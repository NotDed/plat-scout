"""Background builds: a job runs in its own process, reports progress, can be
cancelled, reads as stopped when its process dies, and can be resumed.

  .venv/bin/python tests/build_jobs.py
"""
import os
import shutil
import signal
import sys
import tempfile
import time
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="plat-scout-jobs-"))
os.environ["PLAT_SCOUT_JOBS"] = str(TMP / "jobs")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from buildagent import jobs  # noqa: E402

WORKER = lambda job_id: [sys.executable, str(ROOT / "tests" / "fake_build_worker.py"), job_id]


def wait(cond, secs=10):
    end = time.time() + secs
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


# a build runs in its own process and records how it ended
job = jobs.start("saryn prime", effort="low", no_research=True, cmd=WORKER)
assert job["status"] == "running" and job["thread"] and job["pid"]
assert wait(lambda: jobs.get(job["id"])["status"] == "done"), jobs.get(job["id"])
done = jobs.get(job["id"])
assert done["usd"] == 0.42 and done["item"] == "Saryn Prime" and Path(done["saved"]).exists(), done
assert jobs.tail(job["id"], 5) == ["researching: meta", "designing the build"]
assert jobs.latest()["id"] == job["id"] and not done["seen"]
jobs.mark_seen(job["id"])
assert jobs.get(job["id"])["seen"]

# a failure keeps the error
job = jobs.start("boom", cmd=WORKER)
assert wait(lambda: jobs.get(job["id"])["status"] == "failed")
assert "400" in jobs.get(job["id"])["error"]

# cancel: the process group is gone, the job says cancelled
job = jobs.start("slow saryn", cmd=WORKER)
assert wait(lambda: jobs.tail(job["id"]) == ["researching: meta"])
assert jobs.running()["id"] == job["id"]
assert jobs.cancel(job["id"])
assert jobs.get(job["id"])["status"] == "cancelled" and jobs.running() is None
try:
    os.kill(job["pid"], 0)
    raise AssertionError("worker still alive after cancel")
except ProcessLookupError:
    pass

# a worker killed from outside (crash, reboot) reads as stopped, not running forever
job = jobs.start("slow excalibur", cmd=WORKER)
assert wait(lambda: jobs.tail(job["id"]) == ["researching: meta"])
os.killpg(job["pid"], signal.SIGKILL)
assert wait(lambda: jobs.get(job["id"])["status"] == "stopped")

# resume picks up the same thread
again = jobs.start(job["query"], thread=job["thread"], resume=True, cmd=WORKER)
assert wait(lambda: jobs.get(again["id"])["status"] == "done")
assert jobs.tail(again["id"]) == ["finishing where it stopped"]
assert jobs.get(again["id"])["thread"] == job["thread"]

# only the newest KEEP folders stay
for n in range(4):
    jobs.start(f"quick {n}", cmd=WORKER)
time.sleep(0.5)
jobs.prune(keep=3)
assert len(list(jobs.JOBS.iterdir())) == 3

shutil.rmtree(TMP)
print("build jobs: ok")
