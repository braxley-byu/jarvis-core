"""The learning loop (the idea comes from Hermes Agent's background review).

After a conversation turn, a quiet reviewer looks at what just happened and
decides whether anything is worth keeping: a new fact about you (memory) or
a workflow worth repeating (skill). It runs in the background, never blocks
replies, and can only touch memory and skills. Every change it makes shows
up in the memory history and can be undone.
"""
from __future__ import annotations

import asyncio
import re
import logging

from .config import CFG
from .events import EVENTS

log = logging.getLogger("learning")
_pending: asyncio.Task | None = None

REVIEW_PROMPT = """You are the quiet note-keeper for {owner}'s assistant. Below is the latest exchange.
Decide if anything should be saved. Be strict: most turns need nothing.

Save a MEMORY (remember / update_memory) only for durable facts {owner} stated or confirmed:
people, accounts, preferences, standing rules, ongoing projects. Never save one-off chatter,
things the assistant guessed, or anything already in the memory list. Never save passwords,
card or account numbers, or ID numbers. If {owner} said something that CHANGES a saved memory (moved, new
job, new port, new class), call remember with replaces=<the old #> so the old one retires instead of both
staying.

Save a PERSON note (person_remember) when {owner} said something lasting about someone in his life: who
they are to him, a commitment he made to them, a preference of theirs. Save a PROJECT note (project_log)
when a decision, a fix, or a next step on one of his projects came up. One fact per call.

If {owner} CORRECTED the assistant ("no, I meant…", "don't do that", "that's wrong"), save the lesson as a
MEMORY phrased as a standing rule ("When X, do Y, not Z") so the mistake isn't repeated.

New SKILLS are made separately (auto-skills: only from jobs that worked, then tested), so don't create
one here. Update an existing skill (read_skill, then save_skill with the same name) only when {owner}
corrected how that job should be done, and keep its steps otherwise as they are.

When finished, or if nothing needs saving, reply with one short line saying what you saved (or "nothing").

CURRENT MEMORIES:
{facts}

CURRENT SKILLS:
{skills}

EXCHANGE:
User: {user}
Tool steps:
{steps}
Assistant: {answer}
"""


# only turns that plausibly teach something are worth a second AI call (this used to run after every turn,
# including ones the PC answered locally for free)
_CUES = re.compile(r"\b(remember|forget|from now on|always|never|usually|prefer|i (?:like|love|hate|want|need|don'?t)|"
                   r"call me|my (?:name|wife|husband|mom|dad|mother|father|brother|sister|son|daughter|friend|roommate|boss|"
                   r"manager|professor|teacher|class|job|work|schedule|birthday|address|car|phone)|i(?:'m| am) (?:a|an|the|at|in|on|going|"
                   r"starting|moving|working)|i (?:work|live|study|go to)|actually|that'?s (?:wrong|not)|not what i|instead|stop|"
                   r"don'?t (?:do|say|use|send|ever)|next time|wrong|correct(?:ion)?)\b", re.I)


_ABOUT_ME = re.compile(r"\b(i|i'm|i've|my|me|we|our)\b", re.I)


def worth_reviewing(user_text: str, steps: list[str]) -> bool:
    t = user_text or ""
    # anything said about himself at some length can hold a lasting fact, even without a cue word
    return len(steps) >= 3 or bool(_CUES.search(t)) or (len(t) > 90 and len(_ABOUT_ME.findall(t)) >= 2)


def schedule_review(user_text: str, steps: list[str], answer: str, source: str = ""):
    """Debounced: only the latest turn is reviewed if several arrive quickly."""
    global _pending
    from . import autoskill
    autoskill.after_turn(user_text, steps, answer, source)   # L6: a job that worked can become a tested skill
    if user_text.startswith("[Scheduled routine") and not steps:
        return
    if not worth_reviewing(user_text, steps):
        return
    if _pending and not _pending.done():
        _pending.cancel()
    try:
        _pending = asyncio.get_running_loop().create_task(_review(user_text, steps, answer))
    except RuntimeError:
        pass


def _learner_model() -> dict | None:
    """2.1: the background note-taker runs on Gemini's free tier when there's a key, so it never spends the Groq
    per-minute token budget that live chat needs. learning.keep_model: true in config.yaml keeps your own choice."""
    m = CFG.get_path("learning.model")
    if CFG.get_path("learning.keep_model", False):
        return m
    from .config import secret
    if secret("GEMINI_API_KEY") and (not m or m.get("provider") == "groq"):
        return {"provider": "gemini", "model": "gemini-flash-lite-latest"}
    return m


async def _review(user_text: str, steps: list[str], answer: str):
    await asyncio.sleep(float(CFG.get_path("learning.delay_seconds", 20)))
    from abilities.skills import list_skill_summaries

    from .brain import BRAIN, Profile
    from .facts import line as facts_line
    from .memory import MEMORY
    from .tools import REGISTRY

    profile = Profile(name="learner", system=lambda: "", learn=False, max_steps=6,
                      allow=["remember", "update_memory", "read_skill", "save_skill", "person_remember", "project_log"])
    prompt = REVIEW_PROMPT.format(
        owner=CFG.get_path("owner.name", "the user"),
        facts="\n".join(facts_line(r) for r in MEMORY.facts()) or "(none)",
        skills=list_skill_summaries(),
        user=user_text[:3000], steps="\n".join(steps)[:4000] or "(none)", answer=answer[:2000])
    messages = [{"role": "user", "content": prompt}]
    tools = [s for s in REGISTRY.schemas() if profile.can_use(s["function"]["name"])]
    stick: dict = {}
    try:
        for _ in range(profile.max_steps):
            msg = await BRAIN.complete(messages, tools, model=_learner_model(), stick=stick)
            if not msg.tool_calls:
                summary = (msg.content or "").strip()
                if summary and summary.lower().strip(". ") != "nothing":
                    EVENTS.emit("learned", text=summary)
                    log.info("learned: %s", summary)
                return
            from .brain import _echo_call

            messages.append({"role": "assistant", "content": msg.content or "",
                             "tool_calls": [_echo_call(c) for c in msg.tool_calls]})
            for c in msg.tool_calls:
                result = await BRAIN.run_tool(c.function.name, c.function.arguments, profile)
                messages.append({"role": "tool", "tool_call_id": c.id, "content": result})
    except asyncio.CancelledError:
        pass
    except Exception as e:
        log.warning("learning review failed: %s", e)
