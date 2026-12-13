"""The regeneration's hash of what each harness's adapter wrote, through the
harness-file module.

Only a target the adapter wrote (`overwrite`, `merge`) is hashed. Its
destination, where it is absent, no regular file or larger than 16 MiB, is
passed over as an absent one, and nothing waits on a pipe or reads a device or
a large file through; one the system refuses to read back, or cannot inspect,
is named as an unreadable adapter output. A `manual` or `unavailable` target's
destination is the file the adapter left as it stood: it is not hashed, not
listed among the written files, and fails no harness, whatever is there.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from hostile_files import (
    HOSTILE,
    ROOT,
    link_into,
    locked,
    needs_posix,
    needs_unsearchable,
    over_bound,
    returns_within,
)
from openphysics.adapters import generate as gen
from openphysics.providers.base import RenderTarget
from read_spies import Reads, count_opens, counting_reads

needs_unreadable = pytest.mark.skipif(
    os.name != "posix" or ROOT, reason="needs a file the user cannot read"
)


def _target(destination: Path, policy: str) -> RenderTarget:
    return RenderTarget(
        target_id=f"t.{destination.name}",
        artifact_kind="skill_file",
        bundle_id=None,
        role_target=None,
        destination=str(destination),
        format="markdown",
        write_policy=policy,  # type: ignore[arg-type]
        content_hash=None,
        visibility_status="exact",
    )


def _regenerate(
    monkeypatch: pytest.MonkeyPatch,
    root: Path,
    destinations: list[Path],
    policy: str = "overwrite",
) -> gen.HarnessAdapterResult:
    monkeypatch.setitem(
        gen._RENDERERS,
        "codex",
        lambda *_args: [_target(path, policy) for path in destinations],
    )
    composition = SimpleNamespace(
        bundles=(),
        role_summaries=SimpleNamespace(summaries={}, delegation_summaries={}),
    )
    return returns_within(
        10,
        lambda: gen.regenerate_for_harness(
            "codex", composition=composition, project_root=root  # type: ignore[arg-type]
        ),
    )


def _loop(path: Path) -> Path:
    partner = path.with_name(path.name + ".partner")
    path.symlink_to(partner)
    partner.symlink_to(path)
    return path


def _unreadable(path: Path) -> Path:
    path.write_text("content\n", encoding="utf-8")
    path.chmod(0)
    return path


@pytest.mark.parametrize("policy", ["overwrite", "merge"])
def test_a_written_regular_destination_is_hashed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, policy: str
) -> None:
    path = tmp_path / "file.md"
    path.write_bytes(b"content")
    result = _regenerate(monkeypatch, tmp_path, [path, tmp_path / "absent", tmp_path], policy)
    assert result.written_files == {str(path): hashlib.sha256(b"content").hexdigest()}
    assert result.diagnostics == []


@needs_posix
@pytest.mark.parametrize("kind", sorted(HOSTILE))
def test_a_written_destination_that_is_no_regular_file_or_over_the_bound_is_passed_over(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    path = HOSTILE[kind](tmp_path / "destination.md")
    result = _regenerate(monkeypatch, tmp_path, [path])
    assert result.written_files == {}
    assert result.diagnostics == []


def test_a_written_destination_over_the_bound_is_not_read_through(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = over_bound(tmp_path / "big.md")
    reads = counting_reads(monkeypatch, path)
    result = _regenerate(monkeypatch, tmp_path, [path])
    assert result.written_files == {}
    assert reads.total == 0


@needs_unsearchable
def test_a_written_destination_that_cannot_be_inspected_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    link = link_into(tmp_path / "AGENTS.md", tmp_path / "elsewhere")
    with locked(tmp_path / "elsewhere"):
        result = _regenerate(monkeypatch, tmp_path, [link], "merge")
    assert result.written_files == {}
    assert result.diagnostics == [
        f"unreadable adapter output {link}: [Errno 13] Permission denied: '{link}'"
    ]


@needs_unreadable
def test_a_written_destination_that_cannot_be_read_back_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _unreadable(tmp_path / "CLAUDE.md")
    try:
        result = _regenerate(monkeypatch, tmp_path, [path], "merge")
    finally:
        path.chmod(0o644)
    assert result.written_files == {}
    assert result.diagnostics == [
        f"unreadable adapter output {path}: [Errno 13] Permission denied: '{path}'"
    ]


def _manual_destination(tmp_path: Path, kind: str) -> Path:
    path = tmp_path / "AGENTS.md"
    if kind == "unreadable":
        return _unreadable(path)
    if kind == "uninspectable":
        return link_into(path, tmp_path / "elsewhere")
    if kind == "loop":
        return _loop(path)
    if kind == "directory":
        path.mkdir()
        return path
    if kind == "regular":
        path.write_text("content\n", encoding="utf-8")
        return path
    return HOSTILE[kind](path)


@needs_unsearchable
@pytest.mark.parametrize("policy", ["manual", "unavailable"])
@pytest.mark.parametrize(
    "kind", ["unreadable", "uninspectable", "loop", "directory", "fifo", "regular"]
)
def test_a_target_the_adapter_did_not_write_is_not_hashed_and_fails_no_harness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, policy: str, kind: str
) -> None:
    path = _manual_destination(tmp_path, kind)
    reads = Reads()
    count_opens(monkeypatch, path, reads)
    try:
        if kind == "uninspectable":
            with locked(tmp_path / "elsewhere"):
                result = _regenerate(monkeypatch, tmp_path, [path], policy)
        else:
            result = _regenerate(monkeypatch, tmp_path, [path], policy)
    finally:
        if kind == "unreadable":
            path.chmod(0o644)
    assert result.written_files == {}
    assert result.diagnostics == []
    assert reads.opens == 0
