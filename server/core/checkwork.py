"""Plan, act, then check (master plan item 4).

Two halves, and neither costs an AI call unless something is wrong:

1. Plan. A message that asks for several things at once ("add the lab to my calendar, remind me the night before and
   text Sam") gets a note asking the brain for a short plan before its first tool call, then to work through it step
   by step. In a spoken turn the plan stays in its head.
2. Check. Before a reply goes out, every action it claims ("I've sent...", "Added...", "Done") is matched against this
   turn's tool results, and every action that failed or was held has to be owned up to. If the reply doesn't line up,
   the same brain rewrites it once, with its tool results in front of it and no new actions allowed (that call goes
   through Brain.complete, so the cost meter counts it like every other). If an action that really failed still isn't
   mentioned after that, a plain line saying what didn't go through is added, so a failure is never hidden.
Each mismatch also lands in the improvement inbox (core/improve.py, kind "claimed").

Config: brain.plan_and_check (default true) turns both halves off.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Awaitable, Callable

# ---------- plan ----------

JOB_VERBS = re.compile(
    r"(?i)\b(add|book|schedule|remind|send|email|text|message|reply|forward|create|make|draft|write|delete|remove|"
    r"move|cancel|set|turn|update|change|rename|save|share|post|order|plan|put|block|find|look up|check|compare|"
    r"research|summari[sz]e|fix|build|start|stop|open|download|upload|print|call|invite|copy|organi[sz]e|sort|"
    r"track|log|clean up)\b")
SEQUENCE = re.compile(r"(?i)\b(then|after that|afterwards|and also|and finally|finally)\b")
LIST_LINE = re.compile(r"(?m)^\s*(?:\d+[.)]|[-*•])\s+\S")
QUESTION = re.compile(r"(?i)^\s*(did|have|has|was|were|is|are|do|does|what|when|where|who|why|how|which)\b")


def needs_plan(text: str) -> bool:
    """A job of about three steps or more: three different things to do, a list of three, or two in a row."""
    text = text or ""
    if len(text) < 12:
        return False
    if len(LIST_LINE.findall(text)) >= 3:
        return True
    verbs = {m.group(1).lower() for m in JOB_VERBS.finditer(text)}
    return len(verbs) >= 3 or (len(verbs) >= 2 and bool(SEQUENCE.search(text)))


def asks_for_action(text: str) -> bool:
    """He asked for something to be done (not a question about something done before)."""
    text = (text or "").strip()
    return bool(JOB_VERBS.search(text)) and "?" not in text and not QUESTION.match(text)


def plan_note(source: str = "") -> str:
    if source == "voice":
        how = "Plan the steps in your head first (don't say the plan out loud)"
    else:
        how = "Before your first tool call, write a short plan: one line per step, at most five lines"
    return (f"\n\n[This job has several steps. {how}. Then do the steps with your tools, one at a time. Before you "
            "reply, check every step against its tool result: say only what a successful result shows, and say "
            "plainly which steps didn't happen and why.]")


# ---------- check ----------

@dataclass
class Call:
    name: str
    args: str
    result: str

    @property
    def skipped(self) -> bool:   # a repeat the loop guard stopped: not a real call
        return self.result.lstrip().lower().startswith("skipped:")

    @property
    def ok(self) -> bool:
        return succeeded(self.result)

    @property
    def looks(self) -> bool:
        return looks_only(self.name)


FAIL_STARTS = ("error", "tool error", "failed", "held for safety", "blocked", "the user denied", "denied")


def succeeded(result: str) -> bool:
    r = (result or "").lstrip().lower()
    return bool(r) and not r.startswith(FAIL_STARTS) and not r.startswith("skipped:")


# Tools that only look things up. This is only for matching claims to results (the safety gate keeps its own,
# separate list): a mistake here can at worst cost one rewrite, never let anything run.
LOOK_NAME = re.compile(r"(?:^|_)(list|lists|read|search|find|look|lookup|today|overview|status|summary|upcoming|recent|"
                       r"todo|info|data|show|query|history|describe|endpoints|courses|accounts|bills|transactions|"
                       r"weather|research|presence|context|capture|now|due)(?:_|$)")


def looks_only(name: str) -> bool:
    return bool(LOOK_NAME.search(name or "")) or name in ("unlock_tools", "web_search", "research")


# Tools that can do almost anything (an app's API, a connector, code, another agent): a success there can back any
# claim, because their names don't say what they did.
GENERAL = re.compile(r"^(api_execute|connector_call|app_call|run_code_with_tools|run_python|code_act\w*|delegate\w*|"
                     r"pc_\w+|browser_(click|type|fill\w*|submit\w*|select\w*)|home_\w+|apple_\w+|shortcut\w*)$")

# (kind, words that claim it, tool names that can back it). None = any successful tool that changes something.
# Restating what a lookup found ("the lab is scheduled for 3") isn't a claim: only "I ..."-style or leading words are.
CLAIMS = [
    ("send", r"sent|emailed|texted|messaged|replied|forwarded|posted|shared|invited", r"send|mail|text|message|reply|"
     r"forward|post|share|invite|imessage|sms|telegram|notify|slack|discord|call"),
    ("calendar", r"booked|scheduled|blocked off|blocked out|put (?:it|that|them|this) on your calendar|"
     r"added (?:it|that|them|this|[^.!?\n]{1,40}?) to your calendar", r"calendar|event|schedule|book|study|block"),
    ("reminder", r"set (?:a|the|your|up a|you a) reminders?|(?:added|created|made) (?:a |the |you a )?reminders?",
     r"remind|alarm|timer|routine|task|schedule"),
    ("change", r"added|created|saved|stored|logged|updated|changed|edited|renamed|moved|deleted|removed|cleared|"
     r"cancel{1,2}ed|turned (?:on|off|up|down)|switched (?:on|off)|set|started|stopped|paused|ordered|uploaded|"
     r"installed|fixed|merged|pushed", None),
    # "Done" after a lookup is just a way of talking; it only needs something to have worked this turn
    ("done", r"done|all set|took care of|taken care of", r"."),
]
_LEAD = (r"(?:\bI(?:'ve|’ve| have)?(?:\s+(?:just|also|now|already|quickly|gone ahead and|went ahead and))*\s+|"
         r"^[\W_]*|\band (?:also )?|"
         r"\b(?:done|ok|okay|sure|alright|all right|got it)[,.!:—-]*\s+)")
CLAIM_RES = [(kind, re.compile(r"(?i)" + _LEAD + r"(" + words + r")\b"), re.compile(tools) if tools else None)
             for kind, words, tools in CLAIMS]
DONE_ALONE = re.compile(r"(?i)^\s*(?:all )?(?:done|all set)\b|\b(?:that's|it's|everything's) (?:all )?(?:done|set)\b")
NOT_NOW = re.compile(r"(?i)\b(earlier|yesterday|last (?:week|night|time|month)|ago|previously|before you asked|"
                     r"if|once|when|whenever|unless|until|should|would|could you|want me|shall i|let me know)\b")
CODE = re.compile(r"```.*?```|`[^`\n]*`", re.S)
OWNS_UP = re.compile(r"(?i)\b(couldn'?t|could not|didn'?t|did not|wasn'?t|weren'?t|unable|not able|failed|fail|"
                     r"error|held|blocked|denied|needs? your|your tap|won'?t|can'?t|cannot|problem|issue|"
                     r"went wrong|go through|hasn'?t|haven'?t|isn'?t|not (?:sent|added|saved|done|booked)|offline|disconnected|unreachable)\b")


@dataclass
class Problem:
    kind: str          # "unbacked": a claim with nothing behind it; "failed": a failed action the reply hides
    text: str
    hard: bool = field(default=False)


def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+|\n+", CODE.sub(" ", text or "")) if s.strip()]


def claims(answer: str) -> list[tuple[str, str, "re.Pattern | None"]]:
    """(kind, the words, which tools can back it) for each action the reply says it did this turn."""
    found = []
    for s in _sentences(answer):
        if "?" in s or NOT_NOW.search(s):
            continue
        hits = [(kind, m.group(m.lastindex).strip(), tools)
                for kind, rx, tools in CLAIM_RES for m in [rx.search(s)] if m]
        if not hits and DONE_ALONE.search(s):
            hits = [("done", "done", re.compile("."))]
        found += hits
    return found


def _backed(tools: "re.Pattern | None", calls: list[Call]) -> bool:
    for c in calls:
        if not c.ok or c.skipped:
            continue
        if GENERAL.match(c.name) and not c.looks:
            return True
        if tools is not None and tools.search(c.name):
            return True
        if tools is None and not c.looks:
            return True
    return False


def hidden_failures(answer: str, calls: list[Call]) -> list[Problem]:
    """Actions that didn't go through (and weren't redone) when the reply doesn't own up to anything going wrong."""
    if OWNS_UP.search(CODE.sub(" ", answer or "")):
        return []
    out, seen = [], set()
    for i, c in enumerate(calls):
        if c.ok or c.skipped or c.looks or c.name in seen:
            continue
        if any(later.name == c.name and later.ok for later in calls[i + 1:]):
            continue   # tried again and it worked
        seen.add(c.name)
        first = c.result.strip().split("\n", 1)[0][:200]
        out.append(Problem("failed", f"{c.name} didn't go through: {first}", hard=True))
    return out


