"""Package presence probes: three-way classification, TTL cache, per-family forms.

Python children probe via a spawned find-don't-load ``find_spec`` (three-way
classified, TTL-cached on the probe argv). Julia children read the project
``Project.toml`` ``[deps]`` through the guarded TOML reader (declared-in-project-env
semantics — no spawn).
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from openphysics.capabilities.base import (
    PackagePresence,
    classify_probe_returncode,
    clear_package_presence_cache,
    probe_package_presence,
    python_package_probe_argv,
)
from openphysics.capabilities.julia import julia_project_package_presence
from tests.unit.render.hostile_files import failing_stat, locked, needs_enforced_modes


def test_classify_returncode_three_way() -> None:
    assert classify_probe_returncode(0) is PackagePresence.PRESENT
    assert classify_probe_returncode(1) is PackagePresence.ABSENT
    # Any other exit code is an unexpected probe failure → fail-open ERROR.
    assert classify_probe_returncode(2) is PackagePresence.ERROR
    assert classify_probe_returncode(127) is PackagePresence.ERROR


def test_python_probe_present_for_stdlib() -> None:
    clear_package_presence_cache()
    # 'sys' is a builtin module — find_spec locates it without importing.
    result = probe_package_presence(python_package_probe_argv(sys.executable, "sys"))
    assert result is PackagePresence.PRESENT


def test_python_probe_confident_absent_for_missing_package() -> None:
    clear_package_presence_cache()
    result = probe_package_presence(
        python_package_probe_argv(sys.executable, "openphysics_no_such_pkg_xyz")
    )
    assert result is PackagePresence.ABSENT


def test_python_probe_argv_is_isolated() -> None:
    """``-I`` keeps the daemon's cwd, PYTHONPATH, and user site-packages out of the
    probe's search path — a stray package directory where the daemon happens to run
    must not read as present."""
    argv = python_package_probe_argv("python3", "sympy")
    assert argv[0] == "python3"
    assert "-I" in argv
    assert any("find_spec" in tok for tok in argv)
    assert any("'sympy'" in tok for tok in argv)


def test_probe_error_fails_open_on_bad_interpreter() -> None:
    """A spawn failure (nonexistent interpreter) classifies ERROR, not ABSENT — so the
    gate fails open rather than stripping a maybe-present package."""
    clear_package_presence_cache()
    result = probe_package_presence(["/nonexistent/interpreter/xyz", "-c", "pass"])
    assert result is PackagePresence.ERROR


def test_probe_timeout_classifies_error() -> None:
    """``TimeoutExpired`` → ERROR (fail-open), same as a spawn failure."""
    clear_package_presence_cache()
    with patch(
        "openphysics.capabilities.base.subprocess.run",
        side_effect=subprocess.TimeoutExpired(cmd="probe", timeout=1),
    ):
        result = probe_package_presence([sys.executable, "-c", "pass"])
    assert result is PackagePresence.ERROR


def test_probe_cache_keyed_on_argv() -> None:
    """The cache key is the full probe argv — a second identical call within TTL
    returns the cached result without re-spawning; a different argv is a fresh probe.
    The argv carries every input the result depends on (interpreter, flags, package),
    so a changed interpreter override keys fresh automatically."""
    clear_package_presence_cache()
    argv = python_package_probe_argv(sys.executable, "no_such_pkg_qwerty")
    assert probe_package_presence(argv) is PackagePresence.ABSENT
    with patch("openphysics.capabilities.base.subprocess.run") as run:
        assert probe_package_presence(list(argv)) is PackagePresence.ABSENT
        run.assert_not_called()  # cached — no spawn
    # A different argv (different package) is a cache miss → real probe.
    other = probe_package_presence(python_package_probe_argv(sys.executable, "sys"))
    assert other is PackagePresence.PRESENT


def test_probe_cache_ttl_expiry_reprobes() -> None:
    """An expired entry re-probes rather than serving the stale result."""
    clear_package_presence_cache()
    argv = python_package_probe_argv(sys.executable, "sys")
    assert probe_package_presence(argv, ttl=0.0) is PackagePresence.PRESENT
    # ttl=0 expires immediately; the next call must spawn again — and the fresh
    # result (mocked exit 1) replaces the cached PRESENT.
    with patch("openphysics.capabilities.base.subprocess.run") as run:
        run.return_value = subprocess.CompletedProcess(argv, 1)
        assert probe_package_presence(argv, ttl=0.0) is PackagePresence.ABSENT
        run.assert_called_once()


# --- Julia child probe: Project.toml [deps] parse (declared-in-project-env) ------


def test_julia_declared_package_is_present(tmp_path: Path) -> None:
    (tmp_path / "Project.toml").write_text(
        '[deps]\nSymbolics = "d1185830-25a6-46b9-8ed8-7cc4140eed4b"\n',
        encoding="utf-8",
    )
    assert (
        julia_project_package_presence(tmp_path, "Symbolics") is PackagePresence.PRESENT
    )
    # Not declared → confident absent. The stacked global environments are
    # deliberately not consulted: "present" means "recorded in the project env".
    assert (
        julia_project_package_presence(tmp_path, "DifferentialEquations")
        is PackagePresence.ABSENT
    )


def test_julia_missing_project_file_is_confident_absent(tmp_path: Path) -> None:
    """No ``Project.toml`` = no project env yet — a confident ABSENT (Install creates
    and records it via ``Pkg.add --project``), not an error."""
    assert julia_project_package_presence(tmp_path, "Symbolics") is PackagePresence.ABSENT


def test_julia_project_without_deps_table_is_absent(tmp_path: Path) -> None:
    (tmp_path / "Project.toml").write_text('name = "proj"\n', encoding="utf-8")
    assert julia_project_package_presence(tmp_path, "Symbolics") is PackagePresence.ABSENT


def test_julia_malformed_project_file_is_error(tmp_path: Path) -> None:
    """An unreadable/malformed ``Project.toml`` → ERROR (fail-open) — the Julia
    analog of the broken-venv dead cell, flagged via ``env_probe_error``."""
    (tmp_path / "Project.toml").write_text("[deps\nnot toml", encoding="utf-8")
    assert julia_project_package_presence(tmp_path, "Symbolics") is PackagePresence.ERROR


def test_julia_probe_spawns_no_subprocess(tmp_path: Path) -> None:
    """The Julia probe is a file read — no interpreter spawn (no startup cost, no
    ``startup.jl`` contamination, nothing to cache)."""
    (tmp_path / "Project.toml").write_text('[deps]\nX = "0"\n', encoding="utf-8")
    with patch("subprocess.run") as run, patch("subprocess.Popen") as popen:
        assert julia_project_package_presence(tmp_path, "X") is PackagePresence.PRESENT
        run.assert_not_called()
        popen.assert_not_called()


# --- Julia child probe: the read goes through the guarded TOML reader ----------


def _stand_in_parser(monkeypatch) -> list[object]:
    """Put a stand-in in the place of ``tomllib``'s two parse functions. It
    records what it is handed and answers a table that declares
    ``Symbolics``, so a file that reaches it reads as present."""
    import tomllib

    calls: list[object] = []

    def parse(source, *_args, **_kwargs):
        calls.append(source)
        return {"deps": {"Symbolics": "0"}}

    monkeypatch.setattr(tomllib, "loads", parse)
    monkeypatch.setattr(tomllib, "load", parse)
    return calls


def test_julia_small_project_file_reaches_the_parser_once(
    tmp_path: Path, monkeypatch
) -> None:
    (tmp_path / "Project.toml").write_text('name = "proj"\n', encoding="utf-8")
    calls = _stand_in_parser(monkeypatch)

    assert julia_project_package_presence(tmp_path, "Symbolics") is PackagePresence.PRESENT
    assert len(calls) == 1


def test_julia_key_of_seventeen_dotted_parts_is_error_before_tomllib(
    tmp_path: Path, monkeypatch
) -> None:
    key = ".".join(f"k{index}" for index in range(17))
    (tmp_path / "Project.toml").write_text(
        f'[deps]\nSymbolics = "0"\n{key} = 1\n', encoding="utf-8"
    )
    calls = _stand_in_parser(monkeypatch)

    assert julia_project_package_presence(tmp_path, "Symbolics") is PackagePresence.ERROR
    assert calls == []


def test_julia_project_file_that_is_not_utf8_is_error(tmp_path: Path) -> None:
    (tmp_path / "Project.toml").write_bytes(b'[deps]\nSymbolics = "\xff\xfe"\n')
    assert julia_project_package_presence(tmp_path, "Symbolics") is PackagePresence.ERROR


def test_julia_project_file_over_the_size_limit_is_error_unread(
    tmp_path: Path, monkeypatch
) -> None:
    from openphysics.providers.codex_toml import SIZE_LIMIT

    body = '[deps]\nSymbolics = "0"\n'
    padding = "#" * (SIZE_LIMIT + 1 - len(body) - 1) + "\n"
    (tmp_path / "Project.toml").write_text(body + padding, encoding="utf-8")
    assert (tmp_path / "Project.toml").stat().st_size == SIZE_LIMIT + 1
    calls = _stand_in_parser(monkeypatch)

    assert julia_project_package_presence(tmp_path, "Symbolics") is PackagePresence.ERROR
    assert calls == []


def test_julia_project_file_with_a_byte_order_mark_is_error_unparsed(
    tmp_path: Path, monkeypatch
) -> None:
    (tmp_path / "Project.toml").write_bytes(
        b'\xef\xbb\xbf[deps]\nSymbolics = "0"\n'
    )
    calls = _stand_in_parser(monkeypatch)

    assert julia_project_package_presence(tmp_path, "Symbolics") is PackagePresence.ERROR
    assert calls == []


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0,
    reason="a file's mode bars no read on Windows or to the superuser",
)
def test_julia_project_file_that_cannot_be_read_is_error(
    tmp_path: Path, monkeypatch
) -> None:
    project_file = tmp_path / "Project.toml"
    project_file.write_text('[deps]\nSymbolics = "0"\n', encoding="utf-8")
    calls = _stand_in_parser(monkeypatch)
    project_file.chmod(0o000)
    try:
        presence = julia_project_package_presence(tmp_path, "Symbolics")
    finally:
        project_file.chmod(0o644)

    assert presence is PackagePresence.ERROR
    assert calls == []


def test_julia_project_file_with_a_line_of_more_than_1024_dots_is_error_unparsed(
    tmp_path: Path, monkeypatch
) -> None:
    """The dots stand in a string value, not in a key."""
    from openphysics.providers.codex_toml import DOT_LIMIT

    dots = "." * (DOT_LIMIT + 1)
    (tmp_path / "Project.toml").write_text(
        f'[deps]\nSymbolics = "0"\n\n[compat]\nnote = "{dots}"\n', encoding="utf-8"
    )
    calls = _stand_in_parser(monkeypatch)

    assert julia_project_package_presence(tmp_path, "Symbolics") is PackagePresence.ERROR
    assert calls == []


def test_julia_project_file_at_the_size_limit_is_read(tmp_path: Path) -> None:
    from openphysics.providers.codex_toml import SIZE_LIMIT

    body = '[deps]\nSymbolics = "0"\n'
    padding = "#" * (SIZE_LIMIT - len(body) - 1) + "\n"
    (tmp_path / "Project.toml").write_text(body + padding, encoding="utf-8")
    assert (tmp_path / "Project.toml").stat().st_size == SIZE_LIMIT

    assert (
        julia_project_package_presence(tmp_path, "Symbolics") is PackagePresence.PRESENT
    )


def test_julia_project_folder_of_that_name_is_absent(tmp_path: Path) -> None:
    (tmp_path / "Project.toml").mkdir()
    assert julia_project_package_presence(tmp_path, "Symbolics") is PackagePresence.ABSENT


def test_julia_project_file_that_goes_away_before_the_read_is_absent(
    tmp_path: Path, monkeypatch
) -> None:
    from openphysics.capabilities import julia as julia_module

    project_file = tmp_path / "Project.toml"
    project_file.write_text('[deps]\nSymbolics = "0"\n', encoding="utf-8")
    real_read = julia_module.read_toml_file

    def read_after_removal(path):
        project_file.unlink()
        return real_read(path)

    monkeypatch.setattr(julia_module, "read_toml_file", read_after_removal)

    assert julia_project_package_presence(tmp_path, "Symbolics") is PackagePresence.ABSENT


def test_julia_project_file_whose_stat_fails_is_error(tmp_path: Path, monkeypatch) -> None:
    """A ``Project.toml`` that could not be inspected is no confident absence:
    the gate fails open on it."""
    project_file = tmp_path / "Project.toml"
    project_file.write_text('[deps]\nSymbolics = "0"\n', encoding="utf-8")
    calls = _stand_in_parser(monkeypatch)
    failing_stat(monkeypatch, project_file)

    assert julia_project_package_presence(tmp_path, "Symbolics") is PackagePresence.ERROR
    assert calls == []


@needs_enforced_modes
def test_julia_project_file_under_a_root_that_cannot_be_searched_is_error(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    (root / "Project.toml").write_text('[deps]\nSymbolics = "0"\n', encoding="utf-8")
    with locked(root):
        presence = julia_project_package_presence(root, "Symbolics")

    assert presence is PackagePresence.ERROR
