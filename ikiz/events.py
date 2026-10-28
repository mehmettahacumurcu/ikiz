"""In-memory event feed. The panel polls /api/events?since=<id> and turns new ones into notifications."""
import threading
import time
from collections import deque

from .config import CFG


class Bus:
    def __init__(self, size=300):
        self._items = deque(maxlen=size)
        self._seq = 0
        self._lock = threading.Lock()

    def emit(self, kind, title, body="", level="info"):
        with self._lock:
            self._seq += 1
            ev = {
                "id": self._seq,
                "ts": time.time(),
                "kind": kind,
                "level": level,
                "title": title,
                "body": body,
                "pc": CFG["name"],
            }
            self._items.append(ev)
        return ev

    @property
    def seq(self):
        return self._seq

    def since(self, last_id=0):
        with self._lock:
            return [e for e in self._items if e["id"] > last_id]


bus = Bus()


class Latch:
    """Fires once when a condition turns true, re-arms when it turns false (no alert spam)."""

    def __init__(self):
        self._on = set()

    def check(self, key, active):
        if active and key not in self._on:
            self._on.add(key)
            return True
        if not active:
            self._on.discard(key)
        return False
