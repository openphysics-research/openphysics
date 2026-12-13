"""OpenCode's user-level roots and its session-database path.

OpenCode resolves its directories through the ``xdg-basedir`` package rather
than through each OS's native application-data conventions, so its roots are
XDG-shaped on every platform — which is exactly the mistake an adapter makes by
reusing :class:`PlatformProfile`'s ``data_root`` on macOS or Windows.

The database path has four branches, and the one that decides which of them
applies (the installation channel) is not observable from a release binary, so
each is pinned here rather than left to a live probe. A fifth entry point sits
ahead of all four: the path ``opencode db path`` reported, which the adapter
threads in so the reader observes the file the installed binary opens.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.oscompat import detect_platform_profile
from openphysics.providers.opencode_paths import (
    DATABASE_FROM_BINARY,
    DATABASE_FROM_RULE,
    IN_MEMORY_DB,
    find_opencode_executable,
    project_agents_dir,
    project_opencode_config_jsonc_path,
    project_opencode_config_path,
    project_opencode_dir,
    project_skills_dir,
    resolve_database_path,
    resolve_opencode_paths,
)


def _linux_profile(home: str = "/home/researcher"):
    return detect_platform_profile({}, home=home, system="Linux")


# --- roots -----------------------------------------------------------------


def test_default_roots_are_xdg_shaped() -> None:
    paths = resolve_opencode_paths(env={}, profile=_linux_profile())
    assert paths.data == Path("/home/researcher/.local/share/opencode")
    assert paths.config == Path("/home/researcher/.config/opencode")
    assert paths.database == Path("/home/researcher/.local/share/opencode/opencode.db")


def test_xdg_environment_overrides_are_honoured() -> None:
    paths = resolve_opencode_paths(
        env={"XDG_DATA_HOME": "/data", "XDG_CONFIG_HOME": "/conf"},
        profile=_linux_profile(),
    )
    assert paths.data == Path("/data/opencode")
    assert paths.config == Path("/conf/opencode")


def test_relative_xdg_environment_roots_are_ignored() -> None:
    paths = resolve_opencode_paths(
        env={"XDG_DATA_HOME": "data", "XDG_CONFIG_HOME": "conf"},
        profile=_linux_profile(),
    )
    assert paths.data == Path("/home/researcher/.local/share/opencode")
    assert paths.config == Path("/home/researcher/.config/opencode")


def test_roots_stay_xdg_shaped_on_macos() -> None:
    """The OS-native root would be ``~/Library/Application Support``; OpenCode
    does not use it."""
    profile = detect_platform_profile({}, home="/Users/researcher", system="Darwin")
    paths = resolve_opencode_paths(env={}, profile=profile)
    assert paths.data == Path("/Users/researcher/.local/share/opencode")
    assert "Application Support" not in str(paths.data)


def test_opencode_config_dir_moves_the_config_but_not_the_data() -> None:
    """The flag replaces the config directory outright; the database stays
    where it was."""
    paths = resolve_opencode_paths(
        env={"OPENCODE_CONFIG_DIR": "/elsewhere/oc"}, profile=_linux_profile()
    )
    assert paths.config == Path("/elsewhere/oc")
    assert paths.data == Path("/home/researcher/.local/share/opencode")


def test_explicit_overrides_win() -> None:
    paths = resolve_opencode_paths(
        data_dir="/tmp/data",
        config_dir="/tmp/conf",
        env={"XDG_DATA_HOME": "/ignored"},
        profile=_linux_profile(),
    )
    assert paths.data == Path("/tmp/data")
    assert paths.config == Path("/tmp/conf")


# --- database path ---------------------------------------------------------


def test_release_channels_use_the_unsuffixed_database() -> None:
    data = Path("/data/opencode")
    for channel in ("latest", "beta", "prod"):
        assert resolve_database_path(data, channel=channel, env={}) == data / "opencode.db"


def test_a_non_release_channel_gets_a_suffixed_database() -> None:
    """A from-source build reports channel ``local``."""
    data = Path("/data/opencode")
    assert resolve_database_path(data, channel="local", env={}) == data / "opencode-local.db"


def test_a_channel_name_is_sanitized_into_the_filename() -> None:
    data = Path("/data/opencode")
    assert (
        resolve_database_path(data, channel="feature/x y", env={})
        == data / "opencode-feature-x-y.db"
    )


def test_disable_channel_db_forces_the_unsuffixed_name() -> None:
    data = Path("/data/opencode")
    for value in ("1", "true"):
        assert (
            resolve_database_path(
                data, channel="local", env={"OPENCODE_DISABLE_CHANNEL_DB": value}
            )
            == data / "opencode.db"
        )
    # `database.ts` compares the two spellings exactly, so nothing else counts.
    for value in ("TRUE", "True", "yes"):
        assert (
            resolve_database_path(
                data, channel="local", env={"OPENCODE_DISABLE_CHANNEL_DB": value}
            )
            == data / "opencode-local.db"
        )


def test_opencode_db_override_absolute_relative_and_in_memory() -> None:
    data = Path("/data/opencode")
    assert (
        resolve_database_path(data, env={"OPENCODE_DB": "/scratch/probe.db"})
        == Path("/scratch/probe.db")
    )
    # A relative value resolves against the data directory, not the cwd.
    assert (
        resolve_database_path(data, env={"OPENCODE_DB": "probe-rel.db"})
        == data / "probe-rel.db"
    )
    # `:memory:` is passed through verbatim by OpenCode, so there is no file to
    # observe; the locator says so rather than inventing a path.
    assert resolve_database_path(data, env={"OPENCODE_DB": IN_MEMORY_DB}) is None


def test_the_override_beats_the_channel() -> None:
    data = Path("/data/opencode")
    assert (
        resolve_database_path(
            data, channel="local", env={"OPENCODE_DB": "/scratch/probe.db"}
        )
        == Path("/scratch/probe.db")
    )


def test_a_reported_database_settles_the_path_the_rule_would_have_guessed() -> None:
    """``opencode db path`` resolved it inside the binary, against that binary's
    own channel and environment; the rule here is the fallback, not the check."""
    data = Path("/data/opencode")
    reported = "/home/r/.local/share/opencode/opencode-local.db"
    assert (
        resolve_database_path(data, channel="latest", database=reported)
        == Path(reported)
    )
    assert (
        resolve_database_path(
            data,
            channel="latest",
            database=reported,
            env={"OPENCODE_DB": "/scratch/probe.db"},
        )
        == Path(reported)
    )


def test_a_reported_in_memory_database_names_no_file() -> None:
    data = Path("/data/opencode")
    assert resolve_database_path(data, database=IN_MEMORY_DB, env={}) is None
    # A relative answer reads the way OpenCode reads a relative $OPENCODE_DB.
    assert resolve_database_path(data, database="probe-rel.db", env={}) == data / "probe-rel.db"


def test_the_resolution_records_which_answer_decided_the_database() -> None:
    """Readiness grades a path the binary named differently from one this
    module computed, so the resolution carries which it was."""
    ruled = resolve_opencode_paths(env={}, profile=_linux_profile())
    reported = resolve_opencode_paths(
        env={}, profile=_linux_profile(), database="/reported/opencode-local.db"
    )
    assert ruled.database_source == DATABASE_FROM_RULE
    assert reported.database_source == DATABASE_FROM_BINARY
    assert reported.database == Path("/reported/opencode-local.db")
    # The roots are untouched by the override.
    assert reported.data == ruled.data


# --- project surfaces ------------------------------------------------------


def test_project_surfaces_are_under_the_dot_opencode_directory() -> None:
    root = Path("/w/project")
    assert project_opencode_dir(root) == root / ".opencode"
    assert project_opencode_config_path(root) == root / ".opencode" / "opencode.json"
    assert project_opencode_config_jsonc_path(root) == root / ".opencode" / "opencode.jsonc"
    assert project_agents_dir(root) == root / ".opencode" / "agent"
    assert project_skills_dir(root) == root / ".opencode" / "skill"


# --- binary lookup ---------------------------------------------------------


def test_binary_lookup_prefers_an_explicit_path_and_fails_closed(tmp_path: Path) -> None:
    binary = tmp_path / "opencode"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    assert find_opencode_executable(explicit_path=binary) == str(binary)
    assert find_opencode_executable(explicit_path=tmp_path / "missing") is None


def test_binary_lookup_reads_the_openphysics_override(tmp_path: Path) -> None:
    binary = tmp_path / "opencode"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    assert (
        find_opencode_executable(env={"OPENPHYSICS_OPENCODE_PATH": str(binary), "PATH": ""})
        == str(binary)
    )


def test_binary_lookup_returns_none_when_not_installed() -> None:
    assert find_opencode_executable(env={"PATH": "/nonexistent"}) is None
