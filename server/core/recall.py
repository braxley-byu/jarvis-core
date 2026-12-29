"""2.4: search past conversations by meaning, not just exact words, now that the server has the memory for it.

A small embedding model (BAAI/bge-small, ~70 MB, runs on the CPU) turns each message into a vector in the
background. A search blends meaning matches with the word matches SQLite already finds (reciprocal-rank fusion), so
"what did we decide about the air filter" also finds "furnace filter goes on the 15th".

Off on the small server, off if the model can't load; search then falls back to words only, as before.
"""
import asyncio
import logging

from .config import CFG, DATA
from .memory import MEMORY

log = logging.getLogger("recall")
MODEL = "BAAI/bge-small-en-v1.5"
_S: dict = {"model": None, "failed": False, "ids": None, "mat": None, "embed": None}
MIN_LEN = 15


def _table():
    MEMORY._q("CREATE TABLE IF NOT EXISTS msg_vec (msg_id INTEGER PRIMARY KEY, v BLOB)")


def wanted() -> bool:
    from .sandbox import roomy
    return bool(CFG.get_path("recall.enabled", True)) and roomy() and not _S["failed"]


def _embedder():
    """A function list[str] -> list[np.ndarray] (normalized), or None."""
    if _S["embed"]:
        return _S["embed"]
    if _S["failed"]:
        return None
    try:
        from fastembed import TextEmbedding
        m = TextEmbedding(MODEL, cache_dir=str(DATA / "models"), threads=1)
        _S["embed"] = lambda texts: list(m.embed(texts, batch_size=32))
        return _S["embed"]
    except Exception as e:
        _S["failed"] = True
        log.warning("meaning search is off: couldn't load %s (%s)", MODEL, e)
        return None


def _np():
    import numpy as np
    return np


def _load():
    np = _np()
    _table()
    rows = MEMORY._q("SELECT msg_id, v FROM msg_vec ORDER BY msg_id").fetchall()
    if rows:
        _S["ids"] = np.array([r[0] for r in rows], dtype=np.int64)
        _S["mat"] = np.vstack([np.frombuffer(r[1], dtype=np.float16) for r in rows]).astype(np.float32)
    else:
        _S["ids"], _S["mat"] = np.zeros(0, dtype=np.int64), None


def index_some(limit: int = 64) -> int:
    """Embed the next batch of messages that don't have a vector yet. Returns how many."""
    emb = _embedder()
    if not emb:
        return 0
    np = _np()
    _table()
    if _S["ids"] is None:
        _load()
    last = int(_S["ids"].max()) if len(_S["ids"]) else 0
    rows = MEMORY._q("SELECT id, content FROM messages WHERE id > ? AND role IN ('user','assistant') "
                     "AND length(content) >= ? ORDER BY id LIMIT ?", (last, MIN_LEN, limit)).fetchall()
    if not rows:
        return 0
    vecs = [np.asarray(v, dtype=np.float32) for v in emb([r[1][:2000] for r in rows])]
    with MEMORY.lock:
        MEMORY.db.executemany("INSERT OR REPLACE INTO msg_vec(msg_id, v) VALUES (?,?)",
                              [(r[0], v.astype(np.float16).tobytes()) for r, v in zip(rows, vecs)])
        MEMORY.db.commit()
    new = np.vstack(vecs)
    mat = new if _S["mat"] is None else np.vstack([_S["mat"], new])
    ids = np.concatenate([_S["ids"], np.array([r[0] for r in rows], dtype=np.int64)])
    _S["mat"], _S["ids"] = mat, ids   # readers take both together
    return len(rows)


def _fts_ids(query: str, n: int) -> list[int]:
    """Word matches, any of the words (ranked), for blending."""
    words = [w for w in "".join(c if c.isalnum() else " " for c in query).split() if len(w) > 2]
    if not words:
        return []
    try:
        rows = MEMORY._q("SELECT msg_id FROM messages_fts WHERE messages_fts MATCH ? ORDER BY rank LIMIT ?",
                         (" OR ".join(f'"{w}"' for w in words), n)).fetchall()
        return [int(r[0]) for r in rows]
    except Exception:
        return []


def search(query: str, limit: int = 10) -> list[dict] | None:
    """Blended search, or None when meaning search isn't available (caller falls back to words only)."""
    if not wanted() or _S["mat"] is None or not len(_S["ids"]):
        return None
    emb = _embedder()
    if not emb:
        return None
    np = _np()
    mat, ids = _S["mat"], _S["ids"]
    n = min(len(ids), mat.shape[0])
    q = np.asarray(emb([query])[0], dtype=np.float32)
    scores = mat[:n] @ q
    top = np.argsort(-scores)[:40]
    sem = [int(ids[i]) for i in top if scores[i] > 0.45]
    fts = _fts_ids(query, 40)
    fused: dict[int, float] = {}
    for lst in (sem, fts):
        for rank, mid in enumerate(lst):
            fused[mid] = fused.get(mid, 0) + 1 / (60 + rank)
    best = sorted(fused, key=lambda m: -fused[m])[:limit]
    if not best:
        return []
    rows = MEMORY._q(f"SELECT id, chat, role, content, ts FROM messages WHERE id IN ({','.join('?' * len(best))})",
                     best).fetchall()
    by = {r["id"]: dict(r) for r in rows}
    return [by[m] for m in best if m in by]


def status() -> str:
    n = len(_S["ids"]) if _S["ids"] is not None else 0
    if not wanted():
        return "meaning search off" + (" (model didn't load)" if _S["failed"] else "")
    return f"meaning search on, {n} messages indexed"


async def loop():
    """Keep the index caught up, gently (one small batch at a time so chat stays fast)."""
    await asyncio.sleep(90)
    while True:
        try:
            if wanted():
                n = await asyncio.to_thread(index_some, 64)
                if n < 64:   # messages caught up: facts, skills and people too (master plan 5)
                    from . import facts
                    n = max(n, await asyncio.to_thread(facts.index_items, 64))
                await asyncio.sleep(3 if n == 64 else 60)
                continue
        except Exception as e:
            log.warning("recall index: %s", e)
        await asyncio.sleep(600)


def setup(app):
    async def start(_app):
        _app["recall_task"] = asyncio.get_running_loop().create_task(loop())
    app.on_startup.append(start)
