"""Install boundary: ``openphysics upgrade`` vs user-modified files.

The endpoint semantics are covered in ``tests/integration/upgrade/``; this
suite pins the user-visible CLI contract — exit codes, the warning naming the
drifted file, preservation in default mode, the staged backup in ``--backup``
mode, and the two properties a real CLI run is the only place to check: that a
host probe answering differently between two runs does not block an upgrade,
and that a blocked run leaves the whole adapter surface untouched once the CLI
(and with it its transient daemon) has exited.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest


#: Directories the adapters write under the project root, plus the two root
#: entry files — the surface ``upgrade`` snapshots and restores.
_ADAPTER_SURFACE_DIRS = (
    Path(".openphysics") / "generated",
    Path(".openphysics") / "agents",
    Path(".claude"),
    Path(".codex"),
)
_ROOT_ENTRY_FILES = ("CLAUDE.md", "AGENTS.md")

_MATHEMATICA_SKILL = (
    Path(".claude") / "skills" / "openphysics-mathematica" / "SKILL.md"
)


def _identity_payload(version: str) -> str:
    return json.dumps(
        {
            "version": version,
            "version_number": 14.0,
            "release_number": 0,
            "system_id": "Linux-x86-64",
            "kernel_command_path": "/mock/WolframKernel",
        }
    )


def _init_project(tmp_path: Path, run_openphysics) -> Path:
    project = tmp_path / "proj"
    project.mkdir()
    result = run_openphysics("init", str(project))
    assert result.returncode == 0, result.stderr
    return project


def _adapter_surface(project: Path) -> dict[str, bytes]:
    """Every byte the adapters own under ``project``, keyed by relative path."""
    surface: dict[str, bytes] = {}
    for relative in _ADAPTER_SURFACE_DIRS:
        root = project / relative
        if not root.is_dir():
            continue
        for candidate in root.rglob("*"):
            if candidate.is_file():
                surface[str(candidate.relative_to(project))] = candidate.read_bytes()
    for name in _ROOT_ENTRY_FILES:
        entry = project / name
        if entry.is_file():
            surface[name] = entry.read_bytes()
    return surface


def _first_generated_role_file(project: Path) -> Path:
    generated = project / ".openphysics" / "generated" / "claude_code"
    candidates = sorted(generated.rglob("*.md"))
    assert candidates, "init produced no generated claude_code artifacts"
    return candidates[0]


def test_upgrade_is_clean_on_a_fresh_project(tmp_path: Path, run_openphysics) -> None:
    project = _init_project(tmp_path, run_openphysics)
    result = run_openphysics("upgrade", "--project-root", str(project))
    assert result.returncode == 0, result.stdout + result.stderr


def test_drift_blocks_with_exit_one_and_preserves_the_edit(
    tmp_path: Path, run_openphysics
) -> None:
    project = _init_project(tmp_path, run_openphysics)
    target = _first_generated_role_file(project)
    edited = target.read_text(encoding="utf-8") + "\nUSER EDIT SENTINEL\n"
    target.write_text(edited, encoding="utf-8")

    result = run_openphysics("upgrade", "--project-root", str(project))
    assert result.returncode == 1, result.stdout + result.stderr
    reported = result.stdout + result.stderr
    # The CLI prints the root-relative path, which is what identifies the file:
    # the basename alone also names the project's own root CLAUDE.md.
    relative = str(target.relative_to(project))
    assert relative in reported, f"warning must name the drifted file: {reported!r}"
    assert "--backup" in reported, "warning must point at the staged-backup path"
    assert target.read_text(encoding="utf-8") == edited, "default mode must not touch the file"


def test_backup_mode_stages_the_edit_then_regenerates(
    tmp_path: Path, run_openphysics
) -> None:
    project = _init_project(tmp_path, run_openphysics)
    target = _first_generated_role_file(project)
    edited = target.read_text(encoding="utf-8") + "\nUSER EDIT SENTINEL\n"
    target.write_text(edited, encoding="utf-8")

    result = run_openphysics("upgrade", "--project-root", str(project), "--backup")
    assert result.returncode == 0, result.stdout + result.stderr

    backups = sorted((project / ".openphysics" / "upgrade-backup").iterdir())
    assert backups, "backup mode must create a timestamped stage dir"
    staged = list(backups[-1].rglob(target.name))
    assert staged and "USER EDIT SENTINEL" in staged[0].read_text(encoding="utf-8"), (
        "the pre-upgrade content must be staged for manual merge"
    )
    assert "USER EDIT SENTINEL" not in target.read_text(encoding="utf-8"), (
        "the live file must be regenerated"
    )


def test_a_probe_answering_differently_between_runs_does_not_block(
    tmp_path: Path, run_openphysics, monkeypatch
) -> None:
    """``{{mathematica:version}}`` renders a live, timeout-bounded host probe
    into the composed skill file, and ``init`` and ``upgrade`` are separate
    processes that probe independently. A probe that answers on one run and
    times out on the next is host variance, not a user edit, so the upgrade
    must apply rather than block.
    """
    project = _init_project(tmp_path, run_openphysics)
    skill = project / _MATHEMATICA_SKILL
    if not skill.is_file():
        # No Wolfram launcher on this host: the capability was screened out at
        # init, so there is no probe-derived file to vary.
        pytest.skip("no Mathematica capability composed on this host")
    healthy = skill.read_text(encoding="utf-8")

    monkeypatch.setenv("OPENPHYSICS_TEST_MATHEMATICA_IDENTITY", "fail")
    result = run_openphysics("upgrade", "--project-root", str(project))
    assert result.returncode == 0, result.stdout + result.stderr

    degraded = skill.read_text(encoding="utf-8")
    assert degraded != healthy, (
        "the degraded probe should have changed the composed file; without a "
        "change this test cannot tell masking from an identical render"
    )
    assert "(version unknown)" in degraded, (
        "an applied upgrade writes the freshly regenerated content, degraded "
        "value included"
    )

    # And the reverse direction: a run that recovers the probe is equally clean.
    monkeypatch.setenv(
        "OPENPHYSICS_TEST_MATHEMATICA_IDENTITY",
        _identity_payload("14.0.0 for Linux x86 (64-bit)"),
    )
    recovered = run_openphysics("upgrade", "--project-root", str(project))
    assert recovered.returncode == 0, recovered.stdout + recovered.stderr
    assert skill.read_text(encoding="utf-8") == healthy


def test_the_identity_stub_crosses_the_subprocess_boundary(
    tmp_path: Path, run_openphysics, monkeypatch
) -> None:
    """The composed bytes must reflect the injected identity, not the host's.

    The in-process ``subprocess.run`` stub never runs in the CLI's own process
    or its transient daemon, so this is the only thing proving the environment
    seam actually reaches the compose that writes the file.
    """
    monkeypatch.setenv(
        "OPENPHYSICS_TEST_MATHEMATICA_IDENTITY",
        _identity_payload("99.9.9 for Linux x86 (64-bit)"),
    )
    project = _init_project(tmp_path, run_openphysics)
    skill = project / _MATHEMATICA_SKILL
    if not skill.is_file():
        pytest.skip("no Mathematica capability composed on this host")
    assert "99.9.9" in skill.read_text(encoding="utf-8")


def test_a_blocked_upgrade_leaves_the_whole_surface_byte_identical(
    tmp_path: Path, run_openphysics
) -> None:
    """A blocked run reports "No changes were made"; the tree must agree.

    Checked after the CLI has exited, so the transient daemon it spawned has
    exited too — a compose that daemon starts on its own initiative lands after
    the endpoint has already restored the snapshot, and would leave regenerated
    bytes on disk under that report.
    """
    project = _init_project(tmp_path, run_openphysics)
    target = _first_generated_role_file(project)
    edited = target.read_text(encoding="utf-8") + "\nUSER EDIT SENTINEL\n"
    target.write_text(edited, encoding="utf-8")

    before = _adapter_surface(project)
    result = run_openphysics("upgrade", "--project-root", str(project))
    assert result.returncode == 1, result.stdout + result.stderr

    after = _adapter_surface(project)
    assert sorted(after) == sorted(before), (
        "a blocked upgrade added or removed adapter-surface files: "
        f"added={sorted(set(after) - set(before))} "
        f"removed={sorted(set(before) - set(after))}"
    )
    changed = [name for name in sorted(before) if before[name] != after[name]]
    assert not changed, f"a blocked upgrade rewrote {changed}"
    assert target.read_text(encoding="utf-8") == edited
