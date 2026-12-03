#!/usr/bin/env python3
"""Look up warframe.market prices for every mod in mods.json.

For each tradable mod: lowest and average sell price at rank 0 and at max rank,
plus average completed trades per day over the last 90 days at each rank.
Also works for arcanes: pass arcanes.json and every output file gets an
"arcane-" prefix instead (arcane-prices.json, arcane-sell-candidates.json, ...).

Writes mod-prices.json and mod-prices.csv next to the input file, and rewrites
sell-candidates.json after every mod so you can watch the ranking build up.

Usage:
  python3 prices.py [data/mods.json] [--all-sellers]
  python3 prices.py [data/mods.json] --from-prices   # re-rank only, no API calls

By default only sellers that are online or in game count, because offline
listings are often years old. --all-sellers counts every visible listing.
"""

import csv
import json
import statistics
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

API = "https://api.warframe.market/v2"
API_V1 = "https://api.warframe.market/v1"  # trade statistics only exist in v1
HEADERS = {"Language": "en", "Platform": "pc", "Crossplay": "true",
           "User-Agent": "plat-scout/1.0"}
DELAY = 0.35  # market allows ~3 requests/second: one request per DELAY, across all threads
WORKERS = 3   # items fetched at once; the rate limit above still holds
_turn_lock, _next_turn = threading.Lock(), 0.0


def wait_turn():
    """Block until this thread may send the next request (shared rate limit)."""
    global _next_turn
    with _turn_lock:
        now = time.monotonic()
        wait = _next_turn - now
        _next_turn = max(now, _next_turn) + DELAY
    if wait > 0:
        time.sleep(wait)


def get(path, base=API, key="data"):
    for attempt in range(5):
        wait_turn()
        req = urllib.request.Request(base + path, headers=HEADERS)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.load(r)[key]
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(2 * (attempt + 1))
                continue
            if e.code == 404:
                return None
            raise
        except urllib.error.URLError:
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"giving up on {path}")


TYPICAL_OF = 5  # "average" = median of this many cheapest sellers


def stats(prices, buys=()):
    """Sell-side summary plus the best buy order (instant-sale price).

    "average" is the typical asking price: the median of the few cheapest
    sellers. A plain mean is wrecked by one wishful 300p listing on a
    low-demand item.
    """
    best_buy = max(buys) if buys else None
    if not prices:
        return {"lowest": None, "average": None, "sellers": 0, "bestBuy": best_buy}
    cheapest = sorted(prices)[:TYPICAL_OF]
    return {"lowest": cheapest[0],
            "average": round(statistics.median(cheapest), 1),
            "sellers": len(prices), "bestBuy": best_buy}


# Void Traces to refine a relic from intact to each level.
REFINE_TRACES = {"intact": 0, "exceptional": 25, "flawless": 50, "radiant": 100}


def closed_days(slug):
    """Daily closed-trade statistics for the last 90 days."""
    data = get(f"/items/{slug}/statistics", base=API_V1, key="payload")
    return (data or {}).get("statistics_closed", {}).get("90days", [])


# ---- price cache: one file per item, reused by every scan within max_age ----
CACHE = Path(__file__).resolve().parent / "data" / "cache" / "market"
SETTINGS = Path(__file__).resolve().parent / "data" / "settings.json"
MAX_AGE_MINUTES = 60  # default for "priceMaxAgeMinutes" in data/settings.json
ORDER_KEYS = ("type", "platinum", "rank", "subtype", "visible", "quantity")
DAY_KEYS = ("datetime", "volume", "median", "avg_price", "subtype", "mod_rank")
max_age = None  # seconds; None = from settings, 0 = always fetch (--fresh)


def cache_max_age():
    if max_age is not None:
        return max_age
    try:
        minutes = json.loads(SETTINGS.read_text()).get("priceMaxAgeMinutes", MAX_AGE_MINUTES)
    except (OSError, ValueError):
        minutes = MAX_AGE_MINUTES
    return minutes * 60


def cached(slug, part, fetch):
    """part ("orders" / "days") of an item's cache file, fetched again when stale."""
    path = CACHE / f"{slug}.json"
    try:
        entry = json.loads(path.read_text())
    except (OSError, ValueError):
        entry = {}
    hit, age = entry.get(part), cache_max_age()
    if hit and age and time.time() - hit["time"] < age:
        return hit["data"]
    data = fetch()
    CACHE.mkdir(parents=True, exist_ok=True)
    try:  # re-read: the other part may have been written meanwhile
        entry = json.loads(path.read_text())
    except (OSError, ValueError):
        entry = {}
    entry[part] = {"time": time.time(), "data": data}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(entry, separators=(",", ":")))  # compact: ~1000 files
    tmp.replace(path)
    return data


