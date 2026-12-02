"""A small in-memory activity log shown in the UI and printed to the console."""
import threading
import time
from collections import deque


class EventLog:
    def __init__(self, maxlen=200):
        self._lock = threading.Lock()
        self._events = deque(maxlen=maxlen)
        self._next_id = 1

    def add(self, text, kind="info"):
        """kind: info, good, warn"""
        with self._lock:
            self._events.append({"id": self._next_id, "ts": time.time(), "text": text, "kind": kind})
            self._next_id += 1
        print(f"[{time.strftime('%H:%M:%S')}] {text}", flush=True)

    def since(self, last_id):
        with self._lock:
            return [e for e in self._events if e["id"] > last_id]
