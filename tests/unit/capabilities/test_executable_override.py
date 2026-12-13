"""The executable-source override generalized into base.py and adopted by the
non-CAS executing capability (LaTeX). The shared helpers carry the operating-mode
logic; an override-capable capability routes ``resolve_executable`` through them so
an override both makes a missing toolchain recoverable and drives the actual
invocation (design §10–§12). CAS coverage lives in the per-backend compute tests.

Detection-only capabilities (Python, Julia) deliberately do *not* declare an
override: OpenPhysics never executes them, so there is no invocation to route and
nothing for ``script`` mode to do."""

from __future__ import annotations

import asyncio
import os

import pytest

from openphysics.capabilities.base import (
    coerce_command,
    effective_operating_mode,
    normalize_operating_mode,
    reap_after_kill,
    resolve_with_override,
    screen_availability,
)
from openphysics.capabilities.latex import LatexCapability, LatexConfig
from openphysics.project import ProjectPaths

posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX /bin/sh stand-in for a routing command")


# --------------------------------------------------------------------------- #
# shared base helpers (the lifted core)                                        #
# --------------------------------------------------------------------------- #


def test_normalize_operating_mode_coerces_unknown_to_auto() -> None:
    assert normalize_operating_mode("SCRIPT") == "script"
    assert normalize_operating_mode("binary") == "binary"
    assert normalize_operating_mode("nonsense") == "auto"
    assert normalize_operating_mode(None) == "auto"


def test_coerce_command_treats_non_list_as_unset() -> None:
    assert coerce_command(["ssh", "host", "cmaple"]) == ["ssh", "host", "cmaple"]
    # A bare string is NOT split into a character list — it is treated as unset.
    assert coerce_command("ssh host cmaple") == []
    assert coerce_command(None) == []
    # A list with a non-string item is ambiguous → unset, not guessed at.
    assert coerce_command(["ok", 22]) == []
    assert coerce_command([]) == []


def test_effective_operating_mode_degrades_empty_backing_field() -> None:
    binary_empty = effective_operating_mode("binary", path=None, command=[])
    assert binary_empty[0] == "auto" and binary_empty[1] is not None
    script_empty = effective_operating_mode("script", path=None, command=[])
    assert script_empty[0] == "auto" and script_empty[1] is not None
    assert effective_operating_mode("script", path=None, command=["x"]) == ("script", None)
    assert effective_operating_mode("binary", path="/p", command=None) == ("binary", None)
    assert effective_operating_mode("auto", path=None, command=None) == ("auto", None)


def test_resolve_with_override_dispatches_by_mode(tmp_path) -> None:
    runnable = tmp_path / "tool"
    runnable.write_text("#!/bin/sh\n", encoding="utf-8")
    os.chmod(runnable, 0o755)
    binary = str(tmp_path / "binary")
    auto = str(tmp_path / "auto")
    resolvers = {"binary_resolver": lambda: binary, "auto_resolver": lambda: auto}

    # script: the routing command's argv[0] is resolved (an absolute exec path works).
    assert resolve_with_override(mode="script", command=[str(runnable)], **resolvers) == str(runnable)
    assert resolve_with_override(mode="script", command=[], **resolvers) is None
    assert resolve_with_override(mode="binary", command=None, **resolvers) == binary
    assert resolve_with_override(mode="auto", command=None, **resolvers) == auto


@pytest.mark.asyncio
async def test_reap_after_kill_bounds_a_wedged_pipe() -> None:
    """The post-kill drain must return even when the child's pipe never closes on
    its own — e.g. a double-forked orphan holding stdout open. The timeout-path
    reap is bounded, so an already-timed-out call cannot wedge forever."""

    class _Wedged:
        def __init__(self) -> None:
            self.calls = 0

        async def communicate(self, _input: bytes | None = None) -> tuple[bytes, bytes]:
            self.calls += 1
            await asyncio.sleep(3600)  # nothing will close the pipe
            return b"", b""

    proc = _Wedged()
    # Returns promptly and swallows the bound's TimeoutError (an unbounded
    # ``communicate()`` here would block for an hour).
    await reap_after_kill(proc, timeout=0.01)
    assert proc.calls == 1


# --------------------------------------------------------------------------- #
# LaTeX — the non-CAS executing capability that adopts the shared affordance    #
# --------------------------------------------------------------------------- #


