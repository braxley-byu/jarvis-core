"""Connectors: plug any app into Jarvis through MCP (Model Context Protocol).

Most big apps now publish an official MCP server (Notion, Linear, Stripe,
Asana, Todoist...). Hubs like Composio and Zapier expose thousands more
through one MCP link. Jarvis keeps a live connection to each one you add,
and the AI calls them with `connector_call`.

Kinds of connector:
  http   - a URL. auth: none | oauth (sign in once in your browser) | header (paste a key)
  stdio  - a program that runs on the server (e.g. `npx some-mcp-server`)

Saved in data/connectors.json. OAuth tokens live in data/oauth/.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlparse

from .channel import OWNER
from .config import CFG, DATA, ROOT
from .events import EVENTS
from .memory import MEMORY

log = logging.getLogger("connectors")
STORE = DATA / "connectors.json"
OAUTH_DIR = DATA / "oauth"
OAUTH_DIR.mkdir(exist_ok=True)
CATALOG = json.loads((ROOT / "core" / "catalog.json").read_text(encoding="utf-8"))["connectors"]

# OAuth "state" value -> future that receives the authorization code from /oauth/callback
OAUTH_WAITING: dict[str, asyncio.Future] = {}


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9_]+", "_", name.lower()).strip("_")[:40] or "app"


def public_url() -> str:
    return (CFG.get_path("web.public_url") or f"http://localhost:{CFG.get_path('pc_link.port', 8765)}").rstrip("/")


class FileTokenStorage:
    """Keeps one connector's OAuth tokens and client registration on disk."""

    def __init__(self, name: str):
        self.path = OAUTH_DIR / f"{name}.json"

    def _load(self) -> dict:
        return json.loads(self.path.read_text()) if self.path.exists() else {}

    def _save(self, data: dict):
        from .fileio import save_json
        save_json(self.path, data, private=True)

    async def get_tokens(self):
        from mcp.shared.auth import OAuthToken

        d = self._load().get("tokens")
        return OAuthToken.model_validate(d) if d else None

    async def set_tokens(self, tokens):
        d = self._load()
        d["tokens"] = tokens.model_dump(mode="json", exclude_none=True)
        # The SDK only keeps the expiry in memory; saving it lets a restart renew the token quietly with the refresh
        # token instead of sending a stale one, getting a 401 and asking him to sign in all over again.
        d["expires_at"] = time.time() + tokens.expires_in if getattr(tokens, "expires_in", None) else None
        self._save(d)

    def expires_at(self):
        return self._load().get("expires_at")

    async def get_client_info(self):
        from mcp.shared.auth import OAuthClientInformationFull

        d = self._load().get("client")
        return OAuthClientInformationFull.model_validate(d) if d else None

    async def set_client_info(self, info):
        d = self._load()
        d["client"] = info.model_dump(mode="json", exclude_none=True)
        self._save(d)


def friendly_error(e: str) -> str:
    """Errors from apps can be whole web pages; say what went wrong in a sentence."""
    import html as _html
    t = str(e)
    low = t.lower()
    if "registration" in low and ("404" in t or "not support" in low or "registration_endpoint" in low):
        return ("This app doesn't let new apps sign themselves up. It needs your own app's Client ID and "
                "Client Secret (the connect sheet walks you through making one).")
    if "401" in t or "unauthorized" in low:
        return "The app turned down the sign-in or the key. Reconnect and approve access again."
    if "timed out" in low or "timeout" in low:
        return "The app didn't answer in time. Try again in a minute."
    t = re.sub(r"<style[\s\S]*?</style>|<script[\s\S]*?</script>", " ", t, flags=re.I)
    t = _html.unescape(re.sub(r"<[^>]+>", " ", t))
    t = re.sub(r"\s+", " ", t).strip()
    return t[:220] + ("…" if len(t) > 220 else "")


def seed_client(name: str, client_id: str, client_secret: str = ""):
    """For apps without self sign-up (Slack): use the owner's own app credentials, so sign-in skips registration."""
    d = json.loads((OAUTH_DIR / f"{name}.json").read_text()) if (OAUTH_DIR / f"{name}.json").exists() else {}
    d["client"] = {"client_id": client_id.strip(), "redirect_uris": [f"{public_url()}/oauth/callback"],
                   "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
                   "token_endpoint_auth_method": "client_secret_post" if client_secret else "none"}
    if client_secret:
        d["client"]["client_secret"] = client_secret.strip()
    d.pop("tokens", None)
    OAUTH_DIR.mkdir(parents=True, exist_ok=True)
    FileTokenStorage(name)._save(d)


@dataclass
class Connector:
    name: str
    spec: dict
    status: str = "off"           # off | connecting | connected | needs_login | error
    error: str = ""
    auth_url: str = ""
    tools: dict = field(default_factory=dict)   # tool name -> mcp Tool
    session: object = None
    task: asyncio.Task | None = None
    stop: asyncio.Event = field(default_factory=asyncio.Event)

    def view(self) -> dict:
        return {"name": self.name, "status": self.status, "error": self.error, "auth_url": self.auth_url,
                "type": self.spec.get("type"), "url": self.spec.get("url", ""),
                "command": " ".join([self.spec.get("command", ""), *self.spec.get("args", [])]).strip(),
                "auth": self.spec.get("auth", "none"), "enabled": self.spec.get("enabled", True),
                "tools": [{"name": n, "description": (t.description or "")[:200]} for n, t in self.tools.items()]}


