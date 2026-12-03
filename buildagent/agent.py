"""Entry points for the CLI and the TUI."""

import json
import sqlite3
import uuid

from . import loadout, rules

DB = loadout.DATA / "builds.sqlite"


def ask(query, thread=None, effort="high", no_research=False, on_progress=None):
    """Run the agent. Same thread = follow-up on the previous build.
    Returns (final state, thread id, estimated USD)."""
    from langgraph.checkpoint.sqlite import SqliteSaver

    from . import llm
    from .graph import build_graph

    thread = thread or uuid.uuid4().hex[:8]
    conn = sqlite3.connect(DB, check_same_thread=False)
    try:
        graph = build_graph(SqliteSaver(conn))
        config = {"configurable": {"thread_id": thread, "on_progress": on_progress},
                  "recursion_limit": 40}
        state = graph.invoke({"query": query, "options": {"effort": effort, "no_research": no_research}},
                             config)
    finally:
        conn.close()
    usd = sum(llm.cost(u, model) for model, u in (state.get("usage") or {}).items())
    return state, thread, usd


def dry(name):
    """No API calls: what you own of an item and how its current build checks out."""
    owned = loadout.find_owned(name)
    if not owned:
        return f"you don't own anything called {name!r}"
    check = rules.validate({"item": owned["name"], **owned["build"]}, owned, loadout.owned_mods())
    head = {k: owned[k] for k in ("name", "rank", "reactor", "exilus", "forma", "shards")}
    return json.dumps({"owned": head, "polarities": {str(k): v for k, v in owned["polarities"].items()},
                       "currentBuild": owned["build"], "check": check}, indent=2)
