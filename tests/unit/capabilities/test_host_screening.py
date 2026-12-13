"""Host-screening policy: a capability is unavailable iff a readiness check is
blocking (the host dependency is absent); the reason is that check's message."""

from openphysics.capabilities.base import (
    CapabilityDefinition,
    CapabilityPlugin,
    CapabilityTool,
    host_executable_check,
    screen_availability,
)
from openphysics.common import ReadyCheck


def _check(status: str, message: str = "", id: str = "c") -> ReadyCheck:
    return ReadyCheck(id=id, label=id, status=status, message=message)


def test_blocking_check_makes_capability_unavailable() -> None:
    available, reason = screen_availability([_check("blocking", "julia not on PATH")])
    assert available is False
    assert reason == "julia not on PATH"


def test_warning_and_ready_leave_capability_available() -> None:
    available, reason = screen_availability(
        [_check("warning", "scholar key missing"), _check("ready", "ok")]
    )
    assert available is True
    assert reason == ""


def test_no_checks_means_available() -> None:
    assert screen_availability([]) == (True, "")


# --------------------------------------------------------------------------- #
# the MCP tool gate: enabled && available                                       #
# --------------------------------------------------------------------------- #


class _Fake(CapabilityPlugin):
    """Minimal plugin whose enablement and readiness the test dictates."""

    definition = CapabilityDefinition(
        capability_id="fake",
        display_name="Fake",
        tool_surface=(
            CapabilityTool(name="do_thing", description="", surface="mcp"),
            CapabilityTool(name="daemon_thing", description="", surface="daemon"),
        ),
        instruction_blocks=(),
    )

    def __init__(self, *, enabled: bool, checks: list[ReadyCheck]) -> None:
        self._enabled = enabled
        self._checks = checks

    def enabled(self) -> bool:
        return self._enabled

    def host_readiness_checks(self) -> list[ReadyCheck]:
        return list(self._checks)

    def disabled_readiness_checks(self) -> list[ReadyCheck]:
        return [_check("ready", "fake is disabled", id="capability_fake_disabled")]


def test_mcp_tools_require_enabled_and_available() -> None:
    """architecture.md §Capability plugins — literature catalog rules: MCP tools are
    gated on ``enabled && available``. Gating on ``enabled`` alone leaves a
    capability's tools in the live list with its host dependency missing, so the
    agent discovers the failure at call time instead of never being offered it."""
    ready = [_check("ready", "ok")]
    absent = [_check("blocking", "kernel not detected")]

    assert _Fake(enabled=True, checks=ready).mcp_tools() != ()
    assert _Fake(enabled=True, checks=absent).mcp_tools() == ()
    assert _Fake(enabled=False, checks=ready).mcp_tools() == ()


def test_mcp_tool_gate_fails_open_on_an_error_shaped_check() -> None:
    """The gate omits only on a *confident* absence. An error-shaped condition is
    reported ``warning`` and must leave the tools registered — a flaky probe or an
    unreachable host degrades a capability, it does not silently strip it."""
    degraded = [_check("ready", "ok"), _check("warning", "host unreachable")]
    assert _Fake(enabled=True, checks=degraded).mcp_tools() != ()


def test_mcp_tool_gate_keeps_the_surface_filter() -> None:
    """Only ``surface == "mcp"`` tools are contributed; daemon-surface tools are not
    part of the MCP list at any availability."""
    tools = _Fake(enabled=True, checks=[_check("ready")]).mcp_tools()
    assert [tool.name for tool in tools] == ["do_thing"]


def test_capabilities_report_wires_availability_into_every_entry(project_root) -> None:
    """``capabilities_report`` (consumed by the wizard's dynamic catalog) carries
    ``available`` + ``unavailable_reason`` on every entry, with the screening
    invariant: a reason is present iff the capability is unavailable."""
    from openphysics.service import BackendService

    backend = BackendService(project_root)
    backend.initialize_project()
    report = backend.capabilities_report()

    assert report  # the registry is non-empty
    for entry in report:
        assert isinstance(entry.get("available"), bool)
        assert isinstance(entry.get("unavailable_reason"), str)
        if entry["available"]:
            assert entry["unavailable_reason"] == ""
        else:
            assert entry["unavailable_reason"] != ""


def test_capabilities_report_carries_children_block(project_root) -> None:
    """Each parent entry carries a ``children`` list; the composing parents (python,
    julia) name their composed children with ``{id, display_name, enabled, active}``
    The Settings panel renders these as nested toggles."""
    from openphysics.service import BackendService

    backend = BackendService(project_root)
    backend.initialize_project()
    report = backend.capabilities_report()
    by_id = {e["capability_id"]: e for e in report}

    # Every entry has a children list (empty for non-composing parents).
    for entry in report:
        assert isinstance(entry.get("children"), list)

    python_children = {c["id"]: c for c in by_id["python"]["children"]}
    assert set(python_children) == {"sympy", "mpmath"}
    assert by_id["julia"]["children"] and {
        c["id"] for c in by_id["julia"]["children"]
    } == {"symbolics", "diffeq"}
    assert by_id["latex"]["children"] == []  # a non-composing parent

    sympy = python_children["sympy"]
    assert sympy["display_name"] == "SymPy"
    assert isinstance(sympy["enabled"], bool)
    assert isinstance(sympy["active"], bool)


