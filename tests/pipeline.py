"""Pipeline rules without network: trade plan, ducat keep list, subtype stats.

  .venv/bin/python tests/pipeline.py
"""
import io
import json
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import planner  # noqa: E402
import prices  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="plat-scout-test-"))


def price(lowest, tpd=2):
    return {"lowest": lowest, "average": lowest, "sellers": 3, "bestBuy": None,
            "tradesPerDay": tpd, "buyDemand": 0, "soldAvg": None, "trend": None}


def result(name, lowest, copies, ducats=0):
    return {"name": name, "slug": name.lower().replace(" ", "_"), "owned": copies,
            "ownedRank0": copies, "equipped": 0, "rarity": "Rare", "ownedMax": 0, "maxRank": 0,
            "isArcane": False, "bulk": False, "ducats": ducats, "vaulted": False,
            "rank0": price(lowest), "maxRankPrice": price(None, 0)}


def owned(name, copies):
    return {"uniqueName": "/" + name, "name": name, "count": copies, "rank": 0, "rarity": "Rare"}


PARTS = ["Saryn Prime Systems Blueprint", "Saryn Prime Chassis Blueprint"]


def write(name, data):
    (TMP / name).write_text(json.dumps(data))


def setup(set_score):
    write("item-prices.json", [result(PARTS[0], 20, 1), result(PARTS[1], 15, 2),
                               result("Ayatan Anasa Sculpture", 8, 1)])
    write("items.json", [owned(PARTS[0], 1), owned(PARTS[1], 2), owned("Ayatan Anasa Sculpture", 1)])
    write("set-candidates.json", {"candidates": [
        {"name": "Saryn Prime Set", "action": "complete! sell as a set", "complete": True, "lowestPrice": 60, "score": set_score,
         "tradesPerDay": 2, "url": "https://warframe.market/items/saryn_prime_set",
         "parts": [{"name": p, "need": 1, "have": 1} for p in PARTS]}]})


def plan(trades_left=5, mr=5):
    write("inventory.json", {"PlayerLevel": mr, "TradesRemaining": trades_left,
                             "RegularCredits": 10_000_000})
    planner.main()
    return json.loads((TMP / "trade-plan.json").read_text())


planner.DATA = TMP
planner.trading_tax = lambda slugs: {}

# set worth more than its parts: sold whole, its parts only beyond the set's copies
setup(set_score=25)
rows = {r["name"]: r for r in plan()["candidates"]}
assert rows["Saryn Prime Set"]["yourCopies"] == 1, rows
assert PARTS[0] not in rows, "part already inside the set was sold again"
assert rows[PARTS[1]]["yourCopies"] == 1, "only the spare chassis is sold on its own"

# set worth less than its parts: parts are sold, the set isn't
setup(set_score=-5)
rows = {r["name"]: r for r in plan()["candidates"]}
assert "Saryn Prime Set" not in rows, rows
assert rows[PARTS[0]]["yourCopies"] == 1 and rows[PARTS[1]]["yourCopies"] == 2

# no trades left today: nothing planned for day 1
p = plan(trades_left=0)
assert min(r["dayFirst"] for r in p["candidates"]) == 2, p["candidates"]
assert p["todayPlat"] == 0

# ducats: a part of a set worth finishing is kept once set-candidates.json exists
write("item-prices.json", [result(PARTS[0], 2, 1, ducats=45)])
write("items.json", [owned(PARTS[0], 1)])
(TMP / "set-candidates.json").unlink()
prices.rewrite_ducats(TMP)
duc = json.loads((TMP / "item-ducat-candidates.json").read_text())["candidates"]
assert duc[0]["action"].startswith("trade to Baro"), duc
setup(set_score=25)
write("item-prices.json", [result(PARTS[0], 2, 1, ducats=45)])
write("items.json", [owned(PARTS[0], 1)])
prices.rewrite_ducats(TMP)
duc = json.loads((TMP / "item-ducat-candidates.json").read_text())["candidates"]
assert duc[0]["action"].startswith("keep: completes your full Saryn Prime Set"), duc

