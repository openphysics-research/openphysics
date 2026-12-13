"""What a lapsed directory's `changed since` can honestly say.

The reference manifest is the union of the `kind: file` entries over the
revision's product-carrying reports, each with the hash it was recorded at. A
report written before the entry carried a hash records the path and nothing to
compare it to — and the diff then called every file on disk `unrecorded`, which
is a claim about the record that is not true. The manifest reports that case
instead.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.store import ensure_project


CODE_DIR = "code/graviton-factor.0"


def _target(store):
    return store.target_create(label="Graviton factor", deliverables=["the code"])


def _report(store, target, entries, *, round=0):
    store.upsert_communication(
        kind="report",
        role_set="coder",
        target_id=target["id"],
        revision=target["revision"],
        round=round,
        payload={"summary": "round done", "carries_products": True,
                 "artifacts": entries},
    )


def _files(project_root: Path, **bodies: str) -> None:
    for name, body in bodies.items():
        path = project_root / CODE_DIR / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")


def _detail(store, target) -> list[str]:
    with store._connect() as conn:
        return store._directory_lapse_detail(
            conn,
            target_id=target["id"],
            revision=target["revision"],
            ref=CODE_DIR,
            max_round=0,
        )


def test_a_manifest_with_no_hashes_says_so_rather_than_calling_everything_unrecorded(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    target = _target(store)
    _files(project_root, solver="print(1)", helper="print(2)")
    _report(store, target, [
        {"kind": "file", "ref": f"{CODE_DIR}/solver"},
        {"kind": "file", "ref": f"{CODE_DIR}/helper"},
    ])

    assert _detail(store, target) == ["manifest predates the hash record"]


def test_no_entries_at_all_still_reads_as_unrecorded(project_root: Path) -> None:
    """A preserved-mtime land is the scan's disclosed miss: the record holds
    nothing for the file, which is exactly what `unrecorded` says."""
    store = ensure_project(project_root)
    target = _target(store)
    _files(project_root, landed="print(1)")
    _report(store, target, [])

    assert _detail(store, target) == [f"{CODE_DIR}/landed (unrecorded)"]


def test_a_hashed_manifest_diffs_as_before(project_root: Path) -> None:
    from openphysics.store import product_hash

    store = ensure_project(project_root)
    target = _target(store)
    _files(project_root, solver="print(1)")
    digest = product_hash.file_hash(project_root / CODE_DIR / "solver")
    _report(store, target, [
        {"kind": "file", "ref": f"{CODE_DIR}/solver", "hash": digest},
    ])
    assert _detail(store, target) == []

    _files(project_root, solver="print(2)")
    assert _detail(store, target) == [f"{CODE_DIR}/solver"]
