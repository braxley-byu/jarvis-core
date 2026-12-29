"""Tools that let Jarvis use and manage connected apps (MCP connectors)."""
import json

from core.connectors import CATALOG, CONNECTORS, slug
from core.tools import tool


@tool("Use a connected app: call one of its tools. See the connected apps list in your instructions.",
      connector="Connector name, e.g. 'notion'", tool_name="The app's tool name",
      arguments="Arguments object for that tool (use connector_tool_info first if unsure of the fields)")
async def connector_call(connector: str, tool_name: str, arguments: dict | None = None) -> str:
    return await CONNECTORS.call(slug(connector), tool_name, arguments or {})


@tool("Show what a connected app's tool does and which inputs it takes.",
      connector="Connector name", tool_name="Tool name; leave empty to list every tool briefly")
def connector_tool_info(connector: str, tool_name: str = "") -> str:
    c = CONNECTORS.items.get(slug(connector))
    if not c:
        return "No such connector."
    if not tool_name:
        return "\n".join(f"- {n}: {(t.description or '')[:160]}" for n, t in c.tools.items()) or f"No tools ({c.status})."
    t = c.tools.get(tool_name)
    if not t:
        return f"No tool {tool_name}. Tools: {', '.join(c.tools)}"
    return f"{t.name}: {t.description}\nInputs (JSON schema): {json.dumps(getattr(t, 'input_schema', None) or getattr(t, 'inputSchema', {}))[:6000]}"


@tool("List connected apps and their status.")
def list_connectors() -> str:
    return "\n".join(f"- {c.name}: {c.status} ({len(c.tools)} tools){' ' + c.error[:120] if c.error else ''}"
                     for c in CONNECTORS.items.values()) or "No apps connected yet."


@tool("Search the catalog of apps that can be connected.", query="App name or what you need, e.g. 'tasks'")
def search_connector_catalog(query: str) -> str:
    q = query.lower()
    hits = [c for c in CATALOG if q in c["name"].lower() or q in c["description"].lower()]
    if not hits:
        return ("Nothing in the catalog. Options: a hub like composio or zapier (thousands of apps), "
                "a custom MCP URL, or the cloud browser.")
    return "\n".join(f"- {c['name']} ({c['auth']}): {c['description']}" for c in hits[:15])


@tool("Connect a new app. Use a catalog name, or give a custom MCP URL or command.", sensitive=True,
      name="Catalog name (e.g. 'notion') or a name for a custom connector",
      url="Custom MCP server URL (leave empty for catalog apps)",
      auth="'none', 'oauth' (user signs in via a link) or 'header' (API key)",
      header_name="For auth=header: header name, usually 'Authorization'",
      header_value="For auth=header: the key, e.g. 'Bearer abc123'",
      command="For a local MCP program instead of a URL, e.g. 'npx'", args="Arguments for the command")
async def add_connector(name: str, url: str = "", auth: str = "", header_name: str = "", header_value: str = "",
                        command: str = "", args: list[str] | None = None, client_id: str = "",
                        client_secret: str = "") -> str:
    entry = next((c for c in CATALOG if c["name"] == slug(name)), None)
    if command:
        spec = {"type": "stdio", "command": command, "args": args or []}
    else:
        url = url or (entry or {}).get("url", "")
        if not url:
            return (f"I need an MCP URL for {name}. "
                    + (f"Get it from {entry['docs']}." if entry and entry.get("docs") else ""))
        spec = {"type": "http", "url": url, "auth": auth or (entry or {}).get("auth", "none")}
        if spec["auth"] in ("header", "custom") and header_value:
            spec["auth"] = "header"
            spec["headers"] = {header_name or "Authorization": header_value}
        elif spec["auth"] == "custom":
            spec["auth"] = "none"
        if spec["auth"] == "oauth_app":   # the owner's own app credentials (apps without self sign-up, like Slack)
            if not client_id:
                return f"{name} needs your own app's Client ID and Client Secret. Connect it from Connections > Apps."
            spec.update(auth="oauth", client_id=client_id, client_secret=client_secret)
    c = await CONNECTORS.add(name, spec)
    status = await CONNECTORS.wait_ready(c.name)
    if status == "connected":
        return f"{c.name} connected with {len(c.tools)} tools."
    if status == "needs_login":
        return f"{c.name} needs the user to sign in. I've sent them the link: {c.auth_url}"
    return f"{c.name} is {status}: {c.error}"


@tool("Disconnect and forget an app.", sensitive=True, name="Connector name")
async def remove_connector(name: str) -> str:
    return "Removed." if await CONNECTORS.remove(slug(name)) else "No such connector."


@tool("Reconnect an app that dropped or errored.", name="Connector name")
async def connector_reconnect(name: str) -> str:
    n = slug(name)
    if n not in CONNECTORS.items:
        return "No such connector."
    await CONNECTORS.reconnect(n)
    status = await CONNECTORS.wait_ready(n)
    c = CONNECTORS.items[n]
    return f"{n}: {status} {c.error or ''} {c.auth_url or ''}".strip()
