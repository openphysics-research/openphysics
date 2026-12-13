"""A file product gates completion exactly as a prenode does.

APPROVED had no meaning for a loop that emits no prenodes: the gate asked for
unapproved *prenodes*, which is `[]` at zero prenodes, so a Writer target whose
Critic returned SERIOUS auto-completed. The gate now reads **products** — the
open prenodes and the files and directories the revision wrote under judged
locations — and `comm.judge_file` is how a Critic records a verdict on one.

Driven through the real MCP surface against a real store, because the claims are
about what the tools do to the record: what the report's artifact list holds,
what `comm.judge_file` accepts, and what the gate reads back.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest


from openphysics.mcp import comm_tools
from openphysics.service import BackendService
from openphysics.store import ensure_project
from openphysics.store.product_judgments import TARGET_COMPLETION_REF, display_path

from tests.conftest import compose_staffing


CRITIC = "writer-critic"
AUTHOR = "writer"


def _backend(project_root: Path) -> BackendService:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, AUTHOR)
    return backend


def _brief(backend: BackendService, target: dict, *, role_set: str, round_: int) -> dict:
    """One dispatch's brief, with the working-directory fields write_brief fills."""
    return backend.store.upsert_communication(
        kind="brief",
        role_set=role_set,
        target_id=target["id"],
        revision=target["revision"],
        round=round_,
        payload={
            "success_criteria": ["drafted the section"],
            "failure_modes": ["DO NOT overstate a source"],
            "write_up_directory": "write-up",
        },
    )


def _covering(backend: BackendService, brief_id: str, **extra) -> dict:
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


def _author_round(
    backend: BackendService, project_root: Path, target: dict, *, round_: int,
    sections: dict[str, str], session: str = "author",
) -> dict:
    """An author dispatch that writes sections and reports."""
    brief = _brief(backend, target, role_set=AUTHOR, round_=round_)
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id=session)
    for relative, body in sections.items():
        _write(project_root, relative, body)
    comm_tools.write_report(
        backend,
        payload=_covering(backend, brief["id"]),
        subagent_session_id=session,
    )
    return brief


def _critic_brief(
    backend: BackendService, target: dict, *, round_: int, session: str = "critic"
) -> dict:
    brief = _brief(backend, target, role_set=CRITIC, round_=round_)
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id=session)
    return brief


def _products(backend: BackendService, target: dict) -> list[dict]:
    """The revision's file and directory products — the half this module is about.

    The seam also carries the target completion, one per revision and always
    present; ``target-completion-verdict/`` covers that row.
    """
    return [
        row
        for row in backend._open_product_approval_rows(target["id"], CRITIC)
        if row["kind"] in ("file", "directory")
    ]


def _judge_completion(
    backend: BackendService, target: dict, *, session: str, critic: str = CRITIC,
    verdict: str = "NOISSUE",
) -> None:
    """The Critic's whole-work verdict, which every landing critic report needs."""
    row = next(
        row
        for row in backend._open_product_approval_rows(target["id"], critic)
        if row["kind"] == "target_completion"
    )
    comm_tools.judge_target_completion(
        backend, hash=row["hash"], verdict=verdict,
        feedback="the deliverables are met", subagent_session_id=session,
    )


def _unapproved_files(backend: BackendService, target: dict, critic: str = CRITIC):
    """``unapproved_products`` less the target completion."""
    return [
        ref
        for ref in backend.unapproved_products(target["id"], critic)
        if ref != TARGET_COMPLETION_REF
    ]


def _ref_row(backend: BackendService, target: dict, ref: str) -> dict:
    for row in backend._open_product_approval_rows(target["id"], CRITIC):
        if row["ref"] == ref:
            return row
    raise AssertionError(f"{ref} is not a product of {target['id']}")


# ---- the denominator ------------------------------------------------------


