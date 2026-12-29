"""2.3: background jobs that survive a restart.

The server restarts itself whenever an update lands, which used to drop any agent job that was still running in the
background. Each background job is now written down before it starts and crossed off when it finishes. On startup,
any job still marked running is started again (at most twice), with a note to the agent that it is picking the work
back up, and Alex gets the result the same way as before.

Master plan 8: per-step checkpoints. Every tool step a background job finishes is written to the job as it happens
(the activity-log row, which already hides keys), so a job picked back up after a restart is told exactly which
steps are done and starts from there instead of from the top.
"""
import asyncio
import contextvars
import time
import uuid

from .memory import MEMORY

KEY = "bg_jobs"
MAX_TRIES = 2
KEEP_DONE = 30
MAX_STEPS = 60
CURRENT: contextvars.ContextVar = contextvars.ContextVar("bg_job", default=None)   # the job this task belongs to


def _all() -> list[dict]:
    return list(MEMORY.get(KEY, []) or [])


def _save(jobs: list[dict]):
    done = [j for j in jobs if j.get("status") != "running"][-KEEP_DONE:]
    MEMORY.set(KEY, [j for j in jobs if j.get("status") == "running"] + done)


def add(agent: str, task: str) -> dict:
    j = {"id": uuid.uuid4().hex[:10], "agent": agent, "task": task, "status": "running",
         "started": time.time(), "tries": 1}
    _save(_all() + [j])
    return j


def finish(jid: str, result: str, status: str = "done"):
    jobs = _all()
    for j in jobs:
        if j["id"] == jid:
            j.update(status=status, ended=time.time(), result=(result or "")[:600])
    _save(jobs)


def step(audit_id, ok: bool):
    """Called after every tool step: inside a background job, a finished step becomes part of its checkpoint."""
    jid = CURRENT.get()
    if not jid or not ok or not audit_id:
        return
    jobs = _all()
    for j in jobs:
        if j["id"] == jid and j.get("status") == "running":
            j["steps"] = (j.get("steps") or [])[-(MAX_STEPS - 1):] + [int(audit_id)]
            j["last_step"] = time.time()
            _save(jobs)
            return


def done_steps(job: dict) -> list[str]:
    """The checkpoint in words: one line per finished step, from the activity log."""
    ids = [int(i) for i in job.get("steps") or []]
    if not ids:
        return []
    rows = MEMORY._q(f"SELECT id, tool, args, result FROM audit WHERE id IN ({','.join('?' * len(ids))}) ORDER BY id",
                     ids).fetchall()
    return [f"- {r['tool']}({(r['args'] or '')[:160]}) -> {(r['result'] or '')[:160]}" for r in rows]


def running() -> list[dict]:
    return [j for j in _all() if j.get("status") == "running"]


def listing() -> list[dict]:
    return sorted(_all(), key=lambda j: -j.get("started", 0))


def resume_text(task: str, job: dict | None = None) -> str:
    done = done_steps(job) if job else []
    if done:
        return ("(Jarvis restarted while you were working on this, so you're picking it back up. These steps already "
                "finished before the restart; don't repeat them, carry on from the next step:\n" + "\n".join(done) +
                ")\n\n" + task)
    return ("(Jarvis restarted while you were working on this, so you're picking it back up. Check what's already "
            "done before redoing anything, so nothing is sent or created twice.)\n\n" + task)


async def resume_all():
    """Start again anything that was cut off by a restart."""
    from .agents import TEAM
    jobs = _all()
    again = []
    for j in jobs:
        if j.get("status") != "running":
            continue
        if j.get("tries", 1) >= MAX_TRIES:
            j.update(status="stopped", ended=time.time(), result="Cut off by restarts twice; not retried again.")
            continue
        j["tries"] = j.get("tries", 1) + 1
        again.append(j)
    _save(jobs)
    for j in again:
        TEAM.run_background(j["agent"], j["task"], job=j)
    return len(again)


def setup(app):
    from aiohttp import web

    async def start(_app):
        async def later():
            await asyncio.sleep(20)   # let tools and channels finish loading first
            try:
                n = await resume_all()
                if n:
                    print(f"[jobs] resumed {n} background job(s) after restart")
            except Exception as e:
                print(f"[jobs] resume failed: {e}")
        _app["jobs_resume"] = asyncio.get_running_loop().create_task(later())

    async def list_jobs(request):
        return web.json_response({"jobs": listing()})

    app.on_startup.append(start)
    app.router.add_get("/api/jobs", list_jobs)
