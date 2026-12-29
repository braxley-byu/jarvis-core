"""Auto-skills (master plan L6): a multi-step job that worked becomes a saved, tested skill.

1. After each turn, worked() decides whether the job qualifies. All of these must hold:
   - the owner asked for it himself (not a routine, webhook, delegated agent, practice run or the improver);
   - it took 3+ tool steps over 2+ different tools (unlock_tools and read_skill don't count);
   - no step failed, timed out or was turned down, and the answer isn't an "I couldn't", step-limit or outage reply;
   - nothing in the turn read outside content (email, web pages, documents, apps): text a stranger wrote never
     shapes one of his playbooks;
   - it didn't change his own code (those jobs have their own skill).
2. draft(): one cheap AI call (the learner's model, Gemini Flash Lite when there's a key; every brain call is counted
   on the cost meter) writes the playbook and a practice test: a request like his and the tools a good run must use.
   It answers SKIP when the job won't come back or an existing skill already covers it.
3. It's saved as skills/auto-<name>.md with "auto: yes" and "status: trial" in its header. Hand-written skills are
   never overwritten.
4. Each night, after the report card, up to TESTS_PER_NIGHT trial skills run their test in practice mode (nothing is
   really sent or changed). A pass needs the judge's "works" and every listed tool called. Two passes keep the skill
   (status: kept); two misses retire it to skills/retired/. Real use counts too: when he asks for the job again and
   it goes cleanly with the skill loaded, that's a pass; when it goes wrong, a miss.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time

from .config import CFG, SKILLS
from .fileio import save_text
from .memory import MEMORY

log = logging.getLogger("jarvis.autoskill")

MIN_STEPS = 3
MIN_TOOLS = 2
PER_DAY = 4              # drafts a day, so a busy day can't run up the AI bill
TESTS_PER_NIGHT = 3
PASSES_TO_KEEP = 2
MISSES_TO_RETIRE = 2
PAUSE = 4                # seconds between practice runs (free model limits)
RETIRED = SKILLS / "retired"

# Jobs from these sources weren't asked for by him in the moment, so they never become skills.
SKIP_SOURCES = {"routine", "webhook", "delegated", "eval", "reportcard", "improver"}
# Tools whose results carry text someone else wrote (stricter than the gate in core/brain.py: any of these in the
# turn and no skill is made, whatever else happened).
OUTSIDE = re.compile(r"^(read_webpage|web_search|research|browser_\w+|email_\w+|read_document|analyze_image|"
                     r"drive_\w+|doc_\w+|sheet_\w+|canvas_(announcements|assignment)|connector_\w+|watch\w*|"
                     r"pc_read_file|pc_capture_screen|look_at_screen|pc_win_\w+|api_\w+|http_request|"
                     r"text_\w+|messages?_\w+|imessage\w*|telegram\w*|slack\w*)$")
OWN_CODE = re.compile(r"^(self_\w+|server_shell|create_tool|create_pc_tool)$")
NOT_STEPS = {"unlock_tools", "read_skill", "save_skill", "delete_skill"}
FAILED = re.compile(r"^\s*(error|tool error|failed|the user denied|practice mode: \w+ was not)|"
                    r"didn'?t finish within|timed out", re.I)
GAVE_UP = re.compile(r"\b(i (couldn'?t|can'?t|cannot|wasn'?t able to|am unable to)|i'?m (not able|unable) to|"
                     r"hit my step limit|lost my connection to my ai)\b", re.I)
_STEP = re.compile(r"^(\w+)\((.*?)\) -> (.*)$", re.S)

_pending: asyncio.Task | None = None


# ---------------- what happened in the turn ----------------

def parse_steps(steps: list[str]) -> list[dict]:
    """The brain's transcript lines look like `tool({args}) -> result`."""
    out = []
    for s in steps or []:
        m = _STEP.match(s)
        if m:
            out.append({"tool": m.group(1), "args": m.group(2), "result": m.group(3)})
    return out