def prune_cache(days=7):
    """Drop cached prices of items not scanned for a while (sold, no longer owned)."""
    cutoff = time.time() - days * 86400
    for f in CACHE.glob("*.json"):
        if f.stat().st_mtime < cutoff:
            f.unlink(missing_ok=True)


def item_orders(slug):
    """Every visible order for an item, trimmed to what the rankings use."""
    def fetch():
        return [{**{k: x[k] for k in ORDER_KEYS if k in x},
                 "user": {"status": (x.get("user") or {}).get("status")}}
                for x in get(f"/orders/item/{slug}") or []]
    return cached(slug, "orders", fetch)


def item_days(slug):
    """closed_days(), through the cache."""
    return cached(slug, "days", lambda: [{k: d[k] for k in DAY_KEYS if k in d}
                                         for d in closed_days(slug)])


def trade_days(days, subtype=None, rank=None, since=None):
    """Daily closed-trade rows for one subtype / rank, optionally from a date on."""
    return [d for d in days if d.get("volume")
            and (subtype is None or d.get("subtype", subtype) == subtype)
            and (rank is None or d.get("mod_rank", 0) == rank)
            and (since is None or datetime.fromisoformat(d["datetime"]) >= since)]


def sold_price(days, subtype=None, rank=None, since=None):
    """Typical price actually traded over 90 days, or None: the median of each
    day's median price, weighted by how many sold that day (odd days with one
    trade at 48p or 1p barely move it)."""
    rows = trade_days(days, subtype, rank, since)
    if not rows:
        return None
    rows.sort(key=lambda d: d.get("median", d["avg_price"]))
    half, seen = sum(d["volume"] for d in rows) / 2, 0
    for d in rows:
        seen += d["volume"]
        if seen >= half:
            return round(d.get("median", d["avg_price"]), 1)


TREND_DAYS = 7
TREND_MOVE = 15      # % change in price that counts as rising / falling
TREND_MIN_TRADES = 3  # fewer trades than this in the last week = not enough data


def trend(days, subtype=None, rank=None):
    """Last week vs the whole 90 days: price and volume change, and a signal."""
    since = datetime.now(timezone.utc) - timedelta(days=TREND_DAYS)
    week = trade_days(days, subtype, rank, since)
    all_rows = trade_days(days, subtype, rank)
    price7, price90 = sold_price(week), sold_price(all_rows)
    vol7 = sum(d["volume"] for d in week) / TREND_DAYS
    vol90 = sum(d["volume"] for d in all_rows) / 90
    pct = round((price7 / price90 - 1) * 100) if price7 and price90 else None
    vpct = round((vol7 / vol90 - 1) * 100) if vol90 else None
    enough = sum(d["volume"] for d in week) >= TREND_MIN_TRADES and pct is not None
    signal = None
    if enough:
        signal = "rising" if pct >= TREND_MOVE else "falling" if pct <= -TREND_MOVE else "stable"
    return {"price7": price7, "price90": price90, "pricePct": pct,
            "vol7": round(vol7, 2), "vol90": round(vol90, 2), "volumePct": vpct, "signal": signal}


def trades_per_day(days, ranks, subtype=None):
    """Average closed trades per day over the 90-day window, keyed by rank."""
    out = {r: 0 for r in ranks}
    for d in days:
        if subtype and d.get("subtype", subtype) != subtype:
            continue
        r = d.get("mod_rank", 0)
        if r in out:
            out[r] += d["volume"]
    return {r: round(v / 90, 2) for r, v in out.items()}


def progress(n, total, label, started):
    """One-line progress bar with percent and time left, redrawn in place."""
    width = 30
    filled = int(width * n / total)
    elapsed = time.monotonic() - started
    left = int(elapsed / n * (total - n)) if n else 0
    bar = "#" * filled + "-" * (width - filled)
    line = f"[{bar}] {n}/{total} {100 * n // total:3d}%  ~{left // 60}m{left % 60:02d}s left  {label}"
    print("\r" + line[:100].ljust(100), end="", flush=True)


