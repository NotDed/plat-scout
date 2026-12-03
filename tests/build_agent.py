"""The build agent graph end to end, with Claude, the market and the inventory
stubbed: research fans out, a bad build goes back for a fix, gaps get priced,
and a follow-up on the same thread skips research.

  .venv/bin/python tests/build_agent.py      (needs: uv sync --extra agent)
"""
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import buying  # noqa: E402
from buildagent import agent, graph, llm, loadout, report  # noqa: E402

TMP = ROOT / "data" / "test-tmp"
shutil.rmtree(TMP, ignore_errors=True)
TMP.mkdir(parents=True)
agent.DB = TMP / "builds.sqlite"
report.OUT = TMP / "builds"

INV = {"PlayerLevel": 20, "Upgrades": [], "InfestedFoundry": {"ConsumedSuits": []},
       "Suits": [{"ItemType": "/Lotus/Powersuits/Saryn/SarynPrime", "XP": 900000, "Features": 1,
                  "Configs": [{}], "ItemId": {"$oid": "x"}}]}
loadout.load_inventory = lambda: INV
loadout.owned_mods = lambda: {"intensify": {"name": "Intensify", "rank": 5, "count": 1},
                              "streamline": {"name": "Streamline", "rank": 5, "count": 1}}
buying.sellers = lambda slug, rank=None, subtype=None: [{"price": 12}]
report.prices.DELAY = 0

calls = {"structured": 0, "research": [], "synth": 0}


def structured(model, system, content, schema, effort="low"):
    calls["structured"] += 1
    return {"item": "saryn", "content": "steel path", "playstyle": "nuke",
            "constraints": [], "follow_up": calls["structured"] > 1}


BAD = {"title": "Owned", "item": "Saryn Prime", "why": "x",
       "mods": [{"slot": 0, "name": "Continuity", "rank": 5},
                {"slot": 1, "name": "Primed Continuity", "rank": 10}]}
GOOD = {"title": "Owned", "item": "Saryn Prime", "why": "spores go brr",
        "mods": [{"slot": 0, "name": "Intensify", "rank": 5},
                 {"slot": 1, "name": "Primed Continuity", "rank": 10},
                 {"slot": "aura", "name": "Growing Power", "rank": 5}],
        "arcanes": ["Arcane Energize"]}


def run(model, system, content, tools=(), server_tools=(), effort="medium", stop_tool=None, on_progress=None):
    usage = {"input": 1000, "output": 100, "cache_read": 0, "web_searches": 1}
    if stop_tool == "report_findings":
        calls["research"].append(content.split("\n")[0])
        assert model == llm.FAST and server_tools or tools
        return {"summary": "Saryn runs strength", "findings": [{"claim": "x", "url": "https://e.x"}]}, usage
    calls["synth"] += 1
    assert model == llm.SMART
    validate = next(fn for d, fn in tools if d["name"] == "validate_build")
    assert validate(build=GOOD)["ok"]  # the tool the model sees agrees with the graph
    return {"builds": [BAD if calls["synth"] == 1 else GOOD], "meta_summary": "meta",
            "next_steps": ["farm Growing Power"]}, usage


llm.structured, llm.run = structured, run
progress = []
state, thread, usd = agent.ask("best saryn prime for steel path", on_progress=progress.append)

assert len(calls["research"]) == len(graph.BRANCHES), calls
assert calls["synth"] == 2, calls  # the bad build was sent back once
assert state["checks"][0]["ok"], state["checks"]
names = {g["name"]: g for g in state["gaps"]}
assert names["Primed Continuity"]["price"] == 12 and "Intensify" not in names, names
assert "Saryn Prime" in state["report"] and "Primed Continuity" in state["report"]
assert usd > 0 and list(report.OUT.glob("*.md")), usd
assert any("checking slots" in p for p in progress), progress

# follow-up on the same thread: no new research, previous builds are passed in
state, _, _ = agent.ask("swap intensify for something cheaper", thread=thread)
assert len(calls["research"]) == len(graph.BRANCHES), calls
assert calls["synth"] == 3 and len(state["history"]) == 2, (calls, state["history"])

shutil.rmtree(TMP)
print("build agent: ok")
