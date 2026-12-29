"""People and projects: the long-term picture of who is in his life and what he's building.

Each person or project has a one-line summary plus dated notes (commitments, preferences, decisions, what
went wrong last time). Jarvis looks someone up before drafting a message to them or prepping a meeting,
and logs to a project as work happens, so nothing starts from a blank slate.
"""
from __future__ import annotations

import re
import time
from datetime import datetime

from core.memory import MEMORY, SECRET_REFUSED, SecretInMemory, no_secrets
from core.tools import tool

MEMORY._q("""CREATE TABLE IF NOT EXISTS entities(id INTEGER PRIMARY KEY, kind TEXT, name TEXT, aliases TEXT DEFAULT '',
             summary TEXT DEFAULT '', updated REAL)""")
MEMORY._q("""CREATE TABLE IF NOT EXISTS entity_notes(id INTEGER PRIMARY KEY, entity_id INTEGER, text TEXT, ts REAL)""")


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", (s or "").lower()).strip()


def _find(kind: str, name: str):
    key = _norm(name)
    if not key:
        return None
    rows = MEMORY._q("SELECT * FROM entities WHERE kind=?", (kind,)).fetchall()
    for r in rows:  # exact name or alias first
        if key == _norm(r["name"]) or key in [_norm(a) for a in r["aliases"].split(",") if a.strip()]:
            return r
    for r in rows:  # then "Sam" matching "Sam Soter"
        if key in _norm(r["name"]).split() or _norm(r["name"]).startswith(key):
            return r
    return None


def _upsert(kind: str, name: str, summary: str = "", alias: str = ""):
    r = _find(kind, name)
    if r is None:
        cur = MEMORY._q("INSERT INTO entities(kind, name, aliases, summary, updated) VALUES (?,?,?,?,?)",
                        (kind, name.strip(), alias.strip(), summary.strip(), time.time()))
        return cur.lastrowid, True
    aliases = [a.strip() for a in r["aliases"].split(",") if a.strip()]
    if alias and _norm(alias) not in [_norm(a) for a in aliases]:
        aliases.append(alias.strip())
    MEMORY._q("UPDATE entities SET summary=?, aliases=?, updated=? WHERE id=?",
              (summary.strip() or r["summary"], ", ".join(aliases), time.time(), r["id"]))
    return r["id"], False


def _note(eid: int, text: str):
    text = text.strip()
    if not text:
        return
    for r in MEMORY._q("SELECT text FROM entity_notes WHERE entity_id=?", (eid,)).fetchall():
        if _norm(r["text"]) == _norm(text):
            return
    MEMORY._q("INSERT INTO entity_notes(entity_id, text, ts) VALUES (?,?,?)", (eid, text, time.time()))


def _show(r, limit: int = 25) -> str:
    notes = MEMORY._q("SELECT text, ts FROM entity_notes WHERE entity_id=? ORDER BY ts DESC LIMIT ?",
                      (r["id"], limit)).fetchall()
    head = f"{r['name']}" + (f" (also: {r['aliases']})" if r["aliases"] else "") + \
           (f"\n{r['summary']}" if r["summary"] else "")
    return head + "".join(f"\n- {datetime.fromtimestamp(n['ts']):%b %d, %Y}: {n['text']}" for n in notes)


def graph_summary() -> str:
    """Compact list for the system prompt, so Jarvis knows who and what he has notes on."""
    out = []
    for kind, label in (("person", "PEOPLE"), ("project", "PROJECTS")):
        rows = MEMORY._q("SELECT name, summary FROM entities WHERE kind=? ORDER BY updated DESC LIMIT 40",
                         (kind,)).fetchall()
        if rows:
            out.append(f"{label} YOU HAVE NOTES ON ({kind}_lookup for details): " +
                       "; ".join(f"{r['name']}" + (f" ({r['summary'][:60]})" if r["summary"] else "") for r in rows))
    return "\n".join(out)


def graph_names() -> list[str]:
    return [r["name"] for r in MEMORY._q("SELECT name FROM entities").fetchall()]


def graph_dump() -> dict:
    out = {"people": [], "projects": []}
    for r in MEMORY._q("SELECT * FROM entities ORDER BY updated DESC").fetchall():
        notes = MEMORY._q("SELECT id, text, ts FROM entity_notes WHERE entity_id=? ORDER BY ts DESC", (r["id"],)).fetchall()
        out["people" if r["kind"] == "person" else "projects"].append(
            {"id": r["id"], "name": r["name"], "aliases": r["aliases"], "summary": r["summary"],
             "updated": r["updated"], "notes": [dict(n) for n in notes]})
    return out


def graph_delete(eid: int) -> bool:
    MEMORY._q("DELETE FROM entity_notes WHERE entity_id=?", (eid,))
    return MEMORY._q("DELETE FROM entities WHERE id=?", (eid,)).rowcount > 0


@tool("Save something about a PERSON in his life: who they are, a commitment made to them, a preference, a "
      "detail from a conversation. Creates the person if new.",
      name="Their name as he says it", note="The thing to remember (one fact per call)",
      relationship="Who they are to him, e.g. 'wife', 'landlord', 'Calc 2 professor' (first time, or when it changes)",
      also_known_as="Another name they go by")
def person_remember(name: str, note: str = "", relationship: str = "", also_known_as: str = "") -> str:
    try:
        no_secrets(name, note, relationship, also_known_as)
    except SecretInMemory as e:
        return SECRET_REFUSED + str(e)
    eid, new = _upsert("person", name, relationship, also_known_as)
    _note(eid, note)
    return f"{'Added' if new else 'Updated'} {name}."


@tool("Everything you know about a person: who they are and the dated notes. Use before drafting a message "
      "to them, prepping a meeting, or answering a question about them.", name="Name")
def person_lookup(name: str) -> str:
    r = _find("person", name)
    if r is None:
        names = ", ".join(x["name"] for x in MEMORY._q("SELECT name FROM entities WHERE kind='person'").fetchall())
        return f"No notes on {name} yet. People you know: {names or '(none)'}."
    return _show(r)


@tool("Log to a PROJECT he's working on: a decision, progress, a problem and its fix, a part ordered, a next "
      "step. Creates the project if new.",
      name="Project name", note="What happened or was decided", status="One line on where it stands now (optional)")
def project_log(name: str, note: str = "", status: str = "") -> str:
    try:
        no_secrets(name, note, status)
    except SecretInMemory as e:
        return SECRET_REFUSED + str(e)
    eid, new = _upsert("project", name, status)
    _note(eid, note)
    return f"{'Started a log for' if new else 'Logged to'} {name}."


@tool("The history of a project: status and dated log. Use when he returns to a project or asks where it stands.",
      name="Project name")
def project_lookup(name: str) -> str:
    r = _find("project", name)
    if r is None:
        names = ", ".join(x["name"] for x in MEMORY._q("SELECT name FROM entities WHERE kind='project'").fetchall())
        return f"No project called {name}. Projects: {names or '(none)'}."
    return _show(r, 40)


@tool("Forget a person or project entirely.", kind="'person' or 'project'", name="Name")
def graph_forget(kind: str, name: str) -> str:
    r = _find("project" if kind.startswith("proj") else "person", name)
    return "Forgotten." if r is not None and graph_delete(r["id"]) else "Nothing by that name."