@posix_only
def test_latex_script_override_flips_availability(project_paths: ProjectPaths) -> None:
    # A routing command makes the engine available with no local binary on PATH.
    cap = LatexCapability(
        project_paths,
        LatexConfig(enabled=True, engine="pdflatex", operating_mode="script", latex_command=["/bin/sh"]),
    )
    checks = {c.id: c for c in cap.readiness_checks()}
    assert checks["capability_latex_executable"].status == "ready"
    available, _ = screen_availability(cap.readiness_checks())
    assert available is True


def test_latex_script_override_unresolvable_command_blocks(project_paths: ProjectPaths) -> None:
    cap = LatexCapability(
        project_paths,
        LatexConfig(
            enabled=True, engine="pdflatex", operating_mode="script", latex_command=["/no/such/cmd-xyz"]
        ),
    )
    checks = {c.id: c for c in cap.readiness_checks()}
    assert checks["capability_latex_executable"].status == "blocking"
    available, _ = screen_availability(cap.readiness_checks())
    assert available is False


def test_latex_binary_override_resolves_explicit_path(project_paths: ProjectPaths, tmp_path) -> None:
    # binary mode is the genuine need: the engine name is locked to an allowlist
    # (pdflatex/xelatex/lualatex), so an off-PATH engine is reachable only via a path.
    tool = tmp_path / "pdflatex-custom"
    tool.write_text("#!/bin/sh\n", encoding="utf-8")
    os.chmod(tool, 0o755)
    cap = LatexCapability(
        project_paths,
        LatexConfig(enabled=True, engine="pdflatex", operating_mode="binary", latex_path=str(tool)),
    )
    assert cap.resolve_executable() == str(tool)


def test_latex_empty_mode_field_emits_operating_mode_warning(project_paths: ProjectPaths) -> None:
    cap = LatexCapability(
        project_paths,
        LatexConfig(enabled=True, engine="pdflatex", operating_mode="script", latex_command=[]),
    )
    checks = {c.id: c for c in cap.readiness_checks()}
    assert checks["capability_latex_operating_mode"].status == "warning"


def test_latex_script_mode_surfaces_delegated_shell_escape(project_paths: ProjectPaths) -> None:
    """§9: script mode passes ``-no-shell-escape`` but cannot enforce it, so
    readiness must disclose the delegation (parity with the CAS sandbox warnings)."""
    cap = LatexCapability(
        project_paths,
        LatexConfig(
            enabled=True, engine="pdflatex", operating_mode="script", latex_command=["latex-router"]
        ),
    )
    checks = {c.id: c for c in cap.readiness_checks()}
    assert checks["capability_latex_sandbox"].status == "warning"
    assert "shell-escape" in checks["capability_latex_sandbox"].message


# --------------------------------------------------------------------------- #
# LaTeX — the override reaches execution, not only the availability signal      #
# --------------------------------------------------------------------------- #


def test_latex_binary_override_drives_equation_resolution(
    project_paths: ProjectPaths, tmp_path
) -> None:
    """An override must drive the actual engine invocation, not just readiness.
    The literature equation-resolution path resolves its engine through the LaTeX
    capability's operating-mode-aware resolver, so a binary path points the real
    invocation at the chosen engine rather than a PATH lookup."""
    from types import SimpleNamespace

    from openphysics.capabilities.literature.capability import LiteratureCapability

    engine = tmp_path / "pdflatex-custom"
    engine.write_text("#!/bin/sh\n", encoding="utf-8")
    latex = LatexCapability(
        project_paths,
        LatexConfig(
            enabled=True, engine="pdflatex", operating_mode="binary", latex_path=str(engine)
        ),
    )
    registry = SimpleNamespace(get=lambda name: latex if name == "latex" else None)
    resolved = LiteratureCapability._latex_argv(SimpleNamespace(registry=registry))
    assert resolved == [str(engine)]


