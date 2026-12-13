"""FIFO admission across project daemons; the execution gate owns exclusion.

Tickets expire only from this waiting queue. Expiry never declares an executing
child dead or releases its OS gate. A delayed waiter rejoins at the tail.
"""

from __future__ import annotations

import os
import secrets
import time
from pathlib import Path

from ..oscompat import FileLock
from .cache import read_json, write_json


class AdmissionQueue:
    LEASE_SECONDS = 30.0
    RENEW_SECONDS = 10.0

    def __init__(self, directory: Path) -> None:
        self.path = directory / "queue.json"
        self.lock = FileLock(directory / "queue.lock", timeout_seconds=5.0)
        self.ticket = secrets.token_hex(16)
        self.renewed = 0.0

    def is_turn(self) -> bool:
        now = time.time()
        with self.lock.acquire():
            try:
                rows = read_json(self.path)
            except FileNotFoundError:
                rows = []
            live = [row for row in rows if row["expires"] > now]
            own = next((row for row in live if row["ticket"] == self.ticket), None)
            changed = len(rows) != len(live)
            if own is None:
                own = {"ticket": self.ticket, "pid": os.getpid(), "expires": 0}
                live.append(own)
                changed = True
            if changed or now - self.renewed >= self.RENEW_SECONDS:
                own["expires"] = now + self.LEASE_SECONDS
                write_json(self.path, live)
                self.renewed = now
            return live[0]["ticket"] == self.ticket

    def leave(self) -> None:
        with self.lock.acquire():
            try:
                rows = read_json(self.path)
            except FileNotFoundError:
                return
            live = [row for row in rows if row["ticket"] != self.ticket]
            if len(live) != len(rows):
                write_json(self.path, live)
        self.renewed = 0.0
