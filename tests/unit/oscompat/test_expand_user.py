"""``oscompat.expand_user``: a path a person or an agent wrote is expanded as
``os.path.expanduser`` expands it, and one it cannot expand comes back as
written instead of raising."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from openphysics.oscompat import (
    detect_platform_profile,
    expand_user,
    find_executable,
    is_executable,
    resolve_backend_home,
)

posix_only = pytest.mark.skipif(
    os.name != "posix", reason="a user's home is looked up in the password database on POSIX"
)


def _unknown_user() -> str:
    import pwd

    name = "openphysics-no-such-user"
    for suffix in range(1000):
        candidate = f"{name}-{suffix}"
        try:
            pwd.getpwnam(candidate)
        except KeyError:
            return candidate
    raise AssertionError("every candidate name is a user of this host")


def test_a_tilde_is_the_home_directory(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))

    assert expand_user("~") == tmp_path
    assert expand_user("~/bin/tool") == tmp_path / "bin" / "tool"
    assert expand_user(Path("~/bin/tool")) == tmp_path / "bin" / "tool"


@posix_only
def test_a_known_users_tilde_is_that_users_home() -> None:
    import pwd

    entry = pwd.getpwuid(os.getuid())

    assert expand_user(f"~{entry.pw_name}/bin/tool") == Path(entry.pw_dir) / "bin" / "tool"


@posix_only
def test_fallback_names_expand_tilde_and_require_an_executable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    home_tool = tmp_path / "bin" / "tool"
    home_tool.parent.mkdir()
    home_tool.touch()
    home_tool.chmod(0o755)
    fallback = tmp_path / "tool"
    fallback.touch()
    fallback.chmod(0o755)
    env = {"PATH": str(tmp_path)}

    assert find_executable("~/bin/tool", env=env) == str(home_tool)
    assert find_executable("./tool", env=env) == "./tool"
    assert find_executable("bin/tool", env=env) == "bin/tool"
    home_tool.chmod(0o644)
    assert find_executable("~/bin/tool", env=env) is None
    assert find_executable(["~/bin/tool", "tool"], env=env) == str(fallback)


@posix_only
def test_an_unknown_account_and_relative_platform_roots_fall_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pwd

    unknown = f"~{_unknown_user()}/path"
    monkeypatch.setenv("HOME", unknown)
    monkeypatch.setenv("XDG_CONFIG_HOME", unknown)
    monkeypatch.setenv("XDG_DATA_HOME", "relative/data")
    monkeypatch.setenv("XDG_CACHE_HOME", "relative/cache")
    monkeypatch.setenv("XDG_RUNTIME_DIR", "relative/runtime")
    account_home = Path(pwd.getpwuid(os.getuid()).pw_dir)

    profile = detect_platform_profile(system="Linux")
    assert profile.home == account_home
    assert profile.config_root == account_home / ".config"
    assert profile.data_root == account_home / ".local" / "share"
    assert profile.cache_root == account_home / ".cache"
    assert profile.runtime_root is None


@posix_only
def test_platform_roots_expand_against_the_effective_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    import pwd

    account_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    monkeypatch.setenv("HOME", "")
    assert detect_platform_profile(
        {"HOME": "", "XDG_CONFIG_HOME": "~/cfg"}, system="Linux"
    ).config_root == account_home / "cfg"

    monkeypatch.setenv("HOME", str(tmp_path / "ambient"))
    assert detect_platform_profile(
        {"HOME": str(tmp_path / "selected"), "XDG_CONFIG_HOME": "~/cfg"}, system="Linux"
    ).config_root == tmp_path / "selected" / "cfg"
    assert detect_platform_profile(
        {"XDG_CONFIG_HOME": "~/cfg"}, home=tmp_path / "injected", system="Linux"
    ).config_root == tmp_path / "injected" / "cfg"


@posix_only
def test_an_unknown_backend_home_override_keeps_its_spelling() -> None:
    written = f"~{_unknown_user()}/backend"
    assert resolve_backend_home({"OPENPHYSICS_BACKEND_HOME": written}) == Path(written)


@posix_only
def test_an_unknown_users_tilde_comes_back_as_written() -> None:
    written = f"~{_unknown_user()}/bin/wolframscript"

    with pytest.raises(RuntimeError):
        Path(written).expanduser()
    assert expand_user(written) == Path(written)
    assert expand_user(Path(written)) == Path(written)
    assert expand_user(f"~{_unknown_user()}") == Path(f"~{_unknown_user()}")


@posix_only
def test_a_user_name_that_holds_a_null_character_comes_back_as_written() -> None:
    written = "~no\x00body/bin/tool"

    with pytest.raises(ValueError):
        Path(written).expanduser()
    assert expand_user(written) == Path(written)


def test_a_plain_path_is_unchanged(tmp_path: Path) -> None:
    assert expand_user("calculations/run.wl") == Path("calculations/run.wl")
    assert expand_user(tmp_path / "tool") == tmp_path / "tool"
    assert expand_user("a\x00b") == Path("a\x00b")


@posix_only
def test_an_override_under_an_unknown_users_tilde_names_no_executable(
    tmp_path: Path,
) -> None:
    written = f"~{_unknown_user()}/bin/wolframscript"
    on_path = tmp_path / "wolframscript"
    on_path.write_text("#!/bin/sh\n", encoding="utf-8")
    on_path.chmod(0o755)
    env = {"WOLFRAMSCRIPT": written, "PATH": str(tmp_path)}

    assert find_executable("wolframscript", explicit_path=written, env=env) is None
    assert find_executable("wolframscript", env_var="WOLFRAMSCRIPT", env=env) is None
    assert is_executable(written) is False


@pytest.mark.parametrize("written", ["a\x00b", "/a\x00b", "~no\x00body"])
def test_an_override_that_holds_a_null_character_names_no_executable(
    tmp_path: Path, written: str
) -> None:
    on_path = tmp_path / "wolframscript"
    on_path.write_text("#!/bin/sh\n", encoding="utf-8")
    on_path.chmod(0o755)
    override = f"{written}/bin/wolframscript"

    assert (
        find_executable("wolframscript", explicit_path=override, env={"PATH": str(tmp_path)})
        is None
    )
    assert is_executable(override) is False
