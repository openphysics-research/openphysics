"""One project-owned layout task, observed without launching from read requests.

The thread owns source capture, binary IO and child lifecycle. HTTP methods only
change interest/invalidation state or read an immutable completed scene. A child
survives shutdown; its inherited execution gate and durable attempt record let a
replacement coordinator finish recovery without launching over it.
"""

from __future__ import annotations

import hashlib
import threading
import time
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from .cache import LayoutCache, atomic_write, read_layout_file, read_json
from .cadence import LayoutPolicy, Pending
from .execution import ExecutionGate, JobFiles
from .projection import project_snapshot
from .queue import AdmissionQueue
from .transport import default_options, encode_request, unwrap_generation


class OwnershipLost(RuntimeError):
    pass


def source_revisions(revisions: dict) -> dict:
    return {key: revisions.get(key, 0) for key in ("graph", "targets", "presentation")}


class LayoutCoordinator:
    def __init__(
        self, *, cache_directory: Path, execution_directory: Path,
        command: tuple[str, ...], native_identity: str,
        snapshot: Callable[[], dict], revisions: Callable[[], dict],
        ownership: Callable = nullcontext, notify: Callable[[], None] = lambda: None,
        options: dict | None = None, policy: LayoutPolicy = LayoutPolicy(),
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.cache = LayoutCache(cache_directory, retain=policy.retained_generations)
        self.gate = ExecutionGate(execution_directory / "execution.lock")
        self.queue = AdmissionQueue(execution_directory)
        self.command = command
        self.native_identity = native_identity
        self.snapshot = snapshot
        self.revisions = revisions
        self.ownership = ownership
        self.notify = notify
        self.options = options if options is not None else default_options()
        self.policy = policy
        self.clock = clock
        self.owner = uuid4().hex
        self._mutex = threading.RLock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._pending = Pending()
        self._interest: dict[str, float] = {}
        self._seen_revisions: dict | None = None
        self._accepted: dict | None = None
        self._active: dict | None = None
        self._failed: dict | None = None
        self._phase = "idle"
        self._parked = False
        self._error: str | None = None
        self._revision = 0
        self._claimed = False
        self._needs_recovery = True
        self._process = None
        self._attempt_start: float | None = None
        self._timings: dict = {}
        self._stats = {"launches": 0, "cache_hits": 0, "coalesced_invalidations": 0}

    def activate(self, client_id: str, *, retry: bool = False,
                 fresh: bool = False) -> None:
        with self._mutex:
            now = self.clock()
            self._parked = False
            was_interested = any(expires > now for expires in self._interest.values())
            self._interest[client_id] = now + self.policy.interest_seconds
            if not was_interested or retry or fresh:
                self._pending.invalidate(now, immediate=retry or fresh or self._accepted is None,
                                         retry=retry, fresh=fresh)
            self._wake.set()
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="graph-layout", daemon=True)
                self._thread.start()

    def recompute(self, client_id: str) -> None:
        """Queue one solve without a prior pipeline, checkpoint or basis."""
        self.activate(client_id, fresh=True)

    def deactivate(self, client_id: str) -> None:
        with self._mutex:
            self._interest.pop(client_id, None)
        self._wake.set()

    def invalidate(self) -> None:
        """Advisory wake. Persisted revisions, not the poke, establish a change."""
        with self._mutex:
            self._parked = False
        self._wake.set()

    def retry(self) -> None:
        with self._mutex:
            self._parked = False
            self._pending.invalidate(self.clock(), immediate=True, retry=True)
        self._wake.set()

    def read(self) -> dict:
        with self._mutex:
            accepted = self._accepted
            return {
                "status": self._phase, "revision": self._revision,
                "generation": str(accepted["generation"]) if accepted else None,
                "fingerprint": accepted["source"]["fingerprint"] if accepted else None,
                "scene": accepted["source"]["scene"] if accepted else None,
                "geometry": accepted["display"] if accepted else None,
                "presentation": accepted.get("presentation") if accepted else None,
                "active_generation": str(self._active["generation"]) if self._active else None,
                "updating": not self._parked and (
                    self._active is not None or self._pending.first is not None),
                "error": self._error,
                "timings_ms": dict(self._timings), "counters": dict(self._stats),
            }

    def revision(self) -> int:
        with self._mutex:
            return self._revision

    def close(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join()
        # No termination: the detached worker/native retain their own gate.

    def _publish(self, phase: str, error: str | None = None) -> None:
        with self._mutex:
            self._phase = phase
            self._error = error
            self._revision += 1
        self.notify()

    def _check_owner(self, state: dict) -> None:
        if state.get("owner") != self.owner or self._stop.is_set():
            raise OwnershipLost("Layout coordinator ownership changed")

    def _claim(self) -> None:
        with self.ownership(), self.cache.lock.acquire():
            if self._stop.is_set():
                return
            state = self.cache.state()
            state["owner"] = self.owner
            self.cache.save(state)
            self._active = state.get("active")
            self._failed = state.get("failed")
            generation = state.get("accepted")
            if generation is not None:
                try:
                    self._accepted = self.cache.load(generation)
                except (OSError, ValueError, KeyError, TypeError):
                    self._accepted = None
            self._claimed = True
        self._publish("running" if self._active else "pending")

    def _run(self) -> None:
        try:
            while not self._stop.is_set():
                self._wake.clear()
                with self._mutex:
                    self._parked = False
                    serial = self._pending.serial
                try:
                    if not self._claimed:
                        self._claim()
                    self._tick()
                except OwnershipLost:
                    self._publish("superseded")
                    break
                except Exception as exc:
                    # A filesystem/config/source error is visible and quiescent
                    # until a new invalidation/activation/retry; never hot-loop.
                    self._needs_recovery = True
                    with self._mutex:
                        self._parked = True
                        # Admission/source failures have not served an explicit
                        # fresh command. Keep it for the next wake; this thread
                        # still parks below instead of repeatedly retrying IO.
                        if not self._pending.fresh:
                            self._pending.clear(serial)
                    self._publish("error", str(exc))
                    # Infrastructure/source errors wait for an explicit wake,
                    # not the periodic poll. An edit/retry arriving during the
                    # failed operation already set this event and is preserved.
                    self._wake.wait()
                self._wake.wait(self.policy.poll_seconds)
        finally:
            self.queue.leave()

    def _tick(self) -> None:
        now = self.clock()
        with self._mutex:
            self._interest = {key: expiry for key, expiry in self._interest.items() if expiry > now}
            interested = bool(self._interest)
        if interested:
            revisions = source_revisions(self.revisions())
            if revisions != self._seen_revisions:
                with self._mutex:
                    if self._pending.first is not None:
                        self._stats["coalesced_invalidations"] += 1
                    self._pending.invalidate(now)
                self._seen_revisions = revisions
        with self._mutex:
            due = interested and self._pending.due(now, self.policy)
        if self._active is None and not due and not (self._needs_recovery and interested):
            self.queue.leave()
            return
        if self._process is not None and self._process.poll() is None:
            return
        if not self.queue.is_turn():
            if self._active is None and self._phase != "queued":
                self._publish("queued")
            return
        lease = self.gate.try_acquire()
        if lease is None:
            if self._active is None and self._phase != "queued":
                self._publish("queued")
            return
        try:
            with lease:
                # No writer now holds the gate, including an orphaned child.
                with self.ownership(), self.cache.lock.acquire():
                    state = self.cache.state()
                    self._check_owner(state)
                    if self._needs_recovery or self._active is not None or not self._accepted:
                        prior_active = self._active
                        if prior_active is not None:
                            files = JobFiles.for_generation(self.cache.directory, prior_active["generation"])
                            try:
                                completion = read_json(files.completion)
                            except (OSError, ValueError):
                                completion = {}
                            with self._mutex:
                                self._timings["native_process"] = completion.get("elapsed_ms")
                                self._timings["worker_process"] = completion.get("supervisor_elapsed_ms")
                        validation_begin = self.clock()
                        accepted = self.cache.recover(state, self.native_identity)
                        self._needs_recovery = False
                        with self._mutex:
                            self._accepted = accepted
                            self._active = None
                            self._failed = state.get("failed")
                            self._timings["validation_publication_cleanup"] = (self.clock() - validation_begin) * 1000
                            if self._attempt_start is not None:
                                self._timings["observed_total"] = (self.clock() - self._attempt_start) * 1000
                                self._attempt_start = None
                        if prior_active is not None:
                            self._process = None
                            self._publish("error" if self._failed else "ready",
                                          self._failed["message"] if self._failed else None)
                # Recovery may have supplied the exact pending layout. Capture
                # only here, after admission, to include edits during gate wait.
                if due and not self._stop.is_set():
                    self._prepare_and_launch(lease)
        finally:
            # Rejoin at the tail for any follow-up, letting other projects run.
            self.queue.leave()

    def _prepare_and_launch(self, lease: Any) -> None:
        started = self.clock()
        with self._mutex:
            serial = self._pending.serial
            retry = self._pending.retry
            fresh = self._pending.fresh
            pending_since = self._pending.first
        snapshot = self.snapshot()
        projected = project_snapshot(snapshot, self.options)
        fingerprint = projected.fingerprint
        captured = self.clock()
        with self.ownership(), self.cache.lock.acquire():
            state = self.cache.state()
            self._check_owner(state)
            with self._mutex:
                if not any(expiry > self.clock() for expiry in self._interest.values()):
                    return
            accepted = self._accepted
            same_input = accepted and accepted["source"]["fingerprint"] == fingerprint
            if accepted and not same_input and "fingerprint_version" not in accepted["source"]:
                # Migrate the old artifact-salted fingerprint using its saved
                # identity, never the current executable's identity.
                legacy = hashlib.sha256(
                    (accepted["source"]["native_identity"] + fingerprint).encode("ascii")
                ).hexdigest()
                same_input = accepted["source"]["fingerprint"] == legacy
            with self._mutex:
                self._seen_revisions = source_revisions(snapshot["revisions"])
            if (not retry and not fresh and accepted and accepted["resumable"]
                    and same_input):
                source = {**accepted["source"], "scene": projected.scene,
                          "fingerprint": fingerprint, "fingerprint_version": 2}
                self.cache.write_source(accepted["generation"], source)
                with self._mutex:
                    self._accepted = {**accepted, "source": source}
                    self._pending.clear(serial)
                    self._stats["cache_hits"] += 1
                self._publish("ready")
                return
            if (not retry and not fresh and self._failed and not self._failed.get("interrupted")
                    and self._failed.get("native_identity") == self.native_identity
                    and self._failed["fingerprint"] == fingerprint):
                with self._mutex:
                    self._pending.clear(serial)
                self._publish("error", self._failed["message"])
                return
            generation = self.cache.allocate()
            request = {**projected.request, "generation": generation}
            encoded = encode_request(request)
            files = JobFiles.for_generation(self.cache.directory, generation)
            source = {"fingerprint": fingerprint, "native_identity": self.native_identity,
                      "fingerprint_version": 2,
                      "scene": projected.scene,
                      "request_sha256": hashlib.sha256(encoded).hexdigest()}
            self.cache.write_source(generation, source)
            atomic_write(files.request, encoded)
            active = {"generation": generation, "fingerprint": fingerprint,
                      "native_identity": self.native_identity}
            state["active"] = active
            state["failed"] = None
            self.cache.save(state)
            with self._mutex:
                self._active = active
            argv = [*self.command, "run", str(files.request), str(files.output)]
            if not fresh and accepted and accepted["resumable"]:
                prior = read_layout_file(self.cache.result_path(accepted["generation"]))
                atomic_write(files.previous_work, unwrap_generation(prior))
                argv.append(str(files.previous_work))
            # Persist the attempt before spawn. The gate closes either crash
            # window; its worker/native copies survive death of this thread.
            process = lease.spawn(argv, files=files)
            with self._mutex:
                self._process = process
                self._attempt_start = pending_since if pending_since is not None else started
                self._active = active
                self._failed = None
                self._pending.clear(serial, consumed_fresh=fresh)
                self._stats["launches"] += 1
                self._timings = {
                    "snapshot_projection": (captured - started) * 1000,
                    "batch_and_queue": (started - pending_since) * 1000 if pending_since is not None else 0,
                    "request_publication_launch": (self.clock() - captured) * 1000,
                }
            self._publish("running")
