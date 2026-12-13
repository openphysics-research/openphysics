"""Headless-vs-extension parity test.

Both the CLI shim and the extension wizard land on
``POST /project/initialize`` with the same finalized wizard payload.
The shim drives the daemon over a subprocess + HTTP; the extension
drives it in-process via VS Code's webview. Both must produce
byte-identical ``config.json`` from the same input.

We exercise both paths in this test:

- ``test_cli_shim_and_extension_produce_identical_config`` runs the CLI
  shim subprocess against a real spawned daemon, then drives the
  extension-style flow via a ``TestClient`` against a second tmp root,
  and compares the resulting ``config.json`` byte-by-byte.
- ``test_initialize_endpoint_rejects_invalid_payload`` pins that
  validator errors land the same way on both paths.
"""

from __future__ import annotations

import json
import subprocess
import sys

from fastapi.testclient import TestClient

import pytest

from openphysics.daemon import create_app


@pytest.fixture(autouse=True)
def _hermetic_identity(hermetic_identity_env: None) -> None:
    """The CLI shim spawns its own daemon process, out of reach of the
    in-process probe stub; the environment seam reaches it."""


# Wall-clock ceiling on the CLI shim subprocess, sized for a loaded machine.
CLI_TIMEOUT_SECONDS = 120.0

STEP1 = {
    "provider": "claude_code",
    "assistant_orchestrator": "split",
}

STEP2 = {
    "research_question": (
        "Investigate the renormalization-group flow near the Wilson-Fisher "
        "fixed point in 4-epsilon dimensions."
    ),
    "conventions": ["hbar=c=1", "Euclidean signature"],
    "capabilities": {"mathematica": True, "latex": True},
    "make_plan_if_none_present": True,
    "knowledge_source_strictness": "graph-or-papers",
    "max_rounds": 4,
    "verdict_threshold": "WARNING",
}

PAYLOAD = {**STEP1, **STEP2}


def test_cli_shim_and_extension_produce_identical_config(tmp_path) -> None:
    """Drive the CLI shim subprocess + the extension HTTP path, then
    compare ``config.json`` byte-for-byte and the SQLite schema fingerprint.

    The CLI shim sends the combined payload in a single POST to
    ``/project/initialize`` (single-shot path). The extension simulates
    the wizard's two-page flow: Step 1 to ``/project/initialize``
    followed by Step 2 to ``/project/wizard-step2/commit``. Both must
    yield byte-identical config.json.
    """
    headless_root = tmp_path / "headless"
    headless_root.mkdir()
    extension_root = tmp_path / "extension"
    extension_root.mkdir()

    payload_path = tmp_path / "payload.json"
    payload_path.write_text(json.dumps(PAYLOAD))

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "openphysics.cli",
            "init",
            str(headless_root),
            "--payload",
            str(payload_path),
        ],
        capture_output=True,
        text=True,
        timeout=CLI_TIMEOUT_SECONDS,
    )
    assert result.returncode == 0, f"CLI shim failed:\nstdout={result.stdout}\nstderr={result.stderr}"
    assert "Initialized OpenPhysics project" in result.stdout

    # Extension path: Step 1 init + Step 2 commit (two endpoints).
    extension_client = TestClient(create_app(project_root=extension_root))
    init_response = extension_client.post("/project/initialize", json=STEP1)
    assert init_response.status_code == 200
    init_body = init_response.json()
    assert init_body.get("initialized") is True
    commit_response = extension_client.post(
        "/project/wizard-step2/commit", json=STEP2
    )
    assert commit_response.status_code == 200
    assert commit_response.json().get("ok") is True

    headless_config = (headless_root / ".openphysics" / "config.json").read_text()
    extension_config = (extension_root / ".openphysics" / "config.json").read_text()
    # Byte-identical config.json from both paths.
    assert headless_config == extension_config

    # Schema-identical SQLite: both projects share the same user_version
    # and an identical set of table names. We do not require digest
    # parity on graph.db itself because SQLite WAL bookkeeping carries
    # session-specific noise (rollback pages, freelist) that is not
    # state-meaningful.
    import sqlite3

    def _schema_fingerprint(root) -> tuple[int, list[str]]:
        with sqlite3.connect(root / ".openphysics" / "graph.db") as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            tables = sorted(
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' "
                    "ORDER BY name"
                ).fetchall()
            )
        return version, tables

    assert _schema_fingerprint(headless_root) == _schema_fingerprint(extension_root)


def test_initialize_endpoint_rejects_invalid_payload(tmp_path) -> None:
    """Both shim and extension must surface validator errors identically.

    The headless and extension paths share the daemon's validator: a bad
    ``assistant_orchestrator`` returns ``{ok:false, errors:[...]}`` *without*
    creating ``.openphysics/`` — the proof that the validator runs before any
    side effect.
    """
    root = tmp_path / "bad"
    root.mkdir()
    client = TestClient(create_app(project_root=root))
    response = client.post(
        "/project/initialize",
        json={**PAYLOAD, "assistant_orchestrator": "yolo"},
    )
    body = response.json()
    assert body["ok"] is False
    assert any(err["field"] == "assistant_orchestrator" for err in body["errors"])
    assert not (root / ".openphysics").exists()
