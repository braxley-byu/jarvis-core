"""Everything Jarvis remembers, in one SQLite file (data/jarvis.db).

- messages: chat history per conversation
- facts:    long-term memory ("Alex's Arduino is on COM4"), dated: when it was saved, last changed and last
            confirmed, and which newer fact retired it (master plan 5). A retired fact stays in the table.
- fact_log: every memory change, so any change can be undone
- audit:    every tool call, in plain language
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time

from .config import DATA

_SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY, chat TEXT, role TEXT, content TEXT, ts REAL);
CREATE INDEX IF NOT EXISTS messages_by_chat ON messages(chat, id);
CREATE TABLE IF NOT EXISTS facts (id INTEGER PRIMARY KEY, text TEXT, active INTEGER DEFAULT 1, created REAL);
CREATE TABLE IF NOT EXISTS fact_log (id INTEGER PRIMARY KEY, fact_id INTEGER, action TEXT, before TEXT, after TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS audit (id INTEGER PRIMARY KEY, ts REAL, tool TEXT, args TEXT, ok INTEGER, result TEXT);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(content, chat UNINDEXED, msg_id UNINDEXED);
"""


_SECRET_KEY = re.compile(r"(api[_-]?key|token|secret|password|passwd|auth|bearer|credential|private[_-]?key|"
                         r"client[_-]?secret|access[_-]?key)", re.I)
_SECRET_VAL = re.compile(r"\b(sk-[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|"
                         r"AQ\.[A-Za-z0-9_-]{30,}|(?:AKIA|ASIA)[0-9A-Z]{16}|[sr]k_live_[A-Za-z0-9]{16,}|hf_[A-Za-z0-9]{30,}|"
                         r"\d{8,10}:[A-Za-z0-9_-]{35}|"
                         r"github_pat_[A-Za-z0-9_]{20,}|xox[abpr]-[A-Za-z0-9-]{10,}|gsk_[A-Za-z0-9]{20,}|"
                         r"(?:Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{16,}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,})")


_KEY_BLOCK = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\b[a-z][a-z0-9+]{2,}://[^\s:/@]+:[^\s/@]+@", re.I)
_CARD = re.compile(r"(?<![\d.])(?:[2-6]\d{3}([ -]?)\d{4}\1\d{4}\1\d{4}|3[47]\d{2}([ -]?)\d{6}\2\d{5})(?!\d)")
_ID_NUMBER = re.compile(r"(?<![\d-])\d{3}-\d{2}-\d{4}(?![\d-])|"
                        r"\b(?:ssn|social security)\b[^.\n]{0,25}?\b\d{3}[ -]?\d{2}[ -]?\d{4}\b|"
                        r"\bpassport\b[^.\n]{0,25}?\b[A-Z]?\d{8,9}\b", re.I)
_BANK = re.compile(r"\b(?:(?:account|acct)\.? ?(?:number|num|no\b|#)|routing)[^.\n]{0,20}?\b\d{6,17}\b", re.I)
_PASSWORD = re.compile(r"\b(?:(password|passcode|passphrase|passwd)(?! (?:manager|reset|rule|policy|hint))|pin)\b"
                       r"(?=([^\n]{0,80}))", re.I)
_SAYS = re.compile(r"(?:\b(?:is|to|was)\b|:|=)\s*[\"'`]?([^\s\"'`]{4,})", re.I)
# codes a household shares out loud; he may well want these remembered
_SHARED_CODE = re.compile(r"\b(wi-?fi|router|network|garage|door|gate|lock|locker|alarm)\b", re.I)


SECRET_REFUSED = "Blocked, not saved: "


class SecretInMemory(ValueError):
    """Raised instead of saving. The message says what kind of secret it was, never the secret."""