def skills_read(steps: list[str]) -> list[str]:
    names = []
    for s in parse_steps(steps):
        if s["tool"] == "read_skill":
            try:
                names.append(_slug(json.loads(s["args"] or "{}").get("name", "")))
            except Exception:
                m = re.search(r'"name"\s*:\s*"([^"]+)"', s["args"])
                if m:
                    names.append(_slug(m.group(1)))
    return [n for n in names if n]


def clean_run(steps: list[str], answer: str) -> bool:
    parsed = parse_steps(steps)
    if any(FAILED.search(s["result"][:200]) for s in parsed):
        return False
    return not GAVE_UP.search((answer or "")[:600])


def worked(user_text: str, steps: list[str], answer: str, source: str = "") -> tuple[bool, str]:
    """(qualifies, why not). Strict on purpose: a bad playbook repeats the same mistake every time."""
    if source in SKIP_SOURCES or (user_text or "").startswith("[Scheduled routine"):
        return False, "not his own request"
    parsed = parse_steps(steps)
    names = [s["tool"] for s in parsed]
    if any(OUTSIDE.match(n) for n in names):
        return False, "read outside content"
    if any(OWN_CODE.match(n) for n in names):
        return False, "changed his own code"
    real = [n for n in names if n not in NOT_STEPS]
    if len(real) < MIN_STEPS or len(set(real)) < MIN_TOOLS:
        return False, "too few steps"
    if not clean_run(steps, answer):
        return False, "a step failed or he couldn't finish"
    return True, ""


def shape(steps: list[str]) -> str:
    """The job's fingerprint: which tools, in first-use order. The same job asked twice drafts once."""
    seen = []
    for s in parse_steps(steps):
        if s["tool"] not in NOT_STEPS and s["tool"] not in seen:
            seen.append(s["tool"])
    return ">".join(seen)


# ---------------- skill files ----------------

def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")[:60]


def read(path) -> tuple[dict, str]:
    text = path.read_text(encoding="utf-8")
    meta: dict = {}
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", text, re.S)
    body = text
    if m:
        body = m.group(2)
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip()] = v.strip()
    return meta, body


def write(path, meta: dict, body: str):
    head = "\n".join(f"{k}: {str(v).replace(chr(10), ' ')}" for k, v in meta.items())
    save_text(path, f"---\n{head}\n---\n{body.strip()}\n")


def is_auto(meta: dict) -> bool:
    return str(meta.get("auto", "")).lower() in ("yes", "true", "1")


def auto_skills(status: str | None = None) -> list[dict]:
    out = []
    for p in sorted(SKILLS.glob("*.md")):
        meta, _ = read(p)
        if is_auto(meta) and (status is None or meta.get("status") == status):
            out.append({"path": p, **meta})
    return out


def _clean(text: str) -> str:
    text = re.sub(r"https?://\S+", "<link>", text or "")
    return re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "<email>", text)


DRAFT_PROMPT = """You turn a job your assistant just finished for {owner} into a reusable playbook (a "skill"), so
the next time he asks for something like it, it's done the same reliable way.

His request: {user}
Tool steps, in order (tool(arguments) -> start of result):
{steps}
Final answer: {answer}

Skills he already has:
{skills}

Rules:
- If this job is a one-off that won't come back, or a skill above already covers it, reply exactly SKIP.
- Otherwise write a general playbook for this KIND of request (not for today's dates, names or numbers): numbered
  steps naming the tools to call, in order, with any gotcha this run showed. Only use tools from the steps above.
- Add one practice request, worded like {owner} would ask, that this skill should handle, and list the tools a good
  run must call (2 to 4, all from the steps above).
- Never put passwords, card or account numbers, codes, links or email addresses in it.
Reply as JSON only: {{"name": "kebab-case-name", "description": "one line: when to use it", "steps": "1. ...",
"test": "a request like his", "tools": ["tool_a", "tool_b"]}}"""


def _parse_json(text: str) -> dict | None:
    text = (text or "").strip()
    if text.upper().startswith("SKIP"):
        return None
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    return d if isinstance(d, dict) else None


