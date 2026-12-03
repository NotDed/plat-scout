"""Entry points for the CLI and the TUI."""

import json
import sqlite3
import uuid

from . import loadout, report, rules

DB = loadout.DATA / "builds.sqlite"
EFFORTS = ("low", "medium", "high", "xhigh")
# Rough USD per fresh build: research (4 Sonnet branches + web search) plus the
# Opus build step, which grows with effort. Follow-ups skip the research.
RESEARCH_USD = (0.15, 0.45)
SYNTH_USD = {"low": (0.05, 0.15), "medium": (0.10, 0.30), "high": (0.20, 0.60), "xhigh": (0.35, 1.00)}


def estimate(effort="high", research=True, follow_up=False):
    """(low, high) USD for the next question."""
    lo, hi = SYNTH_USD.get(effort, SYNTH_USD["high"])
    if research and not follow_up:
        lo, hi = lo + RESEARCH_USD[0], hi + RESEARCH_USD[1]
    return lo, hi


def _run(thread, graph_input, on_progress):
    from langgraph.checkpoint.sqlite import SqliteSaver

    from . import llm
    from .graph import build_graph

    conn = sqlite3.connect(DB, check_same_thread=False)
    try:
        graph = build_graph(SqliteSaver(conn))
        config = {"configurable": {"thread_id": thread, "on_progress": on_progress},
                  "recursion_limit": 40}
        state = graph.invoke(graph_input, config)
    finally:
        conn.close()
    usd = sum(llm.cost(u, model) for model, u in (state.get("usage") or {}).items())
    return state, thread, usd


def ask(query, thread=None, effort="high", no_research=False, on_progress=None):
    """Run the agent. Same thread = follow-up on the previous build.
    Returns (final state, thread id, estimated USD)."""
    thread = thread or uuid.uuid4().hex[:8]
    return _run(thread, {"query": query, "options": {"effort": effort, "no_research": no_research}},
                on_progress)


def resume(thread, on_progress=None):
    """Finish a build that stopped (cancelled, crashed) from its last checkpoint:
    steps that already finished, research included, aren't run or paid again."""
    return _run(thread, None, on_progress)


def dry(name):
    """No API calls: what you own of an item and how its current build checks out."""
    owned = loadout.find_owned(name)
    if not owned:
        return f"you don't own anything called {name!r}"
    check = rules.validate({"item": owned["name"], **owned["build"]}, owned, loadout.owned_mods())
    head = {k: owned[k] for k in ("name", "rank", "reactor", "exilus", "forma", "shards")}
    return json.dumps({"owned": head, "polarities": {str(k): v for k, v in owned["polarities"].items()},
                       "currentBuild": owned["build"], "check": check}, indent=2)


def add_gaps_to_cart(state):
    """Missing mods and arcanes that sell on warframe.market -> the BUY tab cart.
    Returns the names added."""
    import buying
    cart, added = buying.load_cart(), []
    for g in state.get("gaps") or []:
        if g.get("slug") and g["kind"] in ("mod", "arcane"):
            cart = buying.add(cart, {"slug": g["slug"], "name": g["name"]}, rank=g.get("buyRank"))
            added.append(g["name"])
    return added


def past_builds():
    """Saved builds, newest first: item, request, when, cost, thread, card path."""
    out = []
    for path in report.OUT.glob("*.json"):
        try:
            b = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        out.append({"item": (b.get("target") or {}).get("item", path.stem), "query": b.get("query", ""),
                    "time": b.get("time") or "", "usd": b.get("usd"), "thread": b.get("thread"),
                    "md": path.with_suffix(".md"), "mtime": path.stat().st_mtime})
    out.sort(key=lambda b: -b["mtime"])
    return out


def preflight():
    """Check every request shape against the API without generating anything.
    Returns [(step, error)] for the ones the API would reject."""
    from . import llm
    from .graph import request_shapes
    return [(name, err) for name, model, tools in request_shapes()
            if (err := llm.check_request(model, tools))]
