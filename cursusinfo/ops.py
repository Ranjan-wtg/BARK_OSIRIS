"""Operational safeguards: rate limiting, safe Osiris reloads, and a file watcher.

All state here is in-process. The application is meant to run as a single process
(SQLite, in-memory catalogue); see deploy/README.md for scaling notes.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

from .osiris import OsirisData, load_osiris_csv

log = logging.getLogger("cursusinfo")


class RateLimiter:
    """Sliding-window limit: at most `limit` hits per `window` seconds per key."""

    def __init__(self, limit: int, window: float = 60.0, max_keys: int = 50_000):
        self.limit, self.window, self.max_keys = limit, window, max_keys
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def hit(self, key: str) -> tuple[bool, int]:
        """Record a hit. Returns (allowed, seconds_until_retry)."""
        if self.limit <= 0:
            return True, 0
        now = time.monotonic()
        with self._lock:
            if len(self._hits) > self.max_keys:  # bound memory under a flood of distinct IPs
                self._hits.clear()
            q = self._hits.setdefault(key, deque())
            while q and now - q[0] >= self.window:
                q.popleft()
            if len(q) >= self.limit:
                return False, max(1, int(self.window - (now - q[0])) + 1)
            q.append(now)
            return True, 0


@dataclass
class ReloadResult:
    accepted: bool
    message: str
    data: OsirisData


def check_new_osiris(new: OsirisData, current: OsirisData | None, min_ratio: float) -> ReloadResult:
    """Decide whether a freshly read Osiris file may replace the current one.

    A broken or truncated export must never empty the catalogue: if the new file is
    unreadable, or has far fewer courses than the current one, the current data stays.
    """
    if new.fatal:
        return ReloadResult(False, f"New Osiris file rejected, previous data kept: {new.fatal}", new)
    if current is not None and not current.fatal and current.courses:
        ratio = len(new.courses) / len(current.courses)
        if ratio < min_ratio:
            return ReloadResult(False,
                f"New Osiris file rejected, previous data kept: it has {len(new.courses)} courses, "
                f"against {len(current.courses)} now ({ratio:.0%}, minimum {min_ratio:.0%}). "
                "This usually means the export was cut off.", new)
    if not new.courses:
        return ReloadResult(False, "New Osiris file rejected: it contains no courses.", new)
    return ReloadResult(True, f"Osiris file loaded: {len(new.courses)} courses, {len(new.offerings)} offerings, "
                              f"{len(new.issues)} messages.", new)


class OsirisWatcher(threading.Thread):
    """Polls the Osiris file's modification time and calls `on_change` when it changes.
    Wait for the file to stop changing (two equal readings) so a half-written export
    is not picked up."""

    def __init__(self, path: Path, interval: int, on_change):
        super().__init__(daemon=True, name="osiris-watcher")
        self.path, self.interval, self.on_change = Path(path), interval, on_change
        self._stop_event = threading.Event()  # not '_stop': that name is Thread internals in 3.12
        self._last = self._stamp()

    def _stamp(self):
        try:
            st = self.path.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def run(self) -> None:
        while not self._stop_event.wait(self.interval):
            stamp = self._stamp()
            if stamp is None or stamp == self._last:
                continue
            time.sleep(min(5, self.interval))
            if self._stamp() != stamp:
                continue  # still being written; try next round
            self._last = stamp
            try:
                self.on_change(load_osiris_csv(self.path))
            except Exception:  # never let the watcher die
                log.exception("Reloading the Osiris file failed")

    def stop(self) -> None:
        self._stop_event.set()
