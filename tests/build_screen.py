"""TUI: 7 opens the build expert, a question runs the (stubbed) agent, the
answer shows as Markdown and a follow-up reuses the thread.

  .venv/bin/python tests/build_screen.py
"""
import asyncio
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import tui  # noqa: E402
from buildagent import agent  # noqa: E402

asked = []
release = threading.Event()


def fake_ask(query, thread=None, effort="high", no_research=False, on_progress=None):
    asked.append((query, thread))
    if query == "slow":  # still running when the screen is closed
        release.wait(5)
    on_progress("researching: meta")
    return {"report": f"# Saryn Prime\n\nbuild for {query}"}, "t1", 0.42


agent.ask = fake_ask


async def until(pilot, cond, tries=50):
    for _ in range(tries):
        await pilot.pause(0.05)
        if cond():
            return True
    return False


async def main():
    app = tui.PlatScout()
    async with app.run_test(size=(170, 48)) as pilot:
        await pilot.press("7")
        assert await until(pilot, lambda: isinstance(app.screen, tui.BuildScreen))
        screen = app.screen
        for text in ("saryn steel path", "cheaper please"):
            screen.query_one("#build-ask").value = text
            await pilot.press("enter")
            assert await until(pilot, lambda: not screen.busy and len(asked) and asked[-1][0] == text)
            await pilot.pause(0.1)
        status = str(screen.query_one("#build-status").render())
        assert "$0.42" in status, status
        assert asked == [("saryn steel path", None), ("cheaper please", "t1")], asked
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
    print("build screen: ok")


asyncio.run(main())