MIN_PRICE = 5          # ignore candidates worth less than this (plat)
MIN_TRADES = 0.3       # ignore candidates trading less than this per day
TOP = 250              # how many candidates to keep in each ranking file
WEEK = 7               # sell-candidates-owned.json: copies the market absorbs in this many days


def write_json(path, data):
    """Write via a temp file so a reader never sees a half-written file."""
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    tmp.replace(path)


def arcane_copies_for(rank):
    """Arcanes rank up by fusing copies: rank r needs (r+1)(r+2)/2 copies."""
    return (rank + 1) * (rank + 2) // 2


def candidates(results):
    """Rank sell options by price x trades/day: plat the market moves per day."""
    return candidates_all(results)[:TOP]


ENDO_BASE = {"Common": 10, "Uncommon": 20, "Rare": 30, "Legendary": 40}
CREDITS_PER_ENDO = 48.3  # fusing costs ~48 credits per endo spent


def endo_to_max(rarity, max_rank):
    """Endo to rank a mod from 0 to max_rank: base x (2^max - 1)."""
    base = ENDO_BASE.get(rarity)
    return base * (2 ** max_rank - 1) if base and max_rank else None


def expected_price(p):
    """What a copy will realistically sell for: the cheapest ask, unless the item
    actually trades for less (relics list at 30p but sell at ~2p in bulk)."""
    low, sold = p.get("lowest"), p.get("soldAvg")
    if sold is not None and p.get("tradesPerDay", 0) >= MIN_TRADES:
        return round(min(low, sold) if low is not None else sold, 1)
    return low