def test_the_revisions_write_up_sections_are_products(project_root: Path) -> None:
    """The hook never fired — the Writer wrote with its own editor — and the
    report-time scan is what puts the section in the record."""
    backend = _backend(project_root)
    target = backend.store.target_create(label="Write the introduction")
    _author_round(
        backend, project_root, target, round_=0,
        sections={"write-up/section-1.md": "the introduction"},
    )

    refs = {row["ref"]: row for row in _products(backend, target)}
    assert "write-up/section-1.md" in refs
    assert refs["write-up/section-1.md"]["kind"] == "file"
    assert refs["write-up/section-1.md"]["judged"] is False


def test_a_calculation_directory_and_the_record_directory_are_not_products(
    project_root: Path,
) -> None:
    """The distinction is structural: audit-derivation work's claims are the
    prenodes, and the record directory is evidence a report cites."""
    backend = _backend(project_root)
    target = backend.store.target_create(label="Not products")
    brief = _brief(backend, target, role_set=AUTHOR, round_=0)
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id="author")
    for relative in (
        "calculations/not-products.0/calculation.md",
        ".openphysics/record/calculations/abc.0_R0/check.wl",
        "scratch/notes.md",
    ):
        _write(project_root, relative, "body")
        backend.store.record_session_artifact(
            subagent_session_id="author", artifact_kind="file", artifact_ref=relative
        )
    comm_tools.write_report(
        backend, payload=_covering(backend, brief["id"]), subagent_session_id="author"
    )

    assert _products(backend, target) == []


def test_another_targets_untouched_section_is_not_this_dispatchs_product(
    project_root: Path,
) -> None:
    """`write-up/` is project-wide, so the scan would otherwise attribute every
    section in it to whichever Writer reported next."""
    backend = _backend(project_root)
    first = backend.store.target_create(label="Section one")
    _author_round(
        backend, project_root, first, round_=0,
        sections={"write-up/section-1.md": "one"}, session="author-1",
    )
    second = backend.store.target_create(label="Section two")
    _author_round(
        backend, project_root, second, round_=0,
        sections={"write-up/section-2.md": "two"}, session="author-2",
    )

    assert [row["ref"] for row in _products(backend, second)] == [
        "write-up/section-2.md"
    ]


@pytest.mark.parametrize(
    ("claimed", "written"),
    [
        ("write-up/sec-1.md", "write-up/sec_1.md"),
        ("write-up/Intro.md", "write-up/intro.md"),
    ],
    ids=["underscore-beside-hyphen", "case-only"],
)
def test_a_section_resembling_another_targets_stays_this_dispatchs_product(
    project_root: Path, claimed: str, written: str
) -> None:
    """Another target claims a section by listing the same path, so a name
    that differs by an underscore or by case is this dispatch's own."""
    backend = _backend(project_root)
    first = backend.store.target_create(label="Section one")
    _author_round(
        backend, project_root, first, round_=0,
        sections={claimed: "one"}, session="author-1",
    )
    if (project_root / written).exists():
        pytest.skip("a case-insensitive filesystem holds the two names as one file")
    second = backend.store.target_create(label="Section two")
    _author_round(
        backend, project_root, second, round_=0,
        sections={written: "two"}, session="author-2",
    )

    assert [row["ref"] for row in _products(backend, second)] == [written]


def test_another_targets_section_under_a_non_ascii_name_stays_its_own(
    project_root: Path,
) -> None:
    """A report's payload escapes a non-ASCII name, and the claim is read off
    its entries: a section the first target reported, rewritten during the
    second's dispatch, is the first target's."""
    backend = _backend(project_root)
    first = backend.store.target_create(label="Section one")
    _author_round(
        backend, project_root, first, round_=0,
        sections={"write-up/Übersicht.md": "one"}, session="author-1",
    )
    second = backend.store.target_create(label="Section two")
    _author_round(
        backend, project_root, second, round_=0,
        sections={"write-up/Übersicht.md": "one, revised", "write-up/section-2.md": "two"},
        session="author-2",
    )

    assert [row["ref"] for row in _products(backend, second)] == [
        "write-up/section-2.md"
    ]


