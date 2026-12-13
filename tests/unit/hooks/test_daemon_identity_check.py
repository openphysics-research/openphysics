"""The advisory hooks confirm a daemon's ``/health`` project identity before
POSTing, and carry the bearer token from ``daemon.json``.

A SIGKILL/OOM'd daemon leaves its lock behind; daemons bind ephemeral ports, so
a later daemon for a *different* project can bind the recorded port. Without the
identity check the hook would POST against the wrong project."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from openphysics.daemon_runtime import DaemonLockRecord, write_daemon_lock
from openphysics.hooks import _post, main_identity, subagent_stop, turn_end, turn_start
from openphysics.project import ProjectPaths, health_payload_identifies
from openphysics.service import BackendService
from tests.unit.daemon.engine_stand_ins import listening, respond


@pytest.fixture(autouse=True)
def short_engine_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_post, "_REQUEST_TIMEOUT_SECONDS", 0.3)


def _health_payload(project_root: Path) -> dict[str, object]:
    """The ``/health`` body a daemon serving ``project_root`` really returns.

    Built by calling :meth:`BackendService.health` rather than by hand: a
    hand-written stub keeps answering the shape the client expects long after
    the server stops sending it, which is exactly how the ``project_root`` →
    fingerprint migration left the hook client reading an absent key while this
    suite stayed green.
    """
    return BackendService(project_root).health()


def _health_engine(health_root: Path):
    """A stand-in engine on a loopback port whose ``/health`` body is the one
    :meth:`BackendService.health` builds for ``health_root``."""
    body = json.dumps(_health_payload(health_root)).encode("utf-8")
    return listening(respond("200 OK", body))


def _write_lock(root: Path, *, port: int, token: str = "tok") -> None:
    write_daemon_lock(
        ProjectPaths(root).daemon_path,
        DaemonLockRecord(
            pid=1, port=port, project_root=str(root.resolve()),
            started_at="2026-01-01T00:00:00Z", token=token,
        ),
    )


def test_resolve_accepts_matching_identity(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    with _health_engine(root) as listener:
        _write_lock(root, port=listener.port)
        resolved = _post.resolve_daemon_url(ProjectPaths(root))
    assert resolved == (f"http://127.0.0.1:{listener.port}", "tok")


def test_resolve_rejects_mismatched_identity(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    with _health_engine(other) as listener:  # recorded port now serves 'other'
        _write_lock(root, port=listener.port)
        assert _post.resolve_daemon_url(ProjectPaths(root)) is None
        assert [request.path for request in listener.requests] == ["/health"]


def test_identity_check_accepts_the_payload_the_daemon_actually_serves(
    tmp_path: Path,
) -> None:
    """The client's identity predicate agrees with ``BackendService.health()``.

    The contract pin between the two halves. ``/health`` dropped ``project_root``
    for a salted fingerprint; the CLI shim moved with it and the hook client did
    not, so every advisory hook silently dropped its POST for months. Asserting
    against the server's own output means the next field migration fails here
    instead of in the field.
    """
    root = tmp_path / "proj"
    root.mkdir()
    payload = BackendService(root).health()

    assert health_payload_identifies(payload, root)
    other = tmp_path / "other"
    other.mkdir()
    assert not health_payload_identifies(payload, other)


def test_every_advisory_hook_shares_one_daemon_discovery_path() -> None:
    """All four advisory hooks post through ``_post.post_to_daemon``.

    A second copy of the discovery path means a fix to bearer handling,
    timeout, or the ``/health`` identity semantics has to be applied twice —
    and the copy silently keeps the old behavior when it is not.
    """
    for module in (subagent_stop, main_identity, turn_start, turn_end):
        assert module.post_to_daemon is _post.post_to_daemon, (
            f"{module.__name__} must reuse _post.post_to_daemon rather than "
            "re-implementing daemon discovery."
        )
        assert not hasattr(module, "_resolve_daemon_url"), (
            f"{module.__name__} carries its own _resolve_daemon_url; the "
            "shared _post helper is the single discovery path."
        )
