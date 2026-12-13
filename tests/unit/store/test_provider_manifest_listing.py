"""The metadata listing read over ``provider_artifact_manifests``.

``list_skill_manifests`` serves a listing — manifest identity, provenance and
staleness, plus the render targets its target picker offers for the newest
manifest. The recorded payloads behind those rows (``manifest_json`` runs
~116 KB) belong to ``list_provider_artifact_manifests``, which the artifact
preview, the artifact diff and the readiness compose signals read.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.store import ensure_project


_METADATA_FIELDS = {
    "manifest_id",
    "manifest_version",
    "provider",
    "provider_adapter_version",
    "project_fingerprint",
    "source_inputs_hash",
    "provider_inputs_hash",
    "stale_check_hash",
    "generated_at",
}


def _record(store, provider: str, index: int) -> str:
    stored = store.record_provider_artifact_manifest(
        provider=provider,
        provider_adapter_version=f"{provider}:0.1",
        staffing_snapshot=[{"uid": f"main-{index}", "slot": "main"}],
        settings_snapshot={"provider": provider, "bulk": "s" * 512},
        capability_snapshot={"mathematica": {"enabled": True}},
        source_inputs_hash=f"source-{index}",
        provider_inputs_hash=f"provider-{index}",
        stale_check_hash=f"stale-{index}",
        diagnostics=[{"severity": "info", "code": f"NOTE_{index}"}],
        manifest={
            "manifest_version": 2,
            "composition": {
                "bundle_subscriptions": [{"key": f"calculator-{index}"}],
                "stale_check_hash": f"stale-{index}",
            },
            "render_targets": [
                {"target_id": f"target-{index}", "destination": f"out/{index}.md"}
            ],
            # The bulk a listing must not carry.
            "diagnostic_report": {"bundles": ["b" * 4096]},
            "bundle_size_metrics": {"staff": ["m" * 4096]},
        },
    )
    return str(stored["manifest_id"])


def test_listing_is_metadata_plus_the_newest_manifest_render_targets(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    # Deeper than the retained-full window, so the listing spans rows retention
    # has already slimmed as well as rows it has not.
    for index in range(5):
        _record(store, "claude_code", index)

    summaries = store.list_provider_artifact_manifest_summaries(limit=10)

    assert [row["stale_check_hash"] for row in summaries] == [
        f"stale-{index}" for index in (4, 3, 2, 1, 0)
    ]
    assert set(summaries[0]) == _METADATA_FIELDS | {"manifest"}
    assert summaries[0]["manifest"] == {
        "render_targets": [{"target_id": "target-4", "destination": "out/4.md"}]
    }
    assert summaries[0]["manifest_version"] == 2
    assert summaries[0]["provider_adapter_version"] == "claude_code:0.1"
    assert summaries[0]["generated_at"]
    # Only the newest manifest's targets are offered, so the rows below it stay
    # metadata.
    assert all(set(row) == _METADATA_FIELDS for row in summaries[1:])


def test_listing_leaves_the_recorded_payloads_to_the_full_read(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    _record(store, "claude_code", 0)

    summary = store.list_provider_artifact_manifest_summaries(limit=10)[0]
    full = store.list_provider_artifact_manifests(limit=10)[0]

    for field in ("staffing_snapshot", "settings_snapshot", "capability_snapshot", "diagnostics"):
        assert field not in summary
        assert field in full
    assert "diagnostic_report" not in summary["manifest"]
    assert "composition" not in summary["manifest"]
    assert full["manifest"]["diagnostic_report"]
    assert full["manifest"]["composition"]["stale_check_hash"] == "stale-0"


def test_listing_scopes_to_one_provider_like_the_full_read(project_root: Path) -> None:
    store = ensure_project(project_root)
    _record(store, "claude_code", 0)
    _record(store, "codex", 1)

    unscoped = store.list_provider_artifact_manifest_summaries(limit=10)
    scoped = store.list_provider_artifact_manifest_summaries(
        limit=10, provider="claude_code"
    )

    assert {row["provider"] for row in unscoped} == {"claude_code", "codex"}
    assert [row["provider"] for row in scoped] == ["claude_code"]
    # The render targets follow the scope's newest row, not the table's.
    assert unscoped[0]["manifest"]["render_targets"][0]["target_id"] == "target-1"
    assert scoped[0]["manifest"]["render_targets"][0]["target_id"] == "target-0"


def test_listing_before_any_composition_is_empty(project_root: Path) -> None:
    store = ensure_project(project_root)

    assert store.list_provider_artifact_manifest_summaries(limit=10) == []
