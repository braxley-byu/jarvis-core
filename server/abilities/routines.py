"""Routines: prompts Jarvis runs on a schedule (cron times in the owner's time zone) or once at a set time, plus
tools to list, pause, delete and run them now. ensure_defaults() adds the built-in routines at start-up."""
import re
from datetime import datetime

from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger

from core.config import owner_tz
from core.scheduler import SCHED, fire
from core.tools import tool


def _tz():
    return owner_tz()


def _id(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:50]


@tool("Create a repeating routine: a prompt you run on a schedule and report the result to the user.",
      name="Short name, e.g. 'morning brief'",
      prompt="Full instructions for future-you, e.g. 'Check unread email from the last day, today's calendar, "
             "and the weather; send a short brief.'",
      cron="5-field cron in the user's local time: minute hour day-of-month month day-of-week. "
           "e.g. '0 8 * * mon-fri' = weekdays 8:00, '*/30 7-22 * * *' = every 30 min from 7am-10pm",
      agent="Optional: which team agent runs it (empty = you)")
def create_routine(name: str, prompt: str, cron: str, agent: str = "") -> str:
    trig = CronTrigger.from_crontab(cron, timezone=_tz())
    job = SCHED.add_job(fire, trig, args=[name, prompt, agent], id=_id(name), name=name, replace_existing=True)
    return f"Routine '{name}' set. Next run: {job.next_run_time:%a %b %d %I:%M %p}."


@tool("Schedule a one-time task or reminder for later.",
      when="Local date-time, ISO format e.g. 2026-11-12T18:30",
      prompt="What to do or say then, e.g. 'Remind Alex to call mom'",
      name="Optional short name", agent="Optional: which team agent does it")
def schedule_once(when: str, prompt: str, name: str = "", agent: str = "") -> str:
    dt = datetime.fromisoformat(when)
    if not dt.tzinfo:
        dt = dt.replace(tzinfo=_tz())
    if dt <= datetime.now(_tz()):
        return "That time is already in the past."
    name = name or f"reminder {dt:%b %d %H:%M}"
    SCHED.add_job(fire, DateTrigger(dt), args=[name, prompt, agent], id=_id(name) + f"-{int(dt.timestamp())}",
                  name=name, replace_existing=True)
    return f"Scheduled '{name}' for {dt:%a %b %d %I:%M %p}."


@tool("List all routines and scheduled tasks.")
def list_routines() -> str:
    jobs = [j for j in SCHED.get_jobs() if len(j.args) >= 2]  # skip built-in housekeeping jobs
    if not jobs:
        return "No routines yet."
    out = []
    for j in jobs:
        nxt = f"{j.next_run_time:%a %b %d %I:%M %p}" if j.next_run_time else "paused"
        agent = j.args[2] if len(j.args) > 2 and j.args[2] else "jarvis"
        out.append(f"- {j.name} (id={j.id}) by {agent}, next: {nxt} | {j.trigger}\n  prompt: {j.args[1][:200]}")
    return "\n".join(out)


@tool("Delete a routine or scheduled task.", routine_id="id from list_routines")
def delete_routine(routine_id: str) -> str:
    try:
        SCHED.remove_job(routine_id)
        return "Deleted."
    except Exception:
        return "No routine with that id."


@tool("Pause or resume a routine.", routine_id="id from list_routines", paused="True to pause, False to resume")
def pause_routine(routine_id: str, paused: bool = True) -> str:
    (SCHED.pause_job if paused else SCHED.resume_job)(routine_id)
    return "Paused." if paused else "Resumed."


@tool("Run a routine right now (as a test or a one-off), without changing its schedule.",
      routine_id="id from list_routines")
async def run_routine_now(routine_id: str) -> str:
    j = SCHED.get_job(routine_id)
    if not j:
        return "No routine with that id."
    import asyncio

    asyncio.get_running_loop().create_task(fire(*j.args))
    return f"Running '{j.name}' now; the result will be sent to the user."


WEEKLY_REVIEW = (
    "Sunday weekly review. This is a conversation to plan the week together, so end with the questions and keep "
    "the whole thing short and readable on a phone. Use what's connected; skip anything that isn't.\n"
    "1) LAST WEEK in two lines: what got done (finished to-dos, routines that ran) and what slipped (to-dos still "
    "open).\n"
    "2) THE WEEK AHEAD: anything unusual on the calendar, busiest day first.\n"
    "3) OPEN LOOPS: promises made, people waiting on a reply, projects that went quiet (project_lookup).\n"
    "Then ask: anything else to plan for this week? Offer to put whatever they say on the calendar or the to-do "
    "list. No emoji.")


def ensure_defaults():
    """Routines every Jarvis starts with, added once (deleting one is respected)."""
    from core.memory import MEMORY
    if not MEMORY.get("weekly_review_added"):
        MEMORY.set("weekly_review_added", True)
        if not SCHED.get_job(_id("weekly review")):
            create_routine("weekly review", WEEKLY_REVIEW, "30 19 * * sun")
    if MEMORY.get("weekly_review_version", 1) < 3:   # upgrade the existing review's instructions (keeps his time)
        MEMORY.set("weekly_review_version", 3)
        job = SCHED.get_job(_id("weekly review"))
        if job:
            name, _prompt, agent = (list(job.args) + ["", "", ""])[:3]
            job.modify(args=[name or "weekly review", WEEKLY_REVIEW, agent])