def test_a_hook_recorded_absolute_path_becomes_a_relative_product(
    project_root: Path,
) -> None:
    """Claude Code's envelope passes an absolute `file_path`; the gate addresses
    products by their project-relative path."""
    backend = _backend(project_root)
    target = backend.store.target_create(label="Absolute ref")
    brief = _brief(backend, target, role_set=AUTHOR, round_=0)
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id="author")
    absolute = _write(project_root, "write-up/section-1.md", "body")
    backend.store.record_session_artifact(
        subagent_session_id="author", artifact_kind="file",
        artifact_ref=str(absolute),
    )
    comm_tools.write_report(
        backend, payload=_covering(backend, brief["id"]), subagent_session_id="author"
    )

    (entry,) = [
        item
        for item in backend.store.list_communications(kind="report")[0]["payload"]["artifacts"]
        if item["kind"] == "file"
    ]
    assert entry["ref"] == "write-up/section-1.md"
    assert [row["ref"] for row in _products(backend, target)] == [
        "write-up/section-1.md"
    ]


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink semantics")
def test_the_relativisation_survives_a_symlinked_project_root(
    project_root: Path, tmp_path: Path
) -> None:
    """A plain `relative_to` raises when one side is a symlink and the other is
    not, which would drop every product of a project reached through a link."""
    backend = _backend(project_root)
    link = tmp_path / "linked-root"
    link.symlink_to(project_root, target_is_directory=True)
    backend_through_link = BackendService(link, process="mcp")

    target = backend_through_link.store.target_create(label="Linked root")
    brief = _brief(backend_through_link, target, role_set=AUTHOR, round_=0)
    comm_tools.get_brief(
        backend_through_link, brief_id=brief["id"], subagent_session_id="author"
    )
    absolute = _write(project_root, "write-up/section-1.md", "body")
    backend_through_link.store.record_session_artifact(
        subagent_session_id="author", artifact_kind="file",
        artifact_ref=str(absolute),
    )
    comm_tools.write_report(
        backend_through_link,
        payload=_covering(backend_through_link, brief["id"]),
        subagent_session_id="author",
    )

    assert [
        row["ref"] for row in backend_through_link._open_product_approval_rows(
            target["id"], CRITIC
        )
        if row["kind"] == "file"
    ] == ["write-up/section-1.md"]


# ---- the gate -------------------------------------------------------------


def test_an_unjudged_file_product_refuses_the_critics_closing_report(
    project_root: Path,
) -> None:
    """The vacuity the batch closes: a Writer loop's Critic could declare the
    round clean with nothing judged at all."""
    backend = _backend(project_root)
    target = backend.store.target_create(label="Unjudged section")
    _author_round(
        backend, project_root, target, round_=0,
        sections={"write-up/section-1.md": "draft"},
    )
    critic = _critic_brief(backend, target, round_=0)

    text = comm_tools.write_report(
        backend, payload=_covering(backend, critic["id"]),
        subagent_session_id="critic",
    )

    assert "does not complete the target" in text
    assert "write-up/section-1.md" in text


def test_judging_every_product_lets_the_report_land_and_the_gate_pass(
    project_root: Path,
) -> None:
    backend = _backend(project_root)
    target = backend.store.target_create(label="Judged section")
    _author_round(
        backend, project_root, target, round_=0,
        sections={"write-up/section-1.md": "draft"},
    )
    critic = _critic_brief(backend, target, round_=0)
    comm_tools.judge_file(
        backend,
        path="write-up/section-1.md",
        hash=_ref_row(backend, target, "write-up/section-1.md")["hash"],
        verdict="NOISSUE",
        feedback="traces to the verified graph",
        subagent_session_id="critic",
    )
    _judge_completion(backend, target, session="critic")

    text = comm_tools.write_report(
        backend, payload=_covering(backend, critic["id"]),
        subagent_session_id="critic",
    )

    assert "Report written" in text
    assert _unapproved_files(backend, target) == []