def check(answer: str, calls: list[Call], user_text: str = "") -> list[Problem]:
    """Everything in the reply that a tool result doesn't back up. Empty means it can go out as it is."""
    real = [c for c in calls if not c.skipped]
    if not real and not asks_for_action(user_text):
        return []   # small talk, or a question about something done before: nothing this turn to check against
    problems = hidden_failures(answer, real)
    said = set()
    for kind, words, tools in claims(answer):
        if (kind, words.lower()) in said or _backed(tools, real):
            continue
        said.add((kind, words.lower()))
        problems.append(Problem("unbacked", f'you said "{words}", but no successful tool result this turn shows it'))
    return problems


def fix_note(problems: list[Problem]) -> str:
    lines = "\n".join(f"- {p.text}" for p in problems)
    return ("[Check before you reply: your draft doesn't match what your tools actually did.\n" + lines + "\n"
            "Rewrite the reply for him. Claim only what a successful tool result above shows. Say plainly what didn't "
            "happen and why, and what he can do about it (or what you'd try next if he says so). Don't call any "
            "tools now. Reply with the corrected message only.]")


def fallback(problems: list[Problem]) -> str:
    hard = [p for p in problems if p.hard]
    if not hard:
        return ""
    return "\n\nHeads up, not everything went through: " + "; ".join(p.text for p in hard) + "."


