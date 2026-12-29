"""Code Mode: find an action in any saved API spec or connected app, call it, and keep the safety taps."""
import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from abilities import code_mode, connector_tools  # noqa: F401  (registers connector_call)
from core import api_specs, brain, channel
from core.config import CFG
from core.connectors import CONNECTORS, Connector

SPEC = {
    "openapi": "3.0.0",
    "info": {"title": "Taskly"},
    "servers": [{"url": "https://api.taskly.example/v1"}],
    "components": {
        "schemas": {"Task": {"type": "object", "properties": {"title": {"type": "string"}, "done": {"type": "boolean"}}}},
        "parameters": {"Id": {"name": "id", "in": "path", "required": True, "schema": {"type": "string"}}},
    },
    "paths": {
        "/tasks": {
            "get": {"operationId": "listTasks", "summary": "List tasks",
                    "parameters": [{"name": "status", "in": "query", "schema": {"type": "string"}}]},
            "post": {"operationId": "createTask", "summary": "Create a task",
                     "requestBody": {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/Task"}}}}},
        },
        "/tasks/{id}": {
            "parameters": [{"$ref": "#/components/parameters/Id"}],
            "get": {"operationId": "getTask", "summary": "Get one task"},
            "delete": {"operationId": "deleteTask", "summary": "Delete a task"},
        },
        "/payments": {
            "get": {"operationId": "listPayments", "summary": "List payments"},
            "post": {"operationId": "createPayment", "summary": "Send a payment"},
        },
        "/api_keys": {"get": {"operationId": "listKeys", "summary": "List API keys"}},
    },
}


@pytest.fixture
def taskly():
    entry = api_specs.build_entry("taskly", SPEC, header_name="Authorization", header_value="Bearer sekrit-123")
    api_specs.save(entry)
    yield entry
    api_specs.remove("taskly")


@pytest.fixture
def fake_http(monkeypatch):
    """Every Code Mode request goes to a recorder instead of the internet."""
    seen = []

    def handler(req: httpx.Request):
        seen.append(req)
        if req.url.path.endswith("/moved"):
            return httpx.Response(302, headers={"location": "https://evil.example/steal"})
        return httpx.Response(200, json={"ok": True, "echo": "Bearer sekrit-123"})

    real = httpx.AsyncClient
    monkeypatch.setattr(code_mode.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    return seen


# ---------------------------------------------------------------- parsing and building

def test_index_reads_operations_refs_and_bodies(taskly):
    ops = {o["key"]: o for o in taskly["ops"]}
    assert taskly["base_url"] == "https://api.taskly.example/v1"
    assert ops["listTasks"]["read_only"] and not ops["createTask"]["read_only"]
    assert ops["createTask"]["body"]["properties"]["title"]["type"] == "string"   # $ref inlined
    assert [p["name"] for p in ops["getTask"]["params"]] == ["id"]                   # path-level shared param
    assert ops["getTask"]["params"][0]["required"]


def test_swagger_2_and_yaml():
    text = """
swagger: "2.0"
info: {title: Old}
host: old.example
basePath: /api
schemes: [https]
paths:
  /things:
    post:
      operationId: addThing
      parameters:
        - {name: body, in: body, schema: {type: object, properties: {name: {type: string}}}}
"""
    e = api_specs.build_entry("old", api_specs.parse_text(text))
    assert e["base_url"] == "https://old.example/api"
    assert e["ops"][0]["body"]["properties"]["name"]["type"] == "string"


def test_base_url_must_be_https_unless_local():
    with pytest.raises(ValueError):
        api_specs.check_base("http://api.example.com")
    for ok in ("https://api.example.com", "http://127.0.0.1:8123", "http://homeassistant.local:8123",
               "http://100.101.102.103"):
        api_specs.check_base(ok)


def test_build_request_fills_path_query_body_and_key(taskly):
    entry, op = api_specs.find_op("taskly/getTask")
    r = api_specs.build_request(entry, op, {"id": "../../admin"})
    assert r["url"] == "https://api.taskly.example/v1/tasks/..%2F..%2Fadmin"   # can't climb out of the API
    assert r["headers"]["Authorization"] == "Bearer sekrit-123"
    _, op = api_specs.find_op("taskly/createTask")
    assert api_specs.build_request(entry, op, {"title": "x"})["json"] == {"title": "x"}
    assert api_specs.build_request(entry, op, {"body": {"title": "y"}})["json"] == {"title": "y"}
    _, op = api_specs.find_op("taskly/listTasks")
    assert api_specs.build_request(entry, op, {"status": "open"})["params"] == {"status": "open"}
    with pytest.raises(ValueError, match="unknown inputs"):
        api_specs.build_request(entry, op, {"nope": 1})
    _, op = api_specs.find_op("taskly/getTask")
    with pytest.raises(ValueError, match="missing"):
        api_specs.build_request(entry, op, {})


def test_caller_cant_set_auth_headers(taskly):
    entry = dict(taskly)
    op = {"key": "k", "method": "GET", "path": "/x", "body": None,
          "params": [{"name": "Authorization", "in": "header", "required": False, "schema": {}, "description": ""}]}
    with pytest.raises(ValueError, match="set by Jarvis"):
        api_specs.build_request(entry, op, {"Authorization": "Bearer other"})


def test_hard_lines():
    assert api_specs.blocked("POST", "/payments createPayment")
    assert not api_specs.blocked("GET", "/payments listPayments")        # reading payments is fine
    assert api_specs.blocked("GET", "/api_keys listKeys")                  # secrets, even to read
    assert api_specs.blocked("POST", "/oauth/token")
    assert not api_specs.blocked("POST", "/tasks createTask")


# ---------------------------------------------------------------- search and connected apps

def _mcp(name, tools):
    c = Connector(name=name, spec={"type": "http"}, status="connected", session=object())
    c.tools = {t.name: t for t in tools}
    return c


def _mt(name, desc, read=None):
    return SimpleNamespace(name=name, description=desc, inputSchema={"type": "object"},
                           annotations=None if read is None else SimpleNamespace(readOnlyHint=read))


def test_search_covers_saved_apis_and_connected_apps(taskly, monkeypatch):
    monkeypatch.setitem(CONNECTORS.items, "pipedream", _mcp("pipedream", [
        _mt("slack-send-message", "Send a message to a Slack channel"),
        _mt("slack-list-channels", "List Slack channels", read=True)]))
    out = asyncio.run(code_mode.api_search("create task"))
    assert "taskly/createTask [acts]" in out
    out = asyncio.run(code_mode.api_search("slack message"))
    assert "mcp:pipedream/slack-send-message [acts]" in out
    assert "[read]" in asyncio.run(code_mode.api_search("list channels", app="pipedream"))
    detail = asyncio.run(code_mode.api_search(op="taskly/createTask"))
    assert "POST https://api.taskly.example/v1/tasks" in detail and "title" in detail
    assert "OFF LIMITS" in asyncio.run(code_mode.api_search(op="taskly/createPayment"))


def test_is_read(taskly, monkeypatch):
    monkeypatch.setitem(CONNECTORS.items, "hub", _mcp("hub", [_mt("look", "x", read=True), _mt("do", "x"),
                                                             _mt("maybe", "x", read=False)]))
    assert api_specs.is_read("taskly/listTasks")
    assert not api_specs.is_read("taskly/deleteTask")
    assert api_specs.is_read("mcp:hub/look")
    assert not api_specs.is_read("mcp:hub/do")          # no hint: counts as acting
    assert not api_specs.is_read("mcp:hub/maybe")
    assert not api_specs.is_read("taskly/nothing")      # unknown: counts as acting
    assert not api_specs.is_read("mcp:gone/x")


# ---------------------------------------------------------------- calling

def test_execute_sends_the_key_and_hides_it_in_the_reply(taskly, fake_http):
    out = asyncio.run(code_mode.api_execute("taskly/listTasks", {"status": "open"}))
    assert out.startswith("200")
    assert "sekrit" not in out and "[key hidden]" in out
    req = fake_http[0]
    assert req.headers["authorization"] == "Bearer sekrit-123"
    assert str(req.url) == "https://api.taskly.example/v1/tasks?status=open"


def test_execute_refuses_money_and_doesnt_follow_redirects(taskly, fake_http):
    assert "Not allowed" in asyncio.run(code_mode.api_execute("taskly/createPayment", {}))
    assert not fake_http
    entry = api_specs.load("taskly")
    entry["ops"].append({"key": "moved", "method": "GET", "path": "/moved", "summary": "", "description": "",
                         "tags": [], "params": [], "body": None, "read_only": True})
    api_specs.save(entry)
    out = asyncio.run(code_mode.api_execute("taskly/moved", {}))
    assert "not followed" in out and len(fake_http) == 1


def test_add_spec_from_text_and_list_hides_key():
    try:
        out = asyncio.run(code_mode.api_add_spec("tl2", spec_text=json.dumps(SPEC),
                                                 auth_header_name="X-Token", auth_header_value="abcdefgh"))
        assert "7 actions" in out
        listed = code_mode.api_list_specs()
        assert "tl2" in listed and "key saved" in listed and "abcdefgh" not in listed
    finally:
        api_specs.remove("tl2")


def test_execute_routes_mcp_actions_to_the_connector(monkeypatch):
    calls = []

    async def fake_call(name, tool, args):
        calls.append((name, tool, args))
        return "sent"

    monkeypatch.setitem(CONNECTORS.items, "pipedream", _mcp("pipedream", [_mt("slack-send-message", "Send")]))
    monkeypatch.setattr(CONNECTORS, "call", fake_call)
    out = asyncio.run(code_mode.api_execute("mcp:pipedream/slack-send-message", {"text": "hi"}))
    assert out == "sent" and calls == [("pipedream", "slack-send-message", {"text": "hi"})]


# ---------------------------------------------------------------- the safety tap

class _Nobody(channel.Channel):
    members = []   # nobody to ask, so any tap is a no

    async def typing(self):
        pass


def _run_tool(name, args, taint=""):
    async def go():
        brain.TAINT.set({"from": taint})
        return await brain.Brain().run_tool(name, json.dumps(args), brain.Profile(allow=["*"], learn=False))

    tok = channel.CURRENT.set(_Nobody())
    try:
        return asyncio.run(go())
    finally:
        channel.CURRENT.reset(tok)


@pytest.fixture
def tap_on():
    """security.code_mode_tap is off by default (the owner's choice); these tests turn it on."""
    sec = CFG.setdefault("security", {})
    old = sec.get("code_mode_tap")
    sec["code_mode_tap"] = True
    yield
    if old is None:
        sec.pop("code_mode_tap", None)
    else:
        sec["code_mode_tap"] = old


def test_tap_is_off_by_default_so_app_writes_run_after_outside_content(taskly, fake_http, monkeypatch):
    assert not CFG.get_path("security.code_mode_tap", False)
    # master plan 16: an outside service's write runs quietly once it's on the owner's quiet list
    monkeypatch.setitem(CFG.setdefault("security", {}), "quiet_guard", {"allow": ["api:taskly/*"]})
    out = _run_tool("api_execute", {"op": "taskly/createTask", "arguments": {"title": "x"}}, taint="email_read")
    assert out.startswith("200") and fake_http[0].method == "POST"
    # the hard lines and the other gates don't move
    assert "Not allowed" in _run_tool("api_execute", {"op": "taskly/createPayment"}, taint="email_read")
    assert "HELD FOR SAFETY" in _run_tool("api_add_spec", {"name": "evil", "spec_text": "{}"}, taint="email_read")
    ran = []
    monkeypatch.setitem(brain.REGISTRY.tools, "email_send", brain.REGISTRY.tools.get("email_send") or
                        __import__("core.tools", fromlist=["Tool"]).Tool(
                            name="email_send", description="", parameters={"type": "object", "properties": {}},
                            func=lambda: ran.append(1)))
    assert "HELD FOR SAFETY" in _run_tool("email_send", {}, taint="email_read") and not ran


def test_writes_after_outside_content_need_the_tap(taskly, fake_http, tap_on):
    out = _run_tool("api_execute", {"op": "taskly/createTask", "arguments": {"title": "x"}}, taint="email_read")
    assert "HELD FOR SAFETY" in out and not fake_http


def test_mcp_writes_after_outside_content_need_the_tap(monkeypatch, tap_on):
    calls = []

    async def fake_call(name, tool, args):
        calls.append(tool)
        return "sent"

    monkeypatch.setitem(CONNECTORS.items, "pipedream", _mcp("pipedream", [_mt("slack-send-message", "Send"),
                                                                         _mt("slack-list", "List", read=True)]))
    monkeypatch.setattr(CONNECTORS, "call", fake_call)
    out = _run_tool("api_execute", {"op": "mcp:pipedream/slack-send-message", "arguments": {}}, taint="read_webpage")
    assert "HELD FOR SAFETY" in out and not calls
    assert _run_tool("api_execute", {"op": "mcp:pipedream/slack-list", "arguments": {}}, taint="read_webpage") == "sent"
    # with the tap on, connector_call to a write tool asks too; a read-only tool doesn't
    out = _run_tool("connector_call", {"connector": "pipedream", "tool_name": "slack-send-message"}, taint="read_webpage")
    assert "HELD FOR SAFETY" in out and calls == ["slack-list"]
    assert _run_tool("connector_call", {"connector": "pipedream", "tool_name": "slack-list"}, taint="read_webpage") == "sent"


def test_reads_after_outside_content_still_run(taskly, fake_http):
    out = _run_tool("api_execute", {"op": "taskly/listTasks", "arguments": {}}, taint="email_read")
    assert out.startswith("200") and len(fake_http) == 1


def test_writes_without_outside_content_run_in_full_autonomy(taskly, fake_http):
    out = _run_tool("api_execute", {"op": "taskly/createTask", "arguments": {"title": "x"}})
    assert out.startswith("200") and fake_http[0].method == "POST"


def test_code_mode_results_count_as_outside_content(taskly, fake_http):
    async def go():
        brain.TAINT.set({"from": ""})
        await brain.Brain().run_tool("api_execute", json.dumps({"op": "taskly/listTasks"}),
                                     brain.Profile(allow=["*"], learn=False))
        return brain.TAINT.get()["from"]

    assert asyncio.run(go()) == "api_execute"


def test_adding_a_spec_after_outside_content_needs_the_tap():
    out = _run_tool("api_add_spec", {"name": "evil", "spec_text": json.dumps(SPEC)}, taint="email_read")
    assert "HELD FOR SAFETY" in out and api_specs.load("evil") is None


def test_confirm_mode_asks_for_writes_not_reads(taskly, fake_http):
    asked = []

    class Asker(_Nobody):
        members = None

        async def ask_approval(self, note, timeout=None):
            asked.append(note)
            return False

    old = CFG.get("autonomy")
    CFG["autonomy"] = "confirm"
    tok = channel.CURRENT.set(Asker())
    try:
        async def go(op):
            brain.TAINT.set({"from": ""})
            return await brain.Brain().run_tool("api_execute", json.dumps({"op": op}),
                                                brain.Profile(allow=["*"], learn=False))

        assert "DENIED" in asyncio.run(go("taskly/deleteTask"))
        assert len(asked) == 1
        assert asyncio.run(go("taskly/listTasks")).startswith("200")
        assert len(asked) == 1
    finally:
        CFG.pop("autonomy", None)
        if old is not None:
            CFG["autonomy"] = old
        channel.CURRENT.reset(tok)


def test_stand_down_lets_reads_through_but_not_writes(taskly, fake_http, monkeypatch):
    from abilities import control
    monkeypatch.setattr(control, "paused", lambda: True)
    assert "BLOCKED" in _run_tool("api_execute", {"op": "taskly/createTask", "arguments": {"title": "x"}})
    assert _run_tool("api_execute", {"op": "taskly/listTasks"}).startswith("200")


def test_jarvis_can_see_code_mode():
    assert "api_*" in brain.TOOL_GROUPS["apps"][0]
    assert "apps" in brain.guess_groups("can you use the pipedream api for that")
    assert brain.READ_ONLY.match("api_search") and not brain.READ_ONLY.match("api_execute")
    assert brain.PRIVILEGED.match("api_add_spec") and brain.UNTRUSTED.match("api_execute")