def test_an_edit_after_the_verdict_puts_the_section_back_in_the_gate(
    project_root: Path,
) -> None:
    backend = _backend(project_root)
    target = backend.store.target_create(label="Edited section")
    _author_round(
        backend, project_root, target, round_=0,
        sections={"write-up/section-1.md": "draft"},
    )
    critic = _critic_brief(backend, target, round_=0)
    comm_tools.judge_file(
        backend,
        path="write-up/section-1.md",
        hash=_ref_row(backend, target, "write-up/section-1.md")["hash"],
        verdict="NOISSUE",
        feedback="ok",
        subagent_session_id="critic",
    )
    _judge_completion(backend, target, session="critic")
    comm_tools.write_report(
        backend, payload=_covering(backend, critic["id"]),
        subagent_session_id="critic",
    )
    assert _unapproved_files(backend, target) == []

    _write(project_root, "write-up/section-1.md", "a different claim entirely")

    assert _unapproved_files(backend, target) == [
        "write-up/section-1.md"
    ]


def test_a_stale_hash_is_refused_on_a_file_product(project_root: Path) -> None:
    backend = _backend(project_root)
    target = backend.store.target_create(label="Stale read")
    _author_round(
        backend, project_root, target, round_=0,
        sections={"write-up/section-1.md": "draft"},
    )
    _critic_brief(backend, target, round_=0)
    stale = _ref_row(backend, target, "write-up/section-1.md")["hash"]
    _write(project_root, "write-up/section-1.md", "moved on before the verdict")

    text = comm_tools.judge_file(
        backend, path="write-up/section-1.md", hash=stale, verdict="NOISSUE",
        feedback="ok", subagent_session_id="critic",
    )

    assert "changed after you read it" in text


def test_judge_file_refuses_a_path_that_is_no_product_of_the_revision(
    project_root: Path,
) -> None:
    """A mistyped path cannot mint a phantom product."""
    backend = _backend(project_root)
    target = backend.store.target_create(label="Phantom")
    _author_round(
        backend, project_root, target, round_=0,
        sections={"write-up/section-1.md": "draft"},
    )
    _critic_brief(backend, target, round_=0)

    assert "not a judged product location" in comm_tools.judge_file(
        backend, path="scratch/notes.md", hash="whatever", verdict="NOISSUE",
        feedback="ok", subagent_session_id="critic",
    )
    assert "no product of this target revision" in comm_tools.judge_file(
        backend, path="write-up/section-9.md", hash="whatever", verdict="NOISSUE",
        feedback="ok", subagent_session_id="critic",
    )


def test_judge_file_takes_an_absolute_path_under_the_root_and_refuses_one_outside(
    project_root: Path, tmp_path: Path
) -> None:
    """The write path relativises a hook's absolute ref; so does this one.

    A Critic reading an absolute path off its own tooling was refused a product
    that exists. A path outside the project is refused by what it is, not by
    failing to classify.
    """
    backend = _backend(project_root)
    target = backend.store.target_create(label="Absolute paths")
    _author_round(
        backend, project_root, target, round_=0,
        sections={"write-up/section-1.md": "draft"},
    )
    _critic_brief(backend, target, round_=0)

    absolute = str(project_root / "write-up" / "section-1.md")
    assert "Judged" in comm_tools.judge_file(
        backend, path=absolute,
        hash=_ref_row(backend, target, "write-up/section-1.md")["hash"],
        verdict="NOISSUE", feedback="reads correctly",
        subagent_session_id="critic",
    )
    assert backend.store.list_product_judgments(
        product_ref="write-up/section-1.md"
    ), "the verdict lands under the project-relative ref"

    outside = tmp_path / "elsewhere" / "write-up" / "section-1.md"
    outside.parent.mkdir(parents=True, exist_ok=True)
    outside.write_text("not ours", encoding="utf-8")
    assert "is outside the project" in comm_tools.judge_file(
        backend, path=str(outside), hash="whatever", verdict="NOISSUE",
        feedback="ok", subagent_session_id="critic",
    )


# ---- deletion is judged, not waved through --------------------------------


def _fail_then_delete(backend: BackendService, project_root: Path, target: dict) -> dict:
    """A section this critic failed, then deleted."""
    _author_round(
        backend, project_root, target, round_=0,
        sections={"write-up/section-1.md": "draft"},
    )
    critic = _critic_brief(backend, target, round_=0)
    comm_tools.judge_file(
        backend,
        path="write-up/section-1.md",
        hash=_ref_row(backend, target, "write-up/section-1.md")["hash"],
        verdict="SERIOUS",
        feedback="overstates the source",
        subagent_session_id="critic",
    )
    comm_tools.write_report(
        backend,
        payload=_covering(
            backend, critic["id"], blocked=True, blocked_on="the section overstates"
        ),
        subagent_session_id="critic",
    )
    (project_root / "write-up" / "section-1.md").unlink()
    return critic


