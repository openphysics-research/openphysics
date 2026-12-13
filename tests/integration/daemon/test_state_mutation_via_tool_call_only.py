"""Daemon state mutation only via tool calls / write endpoints.

Per D8, **every** write endpoint takes its mutation input from request body
fields, with no disk → DB path at all. PROJECT.md and its reverse-sync import
were the single documented exception; both are gone, so the invariant now holds
without carve-out and this test pins that there are *zero* such endpoints.

The check is a source-level contract: scan each POST endpoint's source for
references to a PROJECT.md parser or importer. No endpoint may invoke either.
"""

from __future__ import annotations

import inspect

from openphysics.daemon import create_app


# Empty by design: the reverse-sync exception was retired with PROJECT.md. A new
# entry here would re-open the D8 carve-out and needs a contract change first.
DISK_TO_DB_EXCEPTIONS: frozenset[str] = frozenset()
_BANNED_SYMBOLS: tuple[str, ...] = ("parse_project_md", "import_project_md")

# Disk-IO / disk-path symbols a target write endpoint must never touch: a
# ``/target`` POST handler is mutated exclusively through request-body fields,
# so it may not read a file off disk nor expose a disk-path parameter.
_DISK_IO_SYMBOLS: tuple[str, ...] = (
    "parse_project_md",
    "import_project_md",
    "open(",
    "read_text",
    "Path(",
    "file_path",
    "path_on_disk",
)


def test_no_write_endpoint_reads_its_input_off_disk() -> None:
    app = create_app(service=_NoopService())
    paths = {
        route.path
        for route in app.routes
        if "POST" in (getattr(route, "methods", set()) or set())
    }
    assert "/project/import-project-md" not in paths, (
        "The reverse-sync endpoint was retired with PROJECT.md; D8 now has no "
        "disk-to-DB exception."
    )

    violators: list[str] = []
    for route in app.routes:
        path = getattr(route, "path", None)
        methods = getattr(route, "methods", set()) or set()
        if path is None or "POST" not in methods:
            continue
        if path in DISK_TO_DB_EXCEPTIONS:
            continue
        try:
            source = inspect.getsource(route.endpoint)
        except (OSError, TypeError):
            continue
        for symbol in _BANNED_SYMBOLS:
            if symbol in source:
                violators.append(f"{path} references {symbol}")
    assert violators == [], violators


def test_target_writes_do_not_accept_disk_paths() -> None:
    """Target REST endpoints take structured body fields only — never disk reads.

    Mirrors ``test_no_write_endpoint_reads_its_input_off_disk``: scan
    each ``/target`` POST handler's source for disk-IO / disk-path symbols.
    Targets are mutated exclusively through request-body fields, so no handler
    may read a file off disk or expose a disk-path parameter.
    """
    app = create_app(service=_NoopService())
    violators: list[str] = []
    for route in app.routes:
        path = getattr(route, "path", None)
        methods = getattr(route, "methods", set()) or set()
        if path is None or not path.startswith("/target"):
            continue
        if "POST" not in methods:
            continue
        try:
            source = inspect.getsource(route.endpoint)
        except (OSError, TypeError):
            continue
        for symbol in _DISK_IO_SYMBOLS:
            if symbol in source:
                violators.append(f"{path} references {symbol}")
    assert violators == [], violators


class _NoopService:
    def health(self):
        return {
            "ok": True,
            "initialized": False,
            "project_root": "/tmp",
            "db_path": ".openphysics/graph.db",
        }

    def initialize_project(self):
        return {"ok": True, "initialized": True, "project_root": "/tmp", "db_path": ".openphysics/graph.db"}

    def daemon_call(self, method_name, *args, **kwargs):
        return {}

    def initialized(self):
        return False
