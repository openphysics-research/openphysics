"""Golden snapshots of composed bundles.

Composes a canonical fixture staffing (split-AO mains + Calculator — inducing
the Calculator-Critic) with every tool-bearing/language capability enabled
(dual-CAS mathematica+maple, latex, python, julia, literature), substitution
probes stubbed for determinism, and diffs every bundle body against the
committed goldens under ``golden/``. The breadth is deliberate: the goldens
must capture multi-capability injection (several "From <Capability>:" lines,
contribution dedupe, the ad-hoc-dependency rules) — the composition surface
most likely to regress.

A diff means the composition output changed. If the change is intended,
regenerate deliberately:

    OPENPHYSICS_UPDATE_SNAPSHOTS=1 pytest tests/contract/skill-composition-snapshots

and commit the updated goldens with the change that caused them.
"""

from __future__ import annotations

import difflib
import os
import re
from pathlib import Path

import pytest

from openphysics.skills import compose_instruction_bundles, load_builtin_source_library

GOLDEN_DIR = Path(__file__).resolve().parent / "golden"
UPDATE = os.environ.get("OPENPHYSICS_UPDATE_SNAPSHOTS") == "1"

_STAFF = [
    {"uid": "fixture-assistant", "slot": "main", "enabled": True, "roles": ["assistant"], "model": None, "effort": None},
    {"uid": "fixture-orchestrator", "slot": "main", "enabled": True, "roles": ["orchestrator"], "model": None, "effort": None},
    {"uid": "fixture-calculator", "slot": "subagent", "enabled": True, "roles": ["calculator"], "model": None, "effort": None},
]
_CAPABILITIES = {
    "mathematica": {"enabled": True},
    "maple": {"enabled": True},
    "latex": {"enabled": True},
    "python": {"enabled": True},
    "julia": {"enabled": True},
    "literature": {"enabled": True},
    "git": {"enabled": True},
}
# Compose-state keys the fixture deliberately leaves unset, so a fragment gating
# on one composes as it does for a project that never set it. Every other key in
# the registry is carried below; `test_the_fixture_triages_every_compose_state_key`
# holds the two sets to a partition, so a key added to the registry has to be
# placed in one of them rather than silently blanking whatever gates on it.
_UNSET_COMPOSE_STATE_KEYS = {
    "state.harness",
    "state.auto_flag_clearing",
    "state.labels_locked",
    "state.digester_emit_prenodes",
    "state.digester_notes_enabled",
    "state.cartography_enabled",
    "state.mathematica_active",
    "state.maple_active",
    "state.latex_active",
    "state.python_active",
    "state.julia_active",
    "state.git_active",
    "state.literature_active",
    "state.cartography_active",
    "state.sympy_active",
    "state.mpmath_active",
    "state.symbolics_active",
    "state.diffeq_active",
    # Bundle-shape key: the compositor derives it per member from the roles it
    # is composing, whatever the fixture supplies — deliberately not
    # fixture-triaged state.
    "state.bundle_has_assistant",
}
_COMPOSE_STATE_KEYS = {
    "state.allow_adhoc_dependencies": True,
    # The config-backed keys body-level conditional blocks switch on; absent
    # keys fail every arm and silently blank the fragment, so the fixture
    # carries the vocab default the state builder would supply.
    "state.knowledge_source_strictness": "graph-or-papers",
    # The fixture staffs split mains (assistant + orchestrator), for which
    # BackendService._derive_merged_main yields False. Without the key, every
    # `state.merged_main: false` fragment — the Assistant<->Orchestrator
    # coordination contract — silently blanks out of the goldens.
    "state.merged_main": False,
}