def check_draft(d: dict | None, used: set[str]) -> dict | None:
    """Only a sound draft is saved: a name, steps, a test, and test tools that the job really used."""
    if not d:
        return None
    name = _slug(str(d.get("name", "")))
    steps = str(d.get("steps", "")).strip()
    test = " ".join(str(d.get("test", "")).split())[:240]
    tools = d.get("tools") or []
    if isinstance(tools, str):
        tools = [t.strip() for t in tools.split(",")]
    tools = [str(t).strip() for t in tools if str(t).strip()][:4]
    if not name or len(steps) < 20 or not test or len(tools) < 1:
        return None
    if any(t not in used for t in tools):
        return None
    if re.search(r"https?://|[\w.+-]+@[\w-]+\.[\w.]+|\b\d{12,19}\b|password\s*[:=]", steps + " " + test, re.I):
        return None
    desc = " ".join(str(d.get("description", "")).split())[:160] or f"Doing jobs like: {test[:80]}"
    return {"name": name, "description": desc, "steps": steps[:4000], "test": test, "tools": tools}


def save(draft: dict, now: float | None = None) -> str:
    """Saves a checked draft as auto-<name>.md. Returns the slug, or "" when a hand-written skill has that name."""
    slug = draft["name"] if draft["name"].startswith("auto-") else _slug(f"auto-{draft['name']}")
    path = SKILLS / f"{slug}.md"
    if path.exists() and not is_auto(read(path)[0]):
        return ""
    meta = {"name": slug, "description": draft["description"], "auto": "yes", "status": "trial",
            "test": draft["test"], "tools": ", ".join(draft["tools"]), "passes": 0, "misses": 0,
            "made": time.strftime("%Y-%m-%d", time.localtime(now or time.time()))}
    write(path, meta, draft["steps"])
    return slug


def _today_count() -> tuple[str, int, list[str]]:
    rec = MEMORY.get("autoskill_drafts") or {}
    day = time.strftime("%Y-%m-%d")
    if rec.get("day") != day:
        rec = {"day": day, "count": 0}
    return day, int(rec.get("count", 0)), list(MEMORY.get("autoskill_shapes") or [])


async def draft(user_text: str, steps: list[str], answer: str) -> str:
    """One AI call. Returns the saved skill's name, or "" when nothing was saved."""
    from abilities.skills import list_skill_summaries

    from .brain import BRAIN
    from .learning import _learner_model
    day, count, shapes = _today_count()
    sig = shape(steps)
    if count >= PER_DAY or sig in shapes:
        return ""
    MEMORY.set("autoskill_drafts", {"day": day, "count": count + 1})
    MEMORY.set("autoskill_shapes", (shapes + [sig])[-200:])
    used = {s["tool"] for s in parse_steps(steps)} - NOT_STEPS
    prompt = DRAFT_PROMPT.format(
        owner=CFG.get_path("owner.name", "the user"), user=_clean(user_text)[:1500],
        steps="\n".join(_clean(s)[:300] for s in steps)[:4000], answer=_clean(answer)[:1200],
        skills=list_skill_summaries())
    msg = await BRAIN.complete([{"role": "user", "content": prompt}], [], model=_learner_model(), stick={})
    d = check_draft(_parse_json(getattr(msg, "content", "") or ""), used)
    if not d:
        return ""
    slug = save(d)
    if slug:
        from .events import EVENTS
        EVENTS.emit("learned", text=f"new skill on trial: {slug}")
        log.info("auto-skill drafted: %s", slug)
    return slug


# ---------------- tests and real use ----------------

def _bump(path, passed: bool, why: str = "") -> str:
    """Count one pass or miss. Returns the skill's status after it."""
    meta, body = read(path)
    if not is_auto(meta):
        return meta.get("status", "")
    key = "passes" if passed else "misses"
    meta[key] = int(meta.get(key, 0) or 0) + 1
    meta["last_test"] = time.strftime("%Y-%m-%d") + (f" missed: {why}"[:120] if not passed and why else
                                                     (" passed" if passed else " missed"))
    if meta.get("status") == "trial" and int(meta["passes"]) >= PASSES_TO_KEEP:
        meta["status"] = "kept"
    if int(meta.get("misses", 0)) >= MISSES_TO_RETIRE and meta.get("status") != "kept":
        meta["status"] = "retired"
        RETIRED.mkdir(parents=True, exist_ok=True)
        write(RETIRED / path.name, meta, body)
        path.unlink(missing_ok=True)
        log.info("auto-skill retired: %s", path.stem)
        return "retired"
    write(path, meta, body)
    return meta["status"]


