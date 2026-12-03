"""A build worker process without Claude, for the job tests.

  python tests/fake_build_worker.py <job id>

Writes a saved build next to the jobs folder (PLAT_SCOUT_JOBS). A query
containing "slow" takes FAKE_SLOW seconds (default 30: time to cancel or kill
it), "boom" fails.
"""
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from buildagent import jobs  # noqa: E402

OUT = Path(os.environ["PLAT_SCOUT_JOBS"]).parent


def ask(query, thread=None, effort="high", no_research=False, on_progress=None):
    on_progress("researching: meta")
    if "slow" in query:
        time.sleep(float(os.environ.get("FAKE_SLOW", "30")))
    if "boom" in query:
        raise RuntimeError("Error code: 400 - bad request")
    on_progress("designing the build")
    saved = OUT / f"saryn-{thread}.json"
    layout = {"0": {"name": "Intensify", "rank": 5, "pol": "madurai", "drain": 6, "modPol": "madurai"},
              "1": {"name": "Primed Continuity", "rank": 10, "pol": "madurai", "drain": 8, "modPol": "madurai"},
              "aura": {"name": "Growing Power", "rank": 5, "pol": "madurai", "drain": -14, "modPol": "madurai"}}
    saved.write_text(json.dumps({
        "query": query, "thread": thread, "effort": effort, "no_research": no_research,
        "builds": {"builds": [{"title": "Best with what you own", "arcanes": ["Arcane Energize"],
                               "mods": [{"slot": 0, "name": "Intensify", "rank": 5}]}]},
        "checks": [{"ok": True, "used": 20, "capacity": 60, "kind": "Warframes", "layout": layout,
                    "slots": {"0": "madurai", "1": "madurai", "aura": "madurai"}, "forma": {}, "gaps": [],
                    "elements": [{"type": "Viral", "from": ["Malignant Force", "Primed Cryo Rounds"]}]}],
        "current": {"mods": [{"slot": 0, "name": "Intensify", "rank": 5},
                             {"slot": 1, "name": "Continuity", "rank": 5}], "arcanes": [],
                    "check": {"elements": [{"type": "Magnetic", "from": []}, {"type": "Radiation", "from": []}]}},
        "inventoryDate": "2026-10-15",
        "gaps": [{"kind": "mod", "name": "Primed Continuity", "slug": "primed_continuity",
                  "buyRank": 0, "price": 12}]}))
    saved.with_suffix(".md").write_text(f"# Saryn Prime\n\nbuild for {query}")
    return {"saved": str(saved), "target": {"item": "Saryn Prime"}}, thread, 0.42


def resume(thread, on_progress=None):
    on_progress("finishing where it stopped")
    return ask("resumed", thread=thread, on_progress=lambda s: None)


jobs.run_job(sys.argv[1], ask=ask, resume=resume)