def _safe_name(bundle_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", bundle_id) + ".md"


def _compose_fixture(
    monkeypatch: pytest.MonkeyPatch,
    *,
    staff: list[dict] | None = None,
    extra_state: dict | None = None,
) -> dict[str, str]:
    """Compose the fixture and return {bundle_id: body} with stubbed probes.

    ``staff`` / ``extra_state`` support the variant snapshots (joint-main,
    codex-harness) in ``test_composition_snapshot_variants.py``; the default
    fixture is unchanged.
    """
    from openphysics.capabilities import julia as julia_module
    from openphysics.capabilities import maple as maple_module
    from openphysics.capabilities import mathematica as mathematica_module
    from openphysics.capabilities import python as python_module
    from openphysics.skills import ComposeState

    monkeypatch.setattr(
        mathematica_module,
        "get_version",
        lambda: {"version": "14.0.0", "raw": "WolframScript 14.0.0"},
    )
    monkeypatch.setattr(mathematica_module, "list_libraries", lambda: [])
    monkeypatch.setattr(maple_module, "get_version", lambda: {"version": "2026.0"})
    monkeypatch.setattr(maple_module, "list_libraries", lambda: [])
    monkeypatch.setattr(
        python_module,
        "get_version",
        lambda: {
            "version": "3.12.0",
            "raw": "Python 3.12.0",
            # The project venv's interpreter; the goldens carry a placeholder
            # for the one machine-specific part of it.
            "path": "<project>/.venv/bin/python",
            "command": "<project>/.venv/bin/python",
        },
    )
    monkeypatch.setattr(
        julia_module,
        "get_version",
        lambda: {"interpreter": "julia", "version": "1.11.0", "raw": "julia version 1.11.0"},
    )
    # uv resolves through the backend install's provision journal, so whether a
    # host renders the bare command or an absolute path depends on whether that
    # journal recorded a system uv or the managed copy. Pinned to the on-PATH
    # arm: a real machine-independent value rather than a placeholder, so the
    # goldens never carry a developer's install layout.
    monkeypatch.setattr(
        python_module,
        "get_uv_command",
        lambda context=None: {"path": "uv", "on_path": True, "command": "uv"},
    )
    # The install directory is the machine-specific system token the compositor
    # itself supplies; the goldens carry a placeholder for it.
    from openphysics.skills import compositor as compositor_module

    monkeypatch.setattr(
        compositor_module, "backend_install_dir", lambda: "<backend-install-dir>"
    )

    library = load_builtin_source_library()
    state = dict(_COMPOSE_STATE_KEYS)
    state.update(extra_state or {})
    result = compose_instruction_bundles(
        library,
        staff if staff is not None else _STAFF,
        _CAPABILITIES,
        compose_state=ComposeState(state=state),
    )
    assert result.ok, [d for d in result.diagnostics if d.severity == "error"]
    return {bundle.bundle_id: str(bundle.body) for bundle in result.bundles}


def test_composed_bundles_match_goldens(monkeypatch: pytest.MonkeyPatch) -> None:
    bodies = _compose_fixture(monkeypatch)

    if UPDATE:
        GOLDEN_DIR.mkdir(exist_ok=True)
        for stale in GOLDEN_DIR.glob("*.md"):
            stale.unlink()
        for bundle_id, body in bodies.items():
            (GOLDEN_DIR / _safe_name(bundle_id)).write_text(body, encoding="utf-8")
        return

    assert GOLDEN_DIR.is_dir(), (
        "No goldens committed yet; generate them with "
        "OPENPHYSICS_UPDATE_SNAPSHOTS=1 pytest tests/contract/skill-composition-snapshots"
    )

    expected_files = {_safe_name(bundle_id) for bundle_id in bodies}
    on_disk = {p.name for p in GOLDEN_DIR.glob("*.md")}
    assert expected_files == on_disk, (
        f"Bundle set changed. Missing goldens: {sorted(expected_files - on_disk)}; "
        f"orphaned goldens: {sorted(on_disk - expected_files)}. "
        "Regenerate deliberately with OPENPHYSICS_UPDATE_SNAPSHOTS=1."
    )

    diffs: list[str] = []
    for bundle_id, body in sorted(bodies.items()):
        golden = (GOLDEN_DIR / _safe_name(bundle_id)).read_text(encoding="utf-8")
        if body != golden:
            delta = "\n".join(
                difflib.unified_diff(
                    golden.splitlines(),
                    body.splitlines(),
                    fromfile=f"golden/{_safe_name(bundle_id)}",
                    tofile=f"composed:{bundle_id}",
                    lineterm="",
                )
            )
            diffs.append(delta)
    assert not diffs, (
        "Composed bundles diverge from committed goldens; if intended, regenerate "
        "with OPENPHYSICS_UPDATE_SNAPSHOTS=1 and commit.\n\n" + "\n\n".join(diffs)
    )


#: Substitution callables the fixture monkeypatches. Every one is a host probe
#: — `skill-authoring.md` §4.2 states these values are environment-derived
#: ("host probes, resolved paths"), so an unstubbed one bakes whatever the
#: machine that regenerated the goldens happened to hold into a committed file.
_STUBBED_SUBSTITUTION_CALLABLES = {
    "openphysics.capabilities.julia.get_version",
    "openphysics.capabilities.maple.get_version",
    "openphysics.capabilities.maple.list_libraries",
    "openphysics.capabilities.mathematica.get_version",
    "openphysics.capabilities.mathematica.list_libraries",
    "openphysics.capabilities.python.get_uv_command",
    "openphysics.capabilities.python.get_version",
}
#: The rest: these read only the capability config the fixture itself supplies
#: in `_CAPABILITIES`, so they are already deterministic and stubbing them would
#: hide the config plumbing the goldens are meant to exercise.
_CONFIG_ONLY_SUBSTITUTION_CALLABLES = {
    "openphysics.capabilities.maple.get_timeout_seconds",
    "openphysics.capabilities.mathematica.get_timeout_seconds",
}


def test_the_fixture_triages_every_substitution_callable() -> None:
    """The callables the fixture stubs and the ones it deliberately lets run
    partition every substitution the builtin library declares.

    A host probe neither stubbed nor triaged writes the regenerating machine's
    own answer into a golden — a resolved absolute path, an installed version —
    and the file then only matches on machines that answer identically.
    """
    library = load_builtin_source_library()
    declared = {
        source.source_callable
        for meta in (
            list(library.list_capability_metadata()) + list(library.list_guide_metadata())
        )
        for source in meta.provides_substitutions
    }

    assert not _STUBBED_SUBSTITUTION_CALLABLES & _CONFIG_ONLY_SUBSTITUTION_CALLABLES, (
        sorted(_STUBBED_SUBSTITUTION_CALLABLES & _CONFIG_ONLY_SUBSTITUTION_CALLABLES)
    )
    triaged = _STUBBED_SUBSTITUTION_CALLABLES | _CONFIG_ONLY_SUBSTITUTION_CALLABLES
    assert triaged == declared, (
        "substitution callables the fixture does not triage: "
        f"{sorted(declared - triaged)}; callables the fixture names that the "
        f"library does not declare: {sorted(triaged - declared)}"
    )


def test_the_fixture_triages_every_compose_state_key() -> None:
    """The fixture's ``state.*`` keys and the ones it leaves unset partition the
    compose-time registry.

    ``compose_state_snapshot`` builds its ``ComposeState`` from that registry, so
    a key the fixture neither sets nor lists is one the goldens were regenerated
    against without anyone deciding what it should hold — and a body-level block
    switching on it fails every arm and blanks out of the golden it belongs in.
    """
    from openphysics.skills.composer.state_namespaces import COMPOSE_STATE_KEYS

    carried = set(_COMPOSE_STATE_KEYS)

    assert not carried & _UNSET_COMPOSE_STATE_KEYS, sorted(
        carried & _UNSET_COMPOSE_STATE_KEYS
    )
    assert carried | _UNSET_COMPOSE_STATE_KEYS == set(COMPOSE_STATE_KEYS), (
        "compose-state keys the fixture does not triage: "
        f"{sorted(set(COMPOSE_STATE_KEYS) - carried - _UNSET_COMPOSE_STATE_KEYS)}; "
        "keys the fixture names that the registry does not have: "
        f"{sorted((carried | _UNSET_COMPOSE_STATE_KEYS) - set(COMPOSE_STATE_KEYS))}"
    )
