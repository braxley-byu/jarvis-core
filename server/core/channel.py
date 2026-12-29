"""Where Jarvis's words go.

A Channel is one place you can be reached (Telegram, the web app, the
terminal). Tools push things to the *current* channel (screenshots,
progress), and approvals can be answered from any channel that shows them.
OWNER is a broadcast to every channel you have, used by routines and
background agents.
"""
from __future__ import annotations

import asyncio
import contextvars
import uuid
from pathlib import Path

from .events import EVENTS

# approval id -> future(bool); resolved by whichever channel the user answers on
APPROVALS: dict[str, asyncio.Future] = {}


def resolve_approval(key: str, ok: bool) -> bool:
    fut = APPROVALS.get(key)
    if fut and not fut.done():
        fut.set_result(ok)
        EVENTS.emit("approval_done", id=key, ok=ok)
        return True
    return False


class Channel:
    """Base class: prints to the terminal. Subclasses override what they support."""
    name = "cli"

    async def send_text(self, text: str):
        print(f"[jarvis] {text}")

    async def send_file(self, path: str | Path, caption: str = ""):
        print(f"[jarvis file] {path} {caption}")

    async def typing(self):
        pass

    async def display_approval(self, key: str, summary: str):
        """Draw Approve/Deny in this channel. Base (terminal): auto-approve."""
        resolve_approval(key, True)

    async def show_approval(self, key: str, summary: str):
        await self.display_approval(key, summary)

    async def ask_approval(self, summary: str, timeout: float = 1800) -> bool:
        key = uuid.uuid4().hex[:12]
        fut = asyncio.get_running_loop().create_future()
        APPROVALS[key] = fut
        EVENTS.emit("approval", id=key, summary=summary)
        try:
            await self.show_approval(key, summary)
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            return False
        finally:
            APPROVALS.pop(key, None)


class Broadcast(Channel):
    """Sends to every registered owner channel. Used for routines, agents, alerts."""
    name = "owner"

    def __init__(self):
        self.members: list[Channel] = []

    def add(self, ch: Channel):
        self.members.append(ch)

    def _live(self) -> list:
        """Everyone who should hear it: Telegram steps aside once Jarvis can text (core/reach.py)."""
        try:
            from . import reach
            if reach.telegram_quiet():
                return [m for m in self.members if m.name != "telegram"]
        except Exception:
            pass
        return list(self.members)

    async def _each(self, method: str, *args):
        for m in self._live():
            try:
                await getattr(m, method)(*args)
            except Exception as e:  # one dead channel shouldn't silence the rest
                print(f"[channel {m.name}] {method} failed: {e}")

    async def send_text(self, text: str, topic: str | None = None):
        """2.2: a message from School, Home or Money also lands in that topic chat in the Jarvis app (instead of a
        passing notice), so there's one place to read it later. Telegram gets it as before."""
        try:
            from . import chats
            topic = chats.topic_for_caller() if topic is None else topic
            if topic:
                chats.post(topic, text)
        except Exception as e:
            print(f"[channel] topic post failed: {e}")
            topic = ""
        for m in self._live():
            if topic and m.name == "web":
                continue
            try:
                await m.send_text(text)
            except Exception as e:
                print(f"[channel {m.name}] send_text failed: {e}")

    async def send_file(self, path, caption: str = ""):
        await self._each("send_file", path, caption)

    async def show_approval(self, key: str, summary: str):
        if not self.members:
            resolve_approval(key, True)
        await self._each("display_approval", key, summary)


OWNER = Broadcast()
CURRENT: contextvars.ContextVar[Channel] = contextvars.ContextVar("channel", default=OWNER)


def current() -> Channel:
    return CURRENT.get()