def candidates_all(results):
    out = []
    for r in results:
        a, b = r["rank0"], r["maxRankPrice"]
        options = []
        if r["ownedRank0"]:
            options.append(("sell as rank 0" if r["maxRank"] else "sell", a, r["ownedRank0"]))
            if r["maxRank"] and expected_price(b) and expected_price(a) \
                    and expected_price(b) > expected_price(a):
                if r.get("isArcane"):
                    need = arcane_copies_for(r["maxRank"])
                    if r["ownedRank0"] // need:
                        options.append((f"fuse {need} copies into rank {r['maxRank']}, then sell",
                                        b, r["ownedRank0"] // need))
                else:
                    endo = endo_to_max(r.get("rarity"), r["maxRank"])
                    cost = f" (~{endo:,} endo each)" if endo else ""
                    options.append((f"rank to {r['maxRank']} first, then sell{cost}", b, r["ownedRank0"]))
        if r["ownedMax"] and r["maxRank"]:
            spare = " (spare copy)" if r.get("equipped") else ""
            options.append((f"sell at rank {r['maxRank']} (already maxed){spare}", b, r["ownedMax"]))
        refs = r.get("refinements")
        if refs and r["ownedRank0"] and r.get("subtype") in refs:
            # relics: is refining before selling worth the Void Traces?
            now = REFINE_TRACES[r["subtype"]]
            for sub, p in refs.items():
                if REFINE_TRACES[sub] > now and expected_price(p) \
                        and (not expected_price(a) or expected_price(p) > expected_price(a)):
                    options.append((f"refine to {sub} ({REFINE_TRACES[sub] - now} traces), then sell",
                                    p, r["ownedRank0"]))
        for action, p, copies in options:
            exp = expected_price(p)
            if not exp or exp < MIN_PRICE or p["tradesPerDay"] < MIN_TRADES:
                continue
            rank_up = {}
            if action.startswith("rank to") and endo_to_max(r.get("rarity"), r["maxRank"]):
                endo = endo_to_max(r.get("rarity"), r["maxRank"])
                gain = exp - (expected_price(a) or 0)  # extra plat per copy for ranking it
                rank_up = {"endoCost": endo, "creditCost": round(endo * CREDITS_PER_ENDO),
                           "platPerKEndo": round(gain / endo * 1000, 2)}
            out.append({"name": r["name"], "action": action, "lowestPrice": p["lowest"],
                        "expectedPrice": exp, **rank_up,
                        "averagePrice": p["average"], "tradesPerDay": p["tradesPerDay"],
                        "onlineSellers": p["sellers"], "yourCopies": copies,
                        "bestBuy": p.get("bestBuy"), "ducats": r.get("ducats", 0),
                        "bulk": r.get("bulk", False), "buyDemand": p.get("buyDemand", 0),
                        "soldAvg": p.get("soldAvg"), "trend": p.get("trend"),
                        "vaulted": r.get("vaulted", False),
                        "score": round(exp * p["tradesPerDay"], 1),
                        "url": f"https://warframe.market/items/{r['slug']}",
                        **({"refinements": refs} if refs else {})})
    out.sort(key=lambda c: -c["score"])
    return out


SERIOUS_BUY = 0.5  # buy orders below half the lowest sell price are lowballs, not demand
MAX_BUY_QTY = 30   # "buy 9999" orders are standing bulk offers; count at most this per order


def buyer_demand(buy_orders, lowest_sell):
    """Copies online buyers want at a price close to what sellers ask."""
    if lowest_sell is None:
        return 0
    return sum(min(x.get("quantity", 1), MAX_BUY_QTY) for x in buy_orders
               if x["platinum"] >= lowest_sell * SERIOUS_BUY)


def sellable_copies(trades_per_day, buy_demand=0, bulk=False):
    """How many copies the market should absorb in WEEK days."""
    by_history = trades_per_day * WEEK
    return max(by_history, buy_demand) if bulk else by_history


def owned_candidates(results):
    """Same options, ranked by plat you could make from YOUR copies in a week.

    Copies count only up to what the market trades in WEEK days, so 29 copies
    of a mod that sells once a day count as 7, not 29. Bulk-tradable items
    (one buyer can take many) also count what online buyers want right now.
    """
    out = []
    for c in candidates_all(results):
        sellable = min(c["yourCopies"], sellable_copies(c["tradesPerDay"], c.get("buyDemand", 0),
                                                        c.get("bulk", False)))
        out.append({**c, "sellableIn7Days": round(sellable, 1),
                    "potentialPlat": round(c["expectedPrice"] * sellable)})
    out.sort(key=lambda c: -c["potentialPlat"])
    return out[:TOP]


def volume_candidates(results):
    """Ignore price: rank by copies you own x trades per day (easiest to dump)."""
    out = [{**c, "volumeScore": round(c["yourCopies"] * c["tradesPerDay"], 1)}
           for c in candidates_all(results)]
    out.sort(key=lambda c: -c["volumeScore"])
    return out[:TOP]


DUCAT_RATIO = 10  # Baro rule of thumb: ~10 ducats per plat is a fair trade


def load_sets(out_dir):
    """Part name -> prime sets it belongs to (from set-candidates.json, if scanned)."""
    try:
        sets = json.load(open(out_dir / "set-candidates.json"))["candidates"]
    except (OSError, ValueError, KeyError):
        return {}
    part_of = {}
    for st in sets:
        for p in st.get("parts", []):
            part_of.setdefault(p["name"], []).append(st)
    return part_of


def ducat_candidates(results, part_of=None):
    """Prime parts worth more as ducats (Baro Ki'Teer) than as plat, and safe to give up.

    Plat value = the better of what it sells for and the best buy order. A part is
    kept (not suggested) when it belongs to a set you're close to that's worth
    finishing, or to a complete set, when it's vaulted and rising, or when there's
    no price data at all to judge it."""
    part_of = part_of or {}
    safe, keep = [], []
    for r in results:
        ducats = r.get("ducats", 0)
        if not ducats or not r["ownedRank0"]:
            continue
        a = r["rank0"]
        value = max(expected_price(a) or 0, a.get("bestBuy") or 0) or None
        if value is None:
            continue  # no sales, no sellers, no buyers: can't tell it's junk
        ratio = ducats / value
        if ratio < DUCAT_RATIO:
            continue
        row = {"name": r["name"], "lowestPrice": value, "averagePrice": a["average"],
               "bestBuy": a.get("bestBuy"), "tradesPerDay": a["tradesPerDay"],
               "onlineSellers": a["sellers"], "yourCopies": r["ownedRank0"], "ducats": ducats,
               "trend": a.get("trend"), "vaulted": r.get("vaulted", False),
               "url": f"https://warframe.market/items/{r['slug']}"}
        rising = (a.get("trend") or {}).get("signal") == "rising"
        sets = part_of.get(r["name"], [])
        worth = [st for st in sets if st.get("complete") or (st.get("score") or 0) > 0]
        if worth:
            st = max(worth, key=lambda st: st.get("score") or 0)
            why = (f"keep: completes your full {st['name']} (sells for {st.get('lowestPrice')}p)"
                   if st.get("complete") else f"keep: {st['name']} gains +{st['score']}p if completed")
            keep.append({**row, "action": why, "score": 0})
            continue
        if r.get("vaulted") and rising:
            keep.append({**row, "action": "keep: vaulted and rising in price", "score": 0})
            continue
        if sets:
            st = sets[0]
            reason = f"{st['name']} loses {abs(st.get('score') or 0)}p if completed"
        else:
            reason = "not part of a set you're building"
        safe.append({**row, "score": ducats * r["ownedRank0"],
                     "action": f"trade to Baro: {ducats} ducats each ({ratio:.0f} per plat) · safe: {reason}"})
    safe.sort(key=lambda c: -c["score"])
    return safe + keep  # safe ones first; kept ones listed with the reason


def write_candidates(out_dir, results, progress_text, prefix=""):
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    write_json(out_dir / f"{prefix}sell-candidates.json", {
        "updated": now, "progress": progress_text,
        "score": "expected price x trades per day (last 90 days)",
        "candidates": candidates(results)})
    write_json(out_dir / f"{prefix}sell-candidates-owned.json", {
        "updated": now, "progress": progress_text,
        "score": "expected price x copies you own, capped at what sells in 7 days",
        "candidates": owned_candidates(results)})
    write_json(out_dir / f"{prefix}sell-candidates-volume.json", {
        "updated": now, "progress": progress_text,
        "score": "copies you own x trades per day (price ignored, still >= 5p)",
        "candidates": volume_candidates(results)})
    write_json(out_dir / f"{prefix}ducat-candidates.json", {
        "updated": now, "progress": progress_text,
        "score": f"total ducats (parts worth >= {DUCAT_RATIO} ducats per plat, safe to give up)",
        "candidates": ducat_candidates(results, load_sets(out_dir))})


def rewrite_ducats(out_dir):
    """Redo every ducat list from saved prices once set-candidates.json exists
    (a full scan clears it before the prices step reads it). No API calls."""
    part_of = load_sets(out_dir)
    for source, prefix in (("mods", ""), ("arcanes", "arcane-"), ("items", "item-"),
                           ("relics", "relic-")):
        prices_path = out_dir / ("mod-prices.json" if not prefix else f"{prefix}prices.json")
        try:
            results = json.load(open(prices_path))
            refresh_counts(results, owned_copies(out_dir / f"{source}.json"))
        except (OSError, ValueError):
            continue
        name = out_dir / f"{prefix}ducat-candidates.json"
        old = {}
        try:
            old = json.load(open(name))
        except (OSError, ValueError):
            pass
        write_json(name, {**old, "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
                          "progress": old.get("progress", f"{len(results)}/{len(results)} checked"),
                          "score": f"total ducats (parts worth >= {DUCAT_RATIO} ducats per plat,"
                                   " safe to give up)",
                          "candidates": ducat_candidates(results, part_of)})


def sell_now_worth(results):
    """Plat your spare copies would bring this week, selling as they are
    (no ranking up or refining): expected price x copies the market takes."""
    total = 0
    for r in results:
        for p, copies in ((r["rank0"], r["ownedRank0"]),
                          (r["maxRankPrice"], r["ownedMax"] if r["maxRank"] else 0)):
            price = expected_price(p)
            if price and copies:
                can = sellable_copies(p.get("tradesPerDay", 0), p.get("buyDemand", 0),
                                      r.get("bulk", False))
                total += price * min(copies, can)
    return round(total)


# result files each scan writes, per tab (inputs, caches, history and token are never touched)
OUTPUTS = {
    "mods": ["mod-prices.json", "mod-prices.csv", "sell-candidates*.json", "ducat-candidates.json"],
    "arcanes": ["arcane-prices.*", "arcane-sell-candidates*.json", "arcane-ducat-candidates.json"],
    "items": ["item-prices.*", "item-sell-candidates*.json", "item-ducat-candidates.json"],
    "relics": ["relic-prices.*", "relic-sell-candidates*.json", "relic-ducat-candidates.json",
               "relic-candidates.json"],
    "sets": ["set-candidates.json"],
}


def clear_results(kinds, data_dir=None):
    """Delete previous scan results so tables start empty; returns how many."""
    data_dir = data_dir or Path(__file__).resolve().parent / "data"
    removed = 0
    for kind in kinds:
        for pattern in OUTPUTS.get(kind, []):
            for f in data_dir.glob(pattern):
                f.unlink()
                removed += 1
    return removed


def record_worth(out_dir, kind, results):
    """Append one point to history.jsonl (next to the data) for the worth sparkline."""
    with open(out_dir / "history.jsonl", "a") as f:
        f.write(json.dumps({"time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                            "kind": kind, "worth": sell_now_worth(results)}) + "\n")


def owned_copies(path):
    """Spare copies per item and rank. Equipped copies don't count: they're in use."""
    owned = {}
    for m in json.load(open(path)):
        if "riven" in m:
            continue  # rivens are traded on the separate riven auction market
        # relics: one entry per refinement, priced separately
        o = owned.setdefault((m["uniqueName"], m.get("subtype")),
                             {"name": m["name"], "subtype": m.get("subtype"),
                              "rarity": m.get("rarity"), "owned": 0, "ranks": {}, "equipped": 0})
        if m.get("equipped"):
            o["equipped"] += m["count"]
            continue
        o["owned"] += m["count"]
        o["ranks"][m["rank"]] = o["ranks"].get(m["rank"], 0) + m["count"]
    return owned


def refresh_counts(results, owned):
    """Re-apply spare-copy counts to saved results (matched by name + subtype)."""
    by_name = {(o["name"], o["subtype"]): o for o in owned.values()}
    for r in results:
        o = by_name.get((r["name"], r.get("subtype")))
        if not o:
            continue
        r["owned"], r["equipped"], r["rarity"] = o["owned"], o["equipped"], o["rarity"]
        r["ownedRank0"] = o["ranks"].get(0, 0)
        r["ownedMax"] = o["ranks"].get(r["maxRank"], 0) if r["maxRank"] else 0


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    run(Path(args[0]) if args else Path(__file__).resolve().parent / "data" / "mods.json",
        all_sellers="--all-sellers" in sys.argv, from_prices="--from-prices" in sys.argv,
        fresh="--fresh" in sys.argv)


def price_row(o, item, orders, days, all_sellers):
    """One owned item priced at rank 0 and max rank (relics: every refinement)."""
    max_rank = item.get("maxRank", 0)
    # compare like with like: mods "regular" (not atragraph), relics "intact"...
    base = o["subtype"] or (item.get("subtypes") or [None])[0]
    live = [x for x in orders
            if x.get("visible", True) and x.get("subtype", base) == base
            and (all_sellers or x["user"].get("status") in ("online", "ingame"))]
    def plat(kind, rank):
        return [x["platinum"] for x in live if x["type"] == kind and x.get("rank", 0) == rank]
    def demand(rank):
        sells = plat("sell", rank)
        return buyer_demand([x for x in live if x["type"] == "buy" and x.get("rank", 0) == rank],
                            min(sells) if sells else None)
    r0, rmax = (plat("sell", 0), plat("buy", 0)), (plat("sell", max_rank), plat("buy", max_rank))
    volume = trades_per_day(days, {0, max_rank}, base)
    refinements = None
    if o["subtype"] in REFINE_TRACES:  # relic: price every refinement level
        online = [x for x in orders if x.get("visible", True)
                  and (all_sellers or x["user"].get("status") in ("online", "ingame"))]
        refinements = {}
        for sub in item.get("subtypes", []):
            if sub not in REFINE_TRACES:
                continue
            st = stats([x["platinum"] for x in online if x["type"] == "sell" and x.get("subtype") == sub],
                       [x["platinum"] for x in online if x["type"] == "buy" and x.get("subtype") == sub])
            st["buyDemand"] = buyer_demand([x for x in online
                                            if x["type"] == "buy" and x.get("subtype") == sub],
                                           st["lowest"])
            st["soldAvg"] = sold_price(days, sub)
            st["trend"] = trend(days, sub)
            if st["lowest"] is None and st["soldAvg"]:
                # nobody online selling this level: fall back to what it sold for
                st["lowest"] = st["average"] = round(st["soldAvg"])
                st["fromHistory"] = True
            st["tradesPerDay"] = trades_per_day(days, {0}, sub)[0]
            refinements[sub] = st
    return {"name": o["name"], "slug": item["slug"], "owned": o["owned"],
            "ownedRank0": o["ranks"].get(0, 0), "equipped": o["equipped"],
            "rarity": o["rarity"],
            "ownedMax": o["ranks"].get(max_rank, 0) if max_rank else 0,
            "maxRank": max_rank,
            "isArcane": "arcane_enhancement" in item.get("tags", []),
            "bulk": bool(item.get("bulkTradable")),
            "ducats": item.get("ducats", 0),
            "vaulted": bool(item.get("vaulted")),
            "rank0": {**stats(*r0), "tradesPerDay": volume[0], "buyDemand": demand(0),
                      "soldAvg": sold_price(days, base, 0),
                      "trend": trend(days, base, 0)},
            "maxRankPrice": {**stats(*rmax), "tradesPerDay": volume[max_rank],
                             "buyDemand": demand(max_rank),
                             "soldAvg": sold_price(days, base, max_rank),
                             "trend": trend(days, base, max_rank)},
            **({"subtype": o["subtype"], "refinements": refinements}
               if refinements else {})}


WRITE_EVERY = 2  # seconds between live ranking rewrites while scanning


def run(mods_path, all_sellers=False, from_prices=False, fresh=False):
    global max_age
    mods_path = Path(mods_path).expanduser()
    out_dir = mods_path.parent
    # mods.json -> mod-prices.json + sell-candidates*.json (original names)
    # arcanes.json -> arcane-prices.json + arcane-sell-candidates*.json
    prefix = "" if mods_path.stem == "mods" else mods_path.stem.rstrip("s") + "-"
    prices_name = "mod-prices" if not prefix else f"{prefix}prices"

    owned = owned_copies(mods_path)

    if from_prices:
        # re-rank from a finished mod-prices.json without calling the API, with
        # copy counts refreshed from the source file (e.g. after equipping mods)
        results = json.load(open(out_dir / f"{prices_name}.json"))
        refresh_counts(results, owned)
        write_candidates(out_dir, results, f"{len(results)}/{len(results)} checked", prefix)
        print(f"rewrote the sell-candidates*.json files in {out_dir}")
        return

    if fresh:
        max_age = 0
    prune_cache()
    import extract
    market = extract.load_market()
    todo = sorted(((o, market[ref]) for (ref, _), o in owned.items() if ref in market),
                  key=lambda t: t[0]["name"])
    print(f"{len(owned)} owned, {len(todo)} tradable on warframe.market")
    print(f"live ranking: {out_dir / (prefix + 'sell-candidates.json')}")

    def fetch(item):
        return item_orders(item["slug"]), item_days(item["slug"])

    by_slug = {}  # relics: one row per refinement, one fetch per item
    for o, item in todo:
        by_slug.setdefault(item["slug"], []).append((o, item))
    results, written, n = [], 0.0, 0
    started = time.monotonic()
    with ThreadPoolExecutor(WORKERS) as pool:
        jobs = {pool.submit(fetch, rows[0][1]): rows for rows in by_slug.values()}
        for job in as_completed(jobs):
            orders, days = job.result()
            for o, item in jobs[job]:
                n += 1
                progress(n, len(todo), o["name"], started)
                results.append(price_row(o, item, orders, days, all_sellers))
            if n == len(todo) or time.monotonic() - written >= WRITE_EVERY:
                write_candidates(out_dir, results, f"{n}/{len(todo)} checked", prefix)
                written = time.monotonic()
    print()

    record_worth(out_dir, mods_path.stem, results)
    results.sort(key=lambda r: -(r["maxRankPrice"]["lowest"] or r["rank0"]["lowest"] or 0))
    write_json(out_dir / f"{prices_name}.json", results)
    with open(out_dir / f"{prices_name}.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["name", "owned", "maxRank",
                    "r0_lowest", "r0_average", "r0_sellers", "r0_trades_per_day",
                    "max_lowest", "max_average", "max_sellers", "max_trades_per_day", "url"])
        for r in results:
            a, b = r["rank0"], r["maxRankPrice"]
            w.writerow([r["name"], r["owned"], r["maxRank"],
                        a["lowest"], a["average"], a["sellers"], a["tradesPerDay"],
                        b["lowest"], b["average"], b["sellers"], b["tradesPerDay"],
                        f"https://warframe.market/items/{r['slug']}"])
    print(f"saved {prefix}sell-candidates*.json, {prices_name}.json and .csv in {out_dir}")


if __name__ == "__main__":
    main()
