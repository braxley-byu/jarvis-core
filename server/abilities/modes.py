"""Modes: one word sets up the room, the PC and the day for what you're about to do.

Each mode is a short playbook Jarvis carries out with the tools he already has (lights, PC, calendar, Canvas,
music). Steps whose device isn't connected are skipped quietly. Ending a mode undoes what it changed.
You can reword any mode by telling Jarvis ("change study mode to also open my notes").
"""
from __future__ import annotations

import time

from core.memory import MEMORY
from core.tools import tool

DEFAULT_MODES: dict[str, dict] = {
    "study": {
        "title": "Study",
        "start": ["Smart lights (if connected): bright, cool white at the desk.",
                  "PC: turn on Windows Do Not Disturb (Focus) so notifications stay quiet.",
                  "PC: close games and game launchers if they're open (Steam, Epic, Discord can stay if a class chat).",
                  "Look at Canvas and the calendar: say in one line what's due next and how long until the next class or shift.",
                  "Set a 50-minute focus timer as a one-time reminder, then a 10-minute break reminder."],
        "end": ["Turn Do Not Disturb back off.", "Lights back to a normal warm white.",
                "Cancel the focus reminders if they haven't fired."],
    },
    "gaming": {
        "title": "Gaming",
        "start": ["PC: switch to the High performance power plan (powercfg) and remember the old one.",
                  "PC: close heavy background apps that aren't needed (browsers with many tabs only if he agrees).",
                  "Smart lights (if connected): dim, in the theme colour or a gaming scene if one exists.",
                  "PC: turn on Windows Do Not Disturb so pop-ups don't interrupt.",
                  "Only speak up for something urgent (a message from family, a calendar event in under 15 minutes)."],
        "end": ["Restore the previous power plan.", "Do Not Disturb off.", "Lights back to normal."],
    },
    "welcome": {
        "title": "Welcome home",
        "start": ["Smart lights (if connected): on, warm white.",
                  "Greet him in one sentence and give a 3-line brief: anything due tonight, the next calendar item, "
                  "and anything important in email.",
                  "If music is set up, offer (don't start) his usual playlist."],
        "end": [],
    },
    "wind down": {
        "title": "Wind down",
        "start": ["Smart lights (if connected): dim and very warm.",
                  "PC: turn on Night light / lower brightness if available.",
                  "Say tomorrow's first event and what time to leave, and anything due before noon tomorrow.",
                  "Remind him of a sensible bedtime based on the first event (no lecture)."],
        "end": ["Lights back to normal."],
    },
}


def _modes() -> dict:
    custom = MEMORY.get("modes") or {}
    return {**DEFAULT_MODES, **custom}


def _find(name: str) -> tuple[str, dict] | tuple[None, None]:
    n = name.strip().lower().replace("mode", "").strip().replace("_", " ")
    ms = _modes()
    if n in ms:
        return n, ms[n]
    for k, v in ms.items():
        if n in (k, v.get("title", "").lower()) or k.startswith(n):
            return k, v
    return None, None


@tool("Start a mode (study, gaming, welcome, wind down, or one he made): sets up lights, PC and reminders for it. "
      "Returns the steps; carry them out now with your tools, skipping anything not connected, then confirm in one line.",
      mode="Which mode")
def start_mode(mode: str) -> str:
    key, m = _find(mode)
    if not m:
        return f"There's no '{mode}' mode. Modes: {', '.join(_modes())}. You can create one with save_mode."
    prev = MEMORY.get("mode_active") or {}
    MEMORY.set("mode_active", {"mode": key, "since": time.time()})
    steps = "\n".join(f"{i + 1}. {s}" for i, s in enumerate(m["start"]))
    pre = (f"(First end '{prev['mode']}' mode: " + "; ".join(_modes().get(prev["mode"], {}).get("end", [])) + ")\n"
           if prev.get("mode") and prev.get("mode") != key and _modes().get(prev["mode"], {}).get("end") else "")
    return f"{m.get('title', key)} mode is on. Do these now:\n{pre}{steps}"


@tool("End the current mode and put things back the way they were.")
def end_mode() -> str:
    cur = MEMORY.get("mode_active") or {}
    if not cur.get("mode"):
        return "No mode is on."
    MEMORY.set("mode_active", {})
    m = _modes().get(cur["mode"], {})
    if not m.get("end"):
        return f"{m.get('title', cur['mode'])} mode is off. Nothing to undo."
    return f"{m.get('title', cur['mode'])} mode is off. Undo now:\n" + "\n".join(f"- {s}" for s in m["end"])


@tool("Create or change a mode: what to do when it starts and what to undo when it ends.", sensitive=True,
      mode="Name, e.g. 'movie night'", start_steps="Steps when it starts, one per item",
      end_steps="Steps to undo when it ends (optional)")
def save_mode(mode: str, start_steps: list[str], end_steps: list[str] | None = None) -> str:
    key = mode.strip().lower().replace(" mode", "")
    custom = MEMORY.get("modes") or {}
    custom[key] = {"title": mode.strip().title(), "start": start_steps, "end": end_steps or []}
    MEMORY.set("modes", custom)
    return f"Saved {mode} mode with {len(start_steps)} steps."


@tool("List the modes and which one is on.")
def list_modes() -> str:
    cur = (MEMORY.get("mode_active") or {}).get("mode")
    return "\n".join(f"- {v.get('title', k)}{' (on now)' if k == cur else ''}: {v['start'][0]}" for k, v in _modes().items())
