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
buying.CART = TMP / "cart.json"

calls = {"structured": 0, "research": [], "synth": 0, "asks": []}
item_asked = ["saryn"]  # what intake reads from the request


def structured(model, system, content, schema, effort="low"):
    calls["structured"] += 1
    return {"item": item_asked[-1], "content": "steel path", "playstyle": "nuke",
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
    calls["asks"].append(content[-1]["text"] + content[1]["text"])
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


# the cart gets every missing mod that sells, at rank 0
added = agent.add_gaps_to_cart(state)
assert added == ["Primed Continuity", "Growing Power", "Arcane Energize"], added
cart = buying.load_cart()
assert cart[0]["slug"] == "primed_continuity" and cart[0]["rank"] == 0 and len(cart) == 3, cart
agent.add_gaps_to_cart(state)
assert [x["qty"] for x in buying.load_cart()] == [2, 2, 2]  # same items merge

# past builds: newest first, with the thread to continue it
past = agent.past_builds()
assert len(past) == 2 and past[0]["thread"] == thread and past[0]["md"].exists(), past
assert past[0]["usd"] is not None

# another item on the same thread, research off: nothing of Saryn's carries over
item_asked.append("excalibur")
state, _, _ = agent.ask("now excalibur", thread=thread, no_research=True)
assert state["target"]["item"].startswith("Excalibur"), state["target"]
assert "Previous builds" not in calls["asks"][-1] and "Saryn runs strength" not in calls["asks"][-1]
assert state["research"] == {}, state["research"]

# interrupted at the build step (cancel, crash): resume finishes it without redoing research
item_asked.append("saryn")
crash = {"left": 1}
synth_run = run


def crashing_run(*a, **k):
    if k.get("stop_tool") == "submit_builds" and crash["left"]:
        crash["left"] -= 1
        raise KeyboardInterrupt  # what a killed worker looks like from the graph's side
    return synth_run(*a, **k)


llm.run = crashing_run
research_before = len(calls["research"])
try:
    agent.ask("saryn prime for eso", thread="crash1")
    raise AssertionError("should have been interrupted")
except KeyboardInterrupt:
    pass
research_done = len(calls["research"]) - research_before
assert research_done == len(graph.BRANCHES), research_done
state, _, usd = agent.resume("crash1")
assert len(calls["research"]) - research_before == research_done, "research ran again on resume"
assert state["report"] and state["saved"].endswith(".json") and usd > 0, state.get("saved")

# a research branch that fails still counts what it spent
def failing(model, system, content, tools=(), server_tools=(), effort="medium", stop_tool=None,
            on_progress=None):
    raise llm.AgentError("boom", {"input": 5000, "output": 0, "cache_read": 0, "web_searches": 2})
llm.run = failing
out = graph.run_research({"branch": "meta", "target": state["target"], "options": {}}, None)
assert out["usage"][llm.FAST]["web_searches"] == 2 and "failed" in out["research"]["meta"]["summary"]


def api_error(*a, **k):  # e.g. a 400 from the API: still only that branch is lost
    raise RuntimeError("Error code: 400")
llm.run = api_error
out = graph.run_research({"branch": "community", "target": state["target"], "options": {}}, None)
assert "RuntimeError" in out["research"]["community"]["summary"] and "usage" not in out
for _, _, tools in graph.request_shapes():  # Anthropic's web tools can't reach reddit.com
    assert all("reddit.com" not in (t.get("allowed_domains") or []) for t in tools), tools


# progress notes: non-empty thinking blocks reach on_progress, empty ones don't
class Block:
    def __init__(self, type, **kw):
        self.type = type
        self.__dict__.update(kw)


class Stream:
    def __init__(self, blocks):
        self.blocks = blocks

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def __iter__(self):
        for b in self.blocks:
            yield Block("content_block_stop", content_block=b)

    def get_final_message(self):
        usage = Block("usage", input_tokens=10, output_tokens=5, cache_creation_input_tokens=100,
                      cache_read_input_tokens=0, server_tool_use=None)
        return Block("message", content=self.blocks, stop_reason="end_turn", usage=usage)


sent = {}


class Messages:
    def stream(self, **kw):
        sent.update(kw)
        return Stream([Block("thinking", thinking=""),
                       Block("thinking", thinking="Checking  Miasma\nscaling on the wiki."),
                       Block("thinking", thinking=llm.INTERRUPTED),
                       Block("text", text="done")])


import importlib  # noqa: E402
real = importlib.reload(llm)  # the real run(), with a fake client
real._client = Block("client", beta=Block("beta", messages=Messages()))
notes = []
text, usage = real.run(real.SMART, "sys", "hi", on_progress=notes.append)
assert text == "done" and notes == ["Checking Miasma scaling on the wiki."], notes
assert sent["thinking"] == {"type": "adaptive", "display": "updates"}
assert real.UPDATES_BETA in sent["betas"]
assert usage["cache_write"] == 100 and real.cost(usage, real.SMART) > real.cost({**usage, "cache_write": 0}, real.SMART)

shutil.rmtree(TMP)
print("build agent: ok")
