"""Deep jobs without the PC (master plan 7).

Big jobs (deep research, long analysis, planning) used to need Hermes on his Windows PC. When the PC was off or
asleep, Jarvis had nowhere to send them. deep_job sends a big job to Hermes when the PC is online, and otherwise
to a background agent on the server that runs on the frontier brain (the "deep" tier: gemini-2.5-pro or the deep
brain he picked). The job is written down first (core/jobs.py), so a restart picks it back up, and the result comes
to him in chat like any background job.

Every model call goes through the brain, so it counts on the cost meter, and the provider caps still apply. A day
holds at most deep_jobs.daily_max server-side deep jobs (8 by default) so one runaway day can't spend the month.
Settings: deep_jobs.prefer ("hermes" or "server"), deep_jobs.daily_max.
"""
from __future__ import annotations

import logging
from datetime import datetime

from core.config import CFG
from core.memory import MEMORY
from core.tools import REGISTRY, tool

log = logging.getLogger("deep_job")
AGENT = "deep"
HERMES = "pc_ask_hermes_bg"


def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def used_today() -> int:
    d = MEMORY.get("deep_jobs_day") or {}
    return int(d.get(_today(), 0))


def _count():
    MEMORY.set("deep_jobs_day", {_today(): used_today() + 1})


def hermes_online() -> bool:
    return REGISTRY.get(HERMES) is not None


def _reply_ok(res) -> bool:
    t = str(res or "")
    return bool(t) and not t.startswith(("PC error", "Can't reach Hermes", "Couldn't start Hermes")) and \
        "offline" not in t.lower()[:80]


async def start(task: str) -> dict:
    """Send one big job where it can run now. Returns {"where": "hermes"|"server"|"none", "text"}."""
    task = (task or "").strip()
    if not task:
        return {"where": "none", "text": "No job given."}
    prefer = str(CFG.get_path("deep_jobs.prefer", "hermes"))
    if prefer != "server" and hermes_online():
        try:
            res = await REGISTRY.get(HERMES).call({"task": task})
            if _reply_ok(res):
                return {"where": "hermes", "text": str(res)}
            log.info("Hermes didn't take the job (%s); running it on the server", str(res)[:120])
        except Exception as e:
            log.info("Hermes unreachable (%s); running it on the server", e)
    cap = int(CFG.get_path("deep_jobs.daily_max", 8))
    if used_today() >= cap:
        return {"where": "none", "text": f"That's {cap} big jobs on the server today, the daily limit that keeps the "
                                         "monthly AI budget safe. Ask again tomorrow, or turn the PC on for Hermes."}
    from core.agents import TEAM
    _count()
    ack = TEAM.run_background(AGENT, task)
    return {"where": "server", "text": ack + " (Running on the strongest brain on the server, since the PC is off.)"}


@tool("Hand a big, slow, brain-power job (deep research, long analysis or planning, a long write-up) to a worker "
      "IN THE BACKGROUND and get an instant acknowledgement. It goes to Hermes when his PC is on, otherwise to a "
      "background agent on the strongest brain on the server, so it works even when the PC is off. The result "
      "reaches him in chat when done. After calling it, tell him in one line you're on it, then carry on. Never "
      "use it for quick questions: answer those yourself.",
      task="The full job, written as a complete standalone instruction with every detail the worker needs.")
async def deep_job(task: str) -> str:
    return (await start(task))["text"]


def agent_spec() -> dict:
    """The built-in deep worker (like 'helper'): every tool but the lead's own, the deep brain, room for long work."""
    return {"name": AGENT, "title": "Deep worker",
            "role": "Big jobs that need long research, careful analysis or a plan, done in the background on the "
                    "strongest brain, ending with one clear write-up of the result.",
            "instructions": "Work step by step: plan, gather what you need with your tools, check your facts, then "
                            "write the result. Say plainly what you couldn't find or check. Never send, buy, post "
                            "or change anything outside Jarvis unless the task says to.",
            "tools": ["*"], "max_steps": int(CFG.get_path("deep_jobs.max_steps", 40))}
