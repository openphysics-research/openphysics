"""A product the process cannot read or reach.

A file that may not be read, or a code directory holding a member that cannot
be read, told apart or listed, hashes to the one constant ``unreadable`` and
neither raises: every reader of a hash — the status serve, the dispatch rows,
the completion gate, the Critic's worklist — answers. No verdict lands or
counts at that hash, and a verdict cast while the product could be read counts
again once it can be read at that content. The stat signature the memo and the
attention list key on tells a path that cannot be inspected from one that is
absent, and follows a change of mode.

Permission bits bind a POSIX process that is not root, so every case is
skipped elsewhere.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from openphysics.errors import ValidationError
from openphysics.store import ensure_project, product_hash

pytestmark = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="permission bits bind a POSIX process that is not root",
)

#: The constant, spelled out so the file reads on a tree that lacks it.
UNREADABLE = "unreadable"


def _tree(root: Path, files: dict[str, bytes]) -> Path:
    for relative, body in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    return root


def _code(tmp_path: Path) -> Path:
    return _tree(
        tmp_path / "code" / "x.0",
        {"a.py": b"print(1)\n", "lib/b.py": b"print(2)\n"},
    )


# --- the two hashes ------------------------------------------------------------


def test_a_file_that_cannot_be_read_or_reached_hashes_unreadable(
    tmp_path: Path, chmod
) -> None:
    secret = tmp_path / "secret.md"
    secret.write_text("x", encoding="utf-8")
    locked = _tree(tmp_path / "locked", {"inner.md": b"y"})
    chmod(secret, 0)
    chmod(locked, 0)

    assert product_hash.file_hash(secret) == UNREADABLE
    assert product_hash.file_hash(locked / "inner.md") == UNREADABLE
    with pytest.raises(PermissionError):
        product_hash.checked_file_hash(secret)


def test_a_code_directory_with_a_file_that_cannot_be_read_hashes_unreadable(
    tmp_path: Path, chmod
) -> None:
    code = _code(tmp_path)
    before = product_hash.directory_hash(code)
    chmod(code / "lib" / "b.py", 0)

    assert product_hash.directory_hash(code) == UNREADABLE

    os.chmod(code / "lib" / "b.py", 0o644)
    assert product_hash.directory_hash(code) == before


def test_a_code_directory_with_a_subdirectory_that_cannot_be_listed_hashes_unreadable(
    tmp_path: Path, chmod
) -> None:
    """Before, the subdirectory read as empty and the hash as an ordinary one."""
    code = _code(tmp_path)
    chmod(code / "lib", 0)

    assert product_hash.directory_hash(code) == UNREADABLE


def test_a_directory_product_under_a_parent_that_cannot_be_searched_hashes_unreadable(
    tmp_path: Path, chmod
) -> None:
    code = _code(tmp_path)
    chmod(code.parent, 0)

    assert product_hash.directory_hash(code) == UNREADABLE
    assert product_hash.unreadable_member("directory", code)[0] is None


def test_a_figures_directory_that_cannot_be_searched_leaves_the_hash(
    tmp_path: Path, chmod
) -> None:
    """An excluded directory is pruned before anything under it is listed."""
    code = _tree(_code(tmp_path), {"figures/plot.png": b"png"})
    before = product_hash.directory_hash(code)
    chmod(code / "figures", 0o600)

    assert product_hash.directory_hash(code) == before


def test_excluded_members_that_cannot_be_read_leave_the_hash_and_the_memo(
    tmp_path: Path, chmod
) -> None:
    """A guard: an unlistable ``output/`` subdirectory and an unreadable cache
    file were passed over before and are passed over now."""
    code = _tree(
        _code(tmp_path),
        {"output/run/result.txt": b"42", "__pycache__/a.cpython-312.pyc": b"junk"},
    )
    memo: dict = {}
    with product_hash.memoized_by_stat(memo):
        before = product_hash.product_hash("directory", code)
    keys = set(memo)
    chmod(code / "output" / "run", 0)
    chmod(code / "__pycache__" / "a.cpython-312.pyc", 0)

    assert product_hash.directory_hash(code) == before
    with product_hash.memoized_by_stat(memo):
        assert product_hash.product_hash("directory", code) == before
    assert set(memo) == keys


def test_a_directory_named_as_an_excluded_file_is_still_hashed(tmp_path: Path) -> None:
    """A guard: the two exclusion tests are kept apart, a file name's glob
    never pruning a directory."""
    code = _code(tmp_path)
    before = product_hash.directory_hash(code)
    _tree(code, {"x.pyc/inner.py": b"print(3)\n"})

    assert product_hash.directory_hash(code) != before


def test_the_walk_keeps_every_hash_over_links_and_special_files(tmp_path: Path) -> None:
    """A guard: links, a FIFO and a socket are passed over as before."""
    import socket

    code = _code(tmp_path)
    before = product_hash.directory_hash(code)
    (code / "link.py").symlink_to(code / "a.py")
    (code / "linkdir").symlink_to(code / "lib")
    os.mkfifo(code / "pipe")
    server = socket.socket(socket.AF_UNIX)
    try:
        server.bind(str(code / "sock"))
        assert product_hash.directory_hash(code) == before
    finally:
        server.close()


# --- the memo and the stat signature ---------------------------------------------


def test_a_mode_changed_and_changed_back_reads_its_first_hash_through_the_memo(
    tmp_path: Path, chmod
) -> None:
    path = tmp_path / "section.md"
    path.write_text("the argument", encoding="utf-8")
    memo: dict = {}
    with product_hash.memoized_by_stat(memo):
        first = product_hash.product_hash("file", path)

    chmod(path, 0)
    with product_hash.memoized_by_stat(memo):
        assert product_hash.product_hash("file", path) == UNREADABLE
    # An unreadable hash is not kept: the next read computes it again.
    assert UNREADABLE not in memo.values()

    os.chmod(path, 0o644)
    with product_hash.memoized_by_stat(memo):
        assert product_hash.product_hash("file", path) == first


def test_a_path_that_cannot_be_inspected_reads_apart_from_an_absent_one(
    tmp_path: Path, chmod
) -> None:
    locked = _tree(tmp_path / "locked", {"inner.md": b"y"})
    chmod(locked, 0)
    unreachable = product_hash.stat_signature("file", locked / "inner.md")
    os.chmod(locked, 0o755)
    (locked / "inner.md").unlink()

    assert unreachable != product_hash.stat_signature("file", locked / "inner.md")


def test_the_directory_signature_follows_a_change_of_mode(tmp_path: Path) -> None:
    code = _tree(
        tmp_path / "code" / "x.0",
        {"a.py": b"1", "b.py": b"2", "one/x.py": b"3", "two/x.py": b"4"},
    )
    (code / "empty").mkdir()
    os.chmod(code / "a.py", 0o644)
    os.chmod(code / "b.py", 0o600)
    signatures = [product_hash.stat_signature("directory", code)]

    # Two files whose modes are swapped.
    os.chmod(code / "a.py", 0o600)
    os.chmod(code / "b.py", 0o644)
    signatures.append(product_hash.stat_signature("directory", code))
    # Two files of one name in two directories, whose modes change together.
    os.chmod(code / "one" / "x.py", 0o600)
    os.chmod(code / "two" / "x.py", 0o600)
    signatures.append(product_hash.stat_signature("directory", code))
    # An empty subdirectory made unlistable.
    os.chmod(code / "empty", 0)
    try:
        signatures.append(product_hash.stat_signature("directory", code))
    finally:
        os.chmod(code / "empty", 0o755)

    assert len(set(signatures)) == len(signatures)


# --- no verdict lands or counts at the constant -----------------------------------


def _judged_file_target(store, root: Path) -> tuple[str, str]:
    """A target whose author report lists ``write-up/s.md`` and a Critic round
    0 that is open, ready for a verdict."""
    target = store.target_create(label="Unreadable")
    _tree(root, {"write-up/s.md": b"the argument"})
    brief = store.upsert_communication(
        kind="brief", role_set="writer", target_id=target["id"],
        revision=0, round=0, payload={"objective": "o"},
    )
    store.upsert_communication(
        kind="report", role_set="writer", target_id=target["id"], revision=0,
        round=0, brief_id=brief["id"],
        payload={
            "summary": "s",
            "artifacts": [{
                "kind": "file", "ref": "write-up/s.md",
                "hash": product_hash.file_hash(root / "write-up" / "s.md"),
            }],
        },
    )
    return target["id"], "write-up/s.md"


def _judge(store, target_id: str, ref: str, kind: str = "file", digest: str | None = None):
    return store.judge_product(
        product_kind=kind, product_ref=ref,
        hash=digest or product_hash.product_hash(kind, store.paths.root / ref),
        critic_role_set="writer-critic", verdict="NOISSUE", feedback="holds",
        round=0, target_id=target_id, revision=0,
    )


def _counts(store, target_id: str, ref: str) -> bool:
    (row,) = [
        row for row in store.open_file_product_approval_rows_for_target(
            target_id=target_id, critic_role_set="writer-critic",
            verdict_threshold="WARNING", revision=0,
        )
        if row["ref"] == ref
    ]
    return row["counts"]


def _close(store, target_id: str) -> None:
    report = store.upsert_communication(
        kind="report", role_set="writer-critic", target_id=target_id, revision=0,
        round=0, payload={"summary": "closed"},
    )
    store.close_round_judgments(
        critic_role_set="writer-critic", round=0, target_id=target_id,
        revision=0, report_id=report["id"],
    )


def test_a_verdict_on_a_file_that_cannot_be_read_is_refused(
    project_root: Path, chmod
) -> None:
    store = ensure_project(project_root)
    target_id, ref = _judged_file_target(store, project_root)
    chmod(project_root / ref, 0)

    with pytest.raises(ValidationError) as refusal:
        _judge(store, target_id, ref, digest=UNREADABLE)

    assert str(refusal.value) == (
        "write-up/s.md cannot be read (Permission denied), so no verdict can be "
        "recorded on it. Report it as a blocker."
    )


def test_a_verdict_on_a_directory_holding_a_member_that_cannot_be_read_names_it(
    project_root: Path, chmod
) -> None:
    store = ensure_project(project_root)
    target_id = store.target_create(label="Code")["id"]
    code = _code(project_root)
    chmod(code / "lib" / "b.py", 0)

    with pytest.raises(ValidationError) as refusal:
        _judge(store, target_id, "code/x.0", kind="directory", digest=UNREADABLE)

    assert str(refusal.value) == (
        "code/x.0 holds lib/b.py, which cannot be read (Permission denied), so no "
        "verdict can be recorded on it. Report it as a blocker."
    )


def test_a_verdict_cast_before_counts_again_once_the_file_can_be_read(
    project_root: Path, chmod
) -> None:
    store = ensure_project(project_root)
    target_id, ref = _judged_file_target(store, project_root)
    _judge(store, target_id, ref)
    _close(store, target_id)
    assert _counts(store, target_id, ref) is True

    chmod(project_root / ref, 0)
    assert _counts(store, target_id, ref) is False

    os.chmod(project_root / ref, 0o644)
    assert _counts(store, target_id, ref) is True


def test_a_directorys_verdict_counts_again_once_its_member_can_be_read(
    project_root: Path, chmod,
) -> None:
    store = ensure_project(project_root)
    target_id = store.target_create(label="Code")["id"]
    code = _code(project_root)
    ref = "code/x.0"
    _judge(store, target_id, ref, kind="directory")
    _close(store, target_id)
    assert _counts(store, target_id, ref)

    chmod(code / "lib" / "b.py", 0)
    assert not _counts(store, target_id, ref)

    (code / "lib" / "b.py").chmod(0o644)
    assert _counts(store, target_id, ref)


def test_a_standing_row_at_the_constant_does_not_count(
    project_root: Path, chmod
) -> None:
    """The row is the test's own: the tool refuses to write one."""
    store = ensure_project(project_root)
    target_id, ref = _judged_file_target(store, project_root)
    _judge(store, target_id, ref)
    _close(store, target_id)
    with store._write_transaction() as conn:
        conn.execute(
            "UPDATE product_judgments SET judged_hash = ? WHERE product_ref = ?",
            (UNREADABLE, ref),
        )
    chmod(project_root / ref, 0)

    assert _counts(store, target_id, ref) is False


