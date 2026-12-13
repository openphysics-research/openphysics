"""The OpenCode 2 implementation of the registered OpenCode provider.

The registered class constructs it when the installed major is 2; it is an
``OpenCodeAdapter`` in every respect the service and the registry read, with
the OpenCode 2 forms behind the class-level seams.
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path

import pytest

from openphysics.adapters import regenerate
from openphysics.project import DEFAULT_CONFIG
from openphysics.providers.opencode import OpenCodeAdapter
from openphysics.providers.opencode.config import rendered_major
from openphysics.providers.opencode.v2.adapter import OpenCode2Adapter
from openphysics.providers.registry import provider_adapter_classes


pytestmark = pytest.mark.opencode_major(2)


def _staff() -> tuple[list[dict], dict]:
    config = copy.deepcopy(DEFAULT_CONFIG)
    return config["staff"], config["capabilities"]


def test_the_registered_class_builds_the_opencode_2_implementation() -> None:
    adapter = provider_adapter_classes()["opencode"]()
    assert type(adapter) is OpenCode2Adapter
    assert isinstance(adapter, OpenCodeAdapter)
    assert adapter.provider_name == "opencode"
    # Class-level reads of the registered class stay the OpenCode 1 values.
    assert provider_adapter_classes()["opencode"].skill_command_prefix == "/"


def test_the_instance_prefix_is_the_mention() -> None:
    adapter = OpenCodeAdapter()
    assert adapter.skill_command_prefix == "@"
    capabilities = adapter.capabilities()
    assert capabilities.skill_command_prefix == "@"
    assert capabilities.harness_major == 2
    assert capabilities.harness_version == "2.1.2"


def test_render_touches_only_the_root_file_opencode_reads(tmp_path: Path) -> None:
    """OpenCode 2 reads ``AGENTS.md`` only: the block goes there, created, and a
    ``CLAUDE.md`` of the user's own is left alone."""
    from openphysics.providers.root_guidance import MANAGED_GUIDANCE_HEADER

    (tmp_path / "CLAUDE.md").write_text("# theirs\n", encoding="utf-8")
    staff, capabilities = _staff()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",))

    assert (tmp_path / "CLAUDE.md").read_text(encoding="utf-8") == "# theirs\n"
    assert MANAGED_GUIDANCE_HEADER in (tmp_path / "AGENTS.md").read_text(encoding="utf-8")


def test_render_writes_the_opencode_2_config_form(tmp_path: Path) -> None:
    staff, capabilities = _staff()
    result = regenerate(
        tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",)
    )
    written = json.loads(
        (tmp_path / ".opencode" / "opencode.json").read_text(encoding="utf-8")
    )
    assert rendered_major(written) == 2
    config_target = next(
        t for t in result.per_harness["opencode"].targets
        if t.target_id == "opencode.project_config"
    )
    assert config_target.write_policy == "merge"
    assert config_target.compatibility_notes[:2] == [
        "mcp.servers.openphysics launches this project's own server with an "
        "explicit --project-root, Code Mode off, and an explicit execution timeout "
        "(300000 ms); without it each call falls to OpenCode 2's own 12-hour "
        "default.",
        "The plugins entry points at the plugin directory inside the installed "
        "OpenPhysics package, so the project carries no OpenPhysics JavaScript and "
        "OpenCode applies no approval gate to it.",
    ]


def test_readiness_rows_are_well_formed(tmp_path: Path) -> None:
    rows = OpenCodeAdapter().readiness_checks(tmp_path)
    assert rows
    for row in rows:
        assert row.id and row.label and row.message
        assert row.status in {"ready", "warning", "blocking", "unknown"}


def test_the_setup_actions_are_the_same_on_both_majors() -> None:
    assert {action.id for action in OpenCodeAdapter().setup_actions()} == {
        "opencode.configure",
        "opencode.dismiss_coexistence_findings",
    }
    assert OpenCodeAdapter().initial_setup_action_ids() == ("opencode.configure",)


@pytest.mark.skipif(
    os.name != "posix" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="POSIX permissions",
)
@pytest.mark.parametrize("major", [1, 2])
def test_a_config_file_the_daemon_may_not_write_is_a_manual_target(
    tmp_path: Path, major: int
) -> None:
    from openphysics.providers.opencode import probe
    from openphysics.providers.opencode_paths import project_opencode_config_path

    probe.seed_version_memo(None, {1: (1, 18, 26), 2: (2, 1, 2)}[major])
    path = project_opencode_config_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text('{"theirs": true}\n', encoding="utf-8")
    path.chmod(0o444)
    staff, capabilities = _staff()
    try:
        result = regenerate(
            tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",)
        )
    finally:
        path.chmod(0o644)
    target = next(
        t for t in result.per_harness["opencode"].targets
        if t.target_id == "opencode.project_config"
    )
    assert target.write_policy == "manual"
    assert path.read_text(encoding="utf-8") == '{"theirs": true}\n'
