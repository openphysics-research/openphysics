"""The `{{python:uv_command}}` substitution: what an agent is told to invoke.

An agent shells out through the harness `Bash` tool, where only `PATH` exists.
It cannot see the uv the backend install recorded, so the composed prose has to
carry the resolved invocation: the bare command where `PATH` already reaches it,
and the absolute path where it does not. Which arm a host takes is decided by
the install's provision journal, not by `PATH` alone, so both are exercised here
— the goldens under `tests/contract/skill-composition-snapshots/` pin the
on-PATH arm and cannot cover the other.

A substitution callable must also never raise: an exception mid-compose is a
`substitution_source_error`, which fails the whole compose rather than degrading
the one token (`reference/skill-authoring.md` §4.2).
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from openphysics.capabilities import python as python_capability
from openphysics.capabilities.python import (
    format_uv_command_for_skill,
    get_uv_command,
)

_MANAGED = "/opt/openphysics/bin/uv"
_ON_PATH = "/usr/bin/uv"


def _context(**capabilities: object) -> SimpleNamespace:
    return SimpleNamespace(capabilities={"python": dict(capabilities) or {}})


@pytest.fixture
def uv(monkeypatch: pytest.MonkeyPatch):
    """Drive both halves of the on-PATH comparison independently."""

    def _set(*, resolved: str | None, which: str | None) -> None:
        # `get_uv_command` imports `resolve_uv` inside the call, so the module
        # attribute is what it reads.
        import openphysics.oscompat as oscompat

        monkeypatch.setattr(
            oscompat, "resolve_uv", lambda *, explicit_path=None: resolved
        )
        monkeypatch.setattr(python_capability.shutil, "which", lambda name: which)

    return _set


def test_a_path_resolvable_uv_renders_as_the_bare_command(uv) -> None:
    """Where `PATH` already reaches the same file the install recorded, the
    agent should type `uv`, not a path that only happens to also work."""
    uv(resolved=_ON_PATH, which=_ON_PATH)
    payload = get_uv_command(_context(enabled=True))
    assert payload == {"path": _ON_PATH, "on_path": True, "command": "uv"}
    assert format_uv_command_for_skill(payload) == "uv"


def test_a_managed_uv_off_path_renders_as_its_absolute_path(uv) -> None:
    """The real installed case: the journal recorded the managed copy, which
    `PATH` does not reach. A bare `uv` would send the agent to a different
    binary, or to none."""
    uv(resolved=_MANAGED, which=_ON_PATH)
    payload = get_uv_command(_context(enabled=True))
    assert payload == {"path": _MANAGED, "on_path": False, "command": _MANAGED}
    assert format_uv_command_for_skill(payload) == _MANAGED


def test_uv_absent_from_path_entirely_still_renders_the_resolved_path(uv) -> None:
    uv(resolved=_MANAGED, which=None)
    payload = get_uv_command(_context(enabled=True))
    assert payload is not None and payload["on_path"] is False
    assert format_uv_command_for_skill(payload) == _MANAGED


def test_no_resolvable_uv_yields_no_payload(uv) -> None:
    """Nothing to name. The formatter's fallback covers the prose."""
    uv(resolved=None, which=None)
    assert get_uv_command(_context(enabled=True)) is None


def test_a_disabled_capability_yields_no_payload(uv) -> None:
    uv(resolved=_ON_PATH, which=_ON_PATH)
    assert get_uv_command(_context(enabled=False)) is None


@pytest.mark.parametrize("relative", [False, True])
def test_the_project_config_override_is_handed_to_resolution(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, relative: bool,
) -> None:
    """`integration.uv_path` is an explicit override, and `resolve_uv` fails
    closed on it — so it must actually reach that call rather than being
    dropped for a lower layer."""
    import openphysics.oscompat as oscompat

    seen: list[str | None] = []

    def _resolve(*, explicit_path=None):
        seen.append(explicit_path)
        return _MANAGED

    monkeypatch.setattr(oscompat, "resolve_uv", _resolve)
    monkeypatch.setattr(python_capability.shutil, "which", lambda name: None)
    uv_path = str(tmp_path / "custom" / "uv")
    setting = "custom/uv" if relative else uv_path
    paths = SimpleNamespace(load_config=lambda: {"integration": {"uv_path": setting}})
    if relative:
        paths.root = tmp_path
    context = SimpleNamespace(
        capabilities={"python": {"enabled": True}},
        paths=paths,
    )

    assert get_uv_command(context) is not None
    assert seen == [uv_path]


def test_a_raising_dependency_degrades_to_no_payload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An uncaught exception here fails the entire compose, not one token."""
    import openphysics.oscompat as oscompat

    def _boom(*, explicit_path=None):
        raise OSError("journal unreadable")

    monkeypatch.setattr(oscompat, "resolve_uv", _boom)
    assert get_uv_command(_context(enabled=True)) is None


@pytest.mark.parametrize(
    "payload",
    [None, {}, {"command": ""}, {"command": None}, {"command": 3}, {"path": "/x"}],
)
def test_the_formatter_falls_back_to_a_usable_instruction(payload) -> None:
    """Composed prose reads "run `<cmd>` …", so the token can never render
    empty: a blank would leave the instruction without a verb."""
    assert format_uv_command_for_skill(payload) == "uv"
