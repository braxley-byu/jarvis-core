"""Master plan 5, memory that stays right: dated facts, a newer fact retires the one it replaces (kept, undoable),
search by meaning over facts, skills and people, and the weekly memory check (core/facts.py)."""
import sqlite3
import time

import pytest

from core import config, facts
from core import memory as memory_mod
from core.memory import Memory

DAY = 86400


@pytest.fixture()
def mem(tmp_path, monkeypatch):
    """A fresh memory store (the shared one holds other tests' facts), skills in a temp folder, meaning model off."""
    m = Memory(tmp_path / "jarvis.db")
    monkeypatch.setattr(memory_mod, "MEMORY", m)
    from abilities import memory_tools
    monkeypatch.setattr(memory_tools, "MEMORY", m)
    skills = tmp_path / "skills"
    skills.mkdir()
    monkeypatch.setattr(config, "SKILLS", skills)
    monkeypatch.setattr(facts, "_embedder", lambda: None)
    return m


def _age(m, fid, days, confirmed=None):
    ts = time.time() - days * DAY
    m._q("UPDATE facts SET created=?, updated=?, confirmed=? WHERE id=?", (ts, ts, confirmed, fid))


# ---------------- stored facts survive the upgrade ----------------

def test_old_database_keeps_every_fact_and_gets_dates(tmp_path):
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE facts (id INTEGER PRIMARY KEY, text TEXT, active INTEGER DEFAULT 1, created REAL);
        CREATE TABLE fact_log (id INTEGER PRIMARY KEY, fact_id INTEGER, action TEXT, before TEXT, after TEXT, ts REAL);
        INSERT INTO facts(text, active, created) VALUES ('Alex studies Computer Engineering at State', 1, 1700000000);
        INSERT INTO facts(text, active, created) VALUES ('An old forgotten fact', 0, 1700000100);
        INSERT INTO facts(text, active, created) VALUES ('A fact saved with no date', 1, NULL);
        INSERT INTO fact_log(fact_id, action, after, ts) VALUES (1, 'add', 'Alex studies Computer Engineering at State', 1700000000);
    """)
    db.commit()
    db.close()
    m = Memory(path)
    rows = {r["id"]: dict(r) for r in m._q("SELECT * FROM facts").fetchall()}
    assert len(rows) == 3                                   # nothing dropped, the forgotten one included
    assert rows[1]["text"] == "Alex studies Computer Engineering at State" and rows[1]["updated"] == 1700000000
    assert rows[2]["active"] == 0
    assert rows[3]["created"] and rows[3]["updated"] == rows[3]["created"]
    assert [r["id"] for r in m.facts()] == [1, 3]
    assert m.undo_last().startswith("Removed")              # the old log still undoes
    Memory(path)                                            # opening twice is harmless


# ---------------- same thing, newer answer ----------------

@pytest.mark.parametrize("old,new", [
    ("Alex's Arduino is on COM4", "Alex's Arduino is on COM5"),
    ("Alex's professor for ECE 220 is Dr. Smith.", "Alex's professor for ECE 220 is Dr. Lee"),
    ("Sam works at Target", "Sam works at the State bookstore"),
    ("Alex lives in Denver", "Alex lives in Orem"),
    ("The garage door code is on the fridge", "The garage door code is on the whiteboard"),
])
def test_newer_answer_to_the_same_thing(old, new):
    assert facts.same_subject(old, new)


@pytest.mark.parametrize("old,new", [
    ("Alex is married", "Alex is a sophomore"),                  # both true: nothing owned
    ("Alex's Arduino is on COM4", "Alex's Arduino is an Uno"),   # a different side of the same thing
    ("Alex's favorite food is pizza", "Alex's favorite food is also tacos"),
    ("Sam works at Target", "Sam lives in Denver"),
    ("Alex lives in Denver", "Alex lives with two roommates"),
    ("Alex likes pizza", "Alex likes sushi"),
    ("Alex's Arduino is on COM4", "Alex's Arduino is on COM4."),  # the same fact, not a newer one
])
def test_different_things_are_left_alone(old, new):
    assert not facts.same_subject(old, new)


def test_newer_fact_retires_the_old_one_and_undo_brings_it_back(mem):
    old = mem.add_fact("Alex's Arduino is on COM4")
    got = mem.save_fact("Alex's Arduino is on COM5")
    assert got["replaced"] == [(old, "Alex's Arduino is on COM4")]
    assert [r["text"] for r in mem.facts()] == ["Alex's Arduino is on COM5"]
    row = mem._q("SELECT * FROM facts WHERE id=?", (old,)).fetchone()
    assert row["active"] == 0 and row["retired"] and row["replaced_by"] == got["id"]   # kept, not deleted
    gone = mem.retired_facts()
    assert gone[0]["id"] == old and gone[0]["replaced_with"] == "Alex's Arduino is on COM5"
    assert "COM4" in mem.undo_last()
    assert [r["text"] for r in mem.facts()] == ["Alex's Arduino is on COM4"]


def test_named_replacement_and_repeats(mem):
    a = mem.add_fact("Alex's usual study spot is the library")
    b = mem.add_fact("Alex wants study blocks of 50 minutes")
    got = mem.save_fact("Alex wants study blocks of 25 minutes", replaces=b)
    assert got["replaced"][0][0] == b
    assert {r["id"] for r in mem.facts()} == {a, got["id"]}
    _age(mem, a, 30)
    again = mem.save_fact("alex's usual study spot is the library.")
    assert again == {"id": a, "replaced": [], "known": True}
    assert mem._q("SELECT confirmed FROM facts WHERE id=?", (a,)).fetchone()[0] > time.time() - 60


def test_edits_and_forgets_are_dated(mem):
    a = mem.add_fact("Alex's bike is blue")
    _age(mem, a, 40)
    assert mem.update_fact(a, "Alex's bike is red")
    r = mem._q("SELECT * FROM facts WHERE id=?", (a,)).fetchone()
    assert r["updated"] > time.time() - 60 and r["created"] < time.time() - 39 * DAY
    assert mem.remove_fact(a)
    assert mem._q("SELECT retired FROM facts WHERE id=?", (a,)).fetchone()[0]
    assert "red" in mem.undo_last()
    assert tuple(mem._q("SELECT active, retired FROM facts WHERE id=?", (a,)).fetchone()) == (1, None)


def test_prompt_shows_dates():
    now = time.mktime((2026, 12, 15, 12, 0, 0, 0, 0, -1))
    assert facts.when(time.mktime((2026, 12, 14, 9, 0, 0, 0, 0, -1)), now) == "Dec 14"
    assert facts.when(time.mktime((2025, 3, 3, 9, 0, 0, 0, 0, -1)), now) == "Mar 3, 2025"
    row = {"id": 7, "text": "Alex's car is a Civic", "created": 1, "updated": time.mktime((2026, 12, 1, 9, 0, 0, 0, 0, -1))}
    assert facts.line(row, now) == "#7 (Dec 1): Alex's car is a Civic"


def test_brain_prompt_carries_dated_memories(mem, monkeypatch):
    from core import brain
    monkeypatch.setattr(brain, "MEMORY", mem)
    mem.add_fact("Alex's lab partner is Sam")
    ctx = brain.shared_context()
    assert "newer wins" in ctx
    assert any(l.startswith("#") and "): Alex's lab partner is Sam" in l for l in ctx.splitlines())


# ---------------- search by meaning over facts, skills and people ----------------

CONCEPTS = {"bike": 0, "bicycle": 0, "lock": 1, "padlock": 1, "u-lock": 1, "combo": 1, "garage": 2, "drawer": 2,
            "professor": 3, "teacher": 3, "ece": 4, "circuits": 4, "deadline": 5, "due": 5, "homework": 5,
            "sister": 6, "sibling": 6}


def fake_embed(texts):
    out = []
    for t in texts:
        v = [0.0] * 8
        for w in t.lower().replace("'s", " ").replace(":", " ").split():
            w = w.strip(".,?!()")
            if w in CONCEPTS:
                v[CONCEPTS[w]] += 1
        v[7] = 0.05
        out.append(v)
    return out


def test_words_only_when_the_model_is_off(mem):
    mem.add_fact("Alex's U-lock combo is in the garage drawer")
    (config.SKILLS / "lab-report.md").write_text("---\nname: lab-report\ndescription: How he writes a circuits lab report\n---\n1. ...")
    found, used = facts.search("circuits lab")
    assert not used and found[0]["show"].startswith("Skill lab-report")
    found, _ = facts.search("where is my bicycle padlock")
    assert found == []                    # no shared words: needs meaning


def test_meaning_finds_what_words_miss(mem, monkeypatch):
    monkeypatch.setattr(facts, "_embedder", lambda: fake_embed)
    fid = mem.add_fact("Alex's bike U-lock combo is in the garage drawer")
    mem.add_fact("Alex's professor for ECE 220 is Dr. Smith")
    (config.SKILLS / "homework.md").write_text("---\nname: homework\ndescription: Check what's due this week\n---\n1. ...")
    mem._q("CREATE TABLE IF NOT EXISTS entities(id INTEGER PRIMARY KEY, kind TEXT, name TEXT, aliases TEXT DEFAULT '', "
           "summary TEXT DEFAULT '', updated REAL)")
    mem._q("CREATE TABLE IF NOT EXISTS entity_notes(id INTEGER PRIMARY KEY, entity_id INTEGER, text TEXT, ts REAL)")
    mem._q("INSERT INTO entities(kind, name, summary, updated) VALUES ('person', 'Anna', 'sister', 1)")
    found, used = facts.search("where is my bicycle padlock")
    assert used and found[0]["kind"] == "fact" and found[0]["key"] == str(fid)
    assert facts.search("who teaches circuits", kinds=("fact",))[0][0]["text"].startswith("Alex's professor")
    assert facts.search("homework deadline")[0][0]["kind"] == "skill"
    assert facts.search("my sibling")[0][0]["show"].startswith("Person Anna")
    # a changed fact is embedded again, a removed one leaves the index
    mem.update_fact(fid, "Alex keeps the bike lock combo in his wallet")
    facts.index_items()
    mem.remove_fact(fid)
    facts.index_items()
    keys = [r["key"] for r in mem._q("SELECT key FROM item_vec WHERE kind='fact'").fetchall()]
    assert str(fid) not in keys


def test_recall_tool_and_close_match_hint(mem, monkeypatch):
    from abilities import memory_tools as mt
    monkeypatch.setattr(facts, "_embedder", lambda: fake_embed)
    mem.add_fact("Alex's U-lock combo is in the garage drawer")
    assert "garage drawer" in mt.recall_memory("bicycle padlock")
    out = mt.remember("The bike lock combo lives in the garage drawer")   # not caught as the same thing by words
    assert "Close to #1" in out and "forget the old one" in out
    out = mt.remember("Alex's U-lock combo is in his backpack")
    assert "replaces #1" in out and "retired" in out
    out = mt.remember("Alex's U-lock combo is in his backpack")
    assert out.startswith("Already known")


# ---------------- the weekly memory check ----------------

def test_check_asks_about_old_unconfirmed_facts_and_disagreements_first(mem):
    ids = [mem.add_fact(f"Alex's thing number {i} works fine") for i in range(6)]
    for k, i in enumerate(ids):
        _age(mem, i, 100 - k)
    _age(mem, ids[0], 200, confirmed=time.time() - 20 * DAY)      # confirmed lately: asked last
    new = mem.add_fact("Alex's phone is an iPhone 15")         # saved this week: not asked
    # two that disagree, from before facts were dated (inserted directly, as old data would be)
    a = mem._q("INSERT INTO facts(text, created, updated) VALUES ('Alex''s Wi-Fi router is in the closet', 1, 1)").lastrowid
    b = mem._q("INSERT INTO facts(text, created, updated) VALUES ('Alex''s Wi-Fi router is in the office', 2, 2)").lastrowid
    text = facts.start_check()
    chk = facts.current()
    assert chk["ids"][:2] == [a, b] and len(chk["ids"]) == 5
    assert new not in chk["ids"] and ids[0] not in chk["ids"]
    assert text.startswith("Memory check") and "1 and 2 look like they disagree" in text
    assert f"(#{ids[1]}, saved" in text
    # his answer: numbers map back to the facts
    assert facts.answer("3, 4") == "Marked 2 memories as still right."
    assert mem._q("SELECT confirmed FROM facts WHERE id=?", (chk["ids"][2],)).fetchone()[0]
    assert facts.answer("all") == "Marked 3 memories as still right."
    # next week: different facts, never the ones just asked
    later = facts.start_check(time.time() + 7 * DAY)
    assert later == "" or not set(facts.current()["ids"]) & set(chk["ids"])


def test_check_tools_and_nothing_to_ask(mem):
    from abilities import memory_tools as mt
    assert mt.confirm_memories() == "No memory check is waiting."
    mem.add_fact("Alex's new fact is fresh")
    assert mt.memory_check_now().startswith("Everything I remember")
    old = mem.add_fact("Alex's oldest fact is this one")
    _age(mem, old, 90)
    assert "1. Alex's oldest fact is this one" in mt.memory_check_now()
    assert mt.confirm_memories("#%d" % old) == "Marked 1 memory as still right."
    assert mt.confirm_memories("nothing useful") == "I couldn't tell which memories you meant."


def test_weekly_job_sends_the_check(mem, monkeypatch):
    import asyncio
    from core import channel, context
    sent = []

    class Owner:
        async def send_text(self, t):
            sent.append(t)
    monkeypatch.setattr(channel, "OWNER", Owner())
    monkeypatch.setattr(context, "asleep", lambda: False)
    old = mem.add_fact("Alex's desk lamp is on the left")
    _age(mem, old, 30)
    asyncio.run(facts.weekly())
    assert sent and "desk lamp" in sent[0]
    monkeypatch.setattr(context, "asleep", lambda: True)
    asyncio.run(facts.weekly())
    assert len(sent) == 1                                     # never in quiet hours


def test_naming_one_of_two_that_disagree_retires_the_other(mem):
    a = mem._q("INSERT INTO facts(text, created, updated) VALUES ('Alex''s Wi-Fi router is in the closet', 1, 1)").lastrowid
    b = mem._q("INSERT INTO facts(text, created, updated) VALUES ('Alex''s Wi-Fi router is in the office', 2, 2)").lastrowid
    assert "1 and 2 look like they disagree" in facts.start_check()
    out = facts.answer("2")
    assert f"Retired the one it disagreed with: #{a}" in out
    assert [r["id"] for r in mem.facts()] == [b]
    assert mem._q("SELECT replaced_by FROM facts WHERE id=?", (a,)).fetchone()[0] == b
    assert "closet" in mem.undo_last()
    assert {r["id"] for r in mem.facts()} == {a, b}      # undo keeps the one he named


def test_tools_are_his_to_call():
    from abilities import memory_tools  # noqa: F401  (registers the tools)
    from core import brain
    from core.tools import REGISTRY
    p = brain.Profile(allow=brain._lead_allow())
    for name in ("remember", "recall_memory", "confirm_memories", "memory_check_now"):
        assert REGISTRY.get(name) and p.can_use(name), name
    assert "replaces" in REGISTRY.get("remember").parameters["properties"]
