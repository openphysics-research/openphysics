"""A real daemon process for the sharing scenarios, with the faults a scenario injects.

Run as a script with the daemon's own arguments. ``OPENPHYSICS_E2E_FAULTS`` holds
a JSON object naming the faults to install before the daemon starts:

- ``settle_file``: a path whose number is the arrival settle window in place
  of the contract's 30 s, read again at each check of the window, so a
  scenario holds a torn object ``arriving`` and lets it settle when it
  chooses. A file that is absent or holds no number leaves the window as it
  is.
- ``discovery_interval``: the watcher's interval in place of 10 s.
- ``record_fails_on``: the calls, counted from 1, on which a Push's step 5
  (the draft's adoption of the published checkpoint) raises, leaving the
  attempt ``published`` in a daemon that keeps running.
- ``crash_in_finishing``: the process dies once an install has committed, with
  the marker in ``finishing`` and the journal not yet replayed.
- ``slow_push_seconds``: a Push sleeps this long before writing its objects, so
  a scenario can issue a request while the daemon is running the Push.

A crash is ``os._exit``: no ``finally`` block, lock cleanup or flush runs, as
when the machine loses power.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

CRASH_EXIT_CODE = 86


def _install(faults: dict[str, Any]) -> None:
    if faults.get("settle_file"):
        from openphysics.sharing import discovery

        settle_file = Path(faults["settle_file"])
        settled_signature = discovery._settled_signature

        def _settled_signature(*args: Any, **kwargs: Any) -> Any:
            try:
                discovery._ARRIVAL_SETTLE_SECONDS = float(
                    settle_file.read_text(encoding="utf-8")
                )
            except (OSError, ValueError):
                pass
            return settled_signature(*args, **kwargs)

        discovery._settled_signature = _settled_signature
    if "discovery_interval" in faults:
        from openphysics import daemon

        daemon._SHARING_DISCOVERY_INTERVAL_SECONDS = faults["discovery_interval"]
    if faults.get("record_fails_on"):
        from openphysics.sharing import publish

        record = publish._record
        failing = set(faults.get("record_fails_on") or ())
        calls = {"count": 0}

        def _record(*args: Any, **kwargs: Any) -> Any:
            calls["count"] += 1
            if calls["count"] in failing:
                raise OSError("injected: the draft could not be written")
            return record(*args, **kwargs)

        publish._record = _record
    if faults.get("crash_in_finishing"):
        from openphysics.sharing import install

        def _finish_install(*_args: Any, **_kwargs: Any) -> None:
            os._exit(CRASH_EXIT_CODE)

        install.finish_install = _finish_install
    if faults.get("slow_push_seconds"):
        from openphysics.sharing import publish

        write_objects = publish._write_objects
        delay = float(faults["slow_push_seconds"])

        def _write_objects(*args: Any, **kwargs: Any) -> Any:
            time.sleep(delay)
            return write_objects(*args, **kwargs)

        publish._write_objects = _write_objects


def main() -> int:
    _install(json.loads(os.environ.get("OPENPHYSICS_E2E_FAULTS") or "{}"))
    from openphysics.daemon import main as daemon_main

    return daemon_main(sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