class Connectors:
    def __init__(self):
        self.items: dict[str, Connector] = {}

    # ---------- storage ----------
    def _specs(self) -> dict:
        from .fileio import load_json
        return load_json(STORE, {}) or {}   # a damaged file is set aside (and logged) instead of stopping start-up

    def _save(self):
        from .fileio import save_json
        save_json(STORE, {n: c.spec for n, c in self.items.items()}, private=True, indent=1)  # may hold API keys

    async def start_all(self):
        for name, spec in self._specs().items():
            self.items[name] = Connector(name, spec)
            if spec.get("enabled", True):
                self._launch(self.items[name])

    async def stop_all(self):
        for c in self.items.values():
            await self._halt(c)

    # ---------- lifecycle ----------
    def _launch(self, c: Connector):
        c.stop = asyncio.Event()
        c.task = asyncio.get_running_loop().create_task(self._runner(c), name=f"mcp-{c.name}")

    async def _halt(self, c: Connector):
        c.stop.set()
        if c.task and not c.task.done():
            try:
                await asyncio.wait_for(asyncio.shield(c.task), 5)
            except (asyncio.TimeoutError, Exception):
                c.task.cancel()
        c.session, c.tools, c.status = None, {}, "off"

    def _set(self, c: Connector, status: str, error: str = ""):
        c.status, c.error = status, (friendly_error(error) if error else "")
        EVENTS.emit("connector", name=c.name, status=status, error=c.error, auth_url=c.auth_url)

    async def _runner(self, c: Connector):
        delay = 15
        while not c.stop.is_set():
            self._set(c, "connecting")
            try:
                async with self._open(c) as session:
                    c.session = session
                    listed = await session.list_tools()
                    allow = c.spec.get("tools")  # optional allowlist of tool names
                    c.tools = {t.name: t for t in listed.tools if not allow or t.name in allow}
                    c.auth_url = ""
                    self._set(c, "connected")
                    log.info("connector %s connected with %d tools", c.name, len(c.tools))
                    delay = 15
                    await c.stop.wait()
            except asyncio.CancelledError:
                raise
            except BaseException as e:  # anyio raises ExceptionGroups
                msg = _flatten_error(e)
                c.session, c.tools = None, {}
                if c.status != "needs_login":
                    self._set(c, "error", msg)
                log.warning("connector %s failed: %s", c.name, msg)
            if c.stop.is_set():
                break
            try:
                await asyncio.wait_for(c.stop.wait(), delay)
            except asyncio.TimeoutError:
                pass
            delay = min(delay * 2, 600)
        self._set(c, "off")

    @contextlib.asynccontextmanager
    async def _open(self, c: Connector):
        from mcp import ClientSession

        spec = c.spec
        async with contextlib.AsyncExitStack() as stack:
            if spec.get("type") == "stdio":
                from mcp.client.stdio import StdioServerParameters, stdio_client

                env = {**os.environ, **(spec.get("env") or {})}
                errlog = stack.enter_context(open(DATA / "mcp-stderr.log", "a", encoding="utf-8"))
                read, write = await stack.enter_async_context(stdio_client(
                    StdioServerParameters(command=spec["command"], args=spec.get("args", []), env=env), errlog=errlog))
            else:
                from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

                auth = self._oauth(c) if spec.get("auth") == "oauth" else None
                client = await stack.enter_async_context(
                    create_mcp_http_client(headers=spec.get("headers") or None, auth=auth))
                read, write = await stack.enter_async_context(streamable_http_client(spec["url"], http_client=client))
            session = await stack.enter_async_context(ClientSession(read, write, read_timeout_seconds=180))
            await session.initialize()
            yield session

    def _oauth(self, c: Connector):
        from mcp.client.auth import OAuthClientProvider
        from mcp.shared.auth import AuthorizationCodeResult, OAuthClientMetadata

        redirect = f"{public_url()}/oauth/callback"
        state_box: dict = {}

        async def on_redirect(url: str):
            state = parse_qs(urlparse(url).query).get("state", [""])[0]
            state_box["state"] = state
            OAUTH_WAITING[state] = asyncio.get_running_loop().create_future()
            c.auth_url = url
            self._set(c, "needs_login")
            # One message per sign-in, not one every retry: the Apps page always has the current link.
            sent = MEMORY.get("oauth_link_sent", {}) or {}
            if time.time() - sent.get(c.name, 0) > 12 * 3600:
                sent[c.name] = time.time()
                MEMORY.set("oauth_link_sent", sent)
                await OWNER.send_text(f"{c.name} needs you to sign in. Open this link and approve access (it stays good "
                                      f"for 12 hours, and the Apps page always has the latest one):\n{url}")

        async def on_callback():
            fut = OAUTH_WAITING[state_box["state"]]
            try:
                code, state = await asyncio.wait_for(fut, 12 * 3600)   # the link stays good; no new one every 15 minutes
            finally:
                OAUTH_WAITING.pop(state_box["state"], None)
            self._set(c, "connecting")
            sent = MEMORY.get("oauth_link_sent", {}) or {}
            sent.pop(c.name, None)   # signed in: a future sign-in request may message again
            MEMORY.set("oauth_link_sent", sent)
            return AuthorizationCodeResult(code=code, state=state)

        meta = OAuthClientMetadata(client_name=CFG.get_path("assistant.name", "Jarvis") + " (personal agent)",
                                   redirect_uris=[redirect], grant_types=["authorization_code", "refresh_token"],
                                   response_types=["code"], token_endpoint_auth_method="none")
        class Provider(OAuthClientProvider):
            async def _initialize(self):
                await super()._initialize()
                ctx = self.context
                if ctx.current_tokens:
                    exp = ctx.storage.expires_at()
                    if exp:
                        ctx.token_expiry_time = exp
                    elif ctx.can_refresh_token():
                        ctx.token_expiry_time = time.time() - 1   # unknown age: renew first rather than risk a 401

        return Provider(server_url=c.spec["url"], client_metadata=meta, storage=FileTokenStorage(c.name),
                        redirect_handler=on_redirect, callback_handler=on_callback)

    # ---------- public API ----------
    async def add(self, name: str, spec: dict) -> Connector:
        name = slug(name)
        if name in self.items:
            await self._halt(self.items[name])
        cid, csec = spec.pop("client_id", ""), spec.pop("client_secret", "")   # kept in the 0600 sign-in file only
        if cid:
            seed_client(name, str(cid), str(csec))
        spec.setdefault("enabled", True)
        c = Connector(name, spec)
        self.items[name] = c
        self._save()
        self._launch(c)
        return c

    async def remove(self, name: str) -> bool:
        c = self.items.pop(name, None)
        if not c:
            return False
        await self._halt(c)
        self._save()
        (OAUTH_DIR / f"{name}.json").unlink(missing_ok=True)
        EVENTS.emit("connector", name=name, status="removed")
        return True

    async def set_enabled(self, name: str, enabled: bool):
        c = self.items[name]
        c.spec["enabled"] = enabled
        self._save()
        await self._halt(c)
        if enabled:
            self._launch(c)

    async def reconnect(self, name: str):
        c = self.items[name]
        await self._halt(c)
        self._launch(c)

    async def wait_ready(self, name: str, timeout: float = 20) -> str:
        c = self.items[name]
        for _ in range(int(timeout * 4)):
            if c.status in ("connected", "needs_login", "error"):
                break
            await asyncio.sleep(0.25)
        return c.status

    async def call(self, name: str, tool: str, args: dict) -> str:
        c = self.items.get(name)
        if not c:
            return f"No connector named {name}. Connected: {', '.join(self.items) or 'none'}."
        if c.status == "needs_login":
            return f"{name} needs the user to sign in first: {c.auth_url}"
        if c.status != "connected" or not c.session:
            return f"{name} isn't connected right now ({c.status}: {c.error}). Try connector_reconnect."
        if tool not in c.tools:
            return f"{name} has no tool {tool}. Its tools: {', '.join(c.tools)}"
        result = await asyncio.wait_for(c.session.call_tool(tool, args or {}), 180)
        return _result_text(result)

    def summary(self) -> str:
        if not self.items:
            return "(none yet; the user can add apps in the web app's Connectors page, or ask you to)"
        lines = []
        for c in self.items.values():
            if c.status == "connected":
                names = ", ".join(list(c.tools)[:40]) + (" ..." if len(c.tools) > 40 else "")
                lines.append(f"- {c.name}: {names}")
            else:
                lines.append(f"- {c.name}: [{c.status}] {c.error[:100]}")
        return "\n".join(lines)


def _flatten_error(e: BaseException) -> str:
    if isinstance(e, BaseExceptionGroup):
        return "; ".join(_flatten_error(x) for x in e.exceptions)[:500]
    return f"{type(e).__name__}: {e}"[:500]


def _result_text(result) -> str:
    parts = []
    for item in getattr(result, "content", []) or []:
        kind = getattr(item, "type", "")
        if kind == "text":
            parts.append(item.text)
        elif kind == "image":
            parts.append(f"[image {getattr(item, 'mime_type', None) or getattr(item, 'mimeType', '')}]")
        elif kind == "resource":
            res = getattr(item, "resource", None)
            parts.append(getattr(res, "text", None) or f"[resource {getattr(res, 'uri', '')}]")
        else:
            parts.append(str(item)[:2000])
    structured = getattr(result, "structured_content", None) or getattr(result, "structuredContent", None)
    if structured and not parts:
        parts.append(json.dumps(structured, default=str)[:12000])
    text = "\n".join(parts) or "(no output)"
    return ("ERROR from app: " + text) if (getattr(result, "is_error", False) or getattr(result, "isError", False)) else text


CONNECTORS = Connectors()
