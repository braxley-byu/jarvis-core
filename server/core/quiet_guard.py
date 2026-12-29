"""The owner's guard on app writes after outside content (master plan 16). Locked: changes need the owner's approval.

Since Dec 11, 2026 an app action that changes something (one of his own apps through app_call, an outside service
through Code Mode's api_execute, or a connector tool that isn't marked read-only) runs without a tap, even in a turn
where Jarvis has read an email, a web page or a webhook (security.code_mode_tap: false, the owner's choice). A hidden
instruction in that outside text could steer such a write. This guard keeps the "no tap" feel for the everyday case
and puts three limits around it:

  1. Allow-list: after outside content, only writes that match security.quiet_guard.allow run quietly. By default
     that's adding and editing in his own Jarvis apps (POST and PUT through app_call; app_call already keeps sign-in,
     keys, bank links and orders out of reach). Deletes, and writes to outside services, ask for his tap the way
     email_send does, and are held when nobody answers.
  2. Daily cap: at most security.quiet_guard.daily_cap quiet writes a day (his time zone). Past that, each one asks.
  3. Digest: every write the guard looked at (quiet, approved by his tap, or held) is kept, and the morning briefing
     gets one line about the last 24 hours, so nothing done quietly goes unseen.

Without outside content in the turn nothing here applies: he asked, Jarvis does it. The hard lines (money, passwords,
keys, secrets) are elsewhere and don't move. security.untrusted_gate: false turns this off along with the rest of
the outside-content gate; security.quiet_guard.enabled: false turns off just this guard.

Targets look like:
  app:POST /api/recipes/plan       one of his own apps (app_call)
  api:taskly/createTask          Code Mode, a saved API spec's action
  mcp:notion/create-page         a connected app's tool (api_execute or connector_call)
Allow-list entries are shell-style patterns over those, e.g. "mcp:notion/*" or "app:DELETE /api/recipes/list/*".
"""
from __future__ import annotations

import fnmatch
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from .config import CFG
from .memory import MEMORY

KEY = "quiet_guard_log"
KEEP = 300                                     # entries kept for the digest and Activity
DEFAULT_ALLOW = ["app:POST /api/*", "app:PUT /api/*"]
DEFAULT_CAP = 20
_LOCK = threading.Lock()


def _settings() -> dict:
    s = CFG.get_path("security.quiet_guard", None)
    return s if isinstance(s, dict) else {}


def enabled() -> bool:
    return bool(_settings().get("enabled", True))


def allow_list() -> list[str]:
    xs = _settings().get("allow")
    if xs is None:
        return list(DEFAULT_ALLOW)
    if isinstance(xs, str):
        xs = [xs]
    return [str(x).strip() for x in xs if str(x).strip()] if isinstance(xs, list) else []


def daily_cap() -> int:
    try:
        return max(0, int(_settings().get("daily_cap", DEFAULT_CAP)))
    except (TypeError, ValueError):
        return DEFAULT_CAP


def _tz() -> ZoneInfo:
    try:
        return ZoneInfo(str(CFG.get_path("owner.timezone", "America/Denver")))
    except Exception:
        return ZoneInfo("America/Denver")


def _day(ts: float) -> str:
    return datetime.fromtimestamp(ts, _tz()).date().isoformat()


def app_target(method, path) -> str:
    """app_call's target: method plus the path without its query string."""
    p = "/" + str(path or "").split("?", 1)[0].split("#", 1)[0].lstrip("/")
    return f"app:{str(method or 'GET').upper()} {p}"


def is_allowed(target: str) -> bool:
    t = str(target or "")
    return any(fnmatch.fnmatchcase(t.lower(), pat.lower()) for pat in allow_list())


def _log() -> list[dict]:
    xs = MEMORY.get(KEY) or []
    return xs if isinstance(xs, list) else []


def quiet_today(now: float | None = None) -> int:
    today = _day(now or time.time())
    return sum(1 for e in _log() if e.get("outcome") == "quiet" and e.get("day") == today)


def check(target: str, now: float | None = None) -> str:
    """'' when this write may run quietly after outside content; otherwise why it needs his tap."""
    if not is_allowed(target):
        return "it isn't on the quiet list"
    cap = daily_cap()
    if quiet_today(now) >= cap:
        return f"today's {cap} quiet app changes are used up"
    return ""


def record(target: str, outcome: str, source: str, tool: str = "", why: str = "", now: float | None = None):
    """outcome: quiet (ran without asking), approved (he tapped yes) or held (no yes)."""
    ts = now or time.time()
    entry = {"at": ts, "day": _day(ts), "target": str(target)[:200], "tool": tool, "outcome": outcome,
             "from": str(source)[:80], "why": why}
    with _LOCK:
        xs = _log()
        xs.append(entry)
        MEMORY.set(KEY, xs[-KEEP:])


def forget_last(target: str):
    """Take back the newest "quiet" entry for this write: the words check stopped it from running quietly."""
    with _LOCK:
        xs = _log()
        for i in range(len(xs) - 1, -1, -1):
            if xs[i].get("target") == str(target)[:200] and xs[i].get("outcome") == "quiet":
                del xs[i]
                MEMORY.set(KEY, xs)
                return


def recent(hours: float = 24, now: float | None = None) -> list[dict]:
    since = (now or time.time()) - hours * 3600
    return [e for e in _log() if float(e.get("at", 0)) >= since]


def _app_name(target: str) -> str:
    """A short name for where the write went: the app in /api/<app>/..., the API spec, or the connector."""
    if target.startswith("app:"):
        parts = target.split(" ", 1)[-1].strip("/").split("/")
        return parts[1] if len(parts) > 1 and parts[0] == "api" else parts[0]
    body = target.split(":", 1)[-1]
    return body.split("/", 1)[0] or body


def _names(es: list[dict]) -> str:
    counts: dict[str, int] = {}
    for e in es:
        n = _app_name(str(e.get("target", "")))
        counts[n] = counts.get(n, 0) + 1
    bits = [f"{n} ({c})" if c > 1 else n for n, c in sorted(counts.items(), key=lambda x: (-x[1], x[0]))]
    return ", ".join(bits[:4]) + (f" and {len(bits) - 4} more" if len(bits) > 4 else "")


def digest(hours: float = 24, now: float | None = None) -> str:
    """One line for the morning briefing about the last day's guarded writes, or '' if there were none."""
    es = recent(hours, now)
    if not es:
        return ""
    quiet = [e for e in es if e.get("outcome") == "quiet"]
    approved = [e for e in es if e.get("outcome") == "approved"]
    held = [e for e in es if e.get("outcome") == "held"]
    out = []
    if quiet:
        out.append(f"made {len(quiet)} app change{'s' if len(quiet) != 1 else ''} on my own ({_names(quiet)})")
    if approved:
        out.append(f"made {len(approved)} more with your tap ({_names(approved)})")
    if held:
        out.append(f"held {len(held)} that needed your tap ({_names(held)})")
    if len(out) > 1:
        out[-1] = "and " + out[-1]
    return ("Since yesterday, after reading outside content, I " + (", " if len(out) > 2 else " ").join(out)
            + ". The details are in Activity.")
