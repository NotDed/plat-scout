"""Turn the agent's result into a build card (Markdown) and price the gaps.
Saved to data/builds/<item>-<date>.json/.md."""

import json
import re
import time

import buying
import extract

from . import gamedata, llm
from .loadout import DATA

OUT = DATA / "builds"
MAX_PRICED = 15
SLOT_ORDER = {"aura": -2, "stance": -2, "exilus": -1}


def price_gaps(checks):
    """Every missing mod/arcane across the builds, with the cheapest online seller."""
    market = extract.load_market()
    seen, out = set(), []
    for c in checks:
        for g in c["gaps"]:
            if g["kind"] not in ("mod", "arcane") or g["name"] in seen:
                continue
            seen.add(g["name"])
            entry = {**g}
            m = gamedata.find_mod(g["name"]) or gamedata.find_arcane(g["name"])
            item = market.get(m["uniqueName"]) if m else None
            if item and len(out) < MAX_PRICED:
                try:  # rank 0 is cheapest to buy; rank it up yourself
                    rank, sellers = 0, buying.sellers(item["slug"], rank=0)
                    if not sellers:
                        rank, sellers = None, buying.sellers(item["slug"])
                except Exception:  # market down: still show the gap
                    rank, sellers = 0, []
                entry.update(url=f"https://warframe.market/items/{item['slug']}", slug=item["slug"],
                             buyRank=rank if item.get("maxRank") else None)
                if sellers:
                    entry["price"] = sellers[0]["price"]
            elif not item:
                entry["note"] = "not tradable: farm it"
            out.append(entry)
    return out


def _slot(s):
    return SLOT_ORDER.get(str(s).lower(), int(s) if str(s).isdigit() else 9)


def render(state):
    t, res = state["target"], state["builds"]
    lines = [f"# {t['item']} — {t['content']}", ""]
    if res.get("meta_summary"):
        lines += [res["meta_summary"], ""]
    gaps_by_name = {g["name"]: g for g in state.get("gaps") or []}
    for b, check in zip(res["builds"], state.get("checks") or [{}] * len(res["builds"])):
        status = "valid" if check.get("ok") else "STILL HAS PROBLEMS: " + "; ".join(check.get("violations", []))
        lines += [f"## {b['title']}", f"Capacity {check.get('used', '?')}/{check.get('capacity', '?')} · {status}"]
        if check.get("stats"):
            s = check["stats"]
            lines.append(f"Strength {s['strength']}% · Duration {s['duration']}% · "
                         f"Range {s['range']}% · Efficiency {s['efficiency']}%")
        lines.append("")
        placement = check.get("placement", {})
        at = {v["name"]: (int(k), v.get("pol")) for k, v in (check.get("layout") or {}).items() if k.isdigit()}
        def slot_of(m):  # where it really goes: the validator's layout (keeps elemental order)
            return at[m["name"]][0] if m["name"] in at else _slot(m["slot"])
        for m in sorted(b["mods"], key=slot_of):
            if not str(m["slot"]).isdigit():
                where = m["slot"]
            elif m["name"] in at:
                i, pol = at[m["name"]]
                where = f"slot {i + 1}" + (f", {pol}" if pol else "")
            else:
                where = (placement.get(m["name"]) or "") + " slot"
            lines.append(f"- **{m['name']}** r{m['rank']} ({where}) — {m.get('why', '')}")
        if check.get("elements") is not None:
            made = " + ".join(f"{e['type']} ({' + '.join(e['from'])})" for e in check["elements"]) or "none"
            lines.append(f"- Elements, in slot order: {made}")
        if b.get("arcanes"):
            lines.append(f"- Arcanes: {', '.join(b['arcanes'])}")
        if b.get("helminth"):
            lines.append(f"- Helminth: {b['helminth']}")
        if b.get("shards"):
            lines.append(f"- Shards: {', '.join(b['shards'])}")
        if b.get("forma"):
            lines.append(f"- Forma: " + ", ".join(f"{k} → {v}" for k, v in b["forma"].items()))
        lines += ["", b["why"], ""]
        need = check.get("gaps", [])
        if need:
            lines.append("**You still need:**")
            for g in need:
                p = gaps_by_name.get(g["name"], {})
                cost = f" — {p['price']}p" if p.get("price") else (f" — {p['note']}" if p.get("note") else "")
                extra = f" (have r{g['have']}, need r{g['rank']})" if g["kind"] == "rank_up" else ""
                count = f" ×{g['count']}" if g.get("count") else ""
                lines.append(f"- {g['name']}{count}{extra}{cost}" + (f" · {g['note']}" if g.get("note") and not p else ""))
            lines.append("")
        if b.get("unverified"):
            lines += ["**Unverified:** " + "; ".join(b["unverified"]), ""]
        if b.get("sources"):
            lines.append("Sources: " + " · ".join(
                f"[{s.get('date') or 'undated'}]({s['url']})" for s in b["sources"] if s.get("url")))
            lines.append("")
    if res.get("next_steps"):
        lines += ["## Next steps"] + [f"{i}. {s}" for i, s in enumerate(res["next_steps"][:5], 1)] + [""]
    return "\n".join(lines)


def save(state, md, thread=None):
    OUT.mkdir(parents=True, exist_ok=True)
    base = re.sub(r"[^a-z0-9]+", "-", state["target"]["item"].lower()).strip("-") + time.strftime("-%Y%m%d-%H%M%S")
    stem, n = base, 1
    while (OUT / f"{stem}.json").exists():  # two builds in the same second
        n += 1
        stem = f"{base}-{n}"
    (OUT / f"{stem}.md").write_text(md)
    keep = {k: state.get(k) for k in ("query", "target", "builds", "checks", "gaps", "research", "usage")}
    ctx = state.get("context") or {}
    try:
        inventory_date = time.strftime("%Y-%m-%d", time.localtime((DATA / "inventory.json").stat().st_mtime))
    except OSError:
        inventory_date = None
    keep.update(current=ctx.get("currentBuild"), inventoryDate=inventory_date,
                ownedItem=ctx.get("owned") is not None)
    keep.update(thread=thread, time=time.strftime("%Y-%m-%d %H:%M"),
                usd=round(sum(llm.cost(u, m) for m, u in (state.get("usage") or {}).items()), 2))
    (OUT / f"{stem}.json").write_text(json.dumps(keep, indent=2, ensure_ascii=False, default=str))
    return OUT / f"{stem}.md"
