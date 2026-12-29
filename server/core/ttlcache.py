"""A small shared cache for data sources several parts of Jarvis read on their own schedules (the dashboard, the
sentinel, his tools): calendar, inbox, Canvas, weather. One fetch per few minutes instead of one per reader."""
from __future__ import annotations

import copy
import functools
import threading
import time


_ALL: list = []


def clear_all():
    """After Jarvis changes something (adds an event, sends mail, finishes a task) every cached read starts fresh."""
    for c in _ALL:
        c()


def cached(ttl: float = 240, max_items: int = 32):
    def deco(fn):
        store: dict = {}
        lock = threading.Lock()

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            key = (args, tuple(sorted(kwargs.items())))
            now = time.time()
            with lock:
                hit = store.get(key)
                if hit and now - hit[0] < ttl:
                    return copy.deepcopy(hit[1])   # callers may edit what they get
            val = fn(*args, **kwargs)
            with lock:
                store[key] = (time.time(), val)
                if len(store) > max_items:   # oldest out
                    for k in sorted(store, key=lambda k: store[k][0])[: len(store) - max_items]:
                        store.pop(k, None)
            return copy.deepcopy(val)

        wrapper.cache_clear = lambda: store.clear()
        _ALL.append(wrapper.cache_clear)
        return wrapper
    return deco
