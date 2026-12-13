"""The CLI ``adapters`` path renders every harness with its own skill prefix.

``openphysics adapters`` regenerates every harness from one compose-state
snapshot, which the service took under the configured provider and which
therefore carries that provider's ``state.skill_prefix``. Each harness's text
must spell its own: Claude Code ``/``, Codex ``$``, OpenCode ``/`` on OpenCode 1
and ``@`` on OpenCode 2 — the prefix of the class the version memo selects, which
the one-shot process resolves once before composing.
"""

from __future__ import annotations

import copy
from pathlib import Path

import pytest

from openphysics.adapters import regenerate
from openphysics.project import DEFAULT_CONFIG
from openphysics.providers.opencode import probe
from openphysics.skills import ComposeState


HARNESSES = ("claude_code", "codex", "opencode")

#: Where each harness's wizard guide lands, relative to the project root.
WIZARD_SKILL = {
    "claude_code": Path(".claude/skills/openphysics-wizard/SKILL.md"),
    "codex": Path(".codex/skills/openphysics-wizard/SKILL.md"),
    "opencode": Path(".opencode/skill/openphysics-wizard/SKILL.md"),
}


def _staff() -> tuple[list[dict], dict]:
    config = copy.deepcopy(DEFAULT_CONFIG)
    return config["staff"], config["capabilities"]


@pytest.mark.parametrize(
    ("major", "opencode_prefix"), [(1, "/"), (2, "@")]
)
@pytest.mark.parametrize(
    ("active", "active_prefix"), [("codex", "$"), ("opencode", "@"), ("claude_code", "/")]
)
def test_every_harness_renders_its_own_prefix_from_one_snapshot(
    tmp_path: Path,
    opencode_stub,
    major: int,
    opencode_prefix: str,
    active: str,
    active_prefix: str,
) -> None:
    probe.reset_version_memo()
    stub = opencode_stub(major, seed=False)
    snapshot = ComposeState(
        state={"state.harness": active, "state.skill_prefix": active_prefix}
    )
    staff, capabilities = _staff()

    result = regenerate(
        tmp_path,
        staff=staff,
        capabilities=capabilities,
        harnesses=HARNESSES,
        compose_state=snapshot,
    )

    assert result.ok
    # Resolved once, before composing; the render read the warm memo.
    assert stub.calls == [probe.VERSION_ARGS]
    expected = {"claude_code": "/", "codex": "$", "opencode": opencode_prefix}
    for harness, prefix in expected.items():
        text = (tmp_path / WIZARD_SKILL[harness]).read_text(encoding="utf-8")
        assert f"Invoke `{prefix}openphysics-assistant` first" in text, harness
        for other in {"/", "$", "@"} - {prefix}:
            assert f"`{other}openphysics-assistant`" not in text, (harness, other)


def test_a_regenerate_without_opencode_asks_no_version(
    tmp_path: Path, opencode_stub
) -> None:
    probe.reset_version_memo()
    stub = opencode_stub(2, seed=False)
    staff, capabilities = _staff()
    regenerate(
        tmp_path,
        staff=staff,
        capabilities=capabilities,
        harnesses=("claude_code", "codex"),
        compose_state=ComposeState(state={"state.harness": "opencode"}),
    )
    assert stub.calls == []


def test_the_idempotence_check_resolves_against_the_project_root(
    tmp_path: Path, monkeypatch
) -> None:
    """``openphysics adapters --check`` composes through the same function, so it
    hands the project root over too: the resolver's authoring-mode skip is
    decided by it, and the source checkout spawns nothing."""
    from openphysics.adapters import check_idempotent
    from openphysics.providers.opencode import OpenCodeAdapter

    roots: list[object] = []
    monkeypatch.setattr(
        OpenCodeAdapter,
        "resolve_harness_version",
        lambda self, project_root=None: roots.append(project_root) or 1,
    )
    staff, capabilities = _staff()
    check_idempotent(
        tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",)
    )
    assert roots and roots[0] == tmp_path
