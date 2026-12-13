"""Retention slimming on ``provider_artifact_manifests``.

Superseded rows keep exactly the keying-spine subtree
(``composition.bundle_subscriptions``); the newest ``_KEEP_FULL_MANIFESTS``
rows per provider keep the full manifest for the artifact-preview surface.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.store import ensure_project
from openphysics.store.provider_manifests import _KEEP_FULL_MANIFESTS


def _record(store, provider: str, index: int) -> None:
    store.record_provider_artifact_manifest(
        provider=provider,
        provider_adapter_version=f"{provider}:0.1",
        staffing_snapshot=[],
        settings_snapshot={},
        capability_snapshot={},
        source_inputs_hash=f"source-{index}",
        provider_inputs_hash=f"provider-{index}",
        stale_check_hash=f"stale-{index}",
        diagnostics=[],
        manifest={
            "manifest_version": 2,
            "composition": {
                "bundle_subscriptions": [
                    {
                        "key": f"coder-critic-{index}",
                        "roles": ["coder-critic"],
                        "status_instructions": ["status_instruction.dependency_cycle"],
                    }
                ],
                "stale_check_hash": f"stale-{index}",
            },
            "render_targets": [{"target_id": f"target-{index}"}],
            "diagnostic_report": {"bundles": ["x" * 64]},
        },
    )


def test_superseded_rows_slim_to_the_keying_spine(project_root: Path) -> None:
    store = ensure_project(project_root)
    total = _KEEP_FULL_MANIFESTS + 2
    for index in range(total):
        _record(store, "claude_code", index)

    rows = store.list_provider_artifact_manifests(limit=-1, provider="claude_code")
    assert len(rows) == total

    full, slimmed = rows[:_KEEP_FULL_MANIFESTS], rows[_KEEP_FULL_MANIFESTS:]
    for row in full:
        assert row["manifest"].get("slimmed") is None
        assert row["manifest"]["render_targets"]
    for index, row in zip((1, 0), slimmed):
        assert row["manifest"]["slimmed"] is True
        assert "render_targets" not in row["manifest"]
        assert "diagnostic_report" not in row["manifest"]
        # The keying spine survives verbatim: key, roles, status_instructions.
        assert row["manifest"]["composition"]["bundle_subscriptions"] == [
            {
                "key": f"coder-critic-{index}",
                "roles": ["coder-critic"],
                "status_instructions": ["status_instruction.dependency_cycle"],
            }
        ]


def test_slimming_is_per_provider(project_root: Path) -> None:
    store = ensure_project(project_root)
    for index in range(_KEEP_FULL_MANIFESTS + 1):
        _record(store, "claude_code", index)
    _record(store, "codex", 99)

    codex_rows = store.list_provider_artifact_manifests(limit=-1, provider="codex")
    assert len(codex_rows) == 1
    assert codex_rows[0]["manifest"].get("slimmed") is None

    claude_rows = store.list_provider_artifact_manifests(
        limit=-1, provider="claude_code"
    )
    assert [bool(r["manifest"].get("slimmed")) for r in claude_rows] == [
        False,
        False,
        False,
        True,
    ]


def test_repeated_records_leave_slimmed_rows_stable(project_root: Path) -> None:
    store = ensure_project(project_root)
    for index in range(_KEEP_FULL_MANIFESTS + 3):
        _record(store, "claude_code", index)
    before = store.list_provider_artifact_manifests(limit=-1, provider="claude_code")

    _record(store, "claude_code", 100)
    after = store.list_provider_artifact_manifests(limit=-1, provider="claude_code")

    assert len(after) == len(before) + 1
    # Every previously slimmed row is byte-stable; one more row joined them.
    slim_before = [r["manifest"] for r in before if r["manifest"].get("slimmed")]
    slim_after = [r["manifest"] for r in after if r["manifest"].get("slimmed")]
    assert len(slim_after) == len(slim_before) + 1
    for manifest in slim_before:
        assert manifest in slim_after