@posix_only
def test_latex_script_override_drives_equation_resolution(
    project_paths: ProjectPaths, tmp_path
) -> None:
    """Script mode likewise reaches execution: a single-token routing command is
    resolved as the engine invocation, so it receives the engine flags + tex file
    (the §4 contract). The remote engine the command forwards to need not be local."""
    from types import SimpleNamespace

    from openphysics.capabilities.literature.capability import LiteratureCapability

    router = tmp_path / "latex-router"
    router.write_text("#!/bin/sh\n", encoding="utf-8")
    os.chmod(router, 0o755)
    latex = LatexCapability(
        project_paths,
        LatexConfig(
            enabled=True, engine="pdflatex", operating_mode="script", latex_command=[str(router)]
        ),
    )
    registry = SimpleNamespace(get=lambda name: latex if name == "latex" else None)
    resolved = LiteratureCapability._latex_argv(SimpleNamespace(registry=registry))
    assert resolved == [str(router)]


# --------------------------------------------------------------------------- #
# LaTeX — a multi-token routing command survives argv assembly (§4)             #
# --------------------------------------------------------------------------- #


@posix_only
def test_latex_multi_token_command_reaches_the_compile_argv(
    project_paths: ProjectPaths, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§4: the invocation is ``[*<user command tokens>, *<engine flags>]``. Resolving
    only ``argv[0]`` would run the routing command's launcher bare — ``env`` with no
    ``FOO=1 pdflatex`` behind it — silently mis-invoking the declared command."""
    import subprocess

    cap = LatexCapability(
        project_paths,
        LatexConfig(
            enabled=True,
            engine="pdflatex",
            operating_mode="script",
            latex_command=["/usr/bin/env", "FOO=1", "pdflatex"],
        ),
    )
    tex = project_paths.root / "main.tex"
    tex.write_text(r"\documentclass{article}\begin{document}x\end{document}", encoding="utf-8")

    seen: list[list[str]] = []

    class _Completed:
        returncode = 0

    def fake_run(cmd, **kwargs):  # type: ignore[no-untyped-def]
        seen.append(list(cmd))
        return _Completed()

    monkeypatch.setattr(subprocess, "run", fake_run)
    cap.compile("main.tex")

    assert seen[0] == [
        "/usr/bin/env",
        "FOO=1",
        "pdflatex",
        "-interaction=nonstopmode",
        "-no-shell-escape",
        "main.tex",
    ]


@posix_only
def test_latex_multi_token_command_reaches_the_equation_probe(
    project_paths: ProjectPaths, tmp_path
) -> None:
    """The literature equation probe builds its argv from the same source, so the
    routing command's trailing tokens must survive there too."""
    from types import SimpleNamespace

    from openphysics.capabilities.literature.capability import LiteratureCapability

    latex = LatexCapability(
        project_paths,
        LatexConfig(
            enabled=True,
            engine="pdflatex",
            operating_mode="script",
            latex_command=["/usr/bin/env", "FOO=1", "pdflatex"],
        ),
    )
    registry = SimpleNamespace(get=lambda name: latex if name == "latex" else None)
    assert LiteratureCapability._latex_argv(SimpleNamespace(registry=registry)) == [
        "/usr/bin/env",
        "FOO=1",
        "pdflatex",
    ]


def test_latex_engine_argv_is_a_single_binary_outside_script_mode(
    project_paths: ProjectPaths, tmp_path
) -> None:
    """auto/binary mode has no user tokens to carry: the vector is just the binary,
    so a stale ``latex_command`` left in config cannot leak into the invocation."""
    tool = tmp_path / "pdflatex-custom"
    tool.write_text("#!/bin/sh\n", encoding="utf-8")
    os.chmod(tool, 0o755)
    cap = LatexCapability(
        project_paths,
        LatexConfig(
            enabled=True,
            engine="pdflatex",
            operating_mode="binary",
            latex_path=str(tool),
            latex_command=["/usr/bin/env", "LEAK=1", "pdflatex"],
        ),
    )
    assert cap.engine_argv() == [str(tool)]


# --------------------------------------------------------------------------- #
# config cascade — the new keys are writable via the Settings patch path       #
# --------------------------------------------------------------------------- #


def test_latex_override_keys_are_patchable_via_service(project_root) -> None:
    from openphysics.service import BackendService

    svc = BackendService(project_root)
    svc.initialize_project()
    svc.patch_config_setting(path="capabilities.latex.operating_mode", value="script", scope="project")
    svc.patch_config_setting(path="capabilities.latex.latex_command", value=["/bin/sh"], scope="project")

    latex = svc.get_settings()["capabilities"]["latex"]
    assert latex["operating_mode"] == "script"
    assert latex["latex_command"] == ["/bin/sh"]
