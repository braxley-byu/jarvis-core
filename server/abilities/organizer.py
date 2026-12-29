"""Notes and a to-do list, kept on the server (works without any outside app)."""
from __future__ import annotations

import sqlite3
from datetime import datetime

from core.config import DATA, owner_tz
from core.tools import tool

DB = DATA / "organizer.db"



def _local_now():
    """Now in the owner's time zone (the server runs on UTC)."""
    try:
        return datetime.now(owner_tz())
    except Exception:
        return datetime.now()

def _db():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    c.executescript("""
    CREATE TABLE IF NOT EXISTS notes(id INTEGER PRIMARY KEY, title TEXT, body TEXT, tags TEXT,
                                     created TEXT, updated TEXT);
    CREATE TABLE IF NOT EXISTS tasks(id INTEGER PRIMARY KEY, title TEXT, notes TEXT, due TEXT, list TEXT,
                                     priority INTEGER DEFAULT 2, done INTEGER DEFAULT 0, created TEXT, done_at TEXT);
    """)
    return c


def _now():
    return datetime.now(owner_tz()).strftime("%Y-%m-%d %H:%M")


# ---------------- notes ----------------

@tool("Save a note (ideas, info to keep, meeting notes). Returns its id.",
      title="Short title", body="The note text", tags="Optional comma-separated tags")
def note_add(title: str, body: str, tags: str = "") -> str:
    with _db() as c:
        cur = c.execute("INSERT INTO notes(title, body, tags, created, updated) VALUES(?,?,?,?,?)",
                        (title, body, tags, _now(), _now()))
    return f"Saved note #{cur.lastrowid}: {title}"


@tool("Search or list notes. Empty query lists the newest.", query="Words to look for", limit="Max notes")
def note_search(query: str = "", limit: int = 10) -> str:
    with _db() as c:
        if query:
            like = f"%{query}%"
            rows = c.execute("SELECT * FROM notes WHERE title LIKE ? OR body LIKE ? OR tags LIKE ? "
                             "ORDER BY updated DESC LIMIT ?", (like, like, like, limit)).fetchall()
        else:
            rows = c.execute("SELECT * FROM notes ORDER BY updated DESC LIMIT ?", (limit,)).fetchall()
    if not rows:
        return "No notes found."
    return "\n\n".join(f"#{r['id']} {r['title']} ({r['updated']}){' [' + r['tags'] + ']' if r['tags'] else ''}\n"
                       f"{r['body'][:600]}" for r in rows)


@tool("Edit a note: replace its text or append to it.", note_id="Note id", body="New text",
      append="True to add to the end instead of replacing", title="Optional new title")
def note_edit(note_id: int, body: str, append: bool = True, title: str = "") -> str:
    with _db() as c:
        r = c.execute("SELECT * FROM notes WHERE id=?", (note_id,)).fetchone()
        if not r:
            return f"No note #{note_id}."
        new = (r["body"] + "\n" + body) if append else body
        c.execute("UPDATE notes SET body=?, title=?, updated=? WHERE id=?", (new, title or r["title"], _now(), note_id))
    return f"Updated note #{note_id}."


@tool("Delete a note.", note_id="Note id")
def note_delete(note_id: int) -> str:
    with _db() as c:
        n = c.execute("DELETE FROM notes WHERE id=?", (note_id,)).rowcount
    return f"Deleted note #{note_id}." if n else f"No note #{note_id}."


# ---------------- tasks ----------------

@tool("Add a to-do. Set remind=true with a due time to also get a reminder message then.",
      title="What to do", due="Optional local date or date-time, e.g. 2026-11-14 or 2026-11-14T17:00",
      list_name="Optional list, e.g. school, work, home", priority="1 high, 2 normal, 3 low",
      remind="Send a reminder at the due time", notes="Optional details")
def task_add(title: str, due: str = "", list_name: str = "inbox", priority: int = 2, remind: bool = False,
             notes: str = "") -> str:
    with _db() as c:
        cur = c.execute("INSERT INTO tasks(title, notes, due, list, priority, created) VALUES(?,?,?,?,?,?)",
                        (title, notes, due, list_name or "inbox", priority, _now()))
    msg = f"Added to-do #{cur.lastrowid}: {title}" + (f" (due {due})" if due else "")
    if remind and due:
        from abilities.routines import schedule_once

        when = due if "T" in due else due + "T09:00"
        msg += ". " + schedule_once(when, f"Remind the user about their to-do #{cur.lastrowid}: {title}. "
                                          f"If it's already done (check task_list), skip it.",
                                    name=f"to-do {cur.lastrowid}")
    return msg


@tool("List to-dos. By default shows open ones, most urgent first.", list_name="Optional list filter",
      include_done="Also show finished ones", due_within_days="Only items due within N days (0 = no filter)")
def task_list(list_name: str = "", include_done: bool = False, due_within_days: int = 0) -> str:
    q, args = "SELECT * FROM tasks WHERE 1=1", []
    if not include_done:
        q += " AND done=0"
    if list_name:
        q += " AND list=?"
        args.append(list_name)
    q += " ORDER BY done, CASE WHEN due='' THEN 1 ELSE 0 END, due, priority, id"
    with _db() as c:
        rows = c.execute(q, args).fetchall()
    if due_within_days:
        cutoff = _local_now().toordinal() + due_within_days
        rows = [r for r in rows if r["due"] and datetime.fromisoformat(r["due"][:10]).toordinal() <= cutoff]
    if not rows:
        return "Nothing on the list."
    return "\n".join(f"{'✓' if r['done'] else '•'} #{r['id']} {r['title']}"
                     f"{' — due ' + r['due'] if r['due'] else ''}{' [' + r['list'] + ']' if r['list'] != 'inbox' else ''}"
                     f"{' !' if r['priority'] == 1 else ''}" for r in rows)


@tool("Mark to-dos done (or undo).", task_ids="List of to-do ids", done="False to reopen")
def task_done(task_ids: list[int], done: bool = True) -> str:
    with _db() as c:
        for i in task_ids:
            c.execute("UPDATE tasks SET done=?, done_at=? WHERE id=?", (1 if done else 0, _now() if done else None, int(i)))
    return f"Marked {len(task_ids)} to-do(s) {'done' if done else 'open'}."


@tool("Change a to-do's title, due date, list or priority. Only pass what changes.", task_id="To-do id")
def task_update(task_id: int, title: str = "", due: str = "", list_name: str = "", priority: int = 0) -> str:
    sets, args = [], []
    for col, val in (("title", title), ("due", due), ("list", list_name)):
        if val:
            sets.append(f"{col}=?")
            args.append(val)
    if priority:
        sets.append("priority=?")
        args.append(priority)
    if not sets:
        return "Nothing to change."
    with _db() as c:
        n = c.execute(f"UPDATE tasks SET {', '.join(sets)} WHERE id=?", (*args, task_id)).rowcount
    return f"Updated to-do #{task_id}." if n else f"No to-do #{task_id}."


@tool("Delete to-dos for good.", sensitive=True, task_ids="List of to-do ids")
def task_delete(task_ids: list[int]) -> str:
    with _db() as c:
        for i in task_ids:
            c.execute("DELETE FROM tasks WHERE id=?", (int(i),))
    return f"Deleted {len(task_ids)} to-do(s)."
