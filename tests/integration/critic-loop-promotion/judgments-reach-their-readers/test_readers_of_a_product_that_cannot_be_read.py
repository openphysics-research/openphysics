"""A product the process cannot read, through the readers of its hash.

A code directory holding a file nobody can read, and a judged section whose
mode changes, are read by the status serve, the dispatch rows, the completion
gate and the lapsed-approval card; each answers, and the card follows the
product's mode whether the derivation's memo is warm or the service is new. A
Critic's complete closing report over a product that cannot be read is refused
in a sentence that names it, and a blocked one lands.

Driven through the real MCP surface against a real store. Permission bits bind
a POSIX process that is not root, so every case is skipped elsewhere.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from openphysics.errors import ValidationError
from openphysics.mcp import comm_tools
from openphysics.service import BackendService
from openphysics.store import ensure_project, product_hash

from tests.conftest import compose_staffing

pytestmark = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="permission bits bind a POSIX process that is not root",
)

WRITER = "writer"
WRITER_CRITIC = "writer-critic"
SECTION = "write-up/section-1.md"


def _backend(project_root: Path, *roles: str) -> BackendService:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, *(roles or (WRITER,)))
    return backend


def _brief(backend, target, *, role_set, round_, **payload) -> dict:
    return backend.store.upsert_communication(
        kind="brief", role_set=role_set, target_id=target["id"],
        revision=target["revision"], round=round_,
        payload={
            "success_criteria": ["drafted the section"],
            "failure_modes": ["DO NOT overstate a source"],
            "write_up_directory": "write-up",
            **payload,
        },
    )


def _covering(backend, brief_id: str, **extra) -> dict:
    payload = backend.store.get_communication(brief_id)["payload"]
    return {
        "summary": "round done",
        "success_criteria": [
            {"text": text, "checked": True}
            for text in payload.get("resolved_success_criteria") or ["drafted the section"]
        ],
        "failure_modes": [
            {"text": text, "checked": True}
            for text in payload.get("resolved_failure_modes")
            or ["I DID NOT overstate a source"]
        ],
        **extra,
    }


def _write(project_root: Path, relative: str, body: str) -> Path:
    path = project_root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def _row(backend, target, ref, critic=WRITER_CRITIC) -> dict:
    for row in backend._open_product_approval_rows(target["id"], critic):
        if row["ref"] == ref:
            return row
    raise AssertionError(f"{ref} is not a product of {target['id']}")


def _author_round(backend, project_root, target) -> None:
    brief = _brief(backend, target, role_set=WRITER, round_=0)
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id="author")
    _write(project_root, SECTION, "the argument, in full")
    comm_tools.write_report(
        backend, payload=_covering(backend, brief["id"]), subagent_session_id="author"
    )


def _critic_brief(backend, target) -> dict:
    brief = _brief(backend, target, role_set=WRITER_CRITIC, round_=0)
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id="critic")
    return brief


def _completed_writer_target(project_root: Path) -> BackendService:
    """A Writer target completed on a passing verdict for its one section."""
    backend = _backend(project_root, WRITER)
    target = backend.store.target_create(label="Finished work", deliverables=["a section"])
    _author_round(backend, project_root, target)
    critic = _critic_brief(backend, target)
    comm_tools.judge_file(
        backend, path=SECTION, hash=_row(backend, target, SECTION)["hash"],
        verdict="NOISSUE", feedback="the argument holds", subagent_session_id="critic",
    )
    comm_tools.judge_target_completion(
        backend, hash=_row(backend, target, "target-completion")["hash"],
        verdict="NOISSUE", feedback="the deliverable is met",
        subagent_session_id="critic",
    )
    comm_tools.write_report(
        backend, payload=_covering(backend, critic["id"]), subagent_session_id="critic"
    )
    _inflight(backend, target)
    assert backend.on_subagent_stop(brief_id=critic["id"])["transitioned"] is True
    return backend


def _inflight(backend: BackendService, target: dict) -> None:
    """Put the target where ``on_subagent_stop`` and the dispatch rows act on it."""
    with backend.store._write_transaction() as conn:
        conn.execute(
            "UPDATE targets SET state = 'inflight' WHERE id = ?", (target["id"],)
        )


def _cards(backend: BackendService) -> list[str]:
    return [
        item["body"]
        for item in backend.get_attention()["items"]
        if item["type"] == "approvals_lapsed"
    ]


# --- the lapsed-approval card follows the product's mode ------------------------


@pytest.mark.parametrize("warm", [True, False], ids=["warm", "cold"])
def test_a_mode_changed_and_changed_back_raises_the_card_and_drops_it(
    project_root: Path, chmod, warm: bool
) -> None:
    backend = _completed_writer_target(project_root)
    first = product_hash.file_hash(project_root / SECTION)
    assert _cards(backend) == []

    chmod(project_root / SECTION, 0)
    if not warm:
        backend = BackendService(project_root, process="mcp")
    (card,) = _cards(backend)
    assert SECTION in card

    os.chmod(project_root / SECTION, 0o644)
    if not warm:
        backend = BackendService(project_root, process="mcp")
    assert product_hash.file_hash(project_root / SECTION) == first
    assert _cards(backend) == []


@pytest.mark.parametrize("warm", [True, False], ids=["warm", "cold"])
def test_a_file_made_unreachable_and_then_deleted_leaves_no_card(
    project_root: Path, chmod, warm: bool
) -> None:
    backend = _completed_writer_target(project_root)
    write_up = project_root / "write-up"

    chmod(write_up, 0)
    if not warm:
        backend = BackendService(project_root, process="mcp")
    (card,) = _cards(backend)
    assert SECTION in card

    os.chmod(write_up, 0o755)
    (project_root / SECTION).unlink()
    if not warm:
        backend = BackendService(project_root, process="mcp")
    assert not [card for card in _cards(backend) if SECTION in card]


# --- the readers of a code directory with a member nobody can read -----------------


def _code_target(project_root: Path) -> tuple[BackendService, dict]:
    """A Coder's round whose code directory holds a file of mode 000."""
    backend = _backend(project_root, "coder")
    target = backend.store.target_create(label="Code", deliverables=["a solver"])
    _inflight(backend, target)
    backend.store.set_target_active(target["id"], active=True)
    brief = _brief(backend, target, role_set="coder", round_=0,
                   shared_directory="code/solver.0")
    _write(project_root, "code/solver.0/a.py", "print(1)\n")
    _write(project_root, "code/solver.0/b.py", "print(2)\n")
    backend.store.upsert_communication(
        kind="report", role_set="coder", target_id=target["id"], revision=0,
        round=0, brief_id=brief["id"], payload={"summary": "wrote the solver"},
    )
    return backend, target


