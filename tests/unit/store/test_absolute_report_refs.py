"""A report's absolute `kind: file` ref names the product under the project root.

`comm.write_report` stores refs project-relative, but a report written by a
release that stored the ref the hook recorded holds an absolute path — Claude
Code passes one for Write and Edit — and carries neither `carries_products`
nor a per-entry hash. Every reader of the product set reads such a ref as its
path relative to the root: membership, the gate's rows, the target-completion
hash, a code directory's lapse detail and the write-up claim check.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from openphysics.store import OpenPhysicsStore, ensure_project


CODE_DIR = "code/slug"


def _files(project_root: Path) -> None:
    for relative, body in (
        ("write-up/intro.tex", "absolute"),
        ("write-up/relative.tex", "relative"),
        (f"{CODE_DIR}/a.py", "x = 1\n"),
    ):
        path = project_root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")


def _older_report(store: OpenPhysicsStore, target: dict, refs: list[str]) -> None:
    """An author report in the older shape: absolute refs, no flag, no hash."""
    store.upsert_communication(
        kind="report",
        role_set="writer",
        target_id=target["id"],
        revision=target["revision"],
        round=1,
        payload={
            "summary": "round done",
            "artifacts": [{"kind": "file", "ref": ref} for ref in refs],
        },
    )


def _completion_hash(store: OpenPhysicsStore, target: dict) -> str | None:
    with store._connect() as conn:
        return store._target_completion_hash_in_conn(
            conn, target_id=target["id"], revision=target["revision"]
        )


def _written_under(project_root: Path) -> tuple[OpenPhysicsStore, dict]:
    store = ensure_project(project_root)
    target = store.target_create(label="Writer target")
    _files(project_root)
    real = project_root.resolve()
    _older_report(
        store,
        target,
        [
            str(real / "write-up/intro.tex"),
            "write-up/relative.tex",
            str(real / CODE_DIR / "a.py"),
        ],
    )
    return store, target


def test_an_absolute_ref_under_the_root_is_the_product_it_names(
    project_root: Path,
) -> None:
    store, target = _written_under(project_root)

    assert store.product_refs_for_target(
        target_id=target["id"], revision=target["revision"]
    ) == [
        ("directory", CODE_DIR),
        ("file", "write-up/intro.tex"),
        ("file", "write-up/relative.tex"),
    ]
    rows = store.open_file_product_approval_rows_for_target(
        target_id=target["id"],
        critic_role_set="writer-critic",
        verdict_threshold="WARNING",
        revision=target["revision"],
    )
    assert sorted(row["ref"] for row in rows) == [
        CODE_DIR,
        "write-up/intro.tex",
        "write-up/relative.tex",
    ]


def test_an_edit_to_an_absolute_ref_section_moves_the_target_completion(
    project_root: Path,
) -> None:
    store, target = _written_under(project_root)
    before = _completion_hash(store, target)

    (project_root / "write-up/intro.tex").write_text("absolute, edited", encoding="utf-8")

    assert _completion_hash(store, target) != before


def test_a_code_directory_recorded_by_absolute_refs_predates_the_hash_record(
    project_root: Path,
) -> None:
    store, target = _written_under(project_root)

    with store._connect() as conn:
        detail = store._directory_lapse_detail(
            conn,
            target_id=target["id"],
            revision=target["revision"],
            ref=CODE_DIR,
            max_round=1,
        )
    assert detail == ["manifest predates the hash record"]


def test_an_absolute_ref_claims_its_section_from_another_target(
    project_root: Path,
) -> None:
    store, _ = _written_under(project_root)
    other = store.target_create(label="Another writer target")

    assert store.file_ref_claimed_elsewhere(
        ref="write-up/intro.tex", target_id=other["id"]
    )


def test_an_absolute_ref_outside_the_root_names_no_product(
    project_root: Path, tmp_path: Path
) -> None:
    store = ensure_project(project_root)
    target = store.target_create(label="Writer target")
    outside = tmp_path / "elsewhere" / "write-up" / "stray.tex"
    outside.parent.mkdir(parents=True)
    outside.write_text("not this project's", encoding="utf-8")
    _older_report(store, target, [str(outside)])

    assert store.product_refs_for_target(
        target_id=target["id"], revision=target["revision"]
    ) == []


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink semantics")
def test_the_reading_survives_a_symlinked_project_root(
    project_root: Path, tmp_path: Path
) -> None:
    """A report recorded under the real path reads the same through a link to
    the root, and one recorded through the link reads the same at the real path."""
    ensure_project(project_root)
    link = tmp_path / "linked-root"
    link.symlink_to(project_root, target_is_directory=True)
    through_link = ensure_project(link)
    target = through_link.target_create(label="Writer target")
    _files(project_root)
    _older_report(
        through_link,
        target,
        [str(project_root.resolve() / "write-up/intro.tex"), str(link / "write-up/relative.tex")],
    )

    for store in (through_link, ensure_project(project_root)):
        assert store.product_refs_for_target(
            target_id=target["id"], revision=target["revision"]
        ) == [("file", "write-up/intro.tex"), ("file", "write-up/relative.tex")]
