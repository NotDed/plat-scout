#!/usr/bin/env python3
"""plat-scout: find which of your Warframe items are worth selling."""

import argparse
import json
import sys
from pathlib import Path

import extract
import extras
import fetch_inventory
import planner
import prices

DATA = Path(__file__).resolve().parent / "data"
KINDS = {"mods": ("mods.json", ""), "arcanes": ("arcanes.json", "arcane-"),
         "items": ("items.json", "item-"), "relics": ("relics.json", "relic-")}
RANKINGS = {  # --by value -> (file suffix, field shown as "score")
    "market": ("sell-candidates.json", "score"),
    "owned": ("sell-candidates-owned.json", "potentialPlat"),
    "volume": ("sell-candidates-volume.json", "volumeScore"),
    "ducats": ("ducat-candidates.json", "score"),
    "crack": ("candidates.json", "score"),  # relics only: sell vs crack vs refine
}
SPECIAL = {"sets": "set-candidates.json", "trades": "trade-plan.json"}


def kinds(which):
    return list(KINDS) if which == "all" else [which]


def need(path, hint):
    if not path.exists():
        sys.exit(f"{path.name} not found. Run first: plat-scout {hint}")


def cmd_fetch(a):
    fetch_inventory.fetch(a.auth)


def cmd_extract(a):
    need(DATA / "inventory.json", "fetch")
    extract.main()


def cmd_prices(a):
    if a.fresh:
        prices.max_age = 0  # also for sets / relics in `run`
    for k in kinds(a.kind):
        path = DATA / KINDS[k][0]
        need(path, "extract")
        print(f"== {k}")
        prices.run(path, all_sellers=a.all_sellers)


def cmd_rank(a):
    for k in kinds(a.kind):
        prices.run(DATA / KINDS[k][0], from_prices=True)


def cmd_sets(a):
    need(DATA / "items.json", "extract")
    extras.sets()


def cmd_relics(a):
    need(DATA / "relics.json", "extract")
    extras.relics()


def cmd_plan(a):
    need(DATA / "inventory.json", "fetch")
    planner.main()


def cmd_top(a):
    if a.kind in SPECIAL:
        path, field = DATA / SPECIAL[a.kind], "score"
        need(path, a.kind)
    else:
        name, field = RANKINGS[a.by]
        path = DATA / (KINDS[a.kind][1] + name)
        need(path, f"prices {a.kind}")
    data = json.load(open(path))
    rows = data["candidates"]
    if a.quick:
        rows = [c for c in rows if not c["action"].startswith(("rank to", "fuse", "refine", "buy ", "missing"))]
    rows = rows[:a.n]

    print(f"{a.kind}{'' if a.kind in SPECIAL else ' by ' + a.by}: {data['score']}  ({data['progress']}, {data['updated']})")
    if not rows:
        print("nothing matches")
        return
    w = max(len(c["name"]) for c in rows)
    dash = lambda v: "-" if v is None else v
    def trend(c):
        t = c.get("trend") or {}
        if not t.get("signal"):
            return "-"
        return {"rising": "+", "falling": "-", "stable": "~"}[t["signal"]] + f"{abs(t['pricePct'])}%"
    print(f"{'#':>3}  {'name':<{w}}  {'score':>8}  {'price':>5}  {'buy':>5}  {'avg':>6}  {'/day':>6}  {'trend':>6}  {'own':>5}  action")
    for i, c in enumerate(rows, 1):
        print(f"{i:>3}  {c['name']:<{w}}  {c[field]:>8}  {dash(c.get('lowestPrice')):>5}  "
              f"{dash(c.get('bestBuy')):>5}  {dash(c.get('averagePrice')):>6}  "
              f"{c.get('tradesPerDay', 0):>6}  {trend(c):>6}  {c.get('yourCopies', ''):>5}  {c['action']}")


def cmd_sound(a):
    import alerts
    path, times = alerts.sound_for(a.kind)
    print(f"{a.kind}: {path.name} x{times}" + ("" if alerts.play(a.kind) else "  (could not play)"))


def cmd_tui(a):
    import tui  # textual is only needed for this command
    tui.run()


def cmd_build(a):
    from buildagent import agent, jobs
    if a.job:  # background worker started by the TUI
        jobs.run_job(a.job)
        return
    if a.cancel:
        job = jobs.running()
        print(f"cancelled: {job['query']}" if job and jobs.cancel(job["id"]) else "no build is running")
        return
    if a.resume:
        job = jobs.latest()
        if not job or job["status"] not in ("stopped", "cancelled", "failed"):
            sys.exit("no stopped build to finish")
        print(f"finishing: {job['query']}", file=sys.stderr)
        try:
            state, thread, usd = agent.resume(job["thread"], on_progress=lambda s: print(f"  · {s}", file=sys.stderr))
        except ImportError:
            sys.exit("the build agent needs extra packages: uv sync --extra agent")
        jobs.update(job["id"], status="done", usd=round(usd, 2), saved=state.get("saved"), seen=True,
                    item=(state.get("target") or {}).get("item"))
        print(state["report"])
        return
    if a.list:
        if not agent.past_builds():
            print("no saved builds yet")
        for b in agent.past_builds():
            usd = f"${b['usd']:.2f}" if b["usd"] is not None else ""
            print(f"{b['time']:16}  {b['item'][:24]:24} {usd:>6}  --thread {b['thread'] or '-':8}  {b['query'][:50]}")
        return
    if a.dry:
        print(agent.dry(" ".join(a.query)))
        return
    if a.check:
        try:
            bad = agent.preflight()
        except ImportError:
            sys.exit("the build agent needs extra packages: uv sync --extra agent")
        for name, err in bad:
            print(f"✗ {name}: {err}")
        sys.exit(1 if bad else print("✓ every request the agent sends is accepted (nothing billed)"))
    if not a.query:
        sys.exit('say what to build, e.g. plat-scout build "saryn prime steel path"')
    try:
        state, thread, usd = agent.ask(" ".join(a.query), thread=a.thread, effort=a.effort,
                                       no_research=a.no_research,
                                       on_progress=lambda s: print(f"  · {s}", file=sys.stderr))
    except ImportError:
        sys.exit("the build agent needs extra packages: uv sync --extra agent")
    print(state["report"])
    if a.cart:
        added = agent.add_gaps_to_cart(state)
        print(f"added to the BUY tab cart: {', '.join(added)}" if added else "nothing to buy",
              file=sys.stderr)
    print(f"\n(~${usd:.2f} · follow up with: plat-scout build --thread {thread} \"...\")", file=sys.stderr)


