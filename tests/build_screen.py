"""TUI: 7 opens the build expert. API key menu, effort / research toggles, builds
run as background processes (tests/fake_build_worker.py, no Claude): closing the
screen keeps them going and the app says when one is ready; ctrl+x cancels,
ctrl+u finishes a stopped one; missing parts go to the cart; past builds reopen.

  .venv/bin/python tests/build_screen.py
"""
import asyncio
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="plat-scout-build-"))
os.environ["PLAT_SCOUT_JOBS"] = str(TMP / "jobs")
os.environ["FAKE_SLOW"] = "5"
os.environ.pop("ANTHROPIC_API_KEY", None)
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import alerts  # noqa: E402
import buying  # noqa: E402
import tui  # noqa: E402
from buildagent import agent, jobs, llm  # noqa: E402

alerts.SETTINGS = TMP / "settings.json"
alerts.alert = lambda *a, **k: "muted"  # no real sounds
buying.CART = TMP / "cart.json"
llm.KEY_FILE = TMP / "anthropic-key"
checked = []
llm.check_key = lambda: checked.append(llm.KEY_FILE.read_text())
agent.preflight = lambda: []

real_start = jobs.start
jobs.start = lambda *a, **k: real_start(*a, **k, cmd=lambda job_id: [
    sys.executable, str(ROOT / "tests" / "fake_build_worker.py"), job_id])

old_md = TMP / "old.md"
old_md.write_text("# Old Excalibur build")
old_md.with_suffix(".json").write_text(json.dumps({"gaps": []}))
agent.past_builds = lambda: [{"item": "Excalibur", "query": "exca", "time": "2026-11-30 10:00",
                              "usd": 0.5, "thread": "old1", "md": old_md, "mtime": 1}]


async def until(pilot, cond, secs=8):
    for _ in range(int(secs / 0.05)):
        await pilot.pause(0.05)
        if cond():
            return True
    return False


def text(screen, wid):
    return str(screen.query_one(wid).render())


def saved_of(job):
    return json.loads(Path(jobs.get(job["id"])["saved"]).read_text())


async def ask(pilot, screen, query):
    screen.query_one("#build-ask").value = query
    await pilot.press("enter")


async def main():
    app = tui.PlatScout()
    async with app.run_test(size=(170, 48)) as pilot:
        await pilot.press("7")
        assert await until(pilot, lambda: isinstance(app.screen, tui.BuildScreen))
        screen = app.screen

        # no key: asking is blocked and says how to set one
        assert "ctrl+k" in text(screen, "#build-status")
        await ask(pilot, screen, "saryn")
        assert jobs.latest() is None and "ctrl+k" in text(screen, "#build-status")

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

        # toggles: shown with a cost estimate, saved, and passed to the build
        await pilot.press("ctrl+e")  # high -> xhigh
        await pilot.press("ctrl+r")  # research off
        opts = text(screen, "#build-opts")
        assert "effort xhigh" in opts and "research off" in opts and "~$" in opts, opts
        assert json.loads(alerts.SETTINGS.read_text())["build"] == {"effort": "xhigh", "research": False, "view": "slots"}

        # a build runs in the background and its card shows when done
        await ask(pilot, screen, "saryn steel path")
        first = jobs.latest()
        assert await until(pilot, lambda: "done" in text(screen, "#build-status"))
        assert "$0.42" in text(screen, "#build-status")
        b = saved_of(first)
        assert (b["effort"], b["no_research"]) == ("xhigh", True), b
        # the slot diagram is the default view: changed slot says what was there
        assert screen.query_one("#build-view").current == "build-slots"
        cells = {str(c.border_title): str(c.render()) for c in screen.query(".slot")}
        assert len(cells) == 10, cells  # aura, exilus, 8 slots
        assert "was Continuity" in cells["2 V"] and "✗12p" in cells["2 V"], cells
        assert "was" not in cells["1 V"] and "empty" in cells["3"], cells
        foot = str(screen.query_one(".grid-foot").render())
        assert "ELEMENTS  Viral" in foot and "was Magnetic + Radiation" in foot, foot
        await pilot.press("ctrl+g")
        assert screen.query_one("#build-view").current == "build-out"
        assert json.loads(alerts.SETTINGS.read_text())["build"]["view"] == "text"
        await pilot.press("ctrl+g")
        assert screen.query_one("#build-view").current == "build-slots"
        # follow-up: same thread
        await ask(pilot, screen, "cheaper please")
        assert await until(pilot, lambda: jobs.latest()["status"] == "done"
                           and jobs.latest()["id"] != first["id"])
        assert jobs.latest()["thread"] == first["thread"]

        # ctrl+b: the missing mod goes to the cart
        assert await until(pilot, lambda: not screen.busy and screen.state is not None)
        await pilot.press("ctrl+b")
        assert [(x["slug"], x["rank"]) for x in buying.load_cart()] == [("primed_continuity", 0)]

        # close the screen mid-build: it keeps going, the app says when it's ready
        await ask(pilot, screen, "slow saryn")
        assert await until(pilot, lambda: screen.busy)
        await ask(pilot, screen, "another one")  # one at a time
        assert "one build at a time" in text(screen, "#build-status")
        await pilot.press("escape")
        assert await until(pilot, lambda: app.build_running, secs=5)
        slow = jobs.latest()
        assert await until(pilot, lambda: jobs.get(slow["id"])["seen"], secs=10)  # notified
        assert jobs.get(slow["id"])["status"] == "done" and not app.build_running
        await pilot.press("7")
        assert await until(pilot, lambda: isinstance(app.screen, tui.BuildScreen))
        screen = app.screen
        assert await until(pilot, lambda: "done" in text(screen, "#build-status"))

        # ctrl+x cancels, ctrl+u finishes it from where it stopped
        await ask(pilot, screen, "slow excalibur")
        assert await until(pilot, lambda: screen.busy)
        await pilot.press("ctrl+x")
        assert await until(pilot, lambda: "cancelled" in text(screen, "#build-status"))
        assert jobs.latest()["status"] == "cancelled"
        await pilot.press("ctrl+u")
        assert await until(pilot, lambda: jobs.latest()["resume"] and jobs.latest()["status"] == "done")
        assert await until(pilot, lambda: not screen.busy and "done" in text(screen, "#build-status"))

        # ctrl+o: open a past build, the next question continues its thread
        await pilot.press("ctrl+o")
        assert await until(pilot, lambda: isinstance(app.screen, tui.BuildListScreen))
        await pilot.press("enter")
        assert await until(pilot, lambda: app.screen is screen and screen.thread == "old1")
        await ask(pilot, screen, "more range")
        assert await until(pilot, lambda: jobs.latest()["thread"] == "old1")
        await until(pilot, lambda: not screen.busy)

        await pilot.press("ctrl+n")
        assert screen.thread is None
        await pilot.press("escape")
    shutil.rmtree(TMP)
    print("build screen: ok")


asyncio.run(main())
