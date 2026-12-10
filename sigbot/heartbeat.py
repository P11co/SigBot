"""Receive-pipeline heartbeat: the proof that events still flow.

The bot can't tell a quiet chat from a dead receive pipeline — silence is ambiguous. So instead of
pinging (Note-to-Self doesn't echo back), every raw websocket frame rewrites a small heartbeat file.
A host-side watchdog (scripts/receive-watchdog.sh) restarts the containers when it goes stale:
signal-api hangs have caused silent multi-hour outages while every healthcheck stayed green.
"""
from __future__ import annotations

import time
from pathlib import Path


class Heartbeat:
    def __init__(self, path: str | Path, min_interval: float = 60.0, clock=time.time):
        self.path = Path(path)
        self.min_interval = min_interval  # writes at most this often; frames can be frequent
        self.clock = clock
        self._written = 0.0

    def write(self) -> None:
        """Record a frame, throttled; atomic so the watchdog never reads a half-written file."""
        now = self.clock()
        if now - self._written < self.min_interval:
            return
        self._written = now
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(str(int(now)))
            tmp.replace(self.path)
        except OSError:
            pass  # a missed heartbeat writes itself on the next frame; never break the pump

    def beat_now(self) -> None:
        """Force a write (startup), so a missing file always means trouble."""
        self._written = 0.0
        self.write()