# --- the Critic's worklist detail ---------------------------------------------------


def test_the_lapse_detail_names_a_member_that_cannot_be_read(
    project_root: Path, chmod
) -> None:
    """A directory product under a parent of mode 000: the detail answers and
    names each recorded member ``(unreadable)``."""
    store = ensure_project(project_root)
    target_id = store.target_create(label="Code")["id"]
    code = _code(project_root)
    brief = store.upsert_communication(
        kind="brief", role_set="coder", target_id=target_id, revision=0, round=0,
        payload={"objective": "o", "shared_directory": "code/x.0"},
    )
    store.upsert_communication(
        kind="report", role_set="coder", target_id=target_id, revision=0, round=0,
        brief_id=brief["id"],
        payload={
            "summary": "s",
            "artifacts": [{
                "kind": "file", "ref": "code/x.0/a.py",
                "hash": hashlib.sha256(b"print(1)\n").hexdigest(),
            }],
        },
    )
    chmod(code.parent, 0)

    detail = store.product_lapse_detail(
        target_id=target_id, critic_role_set="coder-critic", revision=0,
        ref="code/x.0", kind="directory", standing={"round": 0},
    )

    assert detail == ["code/x.0/a.py (unreadable)"]


# --- the target's completion while a product cannot be read ------------------------


