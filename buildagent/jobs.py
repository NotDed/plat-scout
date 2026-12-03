"""Builds as background jobs: each one runs in its own process, so closing the
build screen or quitting the TUI never loses it. Standard library only.

A job is a folder data/builds/jobs/<id>/ with job.json (what was asked, the
process, how it ended) and progress.log (one line per progress note). The
worker is `cli.py build --job <id>`, which calls run_job().
"""

import json
import os
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

from .loadout import DATA

JOBS = Path(os.environ.get("PLAT_SCOUT_JOBS") or DATA / "builds" / "jobs")  # env: tests
REPO = Path(__file__).resolve().parent.parent
KEEP = 20
_procs = {}  # id -> Popen, for jobs this process started (reaps them, no zombies)


def _dir(job_id):
    return JOBS / job_id


def _write(job):
    path = _dir(job["id"]) / "job.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(job, indent=2, ensure_ascii=False))
    tmp.replace(path)


def get(job_id):
    try:
        job = json.loads((_dir(job_id) / "job.json").read_text())
    except (OSError, ValueError):
        return None
    if job.get("status") == "running" and not alive(job):
        job["status"] = "stopped"  # the process died: crash, reboot, killed
    return job


def update(job_id, **fields):
    job = get(job_id)
    if job:
        job.update(fields)
        _write(job)
    return job


def alive(job):
    proc = _procs.get(job["id"])
    if proc is not None:
        return proc.poll() is None
    pid = job.get("pid")
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def latest():
    """The most recently started job, or None."""
    if not JOBS.exists():
        return None
    dirs = sorted((d for d in JOBS.iterdir() if (d / "job.json").exists()),
                  key=lambda d: d.stat().st_mtime_ns)
    for d in reversed(dirs):
        job = get(d.name)
        if job:
            return job
    return None


def running():
    job = latest()
    return job if job and job["status"] == "running" else None


def start(query, thread=None, effort="high", no_research=False, resume=False, cmd=None):
    """Start a build in its own process; returns the job."""
    prune()
    job_id = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
    _dir(job_id).mkdir(parents=True, exist_ok=True)
    job = {"id": job_id, "query": query, "thread": thread or uuid.uuid4().hex[:8], "effort": effort,
           "no_research": no_research, "resume": resume, "started": time.strftime("%Y-%m-%d %H:%M"),
           "status": "running", "pid": None, "usd": None, "saved": None, "item": None,
           "error": None, "seen": False}
    _write(job)
    cmd = cmd(job_id) if callable(cmd) else cmd or [sys.executable, "-u", str(REPO / "cli.py"),
                                                      "build", "--job", job_id]
    with open(_dir(job_id) / "worker.log", "ab") as log:
        proc = subprocess.Popen(cmd, cwd=REPO, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                start_new_session=True)  # survives the TUI quitting
    _procs[job_id] = proc
    return update(job_id, pid=proc.pid)


def progress(job_id, text):
    with open(_dir(job_id) / "progress.log", "a") as f:
        f.write(" ".join(str(text).split()) + "\n")


def tail(job_id, n=1):
    try:
        lines = (_dir(job_id) / "progress.log").read_text().splitlines()
    except OSError:
        return []
    return lines[-n:]


def run_job(job_id, ask=None, resume=None):
    """The worker: run the agent for this job and record how it ended."""
    job = get(job_id)
    if job is None:
        raise SystemExit(f"no job {job_id}")
    if ask is None or resume is None:
        from . import agent
        ask, resume = ask or agent.ask, resume or agent.resume
    update(job_id, pid=os.getpid(), status="running")
    note = lambda text: progress(job_id, text)
    try:
        if job["resume"]:
            state, _, usd = resume(job["thread"], on_progress=note)
        else:
            state, _, usd = ask(job["query"], thread=job["thread"], effort=job["effort"],
                                no_research=job["no_research"], on_progress=note)
    except Exception as e:
        if (get(job_id) or {}).get("status") != "cancelled":
            update(job_id, status="failed", error=f"{type(e).__name__}: {e}")
        return
    if (get(job_id) or {}).get("status") == "cancelled":
        return  # cancelled as it finished: keep it cancelled
    update(job_id, status="done", usd=round(usd, 2), saved=state.get("saved"),
           item=(state.get("target") or {}).get("item"))


def cancel(job_id):
    """Stop a running build. The checkpoint keeps what was finished, for resume."""
    job = get(job_id)
    if not job or job["status"] != "running":
        return False
    try:
        os.killpg(job["pid"], signal.SIGTERM)
    except (ProcessLookupError, PermissionError, TypeError):
        pass
    proc = _procs.get(job_id)
    if proc is not None:
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            os.killpg(job["pid"], signal.SIGKILL)
    update(job_id, status="cancelled", seen=True)
    return True


def mark_seen(job_id):
    update(job_id, seen=True)


def prune(keep=KEEP):
    """Drop the oldest finished job folders beyond `keep`."""
    if not JOBS.exists():
        return
    dirs = sorted(JOBS.iterdir(), key=lambda d: d.stat().st_mtime_ns)
    for d in dirs[:-keep] if len(dirs) > keep else []:
        job = get(d.name)
        if job and job["status"] == "running":
            continue
        for f in d.iterdir():
            f.unlink()
        d.rmdir()
