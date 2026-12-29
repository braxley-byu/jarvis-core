"""The override: he can freeze every action Jarvis takes, and see everything Jarvis has done.

While stood down, Jarvis still talks and looks things up, but nothing that changes anything runs:
no messages sent, no files touched, no devices switched, no routines. One word brings him back.
"""
from __future__ import annotations

import time
from datetime import datetime

from core.memory import MEMORY
from core.tools import tool


def paused() -> bool:
    return bool(MEMORY.get("stand_down", False))


def set_paused(on: bool, why: str = "") -> None:
    MEMORY.set("stand_down", bool(on))
    MEMORY.audit("stand_down" if on else "resume", {"why": why}, True, "autonomy paused" if on else "autonomy resumed")
    try:
        from core.events import EVENTS
        EVENTS.emit("autonomy", paused=bool(on))
    except Exception:
        pass


@tool("What you have actually done lately: the action log (every tool you or your agents ran, with results). "
      "Use for 'what did you do today', 'did that email go out', 'why did the lights change'.",
      hours="How far back", contains="Only actions whose tool name or details contain this text")
def action_log(hours: int = 24, contains: str = "") -> str:
    rows = MEMORY._q("SELECT * FROM audit WHERE ts>? ORDER BY id DESC LIMIT 400", (time.time() - hours * 3600,)).fetchall()
    c = contains.lower()
    out = []
    for r in rows:
        line = f"{datetime.fromtimestamp(r['ts']):%a %I:%M %p} {r['agent']}: {r['tool']}({r['args'][:120]}) -> " \
               f"{'ok' if r['ok'] else 'FAILED'} {r['result'][:120]}"
        if not c or c in line.lower():
            out.append(line)
    return "\n".join(out[:60]) or "Nothing in that window."
