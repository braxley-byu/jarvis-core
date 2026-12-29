"""Crash-safe file saves.

Jarvis restarts often (every deploy, out-of-memory kills on the small server, power blips at home). A plain
write_text that's cut off halfway leaves a half-written file: an empty .env loses every key, a truncated
google_token.json signs Google out, a broken agents.json or connectors.json stops them loading. These helpers write
to a temporary file next to the real one and swap it in with one rename, so a reader sees either the old file or
the new one, never half of each. Two threads saving the same file (Gmail and Calendar refreshing the Google token
at once) can't interleave either.
"""
from __future__ import annotations

import contextlib
import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_LOCK = threading.Lock()


def _lock_for(path: Path) -> threading.Lock:
    key = str(path.resolve())
    with _LOCKS_LOCK:
        return _LOCKS.setdefault(key, threading.Lock())


def save_text(path: str | os.PathLike, text: str, *, private: bool = False, encoding: str = "utf-8") -> None:
    """Write text to path all at once. private=True keeps it readable by Jarvis's user only (keys, tokens)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _lock_for(path):
        fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)   # mkstemp is 0600
        try:
            with os.fdopen(fd, "w", encoding=encoding, newline="") as f:
                f.write(text)
                f.flush()
                with contextlib.suppress(OSError):
                    os.fsync(f.fileno())
            if not private:
                mode = 0o644
                with contextlib.suppress(OSError):
                    mode = path.stat().st_mode & 0o777   # keep the old file's permissions
                with contextlib.suppress(OSError):
                    os.chmod(tmp, mode)
            os.replace(tmp, path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise


def save_json(path: str | os.PathLike, data: Any, *, private: bool = False, **dumps_kwargs) -> None:
    """json.dumps(data, **dumps_kwargs) saved crash-safe. Serialising happens first, so a bad value never empties
    the file."""
    save_text(path, json.dumps(data, **dumps_kwargs), private=private)


def load_json(path: str | os.PathLike, default: Any = None) -> Any:
    """The file's JSON, or default when it's missing, empty or unreadable (a broken file is set aside as
    <name>.broken so it can be looked at, instead of failing every load after it)."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return default
    if not text.strip():
        return default
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        with contextlib.suppress(OSError):
            os.replace(path, path.with_name(path.name + ".broken"))
        import logging
        logging.getLogger("fileio").warning("%s was damaged; set aside as %s.broken", path, path.name)
        return default