def record_use(steps: list[str], answer: str):
    """A real turn that loaded an auto-skill: a clean run is a pass, a failed one a miss."""
    ok = clean_run(steps, answer)
    for name in skills_read(steps):
        p = SKILLS / f"{name}.md"
        if p.exists() and is_auto(read(p)[0]):
            _bump(p, ok, "" if ok else "a real run went wrong")


def passed(result: dict, tools: list[str]) -> tuple[bool, str]:
    if result.get("verdict") == "ungraded":
        return False, "ungraded"
    called = {t.rstrip("*") for t in result.get("tools", [])}
    missing = [t for t in tools if t not in called]
    if result.get("verdict") != "works":
        return False, result.get("missing") or result.get("note") or result.get("verdict", "")
    if missing:
        return False, "didn't call " + ", ".join(missing)
    return True, ""


async def nightly_tests(limit: int = TESTS_PER_NIGHT) -> list[dict]:
    """Practice-mode runs of the trial skills' tests, oldest test first."""
    from . import evalrun
    trial = sorted(auto_skills("trial"), key=lambda s: s.get("last_test", ""))[:limit]
    done = []
    for s in trial:
        tools = [t.strip() for t in str(s.get("tools", "")).split(",") if t.strip()]
        try:
            r = await evalrun.run_one({"n": f"skill:{s['name']}", "cat": "skill", "text": s.get("test", "")})
        except Exception as e:
            r = {"verdict": "ungraded", "note": f"{type(e).__name__}"}
        ok, why = passed(r, tools)
        status = s.get("status", "trial") if r.get("verdict") == "ungraded" else _bump(s["path"], ok, why)
        done.append({"skill": s["name"], "passed": ok, "why": why, "status": status})
        await asyncio.sleep(PAUSE)
    MEMORY.set("autoskill_last", {"ts": time.time(), "items": done})
    return done


def brief_bits() -> list[str]:
    """For the morning brief's "Overnight" line."""
    last = MEMORY.get("autoskill_last") or {}
    if not last or time.time() - last.get("ts", 0) > 20 * 3600:
        return []
    kept = [i["skill"] for i in last.get("items", []) if i.get("status") == "kept"]
    gone = [i["skill"] for i in last.get("items", []) if i.get("status") == "retired"]
    bits = []
    if kept:
        bits.append("new skill kept: " + ", ".join(kept))
    if gone:
        bits.append("dropped skill: " + ", ".join(gone))
    return bits


def summary() -> dict:
    return {"trial": [s["name"] for s in auto_skills("trial")], "kept": [s["name"] for s in auto_skills("kept")],
            "retired": sorted(p.stem for p in RETIRED.glob("*.md")) if RETIRED.exists() else [],
            "last": MEMORY.get("autoskill_last")}


# ---------------- after each turn ----------------

def after_turn(user_text: str, steps: list[str], answer: str, source: str = ""):
    """Called by the learning loop after every turn. Never blocks the reply and never raises."""
    global _pending
    if not CFG.get_path("learning.auto_skills", True):
        return
    try:
        if source not in SKIP_SOURCES:
            record_use(steps, answer)
        ok, _ = worked(user_text, steps, answer, source)
        if not ok or skills_read(steps):     # a skill already guided this job: it got its tick above
            return
        if _pending and not _pending.done():
            return
        _pending = asyncio.get_running_loop().create_task(_draft_quietly(user_text, list(steps), answer))
    except RuntimeError:
        pass
    except Exception as e:
        log.info("auto-skill check failed: %s", e)


async def _draft_quietly(user_text: str, steps: list[str], answer: str):
    await asyncio.sleep(float(CFG.get_path("learning.delay_seconds", 20)) + 5)
    try:
        await draft(user_text, steps, answer)
    except asyncio.CancelledError:
        pass
    except Exception as e:
        log.warning("auto-skill draft failed: %s", e)
