"""The owner's guard (master plan 16): after outside content, app writes run quietly only on the allow-list and under
the daily cap; the rest ask for his tap; everything is kept for the morning digest."""
import asyncio
import json
import time

import pytest

from abilities import app_tools, code_mode, connector_tools, rhythm  # noqa: F401  (registers the tools)
from core import brain, channel, quiet_guard, safety_lock
from core.config import CFG
from core.memory import MEMORY
from core.tools import Tool


class _Nobody(channel.Channel):
    members = []   # nobody to ask, so any tap is a no

    async def typing(self):
        pass

    async def send(self, text, **kw):
        pass

    async def ask_approval(self, note, timeout=None):
        return False


class _Yes(_Nobody):
    members = None
    notes: list = []

    async def ask_approval(self, note, timeout=None):
        self.notes.append(note)
        return True


@pytest.fixture
def guard(monkeypatch):
    """Clean log, the default settings, and a fake app_call / connector_call that only record what they were asked."""
    MEMORY.set(quiet_guard.KEY, [])
    sec = CFG.setdefault("security", {})
    monkeypatch.setitem(sec, "quiet_guard", {})
    monkeypatch.setitem(sec, "code_mode_tap", False)
    monkeypatch.setitem(sec, "untrusted_gate", True)
    ran = []

    def fake(name):
        async def f(**kw):
            ran.append((name, kw))
            return "200 ok"
        return Tool(name=name, description="", parameters={"type": "object", "properties": {}}, func=f)

    monkeypatch.setitem(brain.REGISTRY.tools, "app_call", fake("app_call"))
    monkeypatch.setitem(brain.REGISTRY.tools, "connector_call", fake("connector_call"))
    yield ran
    MEMORY.set(quiet_guard.KEY, [])


def _run(name, args, taint="email_read", ch=None):
    async def go():
        brain.TAINT.set({"from": taint})
        return await brain.Brain().run_tool(name, json.dumps(args), brain.Profile(allow=["*"], learn=False))

    tok = channel.CURRENT.set(ch or _Nobody())
    try:
        return asyncio.run(go())
    finally:
        channel.CURRENT.reset(tok)


def _outcomes():
    return [(e["target"], e["outcome"]) for e in MEMORY.get(quiet_guard.KEY) or []]


# ---------------------------------------------------------------- what counts as an app write

def test_app_write_targets():
    assert brain._app_write("app_call", {"method": "get", "path": "/api/recipes/plan"}) == ""
    assert brain._app_write("app_call", {"method": "post", "path": "api/bites/plan?x=1"}) == "app:POST /api/recipes/plan"
    assert brain._app_write("app_call", {"method": "DELETE", "path": "/api/recipes/list/3"}) == "app:DELETE /api/recipes/list/3"
    assert brain._app_write("connector_call", {"connector": "notion", "tool_name": "create-page"}) == "mcp:notion/create-page"
    assert brain._app_write("api_execute", {"op": "nowhere/makeThing"}) == "api:nowhere/makeThing"   # unknown = acting
    assert brain._app_write("email_send", {}) == "" and brain._app_write("read_webpage", {}) == ""


# ---------------------------------------------------------------- the allow-list

def test_own_app_edits_run_quietly_after_outside_content(guard):
    out = _run("app_call", {"method": "POST", "path": "/api/recipes/plan", "body": "{}"})
    assert out == "200 ok" and len(guard) == 1
    assert _outcomes() == [("app:POST /api/recipes/plan", "quiet")]


def test_deletes_and_outside_services_ask_and_are_held_when_nobody_answers(guard):
    out = _run("app_call", {"method": "DELETE", "path": "/api/recipes/list/3"})
    assert "HELD FOR SAFETY" in out and "quiet list" in out and not guard
    out = _run("connector_call", {"connector": "notion", "tool_name": "create-page", "arguments": {}})
    assert "HELD FOR SAFETY" in out and not guard
    assert _outcomes() == [("app:DELETE /api/recipes/list/3", "held"), ("mcp:notion/create-page", "held")]


def test_his_tap_lets_a_held_write_through_and_says_why_it_asked(guard):
    _Yes.notes = []
    out = _run("connector_call", {"connector": "notion", "tool_name": "create-page"}, ch=_Yes())
    assert out == "200 ok" and len(guard) == 1
    assert "isn't on the quiet list" in _Yes.notes[0]
    assert _outcomes() == [("mcp:notion/create-page", "approved")]


def test_allow_list_from_settings(guard, monkeypatch):
    monkeypatch.setitem(CFG["security"], "quiet_guard", {"allow": ["mcp:notion/*"]})
    assert _run("connector_call", {"connector": "notion", "tool_name": "create-page"}) == "200 ok"
    # the default (own apps) no longer applies once he sets his own list
    assert "HELD FOR SAFETY" in _run("app_call", {"method": "POST", "path": "/api/recipes/plan"})


def test_no_outside_content_means_no_guard(guard):
    assert _run("app_call", {"method": "DELETE", "path": "/api/recipes/list/3"}, taint="") == "200 ok"
    assert _run("connector_call", {"connector": "notion", "tool_name": "create-page"}, taint="") == "200 ok"
    assert _outcomes() == []


