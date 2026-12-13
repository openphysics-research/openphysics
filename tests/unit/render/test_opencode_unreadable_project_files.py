"""Project files the OpenCode readiness pass and compose read but cannot hold.

A sibling ``.opencode/opencode.jsonc`` that is not UTF-8, or whose parse raises
for an integer past the parser's digit limit or a nesting past its depth, and a
staging copy of the root guidance that is not UTF-8: on both majors the
readiness pass answers with every row and the compose completes. The sibling
row is the one that says the file could not be read; the staging copy is read
as absent and rewritten by the compose.
"""

from __future__ import annotations

import copy
import os
from pathlib import Path

import pytest

from openphysics.adapters import regenerate
from openphysics.project import DEFAULT_CONFIG
from openphysics.providers.opencode import probe
from openphysics.providers.opencode import readiness as v1_readiness
from openphysics.providers.opencode.v2 import readiness as v2_readiness
from openphysics.providers.opencode_paths import project_opencode_config_jsonc_path
from openphysics.providers.root_guidance import extract_managed_guidance


_VERSIONS = {1: (1, 18, 26), 2: (2, 1, 2)}
_READINESS = {1: v1_readiness, 2: v2_readiness}
_LATIN_1 = "{\n  // café ÿ\n  \"theme\": \"dark\"\n}\n".encode("latin-1")
_DEEP = 200_000


def _compose(project: Path):
    config = copy.deepcopy(DEFAULT_CONFIG)
    staff = [member for member in config["staff"] if member.get("slot") == "main"]
    return regenerate(
        project, staff=staff, capabilities=config["capabilities"], harnesses=("opencode",)
    )


def _rows(project: Path, home: Path, major: int) -> dict:
    rows = _READINESS[major].readiness_checks(
        project, provider_name="opencode", env={"HOME": str(home), "PATH": ""}
    )
    return {row.id: row for row in rows}


def _sibling_bytes(kind: str) -> bytes:
    if kind == "latin-1":
        return _LATIN_1
    if kind == "long-integer":
        return ('{"theme": ' + "7" * 5000 + "}").encode("ascii")
    return ('{"theme": ' + "[" * _DEEP + "]" * _DEEP + "}").encode("ascii")


@pytest.mark.parametrize("major", [1, 2])
@pytest.mark.parametrize("kind", ["latin-1", "long-integer", "deep-nesting"])
def test_a_sibling_that_cannot_be_held_is_the_row_that_says_so(
    tmp_path: Path, major: int, kind: str
) -> None:
    probe.seed_version_memo(None, _VERSIONS[major])
    project = tmp_path / "project"
    home = tmp_path / "home"
    (project / ".openphysics").mkdir(parents=True)
    home.mkdir()
    _compose(project)
    jsonc = project_opencode_config_jsonc_path(project)
    jsonc.write_bytes(_sibling_bytes(kind))

    rows = _rows(project, home, major)

    row = rows["opencode_config_jsonc"]
    assert row.status == "unknown"
    assert row.message.startswith(f"{jsonc} exists but could not be read (")
    assert row.message.endswith(
        "), so whether it redefines a key the adapter wrote is unverified. It "
        "merges after opencode.json, so its scalars win."
    )
    assert "opencode_config_jsonc_plugins" not in rows
    for row_id in ("opencode_binary", "opencode_config", "opencode_plugin", "opencode_database"):
        assert row_id in rows
    assert rows["opencode_plugin"].status == "ready", rows["opencode_plugin"].message
    assert _compose(project).ok
    assert jsonc.read_bytes() == _sibling_bytes(kind)


@pytest.mark.parametrize("major", [1, 2])
def test_a_latin_1_staging_copy_is_read_as_absent_by_the_pass_and_the_compose(
    tmp_path: Path, major: int
) -> None:
    probe.seed_version_memo(None, _VERSIONS[major])
    project = tmp_path / "project"
    home = tmp_path / "home"
    (project / ".openphysics").mkdir(parents=True)
    home.mkdir()
    _compose(project)
    staging = project / ".openphysics" / "generated" / "opencode" / "root_guidance.md"
    staging.write_bytes("# Règles\n\nUnités SI.\n".encode("latin-1"))

    rows = _rows(project, home, major)
    assert rows["opencode_root_guidance"].status == "unknown"

    result = _compose(project)

    assert result.ok
    target = next(
        t for t in result.per_harness["opencode"].targets if t.target_id == "opencode.root_guidance"
    )
    assert target.write_policy == "merge"
    agents = (project / "AGENTS.md").read_text(encoding="utf-8")
    assert extract_managed_guidance(agents).strip() == staging.read_text(encoding="utf-8").strip()
    assert _rows(project, home, major)["opencode_root_guidance"].status == "ready"


@pytest.mark.parametrize("major", [1, 2])
def test_a_dismissal_record_nested_too_deep_reads_as_no_dismissals(
    tmp_path: Path, major: int
) -> None:
    probe.seed_version_memo(None, _VERSIONS[major])
    project = tmp_path / "project"
    home = tmp_path / "home"
    (project / ".openphysics").mkdir(parents=True)
    home.mkdir()
    _compose(project)
    record = v1_readiness.dismissals_path(project)
    record.write_text('{"opencode": ' + "[" * _DEEP + "]" * _DEEP + "}", encoding="utf-8")

    rows = _rows(project, home, major)

    assert "opencode_binary" in rows and "opencode_config" in rows
    assert v1_readiness.load_dismissals(project, provider_name="opencode") == {}
    result = _READINESS[major].run_setup_action(
        "dismiss_coexistence_findings",
        project,
        provider_name="opencode",
        env={"HOME": str(home), "PATH": ""},
    )
    assert result.metadata["dismissed"] == []


@pytest.mark.skipif(
    os.name != "posix" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="POSIX permissions",
)
@pytest.mark.parametrize("major", [1, 2])
def test_the_registration_readers_answer_for_an_opencode_they_cannot_search(
    tmp_path: Path, major: int
) -> None:
    from openphysics.providers.opencode import hooks_settings as v1_hooks
    from openphysics.providers.opencode.v2 import hooks_settings as v2_hooks

    hooks = {1: v1_hooks, 2: v2_hooks}[major]
    probe.seed_version_memo(None, _VERSIONS[major])
    project = tmp_path / "project"
    (project / ".openphysics").mkdir(parents=True)
    _compose(project)
    locked = project / ".opencode"
    locked.chmod(0o000)
    try:
        registration = hooks.plugin_registration(project)
        registered = hooks.plugin_registered(project)
        surface = hooks.hook_firing_surface(project)
    finally:
        locked.chmod(0o755)
    assert registration.entry_present is False
    assert registered is False and surface.registered is False
