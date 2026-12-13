"""An ``OPENPHYSICS_OPENCODE_PATH`` that names no binary OpenPhysics can run.

While the variable is set the lookup consults nothing else, so the binary row
names the variable and its value rather than ``PATH``, and the rows that carry
the binary row's remedy — the session database row, and the version row in
its mismatch state — carry the override's. An empty variable is read as unset:
that is the genuine "not on PATH" state.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from openphysics.providers.opencode import config as v1_config
from openphysics.providers.opencode import hooks_settings as v1_hooks
from openphysics.providers.opencode import probe
from openphysics.providers.opencode import readiness as v1_readiness
from openphysics.providers.opencode.v2 import config as v2_config
from openphysics.providers.opencode.v2 import hooks_settings as v2_hooks
from openphysics.providers.opencode.v2 import readiness as v2_readiness
from openphysics.providers.opencode_paths import (
    project_opencode_config_path,
    resolve_opencode_paths,
)
from openphysics.providers.root_guidance import render_managed_guidance


_VERSIONS = {1: (1, 18, 26), 2: (2, 1, 2)}
_READINESS = {1: v1_readiness, 2: v2_readiness}
_COMMAND = ["python", "-m", "openphysics.mcp.server"]

_OVERRIDE_REMEDY = (
    "Point OPENPHYSICS_OPENCODE_PATH at the binary you run, or unset it to use "
    "the one on PATH."
)
_MISSING_REMEDY = (
    "Install OpenCode, or set OPENPHYSICS_OPENCODE_PATH to the binary you run."
)


def _override_message(value: str, major: int) -> str:
    return (
        f"OPENPHYSICS_OPENCODE_PATH is set to {value}, which is not an OpenCode "
        "binary OpenPhysics can run, so its version, the session database it "
        "opens, and the plugin it loads cannot be confirmed. Composed artifacts "
        f"are still written, in the OpenCode {major} forms."
    )


def _form(major: int) -> dict[str, object]:
    """A configuration carrying OpenCode ``major``'s complete form."""
    if major == 1:
        return {
            "mcp": {v1_config.MCP_SERVER_KEY: v1_config.openphysics_mcp_entry(command=_COMMAND)},
            "plugin": [v1_hooks.plugin_spec()],
        }
    return {
        "mcp": {"servers": {v2_config.MCP_SERVER_KEY: v2_config.openphysics_mcp_entry(command=_COMMAND)}},
        "plugins": [v2_hooks.plugin_spec()],
    }


def _project(tmp_path: Path, major: int, *, form: int | None = None) -> tuple[Path, Path]:
    probe.reset_version_memo()
    probe.seed_version_memo(None, _VERSIONS[major])
    root = tmp_path / "project"
    home = tmp_path / "home"
    (root / ".openphysics" / "generated" / "opencode").mkdir(parents=True)
    home.mkdir()
    (root / ".openphysics" / "generated" / "opencode" / "root_guidance.md").write_text(
        "# guidance\n", encoding="utf-8"
    )
    (root / "AGENTS.md").write_text(render_managed_guidance("", "# guidance"), encoding="utf-8")
    path = project_opencode_config_path(root)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(_form(form or major), indent=2) + "\n", encoding="utf-8")
    return root, home


def _values(tmp_path: Path) -> dict[str, str]:
    return {
        "unexpandable": "~nosuchuser-t2-o3/opencode",
        "absent-path": str(tmp_path / "gone" / "opencode"),
        "bare-name": "opencode-not-on-path",
    }


def _rows(root: Path, home: Path, major: int, env: dict[str, str], **kwargs: object) -> dict:
    rows = _READINESS[major].readiness_checks(root, provider_name="opencode", env=env, **kwargs)
    ids = [row.id for row in rows]
    assert len(ids) == len(set(ids)), ids
    return {row.id: row for row in rows}


@pytest.mark.parametrize("major", [1, 2])
@pytest.mark.parametrize("kind", ["unexpandable", "absent-path", "bare-name"])
def test_an_override_that_names_no_binary_is_named_by_the_rows(
    tmp_path: Path, major: int, kind: str
) -> None:
    root, home = _project(tmp_path, major)
    value = _values(tmp_path)[kind]
    env = {"HOME": str(home), "PATH": str(tmp_path / "bin"), "OPENPHYSICS_OPENCODE_PATH": value}
    (tmp_path / "bin").mkdir()

    rows = _rows(root, home, major, env)

    binary = rows["opencode_binary"]
    assert binary.status == "warning"
    assert binary.message == _override_message(value, major)
    assert binary.remedy == _OVERRIDE_REMEDY
    assert rows["opencode_database"].remedy == _OVERRIDE_REMEDY
    for row_id in (
        "opencode_config",
        "opencode_mcp_timeout",
        "opencode_plugin",
        "opencode_agents",
        "opencode_skills",
        "opencode_root_guidance",
    ):
        assert row_id in rows


@pytest.mark.parametrize("major", [1, 2])
def test_a_reported_database_names_the_override_that_names_no_binary_now(
    tmp_path: Path, major: int
) -> None:
    root, home = _project(tmp_path, major)
    value = str(tmp_path / "gone" / "opencode")
    env = {"HOME": str(home), "PATH": "", "OPENPHYSICS_OPENCODE_PATH": value}
    database = home / ".local" / "share" / "opencode" / "opencode.db"
    paths = resolve_opencode_paths(env=env, database=str(database))
    command = {1: "opencode db path", 2: "opencode debug paths db"}[major]

    row = _rows(root, home, major, env, paths=paths)["opencode_database"]

    assert row.status == "unknown"
    assert row.message == (
        f"Transcript observation reads {database}, which `{command}` reported when "
        "the adapter resolved its paths. OPENPHYSICS_OPENCODE_PATH names no OpenCode "
        "binary now, so that answer cannot be re-confirmed."
    )
    assert row.remedy == _OVERRIDE_REMEDY


@pytest.mark.parametrize("major", [1, 2])
@pytest.mark.parametrize("kind", ["unexpandable", "absent-path", "bare-name"])
def test_the_mismatch_row_with_an_override_that_names_no_binary_carries_its_remedy(
    tmp_path: Path, major: int, kind: str
) -> None:
    root, home = _project(tmp_path, major, form=3 - major)
    env = {"HOME": str(home), "PATH": "", "OPENPHYSICS_OPENCODE_PATH": _values(tmp_path)[kind]}

    row = _rows(root, home, major, env)["opencode_binary"]

    assert row.message.startswith("No opencode binary was found now;")
    assert f"configured in the OpenCode {3 - major} form" in row.message
    assert row.remedy == _OVERRIDE_REMEDY
    assert row.setup_action_id is None


@pytest.mark.parametrize("major", [1, 2])
def test_an_empty_override_is_the_not_on_path_state(tmp_path: Path, major: int) -> None:
    root, home = _project(tmp_path, major)
    env = {"HOME": str(home), "PATH": str(tmp_path / "bin"), "OPENPHYSICS_OPENCODE_PATH": ""}
    (tmp_path / "bin").mkdir()
    database = home / ".local" / "share" / "opencode" / "opencode.db"
    paths = resolve_opencode_paths(env=env, database=str(database))

    rows = _rows(root, home, major, env, paths=paths)

    assert rows["opencode_binary"].message.startswith("The opencode binary is not on PATH")
    assert rows["opencode_binary"].remedy == _MISSING_REMEDY
    assert rows["opencode_database"].message.endswith(
        "No opencode binary is on PATH now, so that answer cannot be re-confirmed."
    )
    assert rows["opencode_database"].remedy == _MISSING_REMEDY