# trade statistics only count the subtype being priced
day = "2026-11-30T00:00:00+00:00"
days = [{"datetime": day, "volume": 10, "median": 5, "avg_price": 5, "subtype": "small"},
        {"datetime": day, "volume": 2, "median": 40, "avg_price": 40, "subtype": "large"}]
assert prices.sold_price(days, "large", 0) == 40
assert prices.sold_price(days, "small", 0) == 5
assert prices.trades_per_day(days, {0}, "large")[0] == round(2 / 90, 2)
assert prices.sold_price(days) == 5  # no subtype: everything
# items whose statistics carry no subtype still count when one is asked for
plain = [{"datetime": day, "volume": 3, "median": 7, "avg_price": 7}]
assert prices.sold_price(plain, "regular", 0) == 7

# rate limit: 3 threads never send more than 3 requests in any second
calls, lock = [], threading.Lock()


class Reply(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def fake_urlopen(req, timeout=None):
    with lock:
        calls.append((time.monotonic(), req.full_url))
    if "/statistics" in req.full_url:
        return Reply(json.dumps({"payload": {"statistics_closed": {"90days": days}}}).encode())
    return Reply(json.dumps({"data": [{"type": "sell", "platinum": 9, "rank": 0, "visible": True,
                                       "quantity": 1, "user": {"status": "ingame", "id": "x"},
                                       "id": "o1", "createdAt": "2026"}]}).encode())


prices.urllib.request.urlopen = fake_urlopen
workers = [threading.Thread(target=lambda: [prices.get("/x") for _ in range(4)]) for _ in range(3)]
for w in workers:
    w.start()
for w in workers:
    w.join()
times = sorted(t for t, _ in calls)
assert len(times) == 12
assert all(times[i + 3] - times[i] >= 0.99 for i in range(len(times) - 3)), times

# price cache: a second scan within max_age sends no request; --fresh does
prices.CACHE = TMP / "cache"
prices.SETTINGS = TMP / "settings.json"
calls.clear()
orders = prices.item_orders("saryn_prime_set")
assert orders == [{"type": "sell", "platinum": 9, "rank": 0, "visible": True, "quantity": 1,
                   "user": {"status": "ingame"}}], orders
prices.item_days("saryn_prime_set")
assert len(calls) == 2
prices.item_orders("saryn_prime_set"), prices.item_days("saryn_prime_set")
assert len(calls) == 2, "cached prices were fetched again"
prices.max_age = 0
prices.item_orders("saryn_prime_set")
assert len(calls) == 3, "--fresh must ignore the cache"
prices.max_age = None
write("settings.json", {"priceMaxAgeMinutes": 0})
prices.item_days("saryn_prime_set")
assert len(calls) == 4, "priceMaxAgeMinutes 0 = always fetch"

# a full scan: parallel, one fetch per item even with two refinements of a relic
import extract  # noqa: E402
extract.load_market = lambda: {
    "/Arcane": {"slug": "arcane_energize", "maxRank": 5, "tags": ["arcane_enhancement"]},
    "/Relic": {"slug": "neo_v12_relic", "maxRank": 0, "tags": ["relic"], "bulkTradable": True,
               "subtypes": ["intact", "exceptional", "flawless", "radiant"]}}
write("settings.json", {})
write("arcanes.json", [{**owned("Arcane Energize", 2), "uniqueName": "/Arcane"}])
write("relics.json", [{**owned("Neo V12 Relic", 3), "uniqueName": "/Relic", "subtype": "intact"},
                      {**owned("Neo V12 Relic", 1), "uniqueName": "/Relic", "subtype": "radiant"}])
calls.clear()
prices.run(TMP / "arcanes.json")
row = json.loads((TMP / "arcane-prices.json").read_text())[0]
assert row["rank0"]["lowest"] == 9 and row["ownedRank0"] == 2, row
prices.run(TMP / "relics.json")
assert sum("neo_v12_relic" in u for _, u in calls) == 2, calls  # orders + statistics, once
assert len(json.loads((TMP / "relic-prices.json").read_text())) == 2
assert (TMP / "relic-sell-candidates-owned.json").exists()

print("pipeline: ok")
