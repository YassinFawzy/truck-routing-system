"""TTL caches — in-memory only. The backend is stateless by design."""
from __future__ import annotations

import threading
import time


class TTLCache:
    def __init__(self, ttl_seconds: float):
        self._ttl = ttl_seconds
        self._data: dict = {}
        self._lock = threading.Lock()

    def clear(self) -> None:
        with self._lock:
            self._data.clear()

    def get(self, key):
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                return None
            expires, value = entry
            if time.monotonic() >= expires:
                del self._data[key]
                return None
            return value

    def set(self, key, value) -> None:
        with self._lock:
            self._data[key] = (time.monotonic() + self._ttl, value)

    def get_or_set(self, key, producer):
        value = self.get(key)
        if value is not None:
            return value
        value = producer()
        self.set(key, value)
        return value
