"""Memory that stays right (master plan 5).

Three parts, all free (no AI calls; meaning search uses the small embedding model that already runs on the server):

1. Dated facts that retire what they replace. Every fact carries when it was saved, last changed and last confirmed.
   A newer fact about the same thing ("Alex's Arduino is on COM5" after "...is on COM4") retires the older one
   instead of sitting beside it. The old one stays in the database, marked retired, and one undo brings it back.
   Same-thing detection is cautious on purpose: "X's thing is ...", "X lives in ...", "X works at ...", with the
   same kind of answer. Anything looser is only pointed out ("close to #12"), never retired on a guess.
2. Meaning search over facts, skills and people/projects: "what's my bike lock" finds "the U-lock combo is in the
   garage drawer". Word search still works when the model is off (the small server).
3. A weekly memory check (Sundays 7:20 PM): five facts he's never confirmed, oldest first, with any two that look
   like they disagree put up front. He answers in chat ("all good", "3 is wrong, it's ..."); nothing is ever
   removed because he didn't answer.

Settings (config.yaml): memory.weekly_check (true), memory.check_count (5), memory.check_cron ("20 19 * * 6").
"""
from __future__ import annotations

import logging
import math
import re
import struct
import time
from datetime import datetime

log = logging.getLogger("facts")

# ---------------- 1. same thing, newer answer ----------------

_PREPS = {"on", "in", "at", "from", "to", "with", "by", "for", "near", "under", "inside", "behind", "next"}
_HEAD = re.compile(r"^(?P<subj>.+?)\s+(?P<verb>is|are|lives|works|drives|goes to school|studies)\s+(?P<rest>.+)$", re.I)
_OWNED = re.compile(r"(?:'s|s')\s|^(?:the|my|our|his|her|their)\s", re.I)
_ADDITIVE = re.compile(r"\b(also|too|as well|another|one of|sometimes|either)\b", re.I)


