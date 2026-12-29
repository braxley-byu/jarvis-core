"""Passwords, keys, card and ID numbers are never saved to long-term memory (every fact goes to the AI with his
questions). The check is in the code that saves, so it holds whoever asks: the note-keeper, a tool, "remember that"
or the Settings page. Every secret below is made up."""
import asyncio
import json

import pytest

from core import memory as memory_mod
from core.memory import Memory, SecretInMemory, secret_kind

KEY = "sk-" + "Ab3" * 10
CARD = "4111 1111 1111 1111"   # the standard test card


@pytest.fixture()
def mem(tmp_path, monkeypatch):
    m = Memory(tmp_path / "jarvis.db")
    from abilities import graph, memory_tools
    from core import brain
    monkeypatch.setattr(memory_mod, "MEMORY", m)
    monkeypatch.setattr(memory_tools, "MEMORY", m)
    monkeypatch.setattr(brain, "MEMORY", m)
    return m, memory_tools, graph, brain


@pytest.mark.parametrize("text,kind", [
    (f"His OpenAI key is {KEY}", "a key or token"),
    ("AWS id AKIA" + "ABCD1234" * 2, "a key or token"),
    ("The bot token is 123456789:" + "aB3_x" * 7, "a key or token"),
    ("The database is postgres://app:hunter22@db.local/x", "a key or token"),
    (f"His Visa is {CARD}", "a card number"),
    ("Amex 378282246310005", "a card number"),
    ("His social is 123-45-6789", "an ID number"),
    ("SSN: 123456789", "an ID number"),
    ("His checking account number is 000123456789", "an account number"),
    ("My Canvas password is Blue42fish", "a password"),
    ("My password to Canvas is Blue42fish", "a password"),
    ("Changed the bank password to s3cret!x", "a password"),
    ("password: Blue42fish", "a password"),
    ("His debit card PIN is 4821", "a PIN"),
])
def test_secrets_are_recognised(text, kind):
    assert secret_kind(text) == kind


@pytest.mark.parametrize("text", [
    "Alex's Arduino is on COM4",
    "The LED pin is GPIO13 and the reset pin is A0",
    "The Wi-Fi password is Blue42fish",            # shared out loud at home; he may want it remembered
    "The garage PIN is 4821",
    "Alex's bike U-lock combo is in the garage drawer",
    "His passwords are in Bitwarden, and the password is stored in 1Password too",
    "Mom's phone is 801-555-0142",
    "The order number is 4111 1111 1111 1112",     # fails the check digit real cards carry
    "The FedEx tracking number is 771234567890",
    "Backups live in /home/brax/projects/jarvis-agent/server/data/copies/live",
    "The file was saved at 1798567200000",
    "Alex's exam is on 2027-01-15",
    "", None,
])
def test_ordinary_facts_still_save(text):
    assert secret_kind(text) == ""


def test_nothing_is_stored_and_the_old_fact_stays(mem):
    m, tools, *_ = mem
    fid = m.add_fact("Alex banks with a credit union")
    with pytest.raises(SecretInMemory) as e:
        m.save_fact(f"Alex's card is {CARD}", replaces=fid)
    assert "4111" not in str(e.value)
    with pytest.raises(SecretInMemory):
        m.update_fact(fid, "Alex's bank password is Blue42fish")
    assert [r["text"] for r in m.facts()] == ["Alex banks with a credit union"]
    from core.checkwork import FAIL_STARTS   # so he can't go on to claim it was saved
    for out in (tools.remember(f"Key {KEY}"), tools.update_memory(fid, f"Key {KEY}")):
        assert out.lower().startswith(FAIL_STARTS) and KEY not in out


def test_people_and_project_notes_are_covered(mem):
    from core.memory import SECRET_REFUSED
    graph = mem[2]
    assert graph.person_remember("Zed Secretkeeper", f"card {CARD}").startswith(SECRET_REFUSED)
    assert graph.project_log("Vault Zed", "note", status=f"key {KEY}").startswith(SECRET_REFUSED)
    assert not {"Zed Secretkeeper", "Vault Zed"} & set(graph.graph_names())


def test_remember_that_says_no_out_loud(mem):
    m, _, _, brain = mem
    said = brain._instant_capture("Jarvis, remember that my bank password is Blue42fish")
    assert "password" in said and "Blue42fish" not in said and not m.facts()
    assert "memory #" in brain._instant_capture("Jarvis, remember that my bike is blue")


def test_a_refused_save_isnt_in_the_activity_log(mem):
    m, tools, *_ = mem
    fact = f"Alex's card is {CARD}"
    m.audit("remember", {"fact": fact}, True, tools.remember(fact), because=fact)
    assert "4111" not in json.dumps([dict(r) for r in m.recent_audit()])


def test_settings_page_gets_a_plain_answer(mem, monkeypatch):
    from core import web
    m = mem[0]
    monkeypatch.setattr(web, "MEMORY", m)
    fid = m.add_fact("Alex's bike is blue")

    class Req:
        match_info = {"id": str(fid)}

        async def json(self):
            return {"text": f"card {CARD}"}
    for call in (web.memory_add, web.memory_edit):
        r = asyncio.run(call(Req()))
        assert r.status == 400 and "card number" in json.loads(r.text)["error"]
    assert [r["text"] for r in m.facts()] == ["Alex's bike is blue"]