def test_the_serve_the_dispatch_rows_and_the_gate_answer_over_it(
    project_root: Path, chmod
) -> None:
    backend, target = _code_target(project_root)
    before = product_hash.directory_hash(project_root / "code" / "solver.0")
    chmod(project_root / "code" / "solver.0" / "b.py", 0)

    rows = backend._dispatch_state_per_target([])
    assert [row["target_id"] for row in rows] == [target["id"]]
    assert "code/solver.0" in backend.unapproved_products(target["id"], "coder-critic")
    assert _row(backend, target, "code/solver.0", "coder-critic")["hash"] == (
        product_hash.UNREADABLE
    )
    assert backend.get_workflow_status(role_set="orchestrator") is not None

    os.chmod(project_root / "code" / "solver.0" / "b.py", 0o644)
    assert product_hash.directory_hash(project_root / "code" / "solver.0") == before


def test_a_complete_closing_report_names_a_product_that_cannot_be_read(
    project_root: Path, chmod
) -> None:
    backend, target = _code_target(project_root)
    critic = _brief(backend, target, role_set="coder-critic", round_=0)
    comm_tools.get_brief(backend, brief_id=critic["id"], subagent_session_id="critic")
    chmod(project_root / "code" / "solver.0" / "b.py", 0)
    # The target's completion cannot be judged while a product cannot be read.
    assert "so the target's completion cannot be judged" in comm_tools.judge_target_completion(
        backend, hash=_row(backend, target, "target-completion", "coder-critic")["hash"],
        verdict="NOISSUE", feedback="met", subagent_session_id="critic",
    )

    refused = comm_tools.write_report(
        backend, payload=_covering(backend, critic["id"]), subagent_session_id="critic"
    )
    # The completion, which cannot be judged now, is not asked for.
    assert (
        "this report does not complete the target: code/solver.0 cannot be read, "
        "so no verdict can be recorded there: write the report as blocked and "
        "name it."
    ) in refused
    assert "target-completion" not in refused
    assert "Judge it" not in refused

    landed = comm_tools.write_report(
        backend,
        payload=_covering(
            backend, critic["id"], blocked=True,
            blocked_on="code/solver.0 holds b.py, which cannot be read",
        ),
        subagent_session_id="critic",
    )
    assert "Report written" in landed


def test_closing_refusal_hashes_a_directory_once(
    project_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend, target = _code_target(project_root)
    real_hash = product_hash.directory_hash
    paths: list[Path] = []

    def counted(path: Path) -> str:
        paths.append(path)
        return real_hash(path)

    monkeypatch.setattr(product_hash, "directory_hash", counted)
    with pytest.raises(ValidationError, match="code/solver.0"):
        comm_tools._refuse_unjudged_products(
            backend,
            {"role_set": "coder-critic", "target_id": target["id"], "revision": 0, "round": 0},
            {"success_criteria": [], "failure_modes": []},
        )
    assert paths == [project_root / "code/solver.0"]