def norm(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", (text or "").lower()).strip()


def _clean(text: str) -> str:
    t = (text or "").strip().rstrip(".!").replace("’", "'")
    return re.sub(r"\s+", " ", t)


def subject(text: str) -> tuple[str, str, str] | None:
    """(what it's about, verb, kind of answer) for facts with one current answer, else None.
    "Alex's Arduino is on COM4" -> ("alexs arduino", "is", "on"); "Sam works at Target" -> ("sam", "works", "at")."""
    t = _clean(text)
    if "?" in t or len(t) > 200:
        return None
    m = _HEAD.match(t)
    if not m:
        return None
    subj, verb, rest = m.group("subj"), m.group("verb").lower(), m.group("rest")
    if _ADDITIVE.search(rest) or rest.lower().startswith(("not ", "no ")):
        return None
    if verb in ("is", "are"):   # "Alex is married" and "Alex is a sophomore" are both true: needs a thing owned
        if not _OWNED.search(subj + " ") or len(subj.split()) > 8:
            return None
    first = rest.split()[0].lower()
    shape = first if first in _PREPS else "value"
    return norm(subj), verb, shape


def same_subject(old: str, new: str) -> bool:
    """True when `new` is a newer answer to the same thing `old` answered, so `old` can retire."""
    a, b = subject(old), subject(new)
    return bool(a and b and a == b and norm(old) != norm(new))


def disagreeing(rows) -> list[tuple]:
    """Pairs of active facts that look like two answers to the same thing (older first)."""
    seen: dict = {}
    out = []
    for r in rows:
        k = subject(r["text"])
        if not k:
            continue
        if k in seen:
            out.append((seen[k], r))
        seen[k] = r
    return out


def when(ts: float | None, now: float | None = None) -> str:
    """Short date for prompts and lists: "Dec 14", or "Mar 3, 2025" in another year."""
    if not ts:
        return "date unknown"
    d, today = datetime.fromtimestamp(ts), datetime.fromtimestamp(now or time.time())
    return f"{d:%b} {d.day}" + ("" if d.year == today.year else f", {d.year}")


def line(r, now: float | None = None) -> str:
    """'#12 (Dec 14): text' with the date it was last changed."""
    keys = r.keys() if hasattr(r, "keys") else r
    ts = (r["updated"] if "updated" in keys else None) or (r["created"] if "created" in keys else None)
    return f"#{r['id']} ({when(ts, now)}): {r['text']}"


# ---------------- 2. search by meaning over facts, skills and people ----------------

_VEC = "CREATE TABLE IF NOT EXISTS item_vec (kind TEXT, key TEXT, sig TEXT, v BLOB, PRIMARY KEY (kind, key))"


def items() -> list[dict]:
    """Everything worth finding by meaning: {"kind", "key", "text", "show"}."""
    from .memory import MEMORY
    out = [{"kind": "fact", "key": str(r["id"]), "text": r["text"], "show": line(r)} for r in MEMORY.facts()]
    try:
        from abilities.skills import _parse
        from .config import SKILLS
        for p in sorted(SKILLS.glob("*.md")):
            meta, _ = _parse(p)
            out.append({"kind": "skill", "key": meta["name"], "text": f"{meta['name']}: {meta['description']}",
                        "show": f"Skill {meta['name']}: {meta['description']}"})
    except Exception as e:
        log.info("skills not searchable: %s", e)
    try:
        ent = MEMORY._q("SELECT id, kind, name, aliases, summary FROM entities").fetchall()
        for r in ent:
            notes = MEMORY._q("SELECT text FROM entity_notes WHERE entity_id=? ORDER BY ts DESC LIMIT 6",
                              (r["id"],)).fetchall()
            body = "; ".join(n["text"] for n in notes)
            label = "Person" if r["kind"] == "person" else "Project"
            head = r["name"] + (f" (also {r['aliases']})" if r["aliases"] else "")
            out.append({"kind": r["kind"], "key": str(r["id"]),
                        "text": f"{head}: {r['summary']} {body}".strip(),
                        "show": f"{label} {head}" + (f": {r['summary']}" if r["summary"] else "") +
                                (f" (notes: {body[:200]})" if body else "")})
    except Exception:   # no people table yet
        pass
    return out


def _sig(text: str) -> str:
    import hashlib
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def _pack(vec) -> bytes:
    v = [float(x) for x in vec]
    return struct.pack(f"<{len(v)}e", *v)


def _unpack(b: bytes) -> list[float]:
    return list(struct.unpack(f"<{len(b) // 2}e", b))


def _unit(v: list[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def _embedder():
    from . import recall
    if not recall.wanted():
        return None
    return recall._embedder()


def index_items(limit: int = 64) -> int:
    """Embed new or changed items, drop vectors of items that are gone. Returns how many were embedded."""
    from .memory import MEMORY
    emb = _embedder()
    if not emb:
        return 0
    MEMORY._q(_VEC)
    have = {(r["kind"], r["key"]): r["sig"] for r in MEMORY._q("SELECT kind, key, sig FROM item_vec").fetchall()}
    cur = items()
    live = {(i["kind"], i["key"]) for i in cur}
    gone = [k for k in have if k not in live]
    todo = [i for i in cur if have.get((i["kind"], i["key"])) != _sig(i["text"])][:limit]
    with MEMORY.lock:
        MEMORY.db.executemany("DELETE FROM item_vec WHERE kind=? AND key=?", gone)
        if todo:
            vecs = emb([i["text"][:1000] for i in todo])
            MEMORY.db.executemany("INSERT OR REPLACE INTO item_vec(kind, key, sig, v) VALUES (?,?,?,?)",
                                  [(i["kind"], i["key"], _sig(i["text"]), _pack(_unit([float(x) for x in v])))
                                   for i, v in zip(todo, vecs)])
        MEMORY.db.commit()
    return len(todo)


def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9']+", (text or "").lower()) if len(w) > 2]


def _word_rank(query: str, cur: list[dict]) -> list[str]:
    qs = _words(query) or [(query or "").lower().strip()]
    scored = []
    for i in cur:
        t = i["text"].lower()
        n = sum(1 for w in qs if w and w in t)
        if n:
            scored.append((n, i))
    scored.sort(key=lambda x: -x[0])
    return [f"{i['kind']}:{i['key']}" for _, i in scored]


def search(query: str, limit: int = 12, kinds: tuple = ("fact", "skill", "person", "project"),
           min_sim: float = 0.5) -> tuple[list[dict], bool]:
    """Facts, skills and people that match by meaning and by words (blended). Returns (items, meaning_used)."""
    from .memory import MEMORY
    cur = [i for i in items() if i["kind"] in kinds]
    by = {f"{i['kind']}:{i['key']}": i for i in cur}
    lists = [_word_rank(query, cur)[:40]]
    emb = _embedder()
    used = False
    if emb and cur:
        try:
            index_items(64)
            q = _unit([float(x) for x in emb([query])[0]])
            rows = MEMORY._q("SELECT kind, key, v FROM item_vec").fetchall()
            sims = []
            for r in rows:
                k = f"{r['kind']}:{r['key']}"
                if k in by:
                    s = sum(a * b for a, b in zip(q, _unpack(r["v"])))
                    if s >= min_sim:
                        sims.append((s, k))
            sims.sort(key=lambda x: -x[0])
            lists.append([k for _, k in sims[:40]])
            used = True
        except Exception as e:
            log.warning("meaning search over memories failed: %s", e)
    fused: dict[str, float] = {}
    for lst in lists:
        for rank, k in enumerate(lst):
            fused[k] = fused.get(k, 0) + 1 / (60 + rank)
    best = sorted(fused, key=lambda k: -fused[k])[:limit]
    return [by[k] for k in best if k in by], used


def near(text: str, skip: set | None = None, min_sim: float = 0.82) -> list[dict]:
    """Saved facts that mean nearly the same as `text` (meaning model only): candidates the new fact may replace."""
    if not _embedder():
        return []
    found, used = search(text, limit=3, kinds=("fact",), min_sim=min_sim)
    if not used:
        return []
    skip = skip or set()
    return [f for f in found if int(f["key"]) not in skip and norm(f["text"]) != norm(text)]


# ---------------- 3. the weekly memory check ----------------

def _cfg(path: str, default):
    try:
        from .config import CFG
        return CFG.get_path(path, default)
    except Exception:
        return default


def pick(n: int = 5, now: float | None = None) -> dict:
    """Which facts to ask about this week: pairs that look like they disagree first, then the facts he has never
    confirmed (or confirmed longest ago), oldest first, skipping any asked in the last 8 weeks."""
    from .memory import MEMORY
    now = now or time.time()
    rows = list(MEMORY.facts())
    asked = {int(k): v for k, v in (MEMORY.get("memory_check_asked") or {}).items()}
    recent = {k for k, v in asked.items() if now - v < 56 * 86400}
    pairs, chosen = [], []
    for a, b in disagreeing(rows):
        if len(chosen) + 2 > n or a["id"] in chosen or b["id"] in chosen or {a["id"], b["id"]} & recent:
            continue
        pairs.append((a["id"], b["id"]))
        chosen += [a["id"], b["id"]]
    fresh = lambda r: r["confirmed"] or r["updated"] or r["created"] or 0   # noqa: E731
    for r in sorted(rows, key=lambda r: (r["confirmed"] is not None, fresh(r), r["id"])):
        if len(chosen) >= n:
            break
        if r["id"] not in chosen and r["id"] not in recent and now - fresh(r) > 7 * 86400:
            chosen.append(r["id"])
    return {"ids": chosen, "pairs": pairs}


def message(check: dict, now: float | None = None) -> str:
    from .memory import MEMORY
    by = {r["id"]: r for r in MEMORY.facts()}
    ids = [i for i in check["ids"] if i in by]
    if not ids:
        return ""
    lines = ["Memory check: are these still right? Say \"all good\", or tell me which number to change or forget."]
    for k, i in enumerate(ids, 1):
        r = by[i]
        lines.append(f"{k}. {r['text']} (#{i}, saved {when(r['updated'] or r['created'], now)})")
    for a, b in check.get("pairs", []):
        if a in ids and b in ids:
            lines.append(f"{ids.index(a) + 1} and {ids.index(b) + 1} look like they disagree: which one is right now?")
    return "\n".join(lines)


def start_check(now: float | None = None) -> str:
    """Pick this week's facts, remember which numbers mean which facts, and return the message ("" if none)."""
    from .memory import MEMORY
    now = now or time.time()
    MEMORY.dedupe_facts()
    check = pick(int(_cfg("memory.check_count", 5)), now)
    text = message(check, now)
    if not text:
        return ""
    asked = MEMORY.get("memory_check_asked") or {}
    asked.update({str(i): now for i in check["ids"]})
    keep = {k: v for k, v in asked.items() if now - v < 365 * 86400}
    MEMORY.set("memory_check_asked", keep)
    MEMORY.set("memory_check", {"ts": now, "ids": check["ids"], "pairs": check["pairs"], "answered": []})
    return text


def current() -> dict | None:
    from .memory import MEMORY
    return MEMORY.get("memory_check")


def answer(which: str) -> str:
    """His answer to the latest check: "all" or numbers ("1, 3") or #ids ("#12"). Marks those as still right."""
    from .memory import MEMORY
    chk = current() or {}
    ids = list(chk.get("ids") or [])
    w = (which or "").strip().lower()
    if not w:
        return message(chk) if ids else "No memory check is waiting."
    picked: list[int] = []
    if w in ("all", "all good", "everything", "yes"):
        picked = [i for i in ids if i not in set(chk.get("answered") or [])]
    else:
        for tok in re.findall(r"#?\d+", w):
            if tok.startswith("#"):
                picked.append(int(tok[1:]))
            elif 1 <= int(tok) <= len(ids):
                picked.append(ids[int(tok) - 1])
    if not picked:
        return "I couldn't tell which memories you meant."
    n = MEMORY.confirm_facts(picked)
    retired = []
    for a, b in chk.get("pairs") or []:   # "which one is right now?": the one he named stays, the other retires
        keep = {a, b} & set(picked)
        if len(keep) == 1:
            k = keep.pop()
            other = b if k == a else a
            if MEMORY.retire_for(other, k):
                retired.append(other)
    if chk:
        chk["answered"] = sorted(set(chk.get("answered") or []) | set(picked))
        MEMORY.set("memory_check", chk)
    out = f"Marked {n} {'memory' if n == 1 else 'memories'} as still right."
    if retired:
        out += " Retired the one it disagreed with: " + ", ".join(f"#{i}" for i in retired) + \
               " (undo_memory_change brings it back)."
    return out


async def weekly():
    """Sunday evening: send the memory check (never in quiet hours; skipped when there's nothing to ask)."""
    if not _cfg("memory.weekly_check", True):
        return
    try:
        from . import context
        if context.asleep():
            return
    except Exception:
        pass
    text = start_check()
    if text:
        from . import channel
        await channel.OWNER.send_text(text)


# ---------------- app API ----------------

def _owner(request) -> bool:
    return request.get("user") in (None, "owner")


async def api_get(request):
    from aiohttp import web
    from .memory import MEMORY
    if not _owner(request):
        return web.json_response({"error": "owner only"}, status=403)
    chk = current() or {}
    by = {r["id"]: dict(r) for r in MEMORY.facts()}
    return web.json_response({"check": chk, "facts": [by[i] for i in chk.get("ids", []) if i in by],
                              "retired": MEMORY.retired_facts(30)})


async def api_post(request):
    """{"run": true} starts a check now; {"confirm": [ids]} marks facts as still right."""
    from aiohttp import web
    from .memory import MEMORY
    if not _owner(request):
        return web.json_response({"error": "owner only"}, status=403)
    b = await request.json()
    if b.get("run"):
        return web.json_response({"text": start_check()})
    try:
        ids = [int(i) for i in b.get("confirm") or []]
    except (TypeError, ValueError):
        return web.json_response({"error": "confirm takes memory numbers"}, status=400)
    return web.json_response({"ok": True, "confirmed": MEMORY.confirm_facts(ids)})


def setup(app):
    app.router.add_get("/api/memory/check", api_get)
    app.router.add_post("/api/memory/check", api_post)
    try:
        from apscheduler.triggers.cron import CronTrigger
        from .config import CFG
        from .scheduler import SCHED
        tz = CFG.get_path("owner.timezone", "America/Denver")
        SCHED.add_job(weekly, CronTrigger.from_crontab(str(_cfg("memory.check_cron", "20 19 * * 6")), timezone=tz),
                      id="memory-check", name="Memory check (Sunday)", replace_existing=True, misfire_grace_time=3600)
    except Exception as e:
        log.info("memory check not scheduled: %s", e)
