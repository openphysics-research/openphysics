"""CLI helpers for serving the daemon and local admin operations."""

from __future__ import annotations

import argparse
import asyncio
import json
import signal
import sys
from contextlib import contextmanager
from importlib.metadata import PackageNotFoundError, version as _dist_version
from pathlib import Path
from typing import Any

from ._daemon_arguments import add_daemon_command, add_global_arguments
from .capabilities.literature import LiteratureCatalog
from .cli_client import DaemonUnavailableError, engine_for_start
from .daemon import run_daemon
from .daemon_runtime import (
    READY_PREFIX,
    DaemonLockRecord,
    daemon_record_replaced,
    engine_base_url,
    engine_host,
    engine_opener,
    read_daemon_lock,
    read_daemon_lock_or_raise,
    record_port,
)
from .errors import OpenPhysicsError
from .providers.registry import provider_names
from .service import BackendService
from .vocab import PROVIDER


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "init":
        return _run_init(args)
    if args.command == "upgrade":
        return _run_upgrade(args)
    if args.command == "daemon":
        return _run_daemon(args)
    if args.command == "literature":
        return _run_literature(args)
    if args.command == "call":
        return _run_call(args)
    if args.command == "target":
        from .cli_targets import run as _run_target

        return _run_target(args)
    if args.command == "settings":
        from .cli_settings import run as _run_settings

        return _run_settings(args)
    if args.command == "guidance":
        from .cli_guidance import run as _run_guidance

        return _run_guidance(args)
    if args.command == "graph":
        from .cli_graph import run as _run_graph

        return _run_graph(args)
    if args.command == "node":
        from .cli_node import run as _run_node

        return _run_node(args)
    if args.command == "dashboard":
        from .cli_status import run as _run_dashboard

        return _run_dashboard(args)
    if args.command == "project":
        from .cli_wizard import run as _run_project

        return _run_project(args)
    if args.command == "share":
        from .cli_share import run as _run_share

        return _run_share(args)
    if args.command == "adapters":
        return _run_adapters(args)
    if args.command == "validate":
        return _run_validate(args)
    if args.command == "preview":
        return _run_preview(args)
    if args.command == "scaffold":
        return _run_scaffold(args)
    if args.command == "regenerate-schemas":
        return _run_regenerate_schemas(args)
    if args.command == "list":
        return _run_list(args)
    if args.command == "status":
        return _run_status(args)
    parser.print_help()
    return 2


