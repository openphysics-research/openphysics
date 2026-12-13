"""Resolving the engine plain-TeX papers compile under.

Plain TeX is a different format, not a different LaTeX engine: `pdflatex` cannot
typeset a `\\bye` at all. The engine that can is `pdftex`, which ships in the
same install, and this is where it is found.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.capabilities.latex import LatexCapability, LatexConfig
from openphysics.capabilities.latex import version as latex_module
from openphysics.project import ProjectPaths


def _bindir(tmp_path: Path, *names: str) -> Path:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    for name in names:
        (bindir / name).write_text("#!/bin/sh\n")
    return bindir


def test_pdftex_is_found_beside_the_configured_engine(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths, tmp_path: Path
) -> None:
    """A TeX install ships pdftex beside pdflatex, so the engine the project
    already resolved names the toolchain the user means — even when a different
    one happens to come first on PATH."""
    bindir = _bindir(tmp_path, "pdflatex", "pdftex")
    monkeypatch.setattr(
        latex_module, "find_executable", lambda name, **k: "/elsewhere/pdftex"
    )
    cap = LatexCapability(project_paths, LatexConfig(enabled=True))
    monkeypatch.setattr(
        LatexCapability, "resolve_executable", lambda self: str(bindir / "pdflatex")
    )
    assert cap.resolve_plain_tex_engine() == str(bindir / "pdftex")


def test_path_answers_when_the_engine_bindir_has_no_pdftex(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths, tmp_path: Path
) -> None:
    bindir = _bindir(tmp_path, "pdflatex")
    monkeypatch.setattr(
        latex_module, "find_executable", lambda name, **k: "/usr/bin/pdftex"
    )
    cap = LatexCapability(project_paths, LatexConfig(enabled=True))
    monkeypatch.setattr(
        LatexCapability, "resolve_executable", lambda self: str(bindir / "pdflatex")
    )
    assert cap.resolve_plain_tex_engine() == "/usr/bin/pdftex"


def test_the_configured_path_wins_and_fails_closed(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths, tmp_path: Path
) -> None:
    """An explicit path is the user naming a binary. It outranks discovery — the
    resolution rule every executable in this codebase follows — because a
    setting that loses to PATH is unreachable on exactly the hosts that have a
    pdftex to find."""
    bindir = _bindir(tmp_path, "pdflatex", "pdftex")
    chosen = tmp_path / "custom" / "pdftex"
    chosen.parent.mkdir()
    chosen.write_text("#!/bin/sh\n")
    cap = LatexCapability(
        project_paths,
        LatexConfig(enabled=True, plain_tex_engine_path=str(chosen)),
    )
    monkeypatch.setattr(
        LatexCapability, "resolve_executable", lambda self: str(bindir / "pdflatex")
    )
    assert cap.resolve_plain_tex_engine() == str(chosen)


def test_a_configured_path_that_does_not_exist_resolves_to_nothing(
    project_paths: ProjectPaths, tmp_path: Path
) -> None:
    """Failing closed: a named binary that is not there is a configuration
    error to surface, not a reason to quietly run a different one."""
    cap = LatexCapability(
        project_paths,
        LatexConfig(enabled=True, plain_tex_engine_path=str(tmp_path / "absent")),
    )
    assert cap.resolve_plain_tex_engine() is None


def test_script_mode_does_not_look_beside_the_routing_command(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths, tmp_path: Path
) -> None:
    """Under an override command, the resolved executable is the router — `ssh`,
    a wrapper script — and its bindir is nothing to do with a TeX install.
    Plain-TeX work is not routed through the override in this version, so the
    sibling step is skipped and PATH is the only discovery left."""
    bindir = _bindir(tmp_path, "router", "pdftex")
    monkeypatch.setattr(latex_module, "find_executable", lambda name, **k: None)
    cap = LatexCapability(
        project_paths,
        LatexConfig(
            enabled=True,
            operating_mode="script",
            latex_command=[str(bindir / "router"), "pdflatex"],
        ),
    )
    assert cap.resolve_plain_tex_engine() is None


def test_nothing_resolves_when_no_pdftex_exists(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths, tmp_path: Path
) -> None:
    bindir = _bindir(tmp_path, "pdflatex")
    monkeypatch.setattr(latex_module, "find_executable", lambda name, **k: None)
    cap = LatexCapability(project_paths, LatexConfig(enabled=True))
    monkeypatch.setattr(
        LatexCapability, "resolve_executable", lambda self: str(bindir / "pdflatex")
    )
    assert cap.resolve_plain_tex_engine() is None


def test_the_config_key_is_read_from_the_project_config(
    project_paths: ProjectPaths, tmp_path: Path
) -> None:
    """Config-file only: there is no tool argument or env var for it."""
    engine = tmp_path / "pdftex"
    engine.write_text("#!/bin/sh\n")
    config_path = project_paths.config_path
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(
        '{"capabilities": {"latex": {"plain_tex_engine_path": "%s"}}}' % engine,
        encoding="utf-8",
    )
    assert LatexConfig.from_project(project_paths).plain_tex_engine_path == str(engine)


def test_the_key_defaults_to_unset(project_paths: ProjectPaths) -> None:
    assert LatexConfig.from_project(project_paths).plain_tex_engine_path is None
