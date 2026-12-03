"""TUI: 7 opens the build expert. API key menu, effort / research toggles, a
question runs the (stubbed) agent, follow-ups reuse the thread, missing parts
go to the cart, past builds reopen their conversation.

  .venv/bin/python tests/build_screen.py
"""
import asyncio
import json
import shutil
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import alerts  # noqa: E402
import buying  # noqa: E402
import tui  # noqa: E402
from buildagent import agent, llm  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="plat-scout-build-"))
alerts.SETTINGS = TMP / "settings.json"
buying.CART = TMP / "cart.json"
llm.KEY_FILE = TMP / "anthropic-key"
llm.os.environ.pop("ANTHROPIC_API_KEY", None)
checked = []
llm.check_key = lambda: checked.append(llm.KEY_FILE.read_text())

asked = []
release = threading.Event()
GAPS = [{"kind": "mod", "name": "Primed Continuity", "slug": "primed_continuity", "buyRank": 0, "price": 12},
        {"kind": "rank_up", "name": "Intensify", "rank": 5, "have": 3},
        {"kind": "mod", "name": "Umbral Intensify", "note": "not tradable: farm it"}]


def fake_ask(query, thread=None, effort="high", no_research=False, on_progress=None):
    asked.append((query, thread, effort, no_research))
    if query == "slow":  # still running when the screen is closed
        release.wait(5)
    on_progress("researching: meta")
    return {"report": f"# Saryn Prime\n\nbuild for {query}", "gaps": GAPS}, "t1", 0.42


agent.ask = fake_ask
agent.preflight = lambda: []
old_md = TMP / "old.md"
old_md.write_text("# Old Excalibur build")
agent.past_builds = lambda: [{"item": "Excalibur", "query": "exca", "time": "2026-11-30 10:00",
                              "usd": 0.5, "thread": "old1", "md": old_md, "mtime": 1}]


async def until(pilot, cond, tries=50):
    for _ in range(tries):
        await pilot.pause(0.05)
        if cond():
            return True
    return False


def text(screen, wid):
    return str(screen.query_one(wid).render())


async def main():
    app = tui.PlatScout()
    async with app.run_test(size=(170, 48)) as pilot:
        await pilot.press("7")
        assert await until(pilot, lambda: isinstance(app.screen, tui.BuildScreen))
        screen = app.screen

        # no key: asking is blocked and says how to set one
        assert "ctrl+k" in text(screen, "#build-status")
        screen.query_one("#build-ask").value = "saryn"
        await pilot.press("enter")
        assert not asked and "ctrl+k" in text(screen, "#build-status")

        # ctrl+k: paste the key, enter saves (600) and checks it
        await pilot.press("ctrl+k")
        assert await until(pilot, lambda: isinstance(app.screen, tui.ApiKeyScreen))
        app.screen.query_one("#key").value = "sk-ant-test"
        await pilot.press("enter")
        assert await until(pilot, lambda: checked == ["sk-ant-test"])
        assert oct(llm.KEY_FILE.stat().st_mode & 0o777) == "0o600"
        assert await until(pilot, lambda: "accepted" in text(app.screen, "#review-body"))
        await pilot.press("escape")
        assert await until(pilot, lambda: app.screen is screen)

        # toggles: shown with a cost estimate, saved, and passed to the agent
        assert "effort high" in text(screen, "#build-opts") and "research on" in text(screen, "#build-opts")
        await pilot.press("ctrl+e")  # high -> xhigh
        await pilot.press("ctrl+r")  # research off
        opts = text(screen, "#build-opts")
        assert "effort xhigh" in opts and "research off" in opts and "~$" in opts, opts
        assert json.loads(alerts.SETTINGS.read_text())["build"] == {"effort": "xhigh", "research": False}

        for q in ("saryn steel path", "cheaper please"):
            screen.query_one("#build-ask").value = q
            await pilot.press("enter")
            assert await until(pilot, lambda: not screen.busy and asked and asked[-1][0] == q)
            await pilot.pause(0.1)
        assert "$0.42" in text(screen, "#build-status")
        assert asked == [("saryn steel path", None, "xhigh", True),
                         ("cheaper please", "t1", "xhigh", True)], asked

        # ctrl+b: the tradable missing mod goes to the cart, nothing else
        await pilot.press("ctrl+b")
        cart = buying.load_cart()
        assert [(x["slug"], x["rank"]) for x in cart] == [("primed_continuity", 0)], cart
        assert "added 1" in text(screen, "#build-status")

        # ctrl+o: open a past build, the next question continues its thread
        await pilot.press("ctrl+o")
        assert await until(pilot, lambda: isinstance(app.screen, tui.BuildListScreen))
        await pilot.press("enter")
        assert await until(pilot, lambda: app.screen is screen and screen.thread == "old1")
        screen.query_one("#build-ask").value = "more range"
        await pilot.press("enter")
        assert await until(pilot, lambda: asked[-1][:2] == ("more range", "old1"))
        await until(pilot, lambda: not screen.busy)

        await pilot.press("ctrl+n")
        assert screen.thread is None
        await pilot.press("escape")
        assert await until(pilot, lambda: not isinstance(app.screen, tui.BuildScreen))

        # esc while the agent runs: the finished answer must not crash the app
        await pilot.press("7")
        assert await until(pilot, lambda: isinstance(app.screen, tui.BuildScreen))
        screen = app.screen
        screen.query_one("#build-ask").value = "slow"
        await pilot.press("enter")
        assert await until(pilot, lambda: asked[-1][0] == "slow")
        assert screen.busy
        await pilot.press("escape")
        assert await until(pilot, lambda: not isinstance(app.screen, tui.BuildScreen))
        release.set()
        assert await until(pilot, lambda: not screen.busy)
        await pilot.pause(0.2)
        assert app.is_running
    shutil.rmtree(TMP)
    print("build screen: ok")


asyncio.run(main())