def cmd_run(a):
    cmd_fetch(a)
    cmd_extract(a)
    print(f"cleared {prices.clear_results(['mods', 'arcanes', 'items', 'relics', 'sets'])}"
          " old result files")
    cmd_prices(a)
    cmd_sets(a)
    cmd_relics(a)
    cmd_plan(a)
    print("\ndone. try: plat-scout tui")


def main():
    p = argparse.ArgumentParser(prog="plat-scout", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True, metavar="command")

    s = sub.add_parser("fetch", help="download your inventory (game must be running)")
    s.add_argument("--auth", help="use this '?accountId=...&nonce=...' instead of reading the game")
    s.set_defaults(func=cmd_fetch)

    s = sub.add_parser("extract", help="split the inventory into mods.json, arcanes.json and items.json")
    s.set_defaults(func=cmd_extract)

    for name, func, text in (("prices", cmd_prices, "scan warframe.market (~5 min mods, ~1 min arcanes; seconds if scanned in the last hour)"),
                             ("run", cmd_run, "fetch + extract + prices + sets + relics + plan in one go")):
        s = sub.add_parser(name, help=text)
        s.add_argument("kind", nargs="?", default="all", choices=[*KINDS, "all"])
        s.add_argument("--all-sellers", action="store_true", help="count offline sellers too")
        s.add_argument("--fresh", action="store_true",
                       help="fetch every price again (default: reuse prices fetched in the last hour)")
        s.set_defaults(func=func, auth=None)

    s = sub.add_parser("sets", help="prime sets you own parts of: complete them or not?")
    s.set_defaults(func=cmd_sets)

    s = sub.add_parser("relics", help="relic crack value vs selling (needs prices relics first)")
    s.set_defaults(func=cmd_relics)

    s = sub.add_parser("plan", help="plan today's trades (MR trades/day, credit tax)")
    s.set_defaults(func=cmd_plan)

    s = sub.add_parser("rank", help="rebuild the rankings from saved prices (no API calls)")
    s.add_argument("kind", nargs="?", default="all", choices=[*KINDS, "all"])
    s.set_defaults(func=cmd_rank)

    s = sub.add_parser("top", help="show the best sell candidates in the terminal")
    s.add_argument("kind", nargs="?", default="mods", choices=[*KINDS, *SPECIAL])
    s.add_argument("--by", choices=list(RANKINGS), default="owned",
                   help="market = price x trades/day, owned = plat from your copies (default), "
                        "volume = copies x trades/day, ducats = parts worth more at Baro, "
                        "crack = relics: sell vs crack vs refine")
    s.add_argument("-n", type=int, default=15, help="how many rows (default 15)")
    s.add_argument("--quick", action="store_true", help="hide options that need ranking up or fusing")
    s.set_defaults(func=cmd_top)

    s = sub.add_parser("sound", help="play an alert sound: message (incoming whisper) or done (trade)")
    s.add_argument("kind", nargs="?", default="message", choices=["message", "done"])
    s.set_defaults(func=cmd_sound)

    s = sub.add_parser("build", help="AI build expert: researches the meta and builds from your inventory")
    s.add_argument("query", nargs="*", help='what you want, e.g. "saryn prime steel path"')
    s.add_argument("--thread", help="continue an earlier build conversation")
    s.add_argument("--effort", default="high", choices=["low", "medium", "high", "xhigh", "max"],
                   help="how hard the build step thinks (default high)")
    s.add_argument("--no-research", action="store_true", help="skip web research (cheaper, faster)")
    s.add_argument("--dry", action="store_true", help="no AI: show what you own of the item and check its build")
    s.add_argument("--cart", action="store_true", help="add the missing mods and arcanes to the BUY tab cart")
    s.add_argument("--list", action="store_true", help="list past builds and their thread ids")
    s.add_argument("--cancel", action="store_true", help="cancel the build running in the background")
    s.add_argument("--resume", action="store_true",
                   help="finish the last cancelled or stopped build from where it stopped")
    s.add_argument("--job", help=argparse.SUPPRESS)  # the TUI's background worker
    s.add_argument("--check", action="store_true",
                   help="check the API key and every request shape, without generating anything")
    s.set_defaults(func=cmd_build)

    s = sub.add_parser("tui", help="browse the rankings in an interactive terminal UI")
    s.set_defaults(func=cmd_tui)

    a = p.parse_args()
    a.func(a)


if __name__ == "__main__":
    main()
