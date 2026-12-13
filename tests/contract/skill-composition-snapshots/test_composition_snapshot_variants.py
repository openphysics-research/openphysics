"""Variant composition snapshots: the joint main and the Codex harness.

The primary golden set (`golden/`) renders split mains with `state.harness`
unset. These variants pin the two other shapes the prose program's
phase-boundary reads need:

- `golden-joint/`: the merged `staff.orchestrator--assistant` bundle
  (`state.merged_main: true`), the artifact a joint-AO review reads.
- `golden-codex/`: the two split main bundles composed under
  `state.harness: codex` — the render in which the harness-gated `codex_*`
  rules appear at all — plus the two guides whose bodies name a skill to
  invoke, which is where the harness's `$` invocation character shows.

Each variant persists only the bundles that differ from the primary set.
Regenerate deliberately, together with the primary goldens:

    OPENPHYSICS_UPDATE_SNAPSHOTS=1 pytest tests/contract/skill-composition-snapshots
"""

from __future__ import annotations

import difflib
from pathlib import Path

import pytest

import importlib.util as _ilu
import sys as _sys

_spec = _ilu.spec_from_file_location(
    "_composition_snapshots_primary",
    Path(__file__).parent / "test_composition_snapshots.py",
)
_primary = _ilu.module_from_spec(_spec)
_sys.modules.setdefault("_composition_snapshots_primary", _primary)
assert _spec.loader is not None
_spec.loader.exec_module(_primary)
UPDATE = _primary.UPDATE
_compose_fixture = _primary._compose_fixture
_safe_name = _primary._safe_name

_JOINT_GOLDEN_DIR = Path(__file__).parent / "golden-joint"
_CODEX_GOLDEN_DIR = Path(__file__).parent / "golden-codex"

_JOINT_STAFF = [
    {"uid": "fixture-joint-main", "slot": "main", "enabled": True,
     "roles": ["orchestrator", "assistant"], "model": None, "effort": None},
    {"uid": "fixture-calculator", "slot": "subagent", "enabled": True,
     "roles": ["calculator"], "model": None, "effort": None},
]


def _check_or_update(golden_dir: Path, bodies: dict[str, str], keep: set[str]) -> None:
    kept = {bundle_id: body for bundle_id, body in bodies.items() if bundle_id in keep}
    assert set(kept) == keep, f"fixture did not compose {sorted(keep - set(kept))}"
    if UPDATE:
        golden_dir.mkdir(exist_ok=True)
        for stale in golden_dir.glob("*.md"):
            stale.unlink()
        for bundle_id, body in kept.items():
            (golden_dir / _safe_name(bundle_id)).write_text(body, encoding="utf-8")
        return
    assert golden_dir.is_dir(), (
        f"No goldens at {golden_dir.name}; generate with "
        "OPENPHYSICS_UPDATE_SNAPSHOTS=1 pytest tests/contract/skill-composition-snapshots"
    )
    diffs: list[str] = []
    for bundle_id, body in sorted(kept.items()):
        golden = (golden_dir / _safe_name(bundle_id)).read_text(encoding="utf-8")
        if body != golden:
            diffs.append(
                "\n".join(
                    difflib.unified_diff(
                        golden.splitlines(),
                        body.splitlines(),
                        fromfile=f"{golden_dir.name}/{_safe_name(bundle_id)}",
                        tofile=f"composed:{bundle_id}",
                        lineterm="",
                    )
                )
            )
    assert not diffs, (
        "Variant bundles diverge from committed goldens; if intended, regenerate "
        "with OPENPHYSICS_UPDATE_SNAPSHOTS=1 and commit.\n\n" + "\n\n".join(diffs)
    )


def test_joint_main_bundle_matches_golden(monkeypatch: pytest.MonkeyPatch) -> None:
    bodies = _compose_fixture(
        monkeypatch,
        staff=_JOINT_STAFF,
        extra_state={"state.merged_main": True},
    )
    _check_or_update(_JOINT_GOLDEN_DIR, bodies, {"staff.orchestrator--assistant"})


def test_codex_harness_main_bundles_match_goldens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bodies = _compose_fixture(
        monkeypatch,
        extra_state={"state.harness": "codex", "state.skill_prefix": "$"},
    )
    _check_or_update(
        _CODEX_GOLDEN_DIR,
        bodies,
        {
            "staff.assistant",
            "staff.orchestrator",
            # The two guide bodies that name a skill to invoke: the generated
            # cold-open sentence and the authored split-AO entry point. Guide
            # bodies compose once for every harness, so these pin the `$`
            # Codex spells a skill invocation with.
            "guide.wizard",
            "guide.openphysics",
        },
    )