def _package_version() -> str:
    try:
        return _dist_version("openphysics")
    except PackageNotFoundError:
        return "unknown"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="openphysics")
    add_global_arguments(parser, _package_version())
    subparsers = parser.add_subparsers(dest="command")

    init_parser = subparsers.add_parser("init", help="Initialize an OpenPhysics project in <dir>.")
    init_parser.add_argument("directory", help="Project directory to initialize.")
    init_parser.add_argument(
        "--payload",
        help="Path to a JSON file with a wizard payload (research_question, "
        "conventions, capabilities, knob defaults). Defaults to an "
        "empty payload (uses config.json defaults).",
        default=None,
    )
    init_parser.add_argument(
        "--provider",
        choices=provider_names(),
        default=None,
        help="Harness provider for the project — the wizard's Step-1 choice. "
        f"Overrides the payload file's provider entry; defaults to "
        f"{PROVIDER.default!r}.",
    )

    upgrade_parser = subparsers.add_parser(
        "upgrade",
        help="Regenerate harness adapter outputs under authored-source safety.",
    )
    upgrade_parser.add_argument(
        "--project-root",
        dest="upgrade_project_root",
        default=None,
        help="OpenPhysics project root (defaults to the current workspace).",
    )
    upgrade_parser.add_argument(
        "--backup",
        action="store_true",
        help="Copy the files the regeneration can write or remove to "
        ".openphysics/upgrade-backup/<timestamp>/, then regenerate past the "
        "default drift block; the copy of what drifted and of what was removed "
        "is kept.",
    )
    upgrade_parser.add_argument(
        "--harness",
        action="append",
        choices=provider_names(),
        default=None,
        help="Limit to a single harness (defaults to the project's configured harness).",
    )

    add_daemon_command(subparsers)

    # Layer 1: generic daemon transport. Reaches any daemon route by construction.
    call_parser = subparsers.add_parser(
        "call",
        help="Call any daemon endpoint: openphysics call <METHOD> <path> [--body JSON] [--query k=v].",
    )
    call_parser.add_argument("method", help="HTTP method (GET, POST, ...).")
    call_parser.add_argument("path", help="Daemon route path, e.g. /targets or /target/T1/active.")
    call_parser.add_argument(
        "--body", default=None, help="JSON request body (string) for write calls."
    )
    call_parser.add_argument(
        "--query", action="append", default=[], help="k=v query parameter; repeatable."
    )
    call_parser.add_argument(
        "--project-root", dest="call_project_root", default=None, help="Workspace root."
    )

    # Layer 2: ergonomic command groups (sugar over Layer 1).
    from .cli_graph import add_parser as _add_graph_parser
    from .cli_guidance import add_parser as _add_guidance_parser
    from .cli_node import add_parser as _add_node_parser
    from .cli_settings import add_parser as _add_settings_parser
    from .cli_share import add_parser as _add_share_parser
    from .cli_status import add_parser as _add_status_parser
    from .cli_targets import add_parser as _add_target_parser
    from .cli_wizard import add_parser as _add_project_parser

    _add_target_parser(subparsers)
    _add_settings_parser(subparsers)
    _add_guidance_parser(subparsers)
    _add_graph_parser(subparsers)
    _add_node_parser(subparsers)
    _add_status_parser(subparsers)
    _add_project_parser(subparsers)
    _add_share_parser(subparsers)

    # Authoring-mode subcommands.
    validate_parser = subparsers.add_parser(
        "validate", help="Validate the on-disk skill library."
    )
    validate_parser.add_argument("--path", help="Override the library root.")
    validate_parser.add_argument("--json", action="store_true", dest="json_output")

    preview_parser = subparsers.add_parser(
        "preview", help="Compose one role bundle and print the rendered text."
    )
    preview_parser.add_argument("--role", required=True)
    preview_parser.add_argument(
        "--state", action="append", default=[], help="key=val state override; repeatable."
    )
    preview_parser.add_argument(
        "--staff", action="append", default=[], help="role=assignment override; repeatable."
    )
    preview_parser.add_argument(
        "--brief", action="append", default=[], help="key=val brief override; repeatable."
    )
    preview_parser.add_argument("--json", action="store_true", dest="json_output")

    scaffold_parser = subparsers.add_parser(
        "scaffold", help="Create a starter role or capability source file."
    )
    scaffold_sub = scaffold_parser.add_subparsers(dest="scaffold_kind", required=True)
    scaffold_role = scaffold_sub.add_parser("role", help="Scaffold a role file.")
    scaffold_role.add_argument("--id", required=True)
    scaffold_cap = scaffold_sub.add_parser(
        "capability", help="Scaffold a capability file."
    )
    scaffold_cap.add_argument("--id", required=True)

    subparsers.add_parser(
        "regenerate-schemas",
        help="Refresh per-kind skill-block JSON schemas from the live registry.",
    )

    list_parser = subparsers.add_parser(
        "list", help="Read-side queries over the authoring catalog."
    )
    list_sub = list_parser.add_subparsers(dest="list_kind", required=True)
    for sub in (
        "predicates",
        "substitutions",
        "subscriptions",
        "sections",
        "render-modes",
        "roles",
        "capabilities",
    ):
        sub_parser = list_sub.add_parser(sub)
        sub_parser.add_argument("--json", action="store_true", dest="json_output")
    fragments_parser = list_sub.add_parser("fragments")
    fragments_parser.add_argument("--kind", default=None)
    fragments_parser.add_argument("--json", action="store_true", dest="json_output")

    status_parser = subparsers.add_parser(
        "status", help="Report daemon authoring-mode status."
    )
    status_parser.add_argument("--json", action="store_true", dest="json_output")

    literature = subparsers.add_parser("literature", help="Inspect and maintain the literature catalog.")
    literature_sub = literature.add_subparsers(dest="literature_command", required=True)
    # Carried by every leaf so the flag is accepted *after* the subcommand, as
    # the other command groups accept theirs.
    literature_common = argparse.ArgumentParser(add_help=False)
    literature_common.add_argument(
        "--project-root",
        dest="literature_project_root",
        default=None,
        help="Workspace root.",
    )

    list_parser = literature_sub.add_parser("list", parents=[literature_common], help="List local literature catalog entries.")
    list_parser.add_argument("--tier", type=int)
    list_parser.add_argument("--tag")
    list_parser.add_argument("--author")
    list_parser.add_argument("--year", type=int)
    list_parser.add_argument("--limit", type=int)
    list_parser.add_argument("--json", action="store_true", dest="json_output")

    show_parser = literature_sub.add_parser("show", parents=[literature_common], help="Show one local literature catalog entry.")
    show_parser.add_argument("identifier")
    show_parser.add_argument("--json", action="store_true", dest="json_output")

    register_parser = literature_sub.add_parser(
        "register",
        parents=[literature_common],
        help="Resolve and register one paper through live literature clients.",
    )
    register_parser.add_argument("identifier")
    register_parser.add_argument("--relevance", required=True)
    register_parser.add_argument("--tier", type=int, choices=(1, 2), default=1)

    fetch_parser = literature_sub.add_parser("fetch", parents=[literature_common], help="Fetch source and PDF assets for one registered paper.")
    fetch_parser.add_argument("identifier")
    fetch_parser.add_argument(
        "--only",
        choices=("source", "pdf"),
        default=None,
        help="Fetch one artifact instead of both.",
    )

    check_parser = literature_sub.add_parser("check", parents=[literature_common], help="Run local literature catalog consistency diagnostics.")
    check_parser.add_argument("--json", action="store_true", dest="json_output")

    check_cites = literature_sub.add_parser(
        "check-citations",
        parents=[literature_common],
        help="Audit paper_references on graph nodes against their cited sources.",
    )
    check_cites.add_argument("--label", default=None, help="Restrict to one node label.")
    check_cites.add_argument("--json", action="store_true", dest="json_output")

    adapters = subparsers.add_parser(
        "adapters",
        help="Regenerate per-harness adapter outputs.",
    )
    adapters.add_argument(
        "--project-root",
        dest="adapters_project_root",
        required=True,
        help="OpenPhysics project root.",
    )
    adapters.add_argument(
        "--regenerate",
        action="store_true",
        help="Render adapter artifacts and exit 0.",
    )
    adapters.add_argument(
        "--check",
        action="store_true",
        help="Verify regeneration is idempotent; exit nonzero on drift.",
    )
    adapters.add_argument(
        "--harness",
        action="append",
        choices=provider_names(),
        default=None,
        help="Limit to a single harness (defaults to all).",
    )

    return parser


