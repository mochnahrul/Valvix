"""
Lightweight, thread-safe/async-safe in-memory TTL caches for stateless Cloud Run execution.
Replaces SQLite/PostgreSQL persistence so the backend scales to zero with zero database cost.
"""

import time
from typing import Dict, Generic, Optional, Tuple, TypeVar

K = TypeVar("K")
V = TypeVar("V")


class TTLCache(Generic[K, V]):
    """Simple bounded in-memory key-value cache with per-entry TTL expiration."""

    def __init__(self, ttl_seconds: int, max_entries: int = 2000) -> None:
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self._store: Dict[K, Tuple[float, V]] = {}

    def get(self, key: K) -> Optional[V]:
        entry = self._store.get(key)
        if not entry:
            return None
        expires_at, value = entry
        if time.monotonic() > expires_at:
            self._store.pop(key, None)
            return None
        return value

    def set(self, key: K, value: V) -> None:
        if len(self._store) >= self.max_entries:
            # Evict expired entries first, then oldest if still full
            now = time.monotonic()
            expired = [k for k, (exp, _) in self._store.items() if now > exp]
            for k in expired:
                self._store.pop(k, None)
            if len(self._store) >= self.max_entries:
                oldest_key = next(iter(self._store))
                self._store.pop(oldest_key, None)
        self._store[key] = (time.monotonic() + self.ttl_seconds, value)

    def delete(self, key: K) -> None:
        self._store.pop(key, None)

    def clear(self) -> None:
        self._store.clear()


# Shared container-warm caches
catalog_cache: TTLCache[int, dict] = TTLCache(ttl_seconds=7 * 24 * 3600, max_entries=5000)
library_cache: TTLCache[str, object] = TTLCache(ttl_seconds=10 * 60, max_entries=200)
persona_cache: TTLCache[Tuple[str, str, str], object] = TTLCache(ttl_seconds=24 * 3600, max_entries=500)
guide_cache: TTLCache[Tuple[int, str], object] = TTLCache(ttl_seconds=7 * 24 * 3600, max_entries=2000)
