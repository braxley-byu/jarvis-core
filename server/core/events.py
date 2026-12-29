"""Tiny publish/subscribe bus. The web app listens here to show live activity:
messages, tool calls, approvals, agent runs, browser updates."""
from __future__ import annotations

import asyncio
import time


class EventBus:
    def __init__(self):
        self.subscribers: set[asyncio.Queue] = set()

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=500)
        self.subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue):
        self.subscribers.discard(q)

    def emit(self, kind: str, **data):
        event = {"type": kind, "ts": time.time(), **data}
        for q in list(self.subscribers):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:  # a stuck browser tab shouldn't block Jarvis
                pass


EVENTS = EventBus()