def test_a_product_deleted_after_a_failing_verdict_holds_the_gate(
    project_root: Path,
) -> None:
    backend = _backend(project_root)
    target = backend.store.target_create(label="Withdrawn section")
    _fail_then_delete(backend, project_root, target)

    row = _ref_row(backend, target, "write-up/section-1.md")
    assert row["vanished"] is True
    assert row["hash"] == "deleted"
    # Unjudged at that hash: the Critic has not said whether withdrawing it was
    # the right fix or whether a deliverable is now missing.
    assert row["judged"] is False
    assert _unapproved_files(backend, target) == [
        "write-up/section-1.md"
    ]

    critic_r1 = _critic_brief(backend, target, round_=1, session="critic-1")
    refused = comm_tools.write_report(
        backend, payload=_covering(backend, critic_r1["id"]),
        subagent_session_id="critic-1",
    )
    assert "does not complete the target" in refused

    comm_tools.judge_file(
        backend, path="write-up/section-1.md", hash="deleted", verdict="NOISSUE",
        feedback="withdrawing it was the right fix", subagent_session_id="critic-1",
    )
    _judge_completion(backend, target, session="critic-1")
    landed = comm_tools.write_report(
        backend, payload=_covering(backend, critic_r1["id"]),
        subagent_session_id="critic-1",
    )
    assert "Report written" in landed
    assert _unapproved_files(backend, target) == []


def test_the_file_reappearing_lapses_the_verdict_on_its_deletion(
    project_root: Path,
) -> None:
    backend = _backend(project_root)
    target = backend.store.target_create(label="Reappearing section")
    _fail_then_delete(backend, project_root, target)
    critic_r1 = _critic_brief(backend, target, round_=1, session="critic-1")
    comm_tools.judge_file(
        backend, path="write-up/section-1.md", hash="deleted", verdict="NOISSUE",
        feedback="withdrawn", subagent_session_id="critic-1",
    )
    _judge_completion(backend, target, session="critic-1")
    comm_tools.write_report(
        backend, payload=_covering(backend, critic_r1["id"]),
        subagent_session_id="critic-1",
    )
    assert _unapproved_files(backend, target) == []

    _write(project_root, "write-up/section-1.md", "back, and rewritten")

    assert _unapproved_files(backend, target) == [
        "write-up/section-1.md"
    ]


def test_a_product_deleted_after_a_passing_verdict_leaves_the_gate(
    project_root: Path,
) -> None:
    """Nothing is missing that a verdict objected to, so the withdrawal needs no
    second verdict — but the Critic is still told it went."""
    backend = _backend(project_root)
    target = backend.store.target_create(label="Passed then withdrawn")
    _author_round(
        backend, project_root, target, round_=0,
        sections={"write-up/section-1.md": "draft"},
    )
    critic = _critic_brief(backend, target, round_=0)
    comm_tools.judge_file(
        backend,
        path="write-up/section-1.md",
        hash=_ref_row(backend, target, "write-up/section-1.md")["hash"],
        verdict="NOISSUE", feedback="fine", subagent_session_id="critic",
    )
    _judge_completion(backend, target, session="critic")
    comm_tools.write_report(
        backend, payload=_covering(backend, critic["id"]),
        subagent_session_id="critic",
    )
    (project_root / "write-up" / "section-1.md").unlink()

    row = _ref_row(backend, target, "write-up/section-1.md")
    assert (row["vanished"], row["approved"]) == (True, True)
    assert _unapproved_files(backend, target) == []

    worklist = comm_tools.get_brief(
        backend,
        brief_id=_critic_brief(backend, target, round_=1, session="critic-1")["id"],
        subagent_session_id="critic-1",
    )
    assert "deleted since" in worklist


