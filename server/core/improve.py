"""The improvement inbox: one list of what went wrong, so Jarvis can fix what happens most.

Fed all day from his own logs only (never from email or web text): tools that failed or timed out, turns where every
brain failed, answers that say he couldn't do something, slow steps, the owner's thumbs-down and corrections, and the
nightly report card's misses. Each problem has a signature, so repeats add up into a count instead of new rows."""
import hashlib
import json
import re
import time

from .memory import MEMORY

_SCHEMA = """CREATE TABLE IF NOT EXISTS improve_inbox (sig TEXT PRIMARY KEY, kind TEXT, title TEXT, count INTEGER,
first REAL, last REAL, example TEXT, weight REAL, status TEXT DEFAULT 'open', note TEXT DEFAULT '')"""
_ready = False

# how much each kind matters to him, beyond how often it happens
WEIGHT = {"thumbs_down": 5.0, "correction": 4.0, "report_card": 3.0, "couldnt": 2.5, "brains_down": 2.0,
          "tool_error": 1.5, "timeout": 1.5, "slow": 1.0,
          "claimed": 3.0, "site_check": 1.5}   # a reply that claimed an action its tools didn't back (core/checkwork.py)
COULDNT = re.compile(r"\b(i (couldn'?t|can'?t|cannot|wasn'?t able to|am unable to|don'?t have (a |any )?(way|tool|access))|"
                     r"i'?m (not able|unable) to|no tool (for|to))\b", re.I)
_NOISE = re.compile(r"\d+|'[^']{12,}'|\"[^\"]{12,}\"|0x[0-9a-f]+|[0-9a-f]{8,}", re.I)


def _db():
    global _ready
    if not _ready:
        MEMORY._q(_SCHEMA)
        _ready = True


def signature(kind: str, title: str) -> str:
    """Same problem, same signature: numbers, ids and quoted specifics are blurred out."""
    core = _NOISE.sub("#", title.lower())[:160]
    return hashlib.sha1(f"{kind}|{core}".encode()).hexdigest()[:16]


def add(kind: str, title: str, example: str = "") -> str:
    """Count one occurrence. Never raises: this runs inside the brain's hot path."""
    try:
        _db()
        sig = signature(kind, title)
        now = time.time()
        MEMORY._q("INSERT INTO improve_inbox(sig, kind, title, count, first, last, example, weight) VALUES "
                  "(?,?,?,?,?,?,?,?) ON CONFLICT(sig) DO UPDATE SET count=count+1, last=excluded.last, "
                  "example=excluded.example, status=CASE WHEN status='fixed' THEN 'open' ELSE status END",
                  (sig, kind, title[:200], 1, now, now, example[:1200], WEIGHT.get(kind, 1.0)))
        return sig
    except Exception:
        return ""


def tool_failed(name: str, result: str, args: str = ""):
    kind = "timeout" if "timed out" in result.lower() or "timeout" in result.lower() else "tool_error"
    first = result.split("\n", 1)[0]
    add(kind, f"{name}: {first[:140]}", f"args: {args[:400]}\nresult: {result[:700]}")


CORRECTION = re.compile(r"^\s*(no[,.! ]|nope|that'?s (wrong|not (right|it|what i))|wrong|not what i (asked|meant)|"
                        r"you (got|did) (it|that) wrong|actually[, ]|i said|i meant)", re.I)


def turn_finished(user_text: str, answer: str, source: str = "", prev_answer: str = ""):
    if source in ("eval", "reportcard") or not answer:
        return
    if prev_answer and CORRECTION.search(user_text or ""):
        add("correction", f"correction: {user_text[:120]}", f"he said: {user_text[:400]}\nafter: {prev_answer[:600]}")
    if COULDNT.search(answer[:600]):
        m = COULDNT.search(answer)
        add("couldnt", f"couldn't: {answer[max(0, m.start() - 20):m.start() + 120].strip()}",
            f"asked: {user_text[:400]}\nanswered: {answer[:700]}")


def feedback(kind: str, user_text: str, answer: str, note: str = ""):
    """kind: thumbs_down | correction."""
    add(kind, f"{kind.replace('_', ' ')}: {user_text[:120]}", f"asked: {user_text[:400]}\nanswered: {answer[:500]}"
        + (f"\nhis note: {note[:300]}" if note else ""))


def score(row: dict, now: float | None = None) -> float:
    """How much fixing this is worth: how often x how much it matters, fading over two weeks of silence."""
    now = now or time.time()
    fade = max(0.15, 1 - (now - row["last"]) / (14 * 86400))
    return round(row["count"] ** 0.7 * row["weight"] * fade, 2)


def top(n: int = 20, status: str = "open", since_days: int = 30) -> list[dict]:
    _db()
    rows = MEMORY._q("SELECT sig, kind, title, count, first, last, example, weight, status, note FROM improve_inbox "
                     "WHERE status=? AND last >= ?", (status, time.time() - since_days * 86400)).fetchall()
    keys = ("sig", "kind", "title", "count", "first", "last", "example", "weight", "status", "note")
    out = [dict(zip(keys, r)) for r in rows]
    for r in out:
        r["score"] = score(r)
    return sorted(out, key=lambda r: -r["score"])[:n]


def mark(sig: str, status: str, note: str = ""):
    """status: open | working | fixed | wontfix."""
    _db()
    MEMORY._q("UPDATE improve_inbox SET status=?, note=? WHERE sig=?", (status, note[:300], sig))


def text(n: int = 10) -> str:
    rows = top(n)
    if not rows:
        return "The improvement inbox is empty."
    return "\n".join(f"[{r['sig']}] score {r['score']} ({r['count']}x, {r['kind']}): {r['title']}" for r in rows)


def as_json(n: int = 40) -> str:
    return json.dumps([{k: v for k, v in r.items() if k != "example"} for r in top(n)])