def secret_kind(text: str) -> str:
    """What kind of secret is written out in this text ("a password", "a card number"...), or "". Every saved fact goes
    to the AI with his questions, so these must never be one. Exact shapes only: guessing by "looks random" mostly
    catches file paths and ids. A plain dictionary-word password isn't recognised; the note-keeper's prompt covers it."""
    t = text or ""
    if _SECRET_VAL.search(t) or _KEY_BLOCK.search(t):
        return "a key or token"
    for m in _CARD.finditer(t):
        digits = [int(c) for c in re.sub(r"\D", "", m.group())]   # real card numbers pass the Luhn check
        if (sum(digits[-1::-2]) + sum(sum(divmod(2 * d, 10)) for d in digits[-2::-2])) % 10 == 0:
            return "a card number"
    if _ID_NUMBER.search(t):
        return "an ID number"
    if _BANK.search(t):
        return "an account number"
    for m in _PASSWORD.finditer(t):
        for v in _SAYS.finditer(m.group(2)):   # "my password for Canvas is X", "changed it to X"
            value = v.group(1).rstrip(".,;:!?)")
            # an Arduino pin is "GPIO13" or "A0"; a bank PIN is four or more digits and nothing else
            looks = (re.search(r"[\d@#$%^&*!]", value) and not value.lower().startswith("http")) if m.group(1) \
                else re.fullmatch(r"\d{4,8}", value)
            around = t[max(0, m.start() - 30):m.start()] + m.group(2)[:v.start()]
            if len(value) >= 4 and looks and not _SHARED_CODE.search(around):
                return "a password" if m.group(1) else "a PIN"
    return ""


def no_secrets(*texts: str):
    """Every way into long-term memory passes through here first."""
    for t in texts:
        kind = secret_kind(t)
        if kind:
            raise SecretInMemory(f"that has {kind} in it, and I don't keep those in memory. "
                                 "A password manager is the safe place for it.")


def redact(v):
    """Keys and tokens never land in the activity log as typed (master plan 18)."""
    if isinstance(v, dict):
        return {k: ("[hidden]" if _SECRET_KEY.search(str(k)) and isinstance(val, (str, int)) and str(val) else redact(val))
                for k, val in v.items()}
    if isinstance(v, list):
        return [redact(x) for x in v]
    if isinstance(v, str):
        return _SECRET_VAL.sub("[hidden]", v)
    return v