def test_a_renamed_section_enters_the_gate_unjudged(project_root: Path) -> None:
    """A rename is a new path: it enters unjudged while the old one leaves."""
    backend = _backend(project_root)
    target = backend.store.target_create(label="Renamed section")
    _author_round(
        backend, project_root, target, round_=0,
        sections={"write-up/section-1.md": "draft"},
    )
    critic = _critic_brief(backend, target, round_=0)
    comm_tools.judge_file(
        backend,
        path="write-up/section-1.md",
        hash=_ref_row(backend, target, "write-up/section-1.md")["hash"],
        verdict="NOISSUE", feedback="fine", subagent_session_id="critic",
    )
    comm_tools.write_report(
        backend, payload=_covering(backend, critic["id"]),
        subagent_session_id="critic",
    )

    # The author's next round moves the section: it writes the new path and
    # removes the old one. (A bare `mv` preserves the mtime, which is the scan's
    # documented miss — the file is not a product until something touches it.)
    _author_round(
        backend, project_root, target, round_=1,
        sections={"write-up/introduction.md": "draft"}, session="author-1",
    )
    (project_root / "write-up" / "section-1.md").unlink()

    unapproved = _unapproved_files(backend, target)
    assert "write-up/introduction.md" in unapproved
    # The old path passed its verdict and is gone: no longer a product.
    assert "write-up/section-1.md" not in unapproved


# ---- the code directory is one product ------------------------------------


CODE_DIR = "code/graviton-factor.0"


def _coder_backend(project_root: Path) -> BackendService:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "coder")
    return backend


def _coder_brief(
    backend: BackendService, target: dict, *, role_set: str, round_: int
) -> dict:
    return backend.store.upsert_communication(
        kind="brief",
        role_set=role_set,
        target_id=target["id"],
        revision=target["revision"],
        round=round_,
        payload={
            "success_criteria": ["wrote the solver"],
            "failure_modes": ["DO NOT skip the limiting case"],
            "shared_directory": CODE_DIR,
            "record_directory": ".openphysics/record/code/abc.0_R0",
        },
    )


def _coder_round(
    backend: BackendService, project_root: Path, target: dict, *, round_: int,
    files: dict[str, str], session: str,
) -> None:
    brief = _coder_brief(backend, target, role_set="coder", round_=round_)
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id=session)
    for relative, body in files.items():
        _write(project_root, relative, body)
    _write(project_root, ".openphysics/record/code/abc.0_R0/check.log", "ran")
    comm_tools.write_report(
        backend, payload=_covering(backend, brief["id"]), subagent_session_id=session
    )


def _coder_products(backend: BackendService, target: dict) -> list[dict]:
    return [
        row
        for row in backend._open_product_approval_rows(target["id"], "coder-critic")
        if row["kind"] in ("file", "directory")
    ]


def test_the_code_directory_is_one_product_named_by_the_briefs_field(
    project_root: Path,
) -> None:
    """Per-file entries recreate the bloat the record-dir scan already solved,
    and the Coder's deliverable is a single runnable artifact."""
    backend = _coder_backend(project_root)
    target = backend.store.target_create(label="Graviton factor")
    _coder_round(
        backend, project_root, target, round_=0, session="coder",
        files={
            f"{CODE_DIR}/solver.py": "print(1)",
            f"{CODE_DIR}/lib/helper.py": "x = 1",
        },
    )

    rows = _coder_products(backend, target)
    assert [(row["ref"], row["kind"]) for row in rows] == [(CODE_DIR, "directory")]


def test_a_file_changed_after_the_verdict_blocks_the_code_directory(
    project_root: Path,
) -> None:
    backend = _coder_backend(project_root)
    target = backend.store.target_create(label="Graviton factor")
    _coder_round(
        backend, project_root, target, round_=0, session="coder",
        files={f"{CODE_DIR}/solver.py": "print(1)"},
    )
    critic = _coder_brief(backend, target, role_set="coder-critic", round_=0)
    comm_tools.get_brief(backend, brief_id=critic["id"], subagent_session_id="critic")
    comm_tools.judge_file(
        backend, path=CODE_DIR,
        hash=_coder_products(backend, target)[0]["hash"],
        verdict="NOISSUE", feedback="runs and reproduces",
        subagent_session_id="critic",
    )
    _judge_completion(backend, target, session="critic", critic="coder-critic")
    comm_tools.write_report(
        backend, payload=_covering(backend, critic["id"]),
        subagent_session_id="critic",
    )
    assert _unapproved_files(backend, target, "coder-critic") == []

    _write(project_root, f"{CODE_DIR}/solver.py", "print(2)")

    assert _unapproved_files(backend, target, "coder-critic") == [CODE_DIR]


