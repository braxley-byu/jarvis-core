"""Master plan 4, plan, act, then check: a job with several steps gets a short plan first, and a reply may only claim
what a successful tool result shows (core/checkwork.py, hooked into Brain.run)."""
import asyncio
from types import SimpleNamespace

import pytest

from core import brain, channel, checkwork, improve
from core.config import CFG
from core.memory import MEMORY
from core.tools import REGISTRY, Tool


def _add_tool(name, fn):
    REGISTRY.add(Tool(name=name, description=name, parameters={"type": "object", "properties": {}}, func=fn))


class _FakeCall(SimpleNamespace):
    def model_dump(self, exclude_none=True):
        return {"id": self.id, "type": self.type,
                "function": {"name": self.function.name, "arguments": self.function.arguments}}


def _call(i, name, args="{}"):
    return _FakeCall(id=f"call{i}", type="function", function=SimpleNamespace(name=name, arguments=args))


def _fake_brain(steps):
    b = brain.Brain()
    seen = []

    async def complete(messages, tools=None, model=None, stick=None, on_text=None):
        seen.append([dict(m) for m in messages])
        step = steps.pop(0)
        if isinstance(step, str):
            if on_text:
                await on_text(step)
            return SimpleNamespace(content=step, tool_calls=None)
        return SimpleNamespace(content="", tool_calls=step)

    b.complete = complete
    return b, seen


class _Quiet(channel.Channel):
    async def typing(self):
        pass


@pytest.fixture(autouse=True)
def _setup(monkeypatch):
    monkeypatch.setattr(brain, "guess_groups", lambda t: set())
    _add_tool("pac_email_send", lambda: "Error: the mail server refused the message (550).")
    _add_tool("pac_calendar_add", lambda: "Added 'Physics lab' on Tue 3 PM.")
    _add_tool("pac_list_events", lambda: "Tue 3 PM Physics lab")
    tok = channel.CURRENT.set(_Quiet())
    yield
    channel.CURRENT.reset(tok)
    CFG.get("brain", {}).pop("plan_and_check", None)


def _run(b, text, chat, source=""):
    return asyncio.run(b.run(chat, text, brain.Profile(allow=["*"], learn=False), source=source))


# ---------- plan ----------

def test_multi_step_jobs_are_spotted():
    assert checkwork.needs_plan("add the physics lab to my calendar, remind me the night before and text Sam")
    assert checkwork.needs_plan("find a time with Sam and then send him an invite")
    assert checkwork.needs_plan("tonight:\n1. order the parts\n2. email the TA\n3. block study time")
    assert not checkwork.needs_plan("what's the weather tomorrow?")
    assert not checkwork.needs_plan("add milk to the grocery list")
    assert not checkwork.needs_plan("hi")


def test_a_multi_step_job_asks_for_a_plan_first():
    b, seen = _fake_brain(["On it."])
    _run(b, "add the physics lab to my calendar, remind me the night before and text Sam", "pac-plan")
    sent = seen[0][-1]["content"]
    assert "write a short plan" in sent and "check every step" in sent


def test_a_spoken_job_keeps_the_plan_quiet():
    b, seen = _fake_brain(["On it."])
    _run(b, "add the lab to my calendar, remind me the night before and text Sam", "pac-voice", source="voice")
    sent = seen[0][-1]["content"]
    assert "don't say the plan out loud" in sent and "write a short plan" not in sent


def test_a_simple_question_gets_no_plan_note():
    b, seen = _fake_brain(["Sunny and 40."])
    _run(b, "what's the weather tomorrow?", "pac-simple")
    assert "[This job has several steps" not in seen[0][-1]["content"]


# ---------- what counts as a claim ----------

def test_claims_are_actions_done_now():
    kinds = {k for k, _, _ in checkwork.claims("I've sent the email to Sam. Added the lab to your calendar.")}
    assert {"send", "calendar"} <= kinds
    assert checkwork.claims("- Added milk to your list")
    assert checkwork.claims("Done!")
    assert not checkwork.claims("I can send it once you say the word.")
    assert not checkwork.claims("Should I add it to your calendar?")
    assert not checkwork.claims("I sent that to Sam yesterday.")
    assert not checkwork.claims("Here's the plan: add the lab, then text Sam.")


