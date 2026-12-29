"""Code Mode (ideas.md, agent item 2): use any app's API without a hand-written ability.

    api_search   find an action across saved API specs and every connected app (Pipedream, Composio, Notion...)
    api_execute  call it

Plus api_add_spec / api_list_specs / api_remove_spec to manage the saved OpenAPI specs.

Reads run freely. Anything that changes something goes through the same safety tap as email_send after outside
content, and moving money, sign-ins and secrets stay off limits (see core/api_specs.py and brain._acts).
This lets Jarvis call apps' APIs. It doesn't let him change his own code.
"""
from __future__ import annotations

import asyncio

import httpx

from core import api_specs
from core.tools import tool


@tool("Code Mode, step 1: find an action in ANY app or API. Searches saved API specs and every connected app's "
      "tools (Pipedream, Composio, Zapier, Notion, GitHub...). Give op to see exactly what one action takes. Use it "
      "when no dedicated tool fits, then call the action with api_execute.",
      query="What you want to do, e.g. 'create issue', 'list playlists', 'turn on light'",
      app="Only search this saved API or connected app (optional)",
      op="An action id from a search, to see its inputs (optional)")
async def api_search(query: str = "", app: str = "", op: str = "") -> str:
    if op:
        return await asyncio.to_thread(api_specs.describe, op)
    hits = await asyncio.to_thread(api_specs.search, query, app)
    if not hits:
        saved = ", ".join(e["name"] for e in api_specs.all_specs()) or "none"
        return (f"Nothing matched. Saved APIs: {saved}. Try other words, list_connectors for connected apps, "
                f"or api_add_spec to add an app's OpenAPI spec.")
    lines = [f"- {h['id']} [{'read' if h['read_only'] else 'acts'}] {h['line']}" for h in hits]
    return "\n".join(lines) + "\n(api_search op=<id> shows the inputs; api_execute runs it.)"


@tool("Code Mode, step 2: run an action found with api_search, by its id. Reads run at once; actions that change "
      "something may ask the owner to tap approve first. Money moves, sign-ins and secrets are never allowed.",
      op="Action id from api_search, e.g. 'github/issues_create' or 'mcp:pipedream/slack-send-message'",
      arguments="Inputs as an object, by name (path, query and body fields together; or put the body under 'body')")
async def api_execute(op: str, arguments: dict | None = None) -> str:
    args = arguments if isinstance(arguments, dict) else {}
    kind, a, b = api_specs.split_id(op)
    if kind == "mcp":
        from core.connectors import CONNECTORS, slug
        c, t = api_specs._mcp_tool(a, b)
        if not c:
            return f"No connected app named {a}."
        if not t:
            return f"{a} has no tool {b}. Use api_search app='{a}'."
        read = api_specs.mcp_read_only(t)
        why = api_specs.blocked("GET" if read else "POST", b)
        if why:
            return f"Not allowed: {why}."
        return await CONNECTORS.call(slug(a), b, args)
    entry, o = api_specs.find_op(op)
    if not entry:
        return f"No saved API named {a}."
    if not o:
        return f"{a} has no action {b}. Use api_search app='{a}'."
    why = api_specs.blocked(o["method"], o["path"] + " " + o["key"])
    if why:
        return f"Not allowed: {why}."
    try:
        req = api_specs.build_request(entry, o, args)
    except ValueError as e:
        return f"Can't call it yet: {e}."
    try:
        async with httpx.AsyncClient(timeout=60, follow_redirects=False) as client:
            r = await client.request(req["method"], req["url"], params=req["params"] or None,
                                     headers=req["headers"] or None,
                                     json=req["json"] if req["json"] is not None else None)
    except Exception as e:
        return f"Couldn't reach {entry['name']}: {type(e).__name__}"
    text = api_specs.redact(r.text, entry)
    if 300 <= r.status_code < 400:
        return f"{r.status_code}: the API tried to send the call elsewhere ({r.headers.get('location', '')[:200]}); not followed."
    out = f"{r.status_code} {text[:8000]}" + (" ...[cut]" if len(text) > 8000 else "")
    return out if r.status_code < 400 else f"The API said no: {out}"


@tool("Save an app's OpenAPI (or Swagger) spec so Code Mode can use its API. Give the spec's URL, or paste it. "
      "Add the key the app gave him if it needs one.", sensitive=True,
      name="Short name for the API, e.g. 'github' or 'homeassistant'",
      spec_url="Where the OpenAPI JSON/YAML lives", spec_text="Or the spec itself, pasted",
      base_url="The API's address, if the spec doesn't say or is wrong",
      auth_header_name="Header for the key, e.g. 'Authorization' or 'X-API-Key'",
      auth_header_value="The key as sent, e.g. 'Bearer abc123'",
      auth_query_name="If the key goes in the URL instead, its parameter name, e.g. 'api_key'",
      auth_query_value="That key")
async def api_add_spec(name: str, spec_url: str = "", spec_text: str = "", base_url: str = "",
                       auth_header_name: str = "", auth_header_value: str = "",
                       auth_query_name: str = "", auth_query_value: str = "") -> str:
    if not spec_text:
        if not spec_url.startswith(("https://", "http://")):
            return "I need the spec's URL or the spec pasted in."
        try:
            async with httpx.AsyncClient(timeout=60, follow_redirects=True) as client:
                r = await client.get(spec_url)
            if r.status_code >= 400:
                return f"Couldn't get the spec: HTTP {r.status_code}."
            if len(r.content) > api_specs.MAX_SPEC_BYTES:
                return "That spec is too big to keep."
            spec_text = r.text
        except Exception as e:
            return f"Couldn't get the spec: {type(e).__name__}"
    try:
        spec = await asyncio.to_thread(api_specs.parse_text, spec_text)
        entry = await asyncio.to_thread(api_specs.build_entry, name, spec, spec_url, base_url,
                                        auth_header_name, auth_header_value, auth_query_name, auth_query_value)
    except Exception as e:
        return f"Couldn't read that spec: {e}"
    if not entry["ops"]:
        return "That spec has no actions in it."
    api_specs.save(entry)
    reads = sum(o["read_only"] for o in entry["ops"])
    key = "with a key" if (auth_header_value or auth_query_value) else "with no key"
    return (f"Saved {entry['name']} ({entry['title']}): {len(entry['ops'])} actions, {reads} read-only, "
            f"calling {entry['base_url']} {key}. Find actions with api_search app='{entry['name']}'.")


@tool("List the APIs saved for Code Mode (keys are never shown).")
def api_list_specs() -> str:
    specs = api_specs.all_specs()
    if not specs:
        return "No APIs saved yet. Connected apps are searchable with api_search too."
    return "\n".join(f"- {e['name']}: {e['title']}, {len(e['ops'])} actions, {e['base_url']}"
                     f"{' (key saved)' if (e.get('auth') or {}).get('value') or (e.get('auth') or {}).get('query_value') else ''}"
                     for e in specs)


@tool("Forget a saved API spec and its key.", sensitive=True, name="The API's saved name")
def api_remove_spec(name: str) -> str:
    return "Removed." if api_specs.remove(name) else "No saved API by that name."