def test_a_re_run_that_rewrites_output_does_not_move_the_code(
    project_root: Path,
) -> None:
    """The code is what is verified, and `principles.md` §1.2 mandates the
    re-run; its by-products are not part of the judged unit."""
    backend = _coder_backend(project_root)
    target = backend.store.target_create(label="Graviton factor")
    _coder_round(
        backend, project_root, target, round_=0, session="coder",
        files={f"{CODE_DIR}/solver.py": "print(1)"},
    )
    before = _coder_products(backend, target)[0]["hash"]

    _write(project_root, f"{CODE_DIR}/output/run.log", "iteration 1")
    _write(project_root, f"{CODE_DIR}/figures/plot.svg", "<svg/>")

    assert _coder_products(backend, target)[0]["hash"] == before


def test_the_worklist_names_what_moved_inside_the_code_directory(
    project_root: Path,
) -> None:
    """The one-hop review model rests on the Critic looking at what changed, so
    the worklist names it: an edited file, a removed file, and a file on disk
    that no report records."""
    backend = _coder_backend(project_root)
    target = backend.store.target_create(label="Graviton factor")
    _coder_round(
        backend, project_root, target, round_=0, session="coder",
        files={
            f"{CODE_DIR}/solver.py": "print(1)",
            f"{CODE_DIR}/dropped.py": "temporary",
        },
    )
    critic = _coder_brief(backend, target, role_set="coder-critic", round_=0)
    comm_tools.get_brief(backend, brief_id=critic["id"], subagent_session_id="critic")
    comm_tools.judge_file(
        backend, path=CODE_DIR,
        hash=_coder_products(backend, target)[0]["hash"],
        verdict="NOISSUE", feedback="runs", subagent_session_id="critic",
    )
    _judge_completion(backend, target, session="critic", critic="coder-critic")
    comm_tools.write_report(
        backend, payload=_covering(backend, critic["id"]),
        subagent_session_id="critic",
    )

    _write(project_root, f"{CODE_DIR}/solver.py", "print(2)")
    (project_root / CODE_DIR / "dropped.py").unlink()
    _write(project_root, f"{CODE_DIR}/unrecorded.py", "landed by cp")

    critic_r1 = _coder_brief(backend, target, role_set="coder-critic", round_=1)
    worklist = comm_tools.get_brief(
        backend, brief_id=critic_r1["id"], subagent_session_id="critic-1"
    )

    assert "changed since" in worklist
    assert f"{CODE_DIR}/solver.py" in worklist
    assert f"{CODE_DIR}/dropped.py (gone)" in worklist
    assert f"{CODE_DIR}/unrecorded.py (unrecorded)" in worklist


def _land_by_bytes(directory: Path, name: bytes, body: bytes) -> None:
    """Write a file under ``name`` as bytes, as an archive or a copy lands one;
    skip where the file system refuses a name that is not valid UTF-8."""
    directory.mkdir(parents=True, exist_ok=True)
    try:
        descriptor = os.open(os.fsencode(directory) + b"/" + name, os.O_CREAT | os.O_WRONLY)
    except OSError:
        pytest.skip("this file system refuses a name that is not valid UTF-8")
    os.write(descriptor, body)
    os.close(descriptor)