def test_a_claim_needs_a_matching_success():
    ok_cal = checkwork.Call("pac_calendar_add", "{}", "Added 'Physics lab'.")
    bad_mail = checkwork.Call("pac_email_send", "{}", "Error: refused (550)")
    look = checkwork.Call("pac_list_events", "{}", "Tue 3 PM Physics lab")
    assert checkwork.check("Added the lab to your calendar.", [ok_cal]) == []
    # a lookup can't back an action
    assert checkwork.check("Added the lab to your calendar.", [look])
    # the calendar worked, the mail didn't: claiming the mail is caught, and so is hiding the failure
    probs = checkwork.check("Added the lab and sent the email to Sam.", [ok_cal, bad_mail])
    assert any(p.kind == "failed" and "pac_email_send" in p.text for p in probs)
    assert any(p.kind == "unbacked" and "sent" in p.text for p in probs)
    # owning up to the failure is fine
    assert checkwork.check("Added the lab. I couldn't send the email: the server refused it.", [ok_cal, bad_mail]) == []
    # a held action counts as not done
    held = checkwork.Call("pac_email_send", "{}", "HELD FOR SAFETY: this turn read outside content")
    assert checkwork.check("Emailed Sam.", [held])
    # tried again and it worked: nothing hidden
    good_mail = checkwork.Call("pac_email_send", "{}", "Sent to sam@example.com")
    assert checkwork.check("Sent the email to Sam.", [bad_mail, good_mail]) == []


def test_small_talk_and_questions_about_the_past_are_left_alone():
    assert checkwork.check("I sent it, yes.", [], "did you send the email to Sam?") == []
    assert checkwork.check("Glad it worked!", [], "thanks") == []
    assert checkwork.check("Added milk.", [], "add milk to my list")   # nothing ran, so nothing was added


# ---------- the check in the real turn loop ----------

def test_a_false_claim_is_rewritten_before_he_sees_it():
    MEMORY._q("DROP TABLE IF EXISTS improve_inbox")
    improve._ready = False
    b, seen = _fake_brain([[_call(1, "pac_email_send")], "Done! I sent the email to Sam.",
                           "I couldn't send the email to Sam: the mail server refused it (550)."])
    pieces = []
    tok = brain.DELTA_SINK.set(lambda p: pieces.append(p))
    try:
        out = _run(b, "email Sam the lab notes", "pac-fix")
    finally:
        brain.DELTA_SINK.reset(tok)
    assert out.startswith("I couldn't send the email to Sam")
    assert len(seen) == 3 and "Check before you reply" in seen[2][-1]["content"]
    assert "pac_email_send didn't go through" in seen[2][-1]["content"]
    # what was streamed is cleared and replaced with the honest reply
    assert None in pieces and pieces[-1] == out
    # the turn's saved reply is the honest one
    last = MEMORY.history("pac-fix", 2)[-1]["content"]
    assert last.startswith("I couldn't send the email")
    assert any(r["kind"] == "claimed" for r in improve.top(20))


def test_an_honest_reply_costs_no_extra_call():
    b, seen = _fake_brain([[_call(1, "pac_calendar_add")], "Added the physics lab to your calendar for Tuesday at 3."])
    out = _run(b, "add the physics lab to my calendar tuesday at 3", "pac-honest")
    assert out.startswith("Added the physics lab") and len(seen) == 2


def test_a_hidden_failure_is_never_lost_even_if_the_rewrite_tries_to_act():
    b, seen = _fake_brain([[_call(1, "pac_email_send")], "All done, emailed Sam.", [_call(2, "pac_email_send")]])
    out = _run(b, "email Sam the lab notes", "pac-fallback")
    assert out.startswith("All done, emailed Sam.")
    assert "not everything went through" in out and "pac_email_send" in out and "550" in out


def test_a_claim_with_no_tool_at_all_is_caught():
    b, seen = _fake_brain(["Added milk to your grocery list.", "I haven't added it yet. Want me to?"])
    out = _run(b, "add milk to my grocery list", "pac-notool")
    assert out == "I haven't added it yet. Want me to?" and len(seen) == 2


def test_it_can_be_turned_off():
    CFG.setdefault("brain", {})["plan_and_check"] = False
    b, seen = _fake_brain([[_call(1, "pac_email_send")], "Done! I sent the email to Sam."])
    out = _run(b, "find Sam's address, email him the notes and then add a reminder", "pac-off")
    assert out == "Done! I sent the email to Sam." and len(seen) == 2
    assert "[This job has several steps" not in seen[0][-1]["content"]


def test_an_outage_reply_is_not_checked():
    b = brain.Brain()
    calls = []

    async def complete(messages, tools=None, model=None, stick=None, on_text=None):
        calls.append(1)
        raise brain.BrainsDown("All brains failed")
    b.complete = complete
    out = _run(b, "add milk to my grocery list", "pac-outage")
    assert "can't reach any of my AI models" in out and len(calls) == 1


def test_done_after_a_lookup_is_fine_but_not_after_nothing():
    look = checkwork.Call("pac_list_events", "{}", "Tue 3 PM Physics lab")
    assert checkwork.check("Done, both look fine.", [look], "check both") == []
    assert checkwork.check("Done!", [], "clean up my desktop")