_CLI_DEFAULT_STEP1: dict[str, Any] = {
    "provider": PROVIDER.default,
    "assistant_orchestrator": "joint",
}


def _resolve_init_payload(
    payload: dict[str, Any], provider: str | None
) -> dict[str, Any]:
    """Step-1 payload resolution for ``init``.

    An explicit ``--provider`` wins over the payload file's entry; missing
    Step-1 fields fill from the CLI defaults. The provider default reads
    ``PROVIDER.default``, the same member ``DEFAULT_CONFIG`` reads, so the CLI
    and the config fallback cannot disagree.
    """
    if provider:
        payload["provider"] = provider
    for field, default in _CLI_DEFAULT_STEP1.items():
        payload.setdefault(field, default)
    return payload


def _run_init(args: argparse.Namespace) -> int:
    """CLI shim: spawn a per-project daemon and POST to /project/initialize.

    ``openphysics init`` is a thin shim that drives
    the daemon's initialization endpoint over HTTP — the same path the
    extension wizard uses. The parity test verifies both paths
    produce byte-identical ``.openphysics/graph.db`` and ``config.json``.

    Step 1 fields (``provider``, ``assistant_orchestrator``) are required by
    ``POST /project/initialize``. The CLI fills them from sensible defaults when
    ``--payload`` omits them, so
    ``openphysics init <dir>`` produces a fully-specified payload the
    daemon accepts.
    """
    project_root = Path(args.directory).resolve()
    payload: dict[str, Any] = {}
    payload_path = getattr(args, "payload", None)
    if payload_path:
        try:
            payload = json.loads(Path(payload_path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"Could not read wizard payload: {exc}", file=sys.stderr)
            return 1
        if not isinstance(payload, dict):
            print("Wizard payload must be a JSON object.", file=sys.stderr)
            return 1
    payload = _resolve_init_payload(payload, getattr(args, "provider", None))
    try:
        return _drive_init_via_daemon(project_root, payload)
    except (DaemonUnavailableError, OpenPhysicsError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


@contextmanager
def _transient_daemon(project_root: Path, *, extra_env: dict[str, str] | None = None):
    """Spawn a per-project daemon, yield ``(base_url, headers)``, and shut it down.

    Shared by the ``init`` and ``upgrade`` shims: both drive a daemon endpoint
    over HTTP the same way the extension does. The daemon prints a single
    ``OPENPHYSICS_DAEMON_READY {…}`` line (``daemon_runtime.READY_PREFIX``) once
    it binds a port; this parses it, yields ``http://host:port`` plus the request
    headers carrying the daemon's bearer token, and requests
    ``POST /admin/shutdown`` on exit. ``extra_env`` overlays the subprocess
    environment. Raises :class:`OpenPhysicsError` if the daemon never reports
    ready before exit.
    """
    import os
    import subprocess
    import urllib.request

    project_root.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, **extra_env} if extra_env else None
    engine_for_start(project_root, replace=True)
    process = subprocess.Popen(
        [
            sys.executable,
            "-P",
            "-m",
            "openphysics.daemon",
            "--project-root",
            str(project_root),
            "--port",
            "0",
            "--idle-timeout-seconds",
            "60",
            "--log-level",
            "warning",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    base: str | None = None
    try:
        ready: dict[str, Any] | None = None
        assert process.stdout is not None
        for raw_line in process.stdout:
            line = raw_line.rstrip("\n")
            if line.startswith(READY_PREFIX):
                ready = json.loads(line[len(READY_PREFIX):])
                break
            if process.poll() is not None:
                break
        if ready is None:
            stderr_text = ""
            if process.stderr is not None:
                stderr_text = process.stderr.read() or ""
            raise OpenPhysicsError(
                "Daemon did not report ready before exit. "
                f"stderr:\n{stderr_text}"
            )
        host = ready.get("host", "127.0.0.1")
        port = int(ready["port"])
        token = ready.get("token")
        headers = {"Content-Type": "application/json"}
        if isinstance(token, str) and token:
            headers["Authorization"] = f"Bearer {token}"
        base = engine_base_url(host, port)
        yield base, headers
    finally:
        if base is not None:
            try:
                engine_opener().open(
                    urllib.request.Request(
                        f"{base}/admin/shutdown",
                        data=b"{}",
                        headers=headers,
                        method="POST",
                    ),
                    timeout=2.0,
                ).read()
            except OSError:
                pass
        try:
            process.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                process.kill()


def _redirect_error_line(exc: Any) -> str | None:
    from .cli_client import http_redirect_detail

    detail = http_redirect_detail(exc)
    if detail is None:
        return None
    return f"HTTP {exc.code}: {detail}"


def _http_error_detail(exc: Any) -> str:
    """Render a redirect, a FastAPI error detail, or the HTTP status."""
    try:
        with exc:
            if (redirect := _redirect_error_line(exc)) is not None:
                return redirect
            body = json.loads(exc.read().decode("utf-8"))
    except (OSError, ValueError):
        body = None
    if isinstance(body, dict) and body.get("detail"):
        detail = body["detail"]
        return detail if isinstance(detail, str) else json.dumps(detail)
    return f"HTTP {getattr(exc, 'code', '?')}"


def _drive_init_via_daemon(project_root: Path, payload: dict[str, Any]) -> int:
    """Spawn the daemon at ``project_root`` and POST /project/initialize."""
    import urllib.error
    import urllib.request

    with _transient_daemon(project_root) as (base, headers):
        request = urllib.request.Request(
            f"{base}/project/initialize",
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with engine_opener().open(request) as response:
                response_payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            # Surface the daemon's FastAPI ``detail`` and exit nonzero.
            print(_http_error_detail(exc), file=sys.stderr)
            return 1
        if isinstance(response_payload, dict) and response_payload.get("ok") is False:
            errors = [
                err for err in response_payload.get("errors", []) if isinstance(err, dict)
            ]
            # A `_`-prefixed field is the envelope's marker for an operation
            # that failed with no form field behind it (`_provider_setup`,
            # `_compose`); its message is a whole sentence, so it prints alone
            # under its own header.
            def _is_operation(err: dict[str, Any]) -> bool:
                return str(err.get("field", "")).startswith("_")

            operations = [err for err in errors if _is_operation(err)]
            fields = [err for err in errors if not _is_operation(err)]
            if fields:
                print("Initialization rejected the wizard payload:", file=sys.stderr)
                for err in fields:
                    print(
                        f"  - {err.get('field')}: {err.get('message')}", file=sys.stderr
                    )
            if operations:
                print("Initialization failed:", file=sys.stderr)
                for err in operations:
                    print(f"  - {err.get('message')}", file=sys.stderr)
            return 1
        print(f"Initialized OpenPhysics project at {project_root}")
        return 0


def _run_upgrade(args: argparse.Namespace) -> int:
    """CLI shim: spawn a per-project daemon and POST /project/upgrade.

    Mirrors ``openphysics init`` — a thin shim over the daemon endpoint so the
    CLI and extension share one project-regeneration path. Blocks on drift
    by default; ``--backup`` copies the files the regeneration can write or
    remove to ``.openphysics/upgrade-backup/<ts>/`` then regenerates, keeping
    the copy of what drifted and what the regeneration removed.
    """
    from .project import find_project_root

    raw_root = getattr(args, "upgrade_project_root", None)
    project_root = Path(raw_root).resolve() if raw_root else find_project_root()
    payload: dict[str, Any] = {"backup": bool(getattr(args, "backup", False))}
    if getattr(args, "harness", None):
        payload["harnesses"] = list(args.harness)
    try:
        return _drive_upgrade_via_daemon(project_root, payload)
    except (DaemonUnavailableError, OpenPhysicsError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


def _drive_upgrade_via_daemon(project_root: Path, payload: dict[str, Any]) -> int:
    """Spawn the daemon at ``project_root`` and POST /project/upgrade."""
    import urllib.error
    import urllib.request

    # Suppress every compose this daemon would initiate on its own so upgrade's
    # drift-checked regeneration is authoritative — otherwise an autonomous
    # compose (startup, a readiness-stale heal, a post-write reconcile) would
    # heal a user's generated-file edit before the endpoint could report/stage
    # it, or land after a blocked run restored the tree.
    with _transient_daemon(
        project_root, extra_env={"OPENPHYSICS_SUPPRESS_AUTONOMOUS_COMPOSE": "1"}
    ) as (base, headers):
        request = urllib.request.Request(
            f"{base}/project/upgrade",
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with engine_opener().open(request) as response:
                result = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            print(_http_error_detail(exc), file=sys.stderr)
            return 1
    return _report_upgrade_result(result)


def _report_upgrade_result(result: Any) -> int:
    """Render an ``openphysics upgrade`` response; exit 1 when drift blocked it."""
    if not isinstance(result, dict):
        print("upgrade: unexpected daemon response.", file=sys.stderr)
        return 1
    version = result.get("version", "unknown")
    warnings = result.get("warnings") or []

    def report_failure() -> int:
        for warning in warnings:
            print(warning, file=sys.stderr)
        return 1

    if result.get("error") == "composition_failed":
        print(
            "upgrade: composition failed. The project files were put back as they were."
            if warnings else "upgrade: composition failed; no changes applied.",
            file=sys.stderr,
        )
        for message in result.get("diagnostics", []):
            print(f"  - {message}", file=sys.stderr)
        return report_failure()
    if result.get("error") == "render_failed":
        print(
            "upgrade: a harness failed to render. The project files were put back as they were."
            if warnings else "upgrade: a harness failed to render; the files the regeneration "
            "wrote or removed were put back as they were.",
            file=sys.stderr,
        )
        for message in result.get("diagnostics", []):
            print(f"  - {message}", file=sys.stderr)
        return report_failure()
    drift = result.get("drift") or []
    if result.get("blocked"):
        restored = "The project files were put back as they were." if warnings else "No changes were made."
        print(
            f"upgrade blocked: regeneration would overwrite {len(drift)} file(s) "
            f"that differ from the current backend (v{version}). {restored}",
            file=sys.stderr,
        )
        for rel in drift:
            print(f"  ~ {rel}", file=sys.stderr)
        print(
            "Re-run with --backup to stage these files to "
            ".openphysics/upgrade-backup/<timestamp>/ and regenerate.",
            file=sys.stderr,
        )
        return report_failure()
    if result.get("ok") is False:
        # Any other refusal the endpoint reports — a compose-lock timeout
        # today. Checked after the two branches that render their own message,
        # so a failure never falls through to the success print.
        print(
            f"upgrade: {result.get('error') or 'failed'}; no changes applied.",
            file=sys.stderr,
        )
        return report_failure()
    regenerated = result.get("regenerated") or []
    print(f"Upgraded OpenPhysics adapter outputs (backend v{version}).")
    print(f"  regenerated {len(regenerated)} file(s)")
    backup_dir = result.get("backup_dir")
    if backup_dir:
        backed = result.get("backup") or []
        print(f"  staged {len(backed)} pre-upgrade file(s) to {backup_dir}")
    for warning in warnings:
        print(warning, file=sys.stderr)
    return 0


def _run_daemon(args: argparse.Namespace) -> int:
    if getattr(args, "daemon_command", None) == "stop":
        # An interrupt anywhere in the stop ends the command with 130, as a
        # shell reports Ctrl-C.
        try:
            return _run_daemon_stop(args)
        except KeyboardInterrupt:
            return 130
    if not getattr(args, "daemon_project_root", None):
        print("daemon: --project-root is required for foreground start.", file=sys.stderr)
        return 2
    try:
        engine_for_start(Path(args.daemon_project_root), replace=True)
    except DaemonUnavailableError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        asyncio.run(
            run_daemon(
                cleanup_at_exit=True,
                project_root=args.daemon_project_root,
                host=args.host,
                port=args.port,
                idle_timeout_seconds=args.idle_timeout_seconds,
                lock_check_interval_seconds=args.lock_check_interval_seconds,
                log_level=args.log_level,
            )
        )
    except SystemExit as exc:
        if isinstance(exc.code, int):
            return exc.code
        if exc.code is not None:
            raise
    return 0


#: How often ``daemon stop`` re-reads the lockfile while it waits.
_STOP_POLL_SECONDS = 0.25
#: How long ``daemon stop`` waits for the daemon to release the project: past
#: the daemon's own 120 s shutdown bound, as the extension's stop is.
_STOP_WAIT_SECONDS = 130.0


def _daemon_record_released(lock: Path, record: dict[str, Any]) -> bool:
    """Whether the daemon ``record`` names has let the project go.

    Release requires an absent lockfile or a snapshot that identifies
    another engine.
    """
    from .oscompat.regular_files import ABSENT, path_kind

    current = read_daemon_lock(lock)
    if current is None:
        return path_kind(lock).kind == ABSENT
    return daemon_record_replaced(
        current,
        DaemonLockRecord(
            pid=record.get("pid"),  # type: ignore[arg-type]
            port=record.get("port"),  # type: ignore[arg-type]
            project_root=record.get("project_root"),  # type: ignore[arg-type]
            started_at=record.get("started_at"),  # type: ignore[arg-type]
        ),
    )


def _wait_for_daemon_release(lock: Path, record: dict[str, Any]) -> bool:
    """Poll until the daemon ``record`` names has let the project go, for at
    most :data:`_STOP_WAIT_SECONDS`; whether it did."""
    import time

    deadline = time.monotonic() + _STOP_WAIT_SECONDS
    while True:
        if _daemon_record_released(lock, record):
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(_STOP_POLL_SECONDS, remaining))


def _run_daemon_stop(args: argparse.Namespace) -> int:
    """Resolve the daemon lockfile, POST /admin/shutdown, and wait for the
    daemon to release the project unless ``--no-wait`` is given."""
    root = Path(getattr(args, "stop_project_root", ".")).resolve()
    from .oscompat.regular_files import ABSENT_ERRNOS
    from .project import ProjectPaths

    lock = ProjectPaths(root).daemon_path
    try:
        data = read_daemon_lock_or_raise(lock)
    except (OSError, ValueError, RecursionError) as exc:
        if isinstance(exc, OSError) and exc.errno in ABSENT_ERRNOS:
            print(f"No daemon lockfile at {lock}.", file=sys.stderr)
        else:
            reason = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
            print(f"Cannot read lockfile {lock}: {reason}", file=sys.stderr)
        return 1
    if data.get("port") is None:
        print("Lockfile is missing the bound port.", file=sys.stderr)
        return 1
    port = record_port(data)
    if port is None:
        print(f"The port in {lock} is not a port number.", file=sys.stderr)
        return 1
    host = engine_host(data.get("host"))
    if host is None:
        print(
            f"The engine's record names the host {data.get('host')}. OpenPhysics stops "
            "engines at localhost, a dotted-decimal IPv4 address in 127.0.0.0/8, or ::1.",
            file=sys.stderr,
        )
        return 1
    import urllib.error
    import urllib.request

    url = f"{engine_base_url(host, port)}/admin/shutdown"
    stop_headers = {}
    token = data.get("token")
    if isinstance(token, str) and token:
        stop_headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=stop_headers, method="POST")
    try:
        with engine_opener().open(request, timeout=5.0):
            pass
    except Exception as exc:  # noqa: BLE001 - surface as CLI error
        error = str(exc)
        if isinstance(exc, urllib.error.HTTPError):
            with exc:
                error = _redirect_error_line(exc) or error
        print(f"Shutdown request failed: {error}", file=sys.stderr)
        return 1
    if getattr(args, "no_wait", False):
        print(f"Requested daemon shutdown on {host}:{port}.")
        return 0
    print(
        f"Requested daemon shutdown on {host}:{port}; waiting for it to finish.",
        flush=True,
    )
    released = _wait_for_daemon_release(lock, data)
    if released:
        print("The daemon has stopped.")
        return 0
    print(
        f"The daemon did not confirm that it stopped within {_STOP_WAIT_SECONDS:g} s; "
        "it may still be finishing work in the project.",
        file=sys.stderr,
    )
    return 1


def _run_call(args: argparse.Namespace) -> int:
    """Layer 1: round-trip any daemon endpoint and print the JSON response."""
    from .cli_client import (
        DaemonHTTPError,
        DaemonUnavailableError,
        daemon_endpoint,
        render_result,
        request,
        resolve_project_root,
    )

    body: Any | None = None
    if args.body is not None:
        try:
            body = json.loads(args.body)
        except json.JSONDecodeError as exc:
            print(f"--body is not valid JSON: {exc}", file=sys.stderr)
            return 1
    query = _parse_kv_pairs(args.query) if args.query else None
    try:
        with daemon_endpoint(resolve_project_root(args, "call_project_root")) as endpoint:
            result = request(
                endpoint, args.method, args.path, body=body, query=query
            )
    except DaemonUnavailableError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except DaemonHTTPError as exc:
        message = f"HTTP {exc.status}"
        if exc.detail != "":
            message = f"{message}: {exc.detail}"
        print(message, file=sys.stderr)
        return 1
    # Always prints JSON (no formatter); shares the {ok:false}→exit 1 mapping with
    # the L2 sugar so a domain rejection exits nonzero regardless of which you use.
    return render_result(result, as_json=True)


def _run_validate(args: argparse.Namespace) -> int:
    from pathlib import Path

    from .skills import (
        load_builtin_fragment_registry,
        load_builtin_source_library,
        load_source_library,
        validate_source_library,
    )
    from .skills.fragments import load_fragments, validate_fragments

    section_registry = None
    if args.path:
        library = load_source_library(args.path)
        # Validate the fragments that belong to the library under test, not the
        # install's own — `--path` names a whole skill-source tree.
        registry, load_diagnostics = load_fragments(Path(args.path) / "fragments")
        # Same rule for sections: a tree carrying its own sections.yaml decides
        # which fragment kinds are renderable within it.
        sections_path = Path(args.path) / "sections.yaml"
        if sections_path.exists():
            from .skills.sections import load_section_registry

            section_registry = load_section_registry(sections_path)
    else:
        library = load_builtin_source_library()
        registry, load_diagnostics = load_builtin_fragment_registry()
    # Load diagnostics first: a fragment that failed to load is absent from the
    # registry, so the passes below report the downstream `unresolved_fragment_id`
    # and never the root cause.
    diagnostics = list(load_diagnostics)
    diagnostics.extend(validate_source_library(library, fragment_registry=registry))
    diagnostics.extend(validate_fragments(registry, section_registry=section_registry))
    payload = {
        "diagnostics": [
            {
                "severity": d.severity,
                "code": d.code,
                "message": d.message,
                "path": d.path,
                "block_id": d.block_id,
                "role_id": d.role_id,
            }
            for d in diagnostics
        ]
    }
    if args.json_output:
        _print_json(payload)
    else:
        if not diagnostics:
            print("validate: clean")
        else:
            for d in diagnostics:
                print(f"{d.severity.upper()} {d.code}: {d.message}")
    error_count = sum(1 for d in diagnostics if d.severity == "error")
    return 1 if error_count else 0


def _parse_kv_pairs(items: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for item in items:
        if "=" not in item:
            continue
        key, raw = item.split("=", 1)
        key = key.strip()
        value: Any = raw.strip()
        if value.lower() == "true":
            value = True
        elif value.lower() == "false":
            value = False
        else:
            try:
                value = int(value)
            except ValueError:
                pass
        out[key] = value
    return out


def _run_preview(args: argparse.Namespace) -> int:
    from .skills import compose_instruction_bundles, load_builtin_source_library
    from .skills.composer import ComposeState

    state_overrides = _parse_kv_pairs(args.state)
    brief_overrides = _parse_kv_pairs(args.brief)
    staff_overrides_raw = _parse_kv_pairs(args.staff)
    library = load_builtin_source_library()
    role = library.get_role_metadata(args.role)
    if role is None:
        print(f"preview: unknown role '{args.role}'", file=sys.stderr)
        return 1
    staff: list[dict[str, Any]] = []
    if role.must_be_main:
        staff.append({
            "uid": f"preview-{args.role}",
            "slot": "main",
            "enabled": True,
            "roles": [args.role],
        })
    else:
        staff.append({
            "uid": "preview-main",
            "slot": "main",
            "enabled": True,
            "roles": ["orchestrator"],
        })
        staff.append({
            "uid": f"preview-{args.role}",
            "slot": "subagent",
            "enabled": True,
            "roles": [args.role],
        })
    staffing: dict[str, Any] = {}
    for role_id, assignment in staff_overrides_raw.items():
        staffing[role_id] = {"assignment": str(assignment)}
    compose_state = ComposeState(
        state=state_overrides,
        staffing=staffing,
        brief=brief_overrides,
    )
    result = compose_instruction_bundles(
        library, staff, {}, compose_state=compose_state
    )
    if args.json_output:
        _print_json(
            {
                "ok": result.ok,
                "bundles": [
                    {
                        "bundle_id": b.bundle_id,
                        "title": b.title,
                        "body": b.body,
                    }
                    for b in result.bundles
                ],
                "diagnostics": [
                    {
                        "severity": d.severity,
                        "code": d.code,
                        "message": d.message,
                    }
                    for d in result.diagnostics
                ],
            }
        )
        return 0 if result.ok else 1
    if not result.ok:
        for d in result.diagnostics:
            if d.severity == "error":
                print(f"ERROR {d.code}: {d.message}", file=sys.stderr)
        return 1
    target_bundle_prefix = f"staff.{args.role}"
    for bundle in result.bundles:
        if (
            bundle.role_id == args.role
            or bundle.bundle_id.startswith(target_bundle_prefix)
        ):
            print(bundle.body)
            return 0
    # Fallback: emit the first staff bundle.
    for bundle in result.bundles:
        if bundle.bundle_kind == "staff":
            print(bundle.body)
            return 0
    print("preview: no bundles emitted.", file=sys.stderr)
    return 1


def _run_scaffold(args: argparse.Namespace) -> int:
    from .skills.scaffolding import (
        ScaffoldError,
        scaffold_capability,
        scaffold_role,
    )

    try:
        if args.scaffold_kind == "role":
            path = scaffold_role(args.id)
        elif args.scaffold_kind == "capability":
            path = scaffold_capability(args.id)
        else:
            print(f"scaffold: unknown kind {args.scaffold_kind!r}", file=sys.stderr)
            return 2
    except ScaffoldError as exc:
        print(f"scaffold: {exc}", file=sys.stderr)
        return 1
    except FileExistsError as exc:
        print(f"scaffold: {exc}", file=sys.stderr)
        return 1
    print(str(path))
    return 0


def _run_regenerate_schemas(args: argparse.Namespace) -> int:
    from .skills.regenerate_schemas import main as regen_main

    return regen_main([])


def _run_list(args: argparse.Namespace) -> int:
    from .skills.fragments import load_builtin_fragment_registry
    from .skills.sections import RENDER_MODES, get_builtin_section_registry
    from .skills import load_builtin_source_library
    from .skills.state_subscriptions import known_state_subscription_ids

    if args.list_kind == "predicates":
        from .skills.composer.state_namespaces import (
            KNOWN_BRIEF_KEYS,
            KNOWN_STATE_KEYS,
            KNOWN_STAFFING_ATTRS,
        )
        payload = {
            "state": sorted(KNOWN_STATE_KEYS),
            "staffing_attributes": sorted(KNOWN_STAFFING_ATTRS),
            "brief": sorted(KNOWN_BRIEF_KEYS),
            "startup_brief_has": True,
        }
        return _emit_list(payload, args)
    if args.list_kind == "substitutions":
        library = load_builtin_source_library()
        payload = [
            {
                "token": sub.token,
                "capability_id": cap.capability_id,
            }
            for cap in library.list_capability_metadata()
            for sub in cap.provides_substitutions
        ]
        return _emit_list(payload, args)
    if args.list_kind == "subscriptions":
        return _emit_list(list(known_state_subscription_ids()), args)
    if args.list_kind == "sections":
        registry = get_builtin_section_registry()
        payload = [
            {
                "id": s.id,
                "display": s.display,
                "z_order": s.z_order,
                "accepts_kinds": list(s.accepts_kinds),
                "render": s.render,
            }
            for s in registry.in_z_order()
        ]
        return _emit_list(payload, args)
    if args.list_kind == "render-modes":
        return _emit_list(list(RENDER_MODES), args)
    if args.list_kind == "fragments":
        registry, _ = load_builtin_fragment_registry()
        ids = sorted(registry.all_ids())
        if args.kind:
            ids = [i for i in ids if i.startswith(f"{args.kind}.")]
        return _emit_list(ids, args)
    if args.list_kind == "roles":
        library = load_builtin_source_library()
        payload = [
            {"role_id": r.role_id, "display_name": r.display_name}
            for r in library.list_role_metadata()
        ]
        return _emit_list(payload, args)
    if args.list_kind == "capabilities":
        library = load_builtin_source_library()
        payload = [
            {
                "capability_id": c.capability_id,
                "display_name": c.display_name,
            }
            for c in library.list_capability_metadata()
        ]
        return _emit_list(payload, args)
    print(f"list: unknown kind {args.list_kind!r}", file=sys.stderr)
    return 2


def _emit_list(payload: Any, args: argparse.Namespace) -> int:
    if getattr(args, "json_output", False):
        _print_json(payload)
        return 0
    if isinstance(payload, list):
        for item in payload:
            print(item if isinstance(item, str) else json.dumps(item, sort_keys=True))
    else:
        _print_json(payload)
    return 0


def _run_status(args: argparse.Namespace) -> int:
    from .authoring_mode import detect_authoring_mode, marker_path

    root = Path(args.project_root or ".").resolve()
    payload = {
        "project_root": str(root),
        "authoring_mode": detect_authoring_mode(root),
        "marker_path": str(marker_path(root)),
        "marker_exists": marker_path(root).exists(),
    }
    if args.json_output:
        _print_json(payload)
    else:
        for key, value in payload.items():
            print(f"{key}: {value}")
    return 0


def _run_literature(args: argparse.Namespace) -> int:
    # The group's own flag wins over the top-level one; with neither, the root
    # stays unresolved so `BackendService` walks up to the enclosing project.
    root = getattr(args, "literature_project_root", None) or args.project_root
    service = BackendService(root)
    catalog = LiteratureCatalog(service.store, service.paths)
    try:
        command = args.literature_command
        if command == "list":
            papers = asyncio.run(
                catalog.list(
                    tier=args.tier,
                    tag=args.tag,
                    author=args.author,
                    year=args.year,
                    limit=args.limit,
                )
            )
            payload = {"papers": [paper.to_dict() for paper in papers], "count": len(papers)}
            _emit_json_or_human(payload, args.json_output, _format_paper_list)
            return 0
        if command == "show":
            paper = asyncio.run(catalog.find(args.identifier))
            if paper is None:
                raise OpenPhysicsError(f"No catalog entry for {args.identifier!r}")
            _emit_json_or_human(paper.to_dict(), args.json_output, _format_paper_detail)
            return 0
        if command == "register":
            payload = service.register_papers(
                [{"identifiers": [args.identifier], "relevance": args.relevance, "tier": args.tier}]
            )
            _print_json(payload)
            return 0
        if command == "fetch":
            if args.only == "pdf":
                payload = service.fetch_pdf(args.identifier)
            elif args.only == "source":
                payload = service.fetch_source(args.identifier)
            else:
                payload = service.fetch_both(args.identifier)
            _print_json(payload)
            return 0
        if command == "check":
            payload = asyncio.run(catalog.check_consistency())
            _emit_json_or_human(payload, args.json_output, _format_consistency)
            return 0
        if command == "check-citations":
            from .capabilities.literature.capability import LiteratureConfig
            from .capabilities.literature.citations import check_citations
            from .formatting import format_lit_check_citations
            window = LiteratureConfig.from_project(service.paths).citation_window
            payload = asyncio.run(
                check_citations(service.store, catalog, window=window, label=args.label)
            )
            _emit_json_or_human(
                payload, args.json_output,
                lambda report: "\n".join([
                    format_lit_check_citations(report), *report["inaccessible_paths"]
                ]),
            )
            return 0
    except OpenPhysicsError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    raise AssertionError(f"Unhandled literature command: {args.literature_command}")


def _run_adapters(args: argparse.Namespace) -> int:
    from .adapters import AdapterDriftError, check_idempotent, regenerate
    from .service import BackendService

    project_root = Path(args.adapters_project_root).resolve()
    service = BackendService(project_root)
    config = service.store.load_config()
    staff = config.get("staff", [])
    capabilities = config.get("capabilities", {})
    compose_state = service.compose_state_snapshot(settings=config)
    harnesses = tuple(args.harness) if args.harness else provider_names()
    try:
        if args.check:
            result = check_idempotent(
                project_root,
                staff=staff,
                capabilities=capabilities,
                harnesses=harnesses,
                compose_state=compose_state,
            )
        else:
            result = regenerate(
                project_root,
                staff=staff,
                capabilities=capabilities,
                harnesses=harnesses,
                compose_state=compose_state,
            )
    except AdapterDriftError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if not result.ok:
        # A failed composition, or a harness that failed to render: each
        # message on stderr, in either mode.
        errors = [
            d.message
            for d in result.composition.diagnostics
            if d.severity == "error"
        ]
        errors.extend(
            message for per in result.per_harness.values() for message in per.diagnostics
        )
        for message in errors:
            print(f"ERROR: {message}", file=sys.stderr)
        return 1
    if args.check:
        print("adapters: idempotent")
        return 0
    for harness, per in result.per_harness.items():
        print(f"{harness}: wrote {len(per.written_files)} files")
    return 0


def _emit_json_or_human(payload: Any, as_json: bool, formatter: Any) -> None:
    if as_json:
        _print_json(payload)
    else:
        print(formatter(payload))


def _print_json(payload: Any) -> None:
    json.dump(payload, sys.stdout, indent=2, sort_keys=True, default=str)
    print()


def _format_paper_list(payload: dict[str, Any]) -> str:
    papers = payload["papers"]
    if not papers:
        return "No papers."
    lines = []
    for paper in papers:
        year = paper.get("publication_year") or ""
        title = paper.get("title") or "(untitled)"
        lines.append(f"{paper['paper_key']}\tT{paper['tier']}\t{year}\t{title}")
    return "\n".join(lines)


def _format_paper_detail(paper: dict[str, Any]) -> str:
    identifiers = ", ".join(f"{key}={value}" for key, value in paper.get("identifiers", {}).items())
    authors = ", ".join(paper.get("authors", []))
    lines = [
        f"{paper['paper_key']}: {paper.get('title') or '(untitled)'}",
        f"folder: {paper.get('folder')}",
        f"tier: {paper.get('tier')}",
    ]
    if identifiers:
        lines.append(f"identifiers: {identifiers}")
    if authors:
        lines.append(f"authors: {authors}")
    if paper.get("relevance"):
        lines.append(f"relevance: {paper['relevance']}")
    return "\n".join(lines)


def _format_consistency(report: dict[str, Any]) -> str:
    status = "ok" if report.get("ok") else "issues"
    parts = [f"literature consistency: {status}"]
    for key in ("direct_duplicates", "latent_duplicates", "schema_issues", "missing_files", "orphan_folders"):
        value = report.get(key) or []
        if value:
            parts.append(f"{key}: {len(value)}")
    return "\n".join([*parts, *report.get("inaccessible_paths", [])])


if __name__ == "__main__":
    raise SystemExit(main())