def test_literature_write_probe_failure_degrades_not_strips(tmp_path) -> None:
    """An unwritable ``literature/`` is an error-shaped condition, not a confident
    host-absence: the check is a ``warning`` (a visible note), never ``blocking`` —
    so the availability screen leaves the capability available and the compose gate
    keeps it in role files (fail-open)."""
    from unittest.mock import MagicMock, patch

    from openphysics.capabilities.literature.capability import (
        LiteratureCapability,
        LiteratureConfig,
    )
    from openphysics.project import ProjectPaths
    from openphysics.store import ensure_project

    ensure_project(tmp_path)
    paths = ProjectPaths(tmp_path)
    lit_dir = paths.literature_dir
    if lit_dir.is_dir():
        lit_dir.rmdir()
    # A *file* where literature/ should be makes the write-probe mkdir raise OSError.
    lit_dir.write_text("not a directory", encoding="utf-8")
    cap = LiteratureCapability(
        paths, store=MagicMock(), config=LiteratureConfig(enabled=True)
    )
    with patch("httpx.head", return_value=MagicMock(status_code=200)):
        checks = cap.readiness_checks()
    writable = next(c for c in checks if c.id == "capability_literature_writable")
    assert writable.status == "warning"
    available, reason = screen_availability(checks)
    assert available is True
    assert reason == ""


def test_host_executable_check_emits_the_screening_signal() -> None:
    """The canonical executable check is the single place that turns "host
    dependency present/absent" into the blocking/ready signal screening keys on —
    so any executable-backed capability that routes through it is screened
    uniformly, with no per-capability wiring."""
    absent = host_executable_check(
        check_id="capability_x_executable",
        label="X interpreter",
        name="xtool",
        resolved=None,
        install_hint="Install xtool.",
    )
    assert absent.status == "blocking"
    # Consequence in the message; the fix steps travel as the remedy, which
    # only the drill-down and human surfaces render.
    assert "xtool" in absent.message
    assert absent.remedy == "Install xtool."

    present = host_executable_check(
        check_id="capability_x_executable",
        label="X interpreter",
        name="xtool",
        resolved="/usr/bin/xtool",
        install_hint="Install xtool.",
    )
    assert present.status == "ready"
    assert "/usr/bin/xtool" in present.message

    # The two halves compose: an absent host executable screens the capability out;
    # a resolved one leaves it available.
    assert screen_availability([absent]) == (False, absent.message)
    assert screen_availability([present]) == (True, "")


def test_capabilities_report_children_carry_install_fields(project_root) -> None:
    """P5d: each child row carries the two availability axes, the install_control the
    Settings child row renders, the dead-cell flag, and installable."""
    from openphysics.service import BackendService

    backend = BackendService(project_root)
    backend.initialize_project()
    report = backend.capabilities_report()
    by_id = {e["capability_id"]: e for e in report}
    sympy = next(c for c in by_id["python"]["children"] if c["id"] == "sympy")
    for key in ("available", "venv_available", "install_control",
                "install_state", "install_message",
                "env_probe_error", "installable"):
        assert key in sympy, key
    assert sympy["installable"] is True
    assert sympy["install_control"] in ("none", "install", "absent")


def test_install_control_matrix(project_root) -> None:
    """Install-only: the control keys on the environment Install would
    provision — Python-family the venv axis, no-venv family (Julia) the single
    project env. Install appears only when that environment confidently lacks the
    package; a fail-open (errored) probe reads available → "none"."""
    from openphysics.service import BackendService

    backend = BackendService(project_root)
    backend.initialize_project()
    py = backend.capabilities.get("python")
    jl = backend.capabilities.get("julia")
    control = backend._install_control
    # Python-family (venv axis decides; system axis never suppresses Install).
    assert control(py, True, True, True) == "none"
    assert control(py, False, True, True) == "none"
    assert control(py, True, False, True) == "install"
    assert control(py, False, False, True) == "install"
    assert control(py, False, False, False) == "absent"
    # Julia (no venv axis): the single env decides.
    assert control(jl, True, False, True) == "none"
    assert control(jl, False, False, True) == "install"
    assert control(jl, False, False, False) == "absent"


def test_install_fails_closed_on_venv_probe_error(project_root) -> None:
    """At the control level: a venv probe *error* counts fail-open available
    so the child row shows no Install button — a transient error must not
    offer Install for a maybe-present package. The dead-cell flag carries the
    signal instead."""
    from unittest.mock import patch

    from openphysics.capabilities.base import PackagePresence, clear_package_presence_cache
    from openphysics.service import BackendService

    backend = BackendService(project_root)
    backend.initialize_project()
    py = backend.capabilities.get("python")
    clear_package_presence_cache()
    with patch.object(type(py), "resolve_venv_interpreter",
                      return_value="/broken/.venv/bin/python"), \
         patch.object(type(py), "venv_package_present",
                      return_value=PackagePresence.ERROR):
        # The patches model a machine change, so ask the host again rather than
        # reading the snapshot init already took.
        backend.invalidate_host_topology()
        children = backend._capability_children_report()
    sympy = next(c for c in children["python"] if c["id"] == "sympy")
    assert sympy["install_control"] != "install"
    assert sympy["env_probe_error"] is True
