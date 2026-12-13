"""How `openphysics init` prints the daemon's validation envelope.

Field errors keep the wizard-payload header. A `_`-prefixed field is the
envelope's marker for an operation that failed with no form field behind it —
`_provider_setup` and `_compose` — whose message is a whole sentence, so it
prints alone under "Initialization failed:".
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from typing import Any

import pytest

from openphysics import cli
from tests.unit.daemon.engine_stand_ins import listening, respond


def _drive(payload: dict[str, Any]) -> int:
    """``openphysics init``'s request, answered by a stand-in engine on a
    loopback port in place of the transient engine."""
    with listening(respond("200 OK", json.dumps(payload).encode("utf-8"))) as listener:

        @contextlib.contextmanager
        def _stand_in_daemon(_root: Path):
            yield f"http://127.0.0.1:{listener.port}", {"Content-Type": "application/json"}

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(cli, "_transient_daemon", _stand_in_daemon)
            code = cli._drive_init_via_daemon(Path("/tmp/project"), {})
    assert [r.path for r in listener.requests] == ["/project/initialize"]
    return code


def test_a_compose_failure_prints_alone_under_the_operation_header(
    capsys: pytest.CaptureFixture[str],
) -> None:
    message = (
        "Skill composition failed: missing_fragment: fragment 'x' is not in "
        "the library. The project was created; fix the cause and submit again "
        "to compose."
    )
    code = _drive(
        {"ok": False, "errors": [{"field": "_compose", "message": message}]},
    )

    assert code == 1
    err = capsys.readouterr().err
    assert "Initialization failed:" in err
    assert f"  - {message}" in err
    assert "_compose" not in err
    assert "wizard payload" not in err


def test_a_field_error_keeps_the_wizard_payload_header(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = _drive(
        {"ok": False, "errors": [{"field": "provider", "message": "unknown harness"}]},
    )

    assert code == 1
    err = capsys.readouterr().err
    assert "Initialization rejected the wizard payload:" in err
    assert "  - provider: unknown harness" in err
    assert "Initialization failed:" not in err