def _completion_hash(store, target_id: str) -> str:
    from openphysics.store.product_judgments import Product

    return store.live_product_hash(Product(kind="target_completion", ref=target_id))


def _judge_completion(store, target_id: str, digest: str):
    return store.judge_product(
        product_kind="target_completion", product_ref=target_id, hash=digest,
        critic_role_set="writer-critic", verdict="NOISSUE", feedback="met",
        round=0, target_id=target_id, revision=0,
    )


def _completion_counts(store, target_id: str) -> bool:
    (row,) = [
        row for row in store.open_product_approval_rows_for_target(
            target_id=target_id, critic_role_set="writer-critic",
            verdict_threshold="WARNING", revision=0,
        )
        if row["kind"] == "target_completion"
    ]
    return row["counts"]


def _rows_of(store, kind: str) -> int:
    with store._connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM product_judgments WHERE product_kind = ?", (kind,)
        ).fetchone()[0]


def test_a_verdict_on_the_completion_is_refused_while_a_product_cannot_be_read(
    project_root: Path, chmod
) -> None:
    store = ensure_project(project_root)
    target_id, ref = _judged_file_target(store, project_root)
    chmod(project_root / ref, 0)

    with pytest.raises(ValidationError) as refusal:
        _judge_completion(store, target_id, _completion_hash(store, target_id))

    assert str(refusal.value) == (
        "write-up/s.md cannot be read (Permission denied), so the target's "
        "completion cannot be judged. Report it as a blocker."
    )
    assert _rows_of(store, "target_completion") == 0