class Memory:
    def __init__(self, path=DATA / "jarvis.db"):
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=15)
        self.db.row_factory = sqlite3.Row
        try:   # WAL: readers never block the writer, and a crash mid-write can't corrupt the file
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=NORMAL")
            self.db.execute("PRAGMA busy_timeout=15000")
        except sqlite3.DatabaseError:
            pass
        self.lock = threading.Lock()
        with self.lock:
            self.db.executescript(_SCHEMA)
            cols = [r[1] for r in self.db.execute("PRAGMA table_info(audit)")]
            if "agent" not in cols:
                self.db.execute("ALTER TABLE audit ADD COLUMN agent TEXT DEFAULT 'jarvis'")
            if "because" not in cols:
                self.db.execute("ALTER TABLE audit ADD COLUMN because TEXT DEFAULT ''")
            self._date_facts()
            self.db.commit()

    def _date_facts(self):
        """Master plan 5: dates on every fact. Adds columns only, so every stored fact survives the upgrade; old facts
        take their saved time as their last-changed time."""
        cols = [r[1] for r in self.db.execute("PRAGMA table_info(facts)")]
        for col, kind in (("updated", "REAL"), ("confirmed", "REAL"), ("retired", "REAL"), ("replaced_by", "INTEGER")):
            if col not in cols:
                self.db.execute(f"ALTER TABLE facts ADD COLUMN {col} {kind}")
        self.db.execute("UPDATE facts SET created=COALESCE(created, ?) WHERE created IS NULL", (time.time(),))
        self.db.execute("UPDATE facts SET updated=created WHERE updated IS NULL")
        if "other" not in [r[1] for r in self.db.execute("PRAGMA table_info(fact_log)")]:
            self.db.execute("ALTER TABLE fact_log ADD COLUMN other INTEGER")

    def _q(self, sql, args=()):
        with self.lock:
            cur = self.db.execute(sql, args)
            self.db.commit()
            return cur

    # ---- chat history ----
    def add_message(self, chat: str, role: str, content: str):
        cur = self._q("INSERT INTO messages(chat, role, content, ts) VALUES (?,?,?,?)",
                      (chat, role, content, time.time()))
        self._q("INSERT INTO messages_fts(content, chat, msg_id) VALUES (?,?,?)", (content, chat, cur.lastrowid))

    def search_messages(self, query: str, limit: int = 10) -> list[sqlite3.Row]:
        """Full-text search over every conversation (falls back to LIKE for odd queries)."""
        try:
            words = " ".join(f'"{w}"' for w in query.replace('"', " ").split())
            return self._q(
                "SELECT m.chat, m.role, m.content, m.ts FROM messages_fts f JOIN messages m ON m.id = f.msg_id "
                "WHERE messages_fts MATCH ? ORDER BY rank LIMIT ?", (words, limit)).fetchall()
        except sqlite3.OperationalError:
            return self._q("SELECT chat, role, content, ts FROM messages WHERE content LIKE ? ORDER BY id DESC LIMIT ?",
                           (f"%{query}%", limit)).fetchall()

    def recent_messages(self, chat: str, limit: int = 100) -> list[dict]:
        rows = self._q("SELECT * FROM (SELECT * FROM messages WHERE chat=? ORDER BY id DESC LIMIT ?) ORDER BY id",
                       (chat, limit)).fetchall()
        return [dict(r) for r in rows]

    def history(self, chat: str, limit: int = 30) -> list[dict]:
        rows = self._q(
            "SELECT role, content FROM (SELECT * FROM messages WHERE chat=? ORDER BY id DESC LIMIT ?) ORDER BY id",
            (chat, limit),
        ).fetchall()
        return [{"role": r["role"], "content": r["content"]} for r in rows]

    def clear_history(self, chat: str):
        """Start a fresh context: older messages move to an archive chat (still searchable)."""
        self._q("UPDATE messages SET chat=? WHERE chat=?", (f"{chat}:archived", chat))

    # ---- long-term facts ----
    def dedupe_facts(self) -> int:
        """Retire exact repeats of the same memory (keeps the oldest). Returns how many were retired."""
        import re as _re
        seen, gone = set(), 0
        for row in self._q("SELECT id, text FROM facts WHERE active=1 ORDER BY id").fetchall():
            k = _re.sub(r"[^a-z0-9 ]", "", row["text"].lower()).strip()
            if k in seen:
                self._q("UPDATE facts SET active=0 WHERE id=?", (row["id"],))
                gone += 1
            seen.add(k)
        return gone

    def add_fact(self, text: str, replaces: int | None = None) -> int:
        return self.save_fact(text, replaces)["id"]

    def save_fact(self, text: str, replaces: int | None = None) -> dict:
        """Save a fact, dated. A newer fact retires the one it replaces: the one named in `replaces`, or an older fact
        about the same thing ("Alex's Arduino is on COM4" when "...is on COM5" comes in). The old one is kept,
        marked retired, and undo_last brings it back. Returns {"id", "replaced": [(id, text)], "known": bool}."""
        from . import facts as _facts
        no_secrets(text)
        text = text.strip()
        key = _facts.norm(text)
        now = time.time()
        rows = self._q("SELECT id, text FROM facts WHERE active=1 ORDER BY id").fetchall()
        for row in rows:
            if _facts.norm(row["text"]) == key:  # already known: don't store it twice, but it's fresh again
                self._q("UPDATE facts SET confirmed=? WHERE id=?", (now, row["id"]))
                return {"id": row["id"], "replaced": [], "known": True}
        old = None
        if replaces:
            old = next((r for r in rows if r["id"] == int(replaces)), None)
        if old is None:
            old = next((r for r in reversed(rows) if _facts.same_subject(r["text"], text)), None)
        cur = self._q("INSERT INTO facts(text, created, updated) VALUES (?,?,?)", (text, now, now))
        fid = cur.lastrowid
        if old is None:
            self._q("INSERT INTO fact_log(fact_id, action, after, ts) VALUES (?,?,?,?)", (fid, "add", text, now))
            return {"id": fid, "replaced": [], "known": False}
        self.retire_for(old["id"], fid)
        return {"id": fid, "replaced": [(old["id"], old["text"])], "known": False}

    def retire_for(self, old_id: int, new_id: int) -> bool:
        """`new_id` is the right answer now: `old_id` retires (kept, and undo_last brings it back)."""
        old = self._q("SELECT text FROM facts WHERE id=? AND active=1", (old_id,)).fetchone()
        new = self._q("SELECT text FROM facts WHERE id=? AND active=1", (new_id,)).fetchone()
        if not old or not new or old_id == new_id:
            return False
        now = time.time()
        self._q("UPDATE facts SET active=0, retired=?, replaced_by=? WHERE id=?", (now, new_id, old_id))
        self._q("INSERT INTO fact_log(fact_id, action, before, after, ts, other) VALUES (?,?,?,?,?,?)",
                (new_id, "replace", old["text"], new["text"], now, old_id))
        return True

    def update_fact(self, fact_id: int, text: str) -> bool:
        no_secrets(text)
        row = self._q("SELECT text FROM facts WHERE id=? AND active=1", (fact_id,)).fetchone()
        if not row:
            return False
        now = time.time()
        self._q("UPDATE facts SET text=?, updated=?, confirmed=? WHERE id=?", (text, now, now, fact_id))
        self._q("INSERT INTO fact_log(fact_id, action, before, after, ts) VALUES (?,?,?,?,?)",
                (fact_id, "edit", row["text"], text, time.time()))
        return True

    def remove_fact(self, fact_id: int) -> bool:
        row = self._q("SELECT text FROM facts WHERE id=? AND active=1", (fact_id,)).fetchone()
        if not row:
            return False
        self._q("UPDATE facts SET active=0, retired=? WHERE id=?", (time.time(), fact_id))
        self._q("INSERT INTO fact_log(fact_id, action, before, ts) VALUES (?,?,?,?)",
                (fact_id, "remove", row["text"], time.time()))
        return True

    def undo_last(self) -> str:
        row = self._q("SELECT * FROM fact_log ORDER BY id DESC LIMIT 1").fetchone()
        if not row:
            return "Nothing to undo."
        if row["action"] == "add":
            self._q("UPDATE facts SET active=0 WHERE id=?", (row["fact_id"],))
            msg = f"Removed the memory I just added: {row['after']}"
        elif row["action"] == "remove":
            self._q("UPDATE facts SET active=1, retired=NULL WHERE id=?", (row["fact_id"],))
            msg = f"Restored: {row['before']}"
        elif row["action"] == "replace":   # the one it retired comes back; a fact saved just now to replace it goes
            new = self._q("SELECT created FROM facts WHERE id=?", (row["fact_id"],)).fetchone()
            fresh = new and new["created"] and new["created"] >= row["ts"] - 1
            if fresh:
                self._q("UPDATE facts SET active=0 WHERE id=?", (row["fact_id"],))
            self._q("UPDATE facts SET active=1, retired=NULL, replaced_by=NULL WHERE id=?", (row["other"],))
            msg = (f"Removed the memory I just added and brought back: {row['before']}" if fresh
                   else f"Brought back: {row['before']}")
        else:
            self._q("UPDATE facts SET text=? WHERE id=?", (row["before"], row["fact_id"]))
            msg = f"Changed back to: {row['before']}"
        self._q("DELETE FROM fact_log WHERE id=?", (row["id"],))
        return msg

    def facts(self) -> list[sqlite3.Row]:
        return self._q("SELECT id, text, created, updated, confirmed FROM facts WHERE active=1 ORDER BY id").fetchall()

    def retired_facts(self, n: int = 50) -> list[dict]:
        """Facts a newer one replaced (or that were forgotten), newest first, with what replaced them."""
        rows = self._q("SELECT f.id, f.text, f.created, f.retired, f.replaced_by, n.text AS replaced_with FROM facts f "
                       "LEFT JOIN facts n ON n.id = f.replaced_by WHERE f.active=0 AND f.retired IS NOT NULL "
                       "ORDER BY f.retired DESC LIMIT ?", (n,)).fetchall()
        return [dict(r) for r in rows]

    def confirm_facts(self, ids) -> int:
        """He said these are still right: they count as fresh again. Returns how many were active."""
        now, n = time.time(), 0
        for i in ids:
            n += self._q("UPDATE facts SET confirmed=? WHERE id=? AND active=1", (now, int(i))).rowcount
        return n

    # ---- audit trail ----
    def audit(self, tool: str, args: dict, ok: bool, result: str, agent: str = "jarvis", because: str = ""):
        if str(result).startswith(SECRET_REFUSED):   # the refused text mustn't end up in the activity log instead
            args, because = {k: "[hidden]" for k in args or {}}, ""
        cur = self._q("INSERT INTO audit(ts, tool, args, ok, result, agent, because) VALUES (?,?,?,?,?,?,?)",
                (time.time(), tool, json.dumps(redact(args), default=str)[:2000], int(ok), redact(str(result))[:500], agent,
                 redact(str(because))[:240]))
        return cur.lastrowid

    def recent_audit(self, n: int = 15) -> list[sqlite3.Row]:
        return self._q("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (n,)).fetchall()[::-1]

    def fact_history(self, n: int = 100) -> list[dict]:
        return [dict(r) for r in self._q("SELECT * FROM fact_log ORDER BY id DESC LIMIT ?", (n,)).fetchall()]

    # ---- small settings ----
    def get(self, k: str, default=None):
        row = self._q("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return json.loads(row["v"]) if row else default

    def set(self, k: str, v):
        self._q("INSERT OR REPLACE INTO kv(k, v) VALUES (?,?)", (k, json.dumps(v)))


MEMORY = Memory()
