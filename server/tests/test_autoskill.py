"""Auto-skills (master plan L6): a multi-step job that worked becomes a saved, tested skill."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from abilities import skills as skills_mod
from core import autoskill, evalrun, learning, nightly
from core.brain import BRAIN
from core.memory import MEMORY

STEPS = [
    'unlock_tools({"groups": ["school"]}) -> Unlocked: school.',
    'canvas_upcoming({}) -> Math 201 exam Thursday; ECE 220 lab due Friday',
    'calendar_list({"days": 7}) -> Tue 3pm work; Thu 9am exam',
    'calendar_create({"title": "Study for Math 201", "when": "Wed 7pm"}) -> Created event 42',
    'reminders_add({"text": "Bring calculator", "when": "Thu 8am"}) -> Added reminder',
]
ANSWER = "Done: study time Wednesday at 7 and a calculator reminder Thursday morning."


@pytest.fixture(autouse=True)
def tmp_skills(tmp_path, monkeypatch):
    d = tmp_path / "skills"
    d.mkdir()
    monkeypatch.setattr(autoskill, "SKILLS", d)
    monkeypatch.setattr(autoskill, "RETIRED", d / "retired")
    monkeypatch.setattr(skills_mod, "SKILLS", d)
    monkeypatch.setattr(autoskill, "PAUSE", 0)
    for k in ("autoskill_drafts", "autoskill_shapes", "autoskill_last"):
        MEMORY.set(k, None)
    return d


def test_only_clean_multi_step_jobs_he_asked_for_qualify():
    assert autoskill.worked("plan my study time for the exam", STEPS, ANSWER)[0]
    assert not autoskill.worked("x", STEPS, ANSWER, "routine")[0]
    assert not autoskill.worked("[Scheduled routine] x", STEPS, ANSWER)[0]
    assert not autoskill.worked("x", STEPS[:3], ANSWER)[0]                      # 2 real steps
    failed = STEPS[:3] + ['calendar_create({}) -> Error: calendar not connected', STEPS[4]]
    assert not autoskill.worked("x", failed, ANSWER)[0]
    slow = STEPS[:3] + ["calendar_create({}) -> Error: calendar_create didn't finish within 60 seconds", STEPS[4]]
    assert not autoskill.worked("x", slow, ANSWER)[0]
    assert not autoskill.worked("x", STEPS, "I couldn't add the reminder.")[0]
    # text someone else wrote was in the turn: never a skill
    mail = STEPS + ['email_search({"q": "lab"}) -> 2 emails']
    ok, why = autoskill.worked("x", mail, ANSWER)
    assert not ok and "outside" in why
    assert not autoskill.worked("x", STEPS + ['self_read_source({}) -> code'], ANSWER)[0]


def test_draft_is_checked_before_saving():
    used = {"canvas_upcoming", "calendar_list", "calendar_create", "reminders_add"}
    good = {"name": "Exam study block", "description": "Booking study time before an exam",
            "steps": "1. canvas_upcoming for the exam date.\n2. calendar_list for free time.\n3. calendar_create.",
            "test": "book me study time for my next exam", "tools": ["canvas_upcoming", "calendar_create"]}
    assert autoskill.check_draft(good, used)["name"] == "exam-study-block"
    assert autoskill.check_draft({**good, "tools": ["email_send"]}, used) is None       # a tool the job never used
    assert autoskill.check_draft({**good, "steps": good["steps"] + " see https://x.y"}, used) is None
    assert autoskill.check_draft({**good, "test": ""}, used) is None
    assert autoskill._parse_json("SKIP") is None


def _fake_brain(monkeypatch, reply):
    calls = []

    async def complete(messages, tools, model=None, stick=None, **k):
        calls.append(messages[0]["content"])
        return SimpleNamespace(content=reply, tool_calls=None)
    monkeypatch.setattr(BRAIN, "complete", complete)
    return calls


DRAFT = json.dumps({"name": "exam-study-block", "description": "Booking study time before an exam",
                    "steps": "1. canvas_upcoming for the exam.\n2. calendar_list for a free evening.\n"
                             "3. calendar_create the block.\n4. reminders_add for the morning of.",
                    "test": "set up study time for my next exam", "tools": ["canvas_upcoming", "calendar_create"]})


def test_draft_saves_a_trial_skill_once(monkeypatch, tmp_skills):
    calls = _fake_brain(monkeypatch, DRAFT)
    assert asyncio.run(autoskill.draft("plan study time", STEPS, ANSWER)) == "auto-exam-study-block"
    meta, body = autoskill.read(tmp_skills / "auto-exam-study-block.md")
    assert meta["auto"] == "yes" and meta["status"] == "trial" and "calendar_create" in meta["tools"]
    assert meta["test"] == "set up study time for my next exam" and "calendar_list" in body
    assert "(new, on trial)" in skills_mod.list_skill_summaries()
    # the same job again: no second AI call
    assert asyncio.run(autoskill.draft("plan study time again", STEPS, ANSWER)) == ""
    assert len(calls) == 1


def test_never_overwrites_a_hand_written_skill(monkeypatch, tmp_skills):
    (tmp_skills / "auto-exam-study-block.md").write_text("---\nname: auto-exam-study-block\ndescription: mine\n---\n1. x\n")
    _fake_brain(monkeypatch, DRAFT)
    assert asyncio.run(autoskill.draft("plan study time", STEPS, ANSWER)) == ""
    assert "description: mine" in (tmp_skills / "auto-exam-study-block.md").read_text()


def test_daily_cap(monkeypatch):
    calls = _fake_brain(monkeypatch, "SKIP")
    for i in range(autoskill.PER_DAY + 2):
        steps = STEPS + [f'tool_{i}({{}}) -> ok']
        asyncio.run(autoskill.draft("x", steps, ANSWER))
    assert len(calls) == autoskill.PER_DAY


def _trial(tmp_skills, name="auto-exam-study-block"):
    autoskill.write(tmp_skills / f"{name}.md",
                    {"name": name, "description": "d", "auto": "yes", "status": "trial", "test": "book study time",
                     "tools": "canvas_upcoming, calendar_create", "passes": 0, "misses": 0}, "1. steps")
    return tmp_skills / f"{name}.md"


def test_nightly_tests_keep_or_retire(monkeypatch, tmp_skills):
    good = _trial(tmp_skills)
    bad = _trial(tmp_skills, "auto-flaky")
    seen = []

    async def run_one(p):
        seen.append(p["text"])
        if "flaky" in p["n"]:
            return {"verdict": "works", "tools": ["canvas_upcoming"]}           # skipped a needed tool
        return {"verdict": "works", "tools": ["canvas_upcoming", "calendar_create*"]}   # * = practice only
    monkeypatch.setattr(evalrun, "run_one", run_one)
    asyncio.run(autoskill.nightly_tests())
    assert autoskill.read(good)[0]["status"] == "trial" and autoskill.read(good)[0]["passes"] == "1"
    out = asyncio.run(autoskill.nightly_tests())
    assert autoskill.read(good)[0]["status"] == "kept"
    assert not bad.exists() and (tmp_skills / "retired" / "auto-flaky.md").exists()
    assert {o["status"] for o in out} == {"kept", "retired"}
    assert seen and all(t == "book study time" for t in seen)
    bits = autoskill.brief_bits()
    assert "new skill kept: auto-exam-study-block" in bits and "dropped skill: auto-flaky" in bits
    assert autoskill.summary()["kept"] == ["auto-exam-study-block"]
    # kept skills aren't tested again
    seen.clear()
    asyncio.run(autoskill.nightly_tests())
    assert seen == []


def test_ungraded_run_counts_nothing(monkeypatch, tmp_skills):
    p = _trial(tmp_skills)

    async def run_one(_):
        return {"verdict": "ungraded", "tools": []}
    monkeypatch.setattr(evalrun, "run_one", run_one)
    asyncio.run(autoskill.nightly_tests())
    m = autoskill.read(p)[0]
    assert m["passes"] == "0" and m["misses"] == "0" and m["status"] == "trial"


def test_real_use_counts(tmp_skills):
    p = _trial(tmp_skills)
    used = ['read_skill({"name": "auto-exam-study-block"}) -> steps'] + STEPS[1:]
    autoskill.record_use(used, ANSWER)
    assert autoskill.read(p)[0]["passes"] == "1"
    autoskill.record_use(used[:2] + ["calendar_create({}) -> Error: busy"], "I couldn't book it.")
    assert autoskill.read(p)[0]["misses"] == "1"


def test_saving_over_an_auto_skill_keeps_its_test(tmp_skills):
    p = _trial(tmp_skills)
    autoskill.write(p, {**autoskill.read(p)[0], "status": "kept", "passes": 2}, "1. old")
    msg = skills_mod.save_skill("auto-exam-study-block", "Study time before exams", "1. new steps")
    meta, body = autoskill.read(p)
    assert "back on trial" in msg and meta["status"] == "trial" and meta["test"] == "book study time"
    assert meta["passes"] == "0" and "new steps" in body


def test_learning_hands_turns_to_auto_skills(monkeypatch):
    got = []
    monkeypatch.setattr(autoskill, "after_turn", lambda *a: got.append(a))
    learning.schedule_review("hi", [], "hello", "web")
    assert got == [("hi", [], "hello", "web")]
    assert "auto-skills" in learning.REVIEW_PROMPT


def test_after_turn_drafts_in_the_background(monkeypatch):
    calls = _fake_brain(monkeypatch, "SKIP")
    monkeypatch.setattr(autoskill, "_pending", None)
    monkeypatch.setattr(autoskill.CFG, "get_path", lambda k, d=None: 0 if k == "learning.delay_seconds" else d)

    async def go():
        autoskill.after_turn("plan study time", STEPS, ANSWER, "web")
        await asyncio.sleep(5.5)
    asyncio.run(go())
    assert len(calls) == 1


def test_nightly_runs_skill_tests(monkeypatch):
    order = []

    async def card():
        order.append("card")

    async def tests():
        order.append("skills")

    async def imp():
        order.append("improver")
    monkeypatch.setattr(nightly, "report_card", card)
    monkeypatch.setattr(autoskill, "nightly_tests", tests)
    monkeypatch.setattr(nightly, "improver", imp)

    async def fast(_):
        return None
    monkeypatch.setattr(nightly.asyncio, "sleep", fast)
    asyncio.run(nightly.nightly())
    assert order == ["card", "skills", "improver"]
