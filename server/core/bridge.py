"""Link to your Windows PC.

The PC node dials OUT to the server over a websocket (so no port
forwarding at home), announces its abilities, and the server registers
them as pc_<name> tools. When the PC disconnects they disappear and the
AI knows the PC is offline.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import uuid

from aiohttp import WSMsgType, web

from . import channel
from .config import DATA, secret
from .tools import REGISTRY, Tool

log = logging.getLogger("bridge")


class PCBridge:
    def __init__(self):
        self.ws: web.WebSocketResponse | None = None
        self.pending: dict[str, asyncio.Future] = {}
        self.name = "PC"

    @property
    def online(self) -> bool:
        return self.ws is not None and not self.ws.closed

    async def call(self, tool_name: str, args: dict):
        if not self.online:
            return "The PC is offline (asleep, off, or the PC node isn't running)."
        cid = uuid.uuid4().hex
        fut = asyncio.get_running_loop().create_future()
        self.pending[cid] = fut
        await self.ws.send_json({"type": "call", "id": cid, "tool": tool_name.removeprefix("pc_"), "args": args})
        try:
            msg = await asyncio.wait_for(fut, timeout=300)
        except asyncio.TimeoutError:
            return "The PC didn't answer within 5 minutes."
        finally:
            self.pending.pop(cid, None)
        if msg.get("file"):
            f = msg["file"]
            path = DATA / "inbox" / f["name"]
            path.write_bytes(base64.b64decode(f["b64"]))
            await channel.current().send_file(path, f.get("caption", ""))
        return msg.get("result") if msg.get("ok") else f"PC error: {msg.get('result')}"

    def _register(self, tools: list[dict]):
        REGISTRY.remove_tag("pc")
        for t in tools:
            REGISTRY.add(Tool(
                name=f"pc_{t['name']}",
                description=f"[On {self.name}, the user's Windows PC] {t['description']}",
                parameters=t["parameters"],
                remote=self.call,
                sensitive=t.get("sensitive", False),
                tags={"pc"},
            ))
        log.info("PC '%s' online with %d tools", self.name, len(tools))
        from .events import EVENTS

        EVENTS.emit("pc", online=True, name=self.name)

    async def handler(self, request: web.Request):
        import secrets as _s
        tok = secret("PC_NODE_TOKEN")
        if not tok or not _s.compare_digest(request.headers.get("Authorization", ""), f"Bearer {tok}"):
            return web.Response(status=401, text="bad token")
        ws = web.WebSocketResponse(heartbeat=25, max_msg_size=64 * 1024 * 1024)
        await ws.prepare(request)
        if self.online:
            await self.ws.close(code=4000, message=b"replaced by a newer PC node")
        self.ws = ws
        try:
            async for raw in ws:
                if raw.type != WSMsgType.TEXT:
                    continue
                msg = json.loads(raw.data)
                if msg["type"] == "hello":
                    self.name = msg.get("name", "PC")
                    self._register(msg.get("tools", []))
                elif msg["type"] == "result" and msg.get("id") in self.pending:
                    fut = self.pending[msg["id"]]
                    if not fut.done():
                        fut.set_result(msg)
                elif msg["type"] == "notify":  # the PC wants to tell you something
                    await deliver_notify(msg)
        finally:
            if self.ws is ws:
                self.ws = None
                REGISTRY.remove_tag("pc")
                for fut in self.pending.values():
                    if not fut.done():
                        fut.set_result({"ok": False, "result": "PC disconnected mid-task."})
                log.info("PC offline")
                from .events import EVENTS

                EVENTS.emit("pc", online=False, name=self.name)
        return ws


BRIDGE = PCBridge()


def _away() -> bool:
    """True only when nobody is known to be home and at least one phone has reported leaving."""
    from . import presence
    ps = presence.who()
    return any(p["home"] is False for p in ps) and not any(p["home"] for p in ps)


async def deliver_notify(msg: dict):
    """An alert from the PC (battery, a finished print...) or from the cameras, on the PC or the server."""
    from .channel import OWNER
    try:
        from . import sentinel
        level = msg.get("level", "normal")
        if msg.get("only_when_away") and not _away():
            level = "info"   # someone's home: keep it in Alerts, don't buzz the phone
        if msg.get("kind") == "camera":
            from . import presence
            if presence.quiet_cameras():
                level = "info"   # one of you is home, so the "someone" on camera is almost certainly you
            elif "|people|" in str(msg.get("key", "")) and _away():
                try:   # 2.0: nobody's home and a person is on camera: say so in the house
                    from . import speaker
                    if speaker.enabled("security"):
                        import asyncio as _a
                        _a.get_running_loop().create_task(speaker.speak(
                            "This is Jarvis. Nobody is home right now, you are on camera, and the owners have been notified.",
                            kind="security", urgent=True, need_home=False))
                except Exception:
                    pass
        # a person on camera while everyone's away is worth a phone call, not just a text
        ring = msg.get("kind") == "camera" and "|people|" in str(msg.get("key", "")) and level != "info" and _away()
        sent = await sentinel.raise_alert(msg.get("kind", "pc"), msg.get("title", "From your PC"),
                                          msg.get("text", ""), level="urgent" if ring else level,
                                          key=msg.get("key", ""), speak=msg.get("speak", ""), call=ring)
        if sent and level != "info" and msg.get("image"):   # camera alerts come with the picture
            path = DATA / "inbox" / f"camera-{uuid.uuid4().hex[:8]}.jpg"
            path.write_bytes(base64.b64decode(msg["image"]))
            await OWNER.send_file(path, msg.get("title", ""))
    except Exception:
        await OWNER.send_text(msg.get("text", ""))