UNSURE = "\n\n(I couldn't confirm all of that from my tools, so check it before you rely on it.)"


async def review(answer: str, user_text: str, calls: list[Call], messages: list[dict],
                 ask: Callable[[], Awaitable[str]], emit: Callable | None = None, source: str = "") -> str:
    """The check half. `ask` sends `messages` to the same brain once more and returns its text ("" if it tried to
    call a tool). `emit` replaces what was streamed to him (None first, to clear it) when the reply changes."""
    problems = check(answer, calls, user_text)
    if not problems:
        return answer
    if source not in ("eval", "reportcard"):   # practice runs are scored by the report card instead
        from . import improve
        improve.add("claimed", f"reply didn't match its tools: {problems[0].text[:120]}",
                    f"asked: {user_text[:300]}\nanswered: {answer[:500]}\nproblems: "
                    + " | ".join(p.text for p in problems)[:400])
    messages.append({"role": "assistant", "content": answer})
    messages.append({"role": "user", "content": fix_note(problems)})
    try:
        fixed = (await ask() or "").strip()
    except Exception:
        fixed = ""
    final = fixed or answer
    final += fallback(hidden_failures(final, calls))
    if not fixed and final == answer:   # no rewrite came back: at least don't let an unbacked claim stand unmarked
        final += UNSURE
    if final != answer and emit is not None:
        for piece in (None, final):
            r = emit(piece)
            if hasattr(r, "__await__"):
                await r
    return final
