"""``openphysics literature …`` takes ``--project-root`` in either position.

Every other command group accepts the flag after its subcommand; `literature`
took it only at the top level, so `openphysics literature list --project-root
<P>` failed with "unrecognized arguments".
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.cli import _build_parser


LEAVES = (
    ("list",),
    ("show", "Smith:2026abc"),
    ("register", "Smith:2026abc", "--relevance", "core"),
    ("fetch", "Smith:2026abc"),
    ("check",),
    ("check-citations",),
)


@pytest.mark.parametrize("leaf", LEAVES, ids=[leaf[0] for leaf in LEAVES])
def test_every_leaf_takes_the_flag_after_the_subcommand(leaf: tuple[str, ...]) -> None:
    args = _build_parser().parse_args(
        ["literature", *leaf, "--project-root", "/tmp/elsewhere"]
    )

    assert args.literature_project_root == "/tmp/elsewhere"


def test_the_top_level_position_still_parses() -> None:
    args = _build_parser().parse_args(
        ["--project-root", "/tmp/elsewhere", "literature", "list"]
    )

    assert args.project_root == "/tmp/elsewhere"
    assert args.literature_project_root is None


def test_the_group_flag_wins_and_neither_leaves_the_root_unresolved(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`_run_literature` prefers the group's own value; with neither set it
    passes nothing, so the service walks up to the enclosing project rather
    than pinning the process's working directory."""
    from openphysics import cli

    seen: list[object] = []

    class _Service:
        def __init__(self, root: object) -> None:
            seen.append(root)
            self.store = object()
            self.paths = object()

    monkeypatch.setattr(cli, "BackendService", _Service)
    monkeypatch.setattr(cli, "LiteratureCatalog", lambda store, paths: object())
    parser = _build_parser()

    for argv, expected in (
        (["literature", "check", "--project-root", "/tmp/group"], "/tmp/group"),
        (["--project-root", "/tmp/top", "literature", "check"], "/tmp/top"),
        (["--project-root", "/tmp/top", "literature", "check",
          "--project-root", "/tmp/group"], "/tmp/group"),
        (["literature", "check"], None),
    ):
        seen.clear()
        # The command itself fails on the stub catalog; only the root matters.
        try:
            cli._run_literature(parser.parse_args(argv))
        except Exception:
            pass
        assert seen == [expected], argv