def test_a_completion_verdict_cast_before_counts_again_once_the_product_can_be_read(
    project_root: Path, chmod
) -> None:
    """A verdict cast while the product was locked would be the Critic's latest
    and hide the one cast while everything could be read; it is refused, so the
    earlier verdict counts again once the product can be read."""
    store = ensure_project(project_root)
    target_id, ref = _judged_file_target(store, project_root)
    _judge(store, target_id, ref)
    _judge_completion(store, target_id, _completion_hash(store, target_id))
    _close(store, target_id)
    assert _completion_counts(store, target_id) is True

    chmod(project_root / ref, 0)
    assert _completion_counts(store, target_id) is False
    with pytest.raises(ValidationError):
        _judge_completion(store, target_id, _completion_hash(store, target_id))

    os.chmod(project_root / ref, 0o644)
    assert _completion_counts(store, target_id) is True


def test_a_refused_verdict_on_what_cannot_be_read_is_no_failed_write(
    project_root: Path, chmod
) -> None:
    from openphysics.logging import read_log_records

    store = ensure_project(project_root)
    target_id, ref = _judged_file_target(store, project_root)
    chmod(project_root / ref, 0)

    with pytest.raises(ValidationError):
        _judge(store, target_id, ref, digest=UNREADABLE)

    assert [
        record for record in read_log_records(store.paths)
        if record["event"] == "store_write_failed"
    ] == []


# --- a notebook nested past the parser's depth --------------------------------------


def test_a_notebook_nested_past_the_parsers_depth_is_hashed_as_it_is(
    tmp_path: Path,
) -> None:
    raw = b"[" * 20000 + b"]" * 20000
    code = _tree(tmp_path / "code" / "x.0", {"deep.ipynb": raw})

    assert product_hash.file_hash(code / "deep.ipynb") == hashlib.sha256(raw).hexdigest()
    assert product_hash.directory_hash(code) not in (UNREADABLE, product_hash.DELETED)
