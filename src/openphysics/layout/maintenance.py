"""Quiesce layout before removing its installation, preserving the gate inode."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import time

from ..oscompat import open_owner_only_file
from .broker import Connection, _read_object
from .cache import atomic_write, sync_directory
from .execution import ExecutionGate


def prepare_removal(directory: Path, *, timeout: float = 2) -> None:
    """Disable admission and prove that no native child or Wasm thread survives.

    The bootstrap lock serializes removal/provisioning. Failed admission rolls
    back our marker; successful removal retains it and the stable gate forever.
    A later verified provision is the only operation that enables layout again.
    """
    directory = directory.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    disabled = directory / "disabled"
    created = False
    try:
        try:
            fd = open_owner_only_file(disabled)
        except FileExistsError:
            pass
        else:
            created = True
            with os.fdopen(fd, "wb") as stream:
                stream.write(b"removing\n")
                stream.flush()
                os.fsync(stream.fileno())
            sync_directory(directory)
        connection = None
        reply = None
        try:
            connection = Connection(_read_object(directory / "broker.json"))
            reply = connection.request("shutdown")
        except (OSError, ValueError, RuntimeError):
            # Unavailable IPC is never proof of exit. The actual gate below
            # also covers an orphaned native child and a stale rendezvous.
            pass
        finally:
            if connection is not None:
                connection.close()
        if reply and reply.get("busy"):
            raise RuntimeError("Graph layout is active. Wait for it to finish and retry removing the backend.")
        gate = ExecutionGate(directory / "execution.lock")
        deadline = time.monotonic() + timeout
        while True:
            lease = gate._try_acquire_local()
            if lease is not None:
                with lease:
                    atomic_write(disabled, b"removed\n")
                return
            if time.monotonic() >= deadline:
                raise RuntimeError("Graph layout is still active. Wait for it to finish and retry removing the backend.")
            time.sleep(.01)
    except BaseException:
        if created:
            disabled.unlink(missing_ok=True)
            sync_directory(directory)
        raise


def main() -> int:
    try:
        if len(sys.argv) != 2:
            raise ValueError("expected the layout execution directory")
        prepare_removal(Path(sys.argv[1]))
    except (OSError, ValueError, RuntimeError) as error:
        print(json.dumps({"ok": False, "error": str(error)}))
        return 1
    print(json.dumps({"ok": True}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