def test_a_lapsed_code_directory_names_a_non_utf8_file_by_its_bytes(
    project_root: Path,
) -> None:
    """A file whose name is not valid UTF-8, landed in a judged code directory,
    lapses the verdict, and the Critic's brief names it as its bytes rather
    than failing to render."""
    backend = _coder_backend(project_root)
    target = backend.store.target_create(label="Graviton factor")
    _coder_round(
        backend, project_root, target, round_=0, session="coder",
        files={f"{CODE_DIR}/solver.py": "print(1)"},
    )
    critic = _coder_brief(backend, target, role_set="coder-critic", round_=0)
    comm_tools.get_brief(backend, brief_id=critic["id"], subagent_session_id="critic")
    comm_tools.judge_file(
        backend, path=CODE_DIR,
        hash=_coder_products(backend, target)[0]["hash"],
        verdict="NOISSUE", feedback="runs", subagent_session_id="critic",
    )
    _judge_completion(backend, target, session="critic", critic="coder-critic")
    comm_tools.write_report(
        backend, payload=_covering(backend, critic["id"]),
        subagent_session_id="critic",
    )

    _land_by_bytes(project_root / CODE_DIR, b"bad\xff.py", b"print(2)\n")

    critic_r1 = _coder_brief(backend, target, role_set="coder-critic", round_=1)
    worklist = comm_tools.get_brief(
        backend, brief_id=critic_r1["id"], subagent_session_id="critic-1"
    )

    assert "changed since" in worklist
    assert f"{CODE_DIR}/bad\\xff.py (unrecorded)" in worklist


def test_a_file_whose_name_is_not_utf8_is_no_report_ref(project_root: Path) -> None:
    """A report's `ref` is text, so a section whose name is not valid UTF-8 is
    not listed: the report lands, its products are the named sections, and the
    record reads back as JSON anywhere."""
    backend = _backend(project_root)
    target = backend.store.target_create(label="Section one")
    brief = _brief(backend, target, role_set=AUTHOR, round_=0)
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id="author")
    _write(project_root, "write-up/section-1.md", "one")
    _land_by_bytes(project_root / "write-up", b"bad\xff.md", b"two")

    comm_tools.write_report(
        backend, payload=_covering(backend, brief["id"]), subagent_session_id="author"
    )

    (report,) = backend.store.list_communications(kind="report")
    assert [
        item["ref"] for item in report["payload"]["artifacts"] if item["kind"] == "file"
    ] == ["write-up/section-1.md"]
    json.dumps(report["payload"], ensure_ascii=False).encode("utf-8")
    assert [row["ref"] for row in _products(backend, target)] == ["write-up/section-1.md"]
    critic = _critic_brief(backend, target, round_=0)
    assert "write-up/section-1.md" in comm_tools.get_brief(
        backend, brief_id=critic["id"], subagent_session_id="critic"
    )


@pytest.mark.skipif(os.name == "nt", reason="POSIX names are bytes")
def test_a_path_renders_as_text_whatever_it_holds() -> None:
    """The display form answers for every str: a UTF-8 name as it is, a name a
    directory walk gave with surrogate escapes as its bytes, and a surrogate no
    file system name gives as its escape."""
    assert display_path("code/é.py") == "code/é.py"
    assert display_path("code/bad\udcff.py") == "code/bad\\xff.py"
    assert display_path("code/\ud800.py") == "code/\\ud800.py"


# ---- residual cases land inflight, never completed ------------------------


def test_a_round_that_produced_no_files_still_has_the_target_completion(
    project_root: Path,
) -> None:
    """Zero file products is not zero products: the target completion is one per
    revision, so the gate has something to adjudicate. What the Critic's verdict
    on it then decides is covered in ``target-completion-verdict/``."""
    backend = _backend(project_root)
    target = backend.store.target_create(label="Nothing produced")
    brief = _brief(backend, target, role_set=AUTHOR, round_=0)
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id="author")
    comm_tools.write_report(
        backend, payload=_covering(backend, brief["id"]), subagent_session_id="author"
    )
    critic = _critic_brief(backend, target, round_=0)

    refused = comm_tools.write_report(
        backend, payload=_covering(backend, critic["id"]),
        subagent_session_id="critic",
    )

    assert "does not complete the target" in refused
    assert TARGET_COMPLETION_REF in refused
    assert _unapproved_files(backend, target) == []
    assert backend.unapproved_products(target["id"], CRITIC) == [
        TARGET_COMPLETION_REF
    ]
