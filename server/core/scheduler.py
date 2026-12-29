"""Routines: prompts Jarvis (or one of his agents) runs on a schedule, then reports to you.

Saved in data/jobs.sqlite so they survive restarts.
If a routine's answer is exactly SKIP, nothing is sent (handy for
'only ping me if something important came in').
"""
from __future__ import annotations

import logging

from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from . import channel
from .config import CFG, DATA
from .events import EVENTS

log = logging.getLogger("routines")

SCHED = AsyncIOScheduler(
    jobstores={"default": SQLAlchemyJobStore(url=f"sqlite:///{DATA / 'jobs.sqlite'}")},
    timezone=CFG.get_path("owner.timezone", "America/Denver"),
    job_defaults={"misfire_grace_time": 3600, "coalesce": True},
)


# Saved jobs whose code was removed. Call drop_retired() right after SCHED.start(), before the first job check,
# so a stored job pointing at deleted code is removed quietly instead of failing to load.
RETIRED_JOBS: tuple[str, ...] = ()   # ids of saved jobs whose code was removed


def drop_retired():
    from apscheduler.jobstores.base import JobLookupError
    for jid in RETIRED_JOBS:
        try:
            SCHED.remove_job(jid)
            log.info("removed retired job %s", jid)
        except JobLookupError:
            pass


RETRY_WAITS = (120, 300)   # seconds before the 2nd and 3rd try when no AI model answered


def _brains_down(err: Exception | None = None, answer: str = "") -> bool:
    from .brain import BrainsDown
    return isinstance(err, BrainsDown) or "All brains failed" in (answer or "")[:200]


async def _with_retries(run, name: str) -> str:
    """A routine that lands on a moment when every AI provider is rate-limited or down (it happens on free tiers,
    often at the top of the hour) used to fail for the day: the morning brief just didn't come. Now it waits and
    tries again, twice, before reporting the failure."""
    import asyncio
    waits = list(CFG.get_path("routines.retry_waits", RETRY_WAITS) or [])
    for attempt in range(len(waits) + 1):
        try:
            answer = await run()
        except Exception as e:
            if attempt >= len(waits) or not _brains_down(e):
                raise
        else:
            if attempt >= len(waits) or not _brains_down(answer=answer):
                return answer
        log.warning("routine %s: no AI model answered; trying again in %ss", name, waits[attempt])
        await asyncio.sleep(float(waits[attempt]))
    raise AssertionError("unreachable")


async def fire(name: str, prompt: str, agent: str = ""):
    """Runs one routine. Must stay a top-level function (the job store saves it by name)."""
    from .agents import TEAM
    from .brain import BRAIN, MAIN_CHAT

    ch = channel.OWNER
    token = channel.CURRENT.set(ch)
    EVENTS.emit("routine", name=name, status="running")
    try:
        text = (f"[Scheduled routine '{name}': the user isn't watching right now; do the job and report. "
                f"If there is nothing worth telling them, answer exactly SKIP.]\n{prompt}")
        # its own conversation: routine prompts and SKIPs no longer pile into the history every later turn resends
        answer = await _with_retries(lambda: TEAM.run(agent, text) if agent
                                     else BRAIN.run(f"routine:{name}", text, source="routine"), name)
        if answer.strip().upper() != "SKIP":
            from .memory import MEMORY
            MEMORY.add_message(MAIN_CHAT, "assistant", f"[{name}] {answer}")   # so "tell me more" still works
            await ch.send_text(f"{name}{f' ({agent})' if agent else ''}\n\n{answer}")
        EVENTS.emit("routine", name=name, status="done")
    except Exception as e:
        log.exception("routine %s failed", name)
        EVENTS.emit("routine", name=name, status="failed")
        await ch.send_text(f"Routine '{name}' failed: {e}")
    finally:
        channel.CURRENT.reset(token)