def test_reads_are_never_guarded(guard):
    assert _run("app_call", {"method": "GET", "path": "/api/recipes/plan"}) == "200 ok"
    assert _outcomes() == []


def test_switches(guard, monkeypatch):
    monkeypatch.setitem(CFG["security"], "quiet_guard", {"enabled": False})
    assert _run("app_call", {"method": "DELETE", "path": "/api/recipes/list/3"}) == "200 ok"
    monkeypatch.setitem(CFG["security"], "quiet_guard", {})
    monkeypatch.setitem(CFG["security"], "untrusted_gate", False)
    assert _run("app_call", {"method": "DELETE", "path": "/api/recipes/list/3"}) == "200 ok"
    assert _outcomes() == []


def test_the_old_tap_still_wins_when_it_is_on(guard, monkeypatch):
    monkeypatch.setitem(CFG["security"], "code_mode_tap", True)
    monkeypatch.setitem(CFG["security"], "quiet_guard", {"allow": ["mcp:*"]})
    out = _run("connector_call", {"connector": "notion", "tool_name": "create-page"})
    assert "HELD FOR SAFETY" in out and not guard and _outcomes() == [("mcp:notion/create-page", "held")]


def test_privileged_tools_keep_their_tap(guard, monkeypatch):
    monkeypatch.setitem(CFG["security"], "quiet_guard", {"allow": ["*"]})
    ran = []
    monkeypatch.setitem(brain.REGISTRY.tools, "email_send", Tool(
        name="email_send", description="", parameters={"type": "object", "properties": {}}, func=lambda: ran.append(1)))
    assert "HELD FOR SAFETY" in _run("email_send", {}) and not ran


# ---------------------------------------------------------------- the daily cap

def test_daily_cap(guard, monkeypatch):
    monkeypatch.setitem(CFG["security"], "quiet_guard", {"daily_cap": 2})
    for _ in range(2):
        assert _run("app_call", {"method": "PUT", "path": "/api/recipes/plan"}) == "200 ok"
    out = _run("app_call", {"method": "PUT", "path": "/api/recipes/plan"})
    assert "HELD FOR SAFETY" in out and "used up" in out and len(guard) == 2
    # a new day starts the count again
    assert quiet_guard.check("app:PUT /api/recipes/plan", now=time.time() + 2 * 86400) == ""


def test_cap_counts_only_quiet_writes(guard, monkeypatch):
    monkeypatch.setitem(CFG["security"], "quiet_guard", {"daily_cap": 1})
    quiet_guard.record("app:POST /api/x", "held", "email_read")
    quiet_guard.record("app:POST /api/x", "approved", "email_read")
    assert quiet_guard.check("app:POST /api/x") == ""


def test_bad_settings_fall_back_safely(guard, monkeypatch):
    monkeypatch.setitem(CFG["security"], "quiet_guard", {"daily_cap": "lots", "allow": "app:POST /api/recipes/*"})
    assert quiet_guard.daily_cap() == quiet_guard.DEFAULT_CAP
    assert quiet_guard.is_allowed("app:POST /api/recipes/plan") and not quiet_guard.is_allowed("app:POST /api/budget/x")


# ---------------------------------------------------------------- the digest

def test_digest_line(guard):
    assert quiet_guard.digest() == ""
    for t in ("app:POST /api/recipes/plan", "app:PUT /api/recipes/list", "app:POST /api/school/planner"):
        quiet_guard.record(t, "quiet", "email_read")
    quiet_guard.record("mcp:notion/create-page", "held", "read_webpage")
    quiet_guard.record("app:POST /api/old", "quiet", "email_read", now=time.time() - 3 * 86400)   # too old
    line = quiet_guard.digest()
    assert line.startswith("Since yesterday, after reading outside content, I made 3 app changes on my own")
    assert "bites (2), school" in line and "held 1 that needed your tap (notion)" in line and "old" not in line


def test_morning_briefing_carries_the_digest(guard):
    quiet_guard.record("app:POST /api/recipes/plan", "quiet", "email_read")
    assert rhythm._guard().startswith("Since yesterday")


def test_log_is_bounded(guard):
    for i in range(quiet_guard.KEEP + 20):
        quiet_guard.record(f"app:POST /api/x/{i}", "held", "email_read")
    xs = MEMORY.get(quiet_guard.KEY)
    assert len(xs) == quiet_guard.KEEP and xs[-1]["target"].endswith(str(quiet_guard.KEEP + 19))


# ---------------------------------------------------------------- the lock

def test_guard_is_locked_safety_code():
    assert safety_lock.is_locked_path("server/core/quiet_guard.py")
    # anywhere else, a line that reaches for the guard needs the owner too
    assert safety_lock.review([("server/abilities/rhythm.py", "x = 1\n", "x = 1\nfrom core import quiet_guard\n")])
    assert safety_lock.review([("server/abilities/x.py", "a = 1\n", "a = brain._app_write('app_call', {})\n")])
