"""The persisted role-set keying spine.

The spine that resolves a role-set key to its ``bundle_subscriptions`` entry is
an accumulation over every retained manifest, and rebuilding it means decoding
each manifest's JSON. It persists instead as one ``project_state_values``
record stamped with the manifest id it accumulates through: a composition folds
its own entries in as the row lands, and a reader whose newest manifest id
matches the stamp resolves keys without touching the manifest table. Every
other case — no record, an older stamp, an undecodable or misshapen value —
falls back to the scan and rewrites the record, so the manifest table stays the
single source of truth and a damaged record costs one rebuild.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest

from openphysics.service import BackendService
from openphysics.store import ensure_project


_RECORD_KEY = BackendService._ROLE_SET_SPINE_STATE_KEY


def _split_staff() -> list[dict[str, object]]:
    return [
        {
            "uid": f"main-{role}",
            "slot": "main",
            "enabled": True,
            "roles": [role],
            "model": None,
            "effort": None,
        }
        for role in ("orchestrator", "assistant")
    ]


def _joint_staff() -> list[dict[str, object]]:
    return [
        {
            "uid": "main-merged",
            "slot": "main",
            "enabled": True,
            "roles": ["assistant", "orchestrator"],
            "model": None,
            "effort": None,
        }
    ]


def _restaff(service: BackendService, staff: list[dict[str, object]]) -> None:
    config = service.store.load_config()
    config["staff"] = staff
    service.store.save_config(config)


def _composed(project_root: Path) -> BackendService:
    """A project whose one composition staffs split-AO (keys `orchestrator`,
    `assistant`)."""
    ensure_project(project_root)
    service = BackendService(project_root)
    _restaff(service, _split_staff())
    service.compose_skills()
    return service


def _count_scans(service: BackendService, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Count the manifest scans the spine falls back to."""
    calls = [0]
    real = service.store.list_manifest_role_set_entries

    def counted(**kwargs):
        calls[0] += 1
        return real(**kwargs)

    monkeypatch.setattr(service.store, "list_manifest_role_set_entries", counted)
    return calls


def _record(service: BackendService) -> dict:
    return service.store.get_state_value(_RECORD_KEY)


def _delete_record(service: BackendService) -> None:
    with service.store._write_transaction() as conn:
        conn.execute("DELETE FROM project_state_values WHERE key = ?", (_RECORD_KEY,))


def test_composition_stamps_the_record_with_its_own_manifest(
    project_root: Path,
) -> None:
    service = _composed(project_root)
    record = _record(service)

    assert record["manifest_id"] == service.store.newest_provider_artifact_manifest_id()
    assert sorted(record["entries"]) == ["assistant", "orchestrator"]
    assert record["entries"]["orchestrator"]["roles"] == ["orchestrator"]


def test_matching_stamp_resolves_keys_without_scanning(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _composed(project_root)

    # A fresh process: no memo, so the read is the cold path the record exists for.
    fresh = BackendService(project_root)
    calls = _count_scans(fresh, monkeypatch)

    assert fresh._roles_for_role_set_key("orchestrator") == ["orchestrator"]
    assert fresh._role_set_key_ever_composed("assistant")
    assert calls[0] == 0


def test_stale_stamp_heals_in_one_scan(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _composed(project_root)
    newest = service.store.newest_provider_artifact_manifest_id()
    service.store.set_state_value(
        _RECORD_KEY, {"manifest_id": "manifest-superseded", "entries": {}}
    )

    stale_reader = BackendService(project_root)
    calls = _count_scans(stale_reader, monkeypatch)
    assert stale_reader._roles_for_role_set_key("orchestrator") == ["orchestrator"]
    assert calls[0] == 1

    healed = _record(stale_reader)
    assert healed["manifest_id"] == newest
    assert sorted(healed["entries"]) == ["assistant", "orchestrator"]

    next_reader = BackendService(project_root)
    next_calls = _count_scans(next_reader, monkeypatch)
    assert next_reader._roles_for_role_set_key("orchestrator") == ["orchestrator"]
    assert next_calls[0] == 0


@pytest.mark.parametrize(
    "damage",
    ["undecodable", "not_a_mapping", "entries_not_a_mapping", "entry_not_a_mapping"],
)
def test_damaged_record_heals_in_one_scan(
    project_root: Path, monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    service = _composed(project_root)
    newest = service.store.newest_provider_artifact_manifest_id()
    if damage == "undecodable":
        with service.store._write_transaction() as conn:
            conn.execute(
                "UPDATE project_state_values SET value_json = ? WHERE key = ?",
                ("{not json at all", _RECORD_KEY),
            )
    elif damage == "not_a_mapping":
        service.store.set_state_value(_RECORD_KEY, ["orchestrator", "assistant"])
    elif damage == "entries_not_a_mapping":
        service.store.set_state_value(
            _RECORD_KEY, {"manifest_id": newest, "entries": ["orchestrator"]}
        )
    else:
        service.store.set_state_value(
            _RECORD_KEY, {"manifest_id": newest, "entries": {"orchestrator": "roles"}}
        )

    reader = BackendService(project_root)
    calls = _count_scans(reader, monkeypatch)
    # The damage never reaches the caller: the key resolves, off the scan.
    assert reader._roles_for_role_set_key("orchestrator") == ["orchestrator"]
    assert calls[0] == 1

    healed = _record(reader)
    assert healed["manifest_id"] == newest
    assert sorted(healed["entries"]) == ["assistant", "orchestrator"]

    next_reader = BackendService(project_root)
    next_calls = _count_scans(next_reader, monkeypatch)
    assert next_reader._roles_for_role_set_key("orchestrator") == ["orchestrator"]
    assert next_calls[0] == 0


def test_second_composition_merges_rather_than_replaces(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _composed(project_root)
    _restaff(service, _joint_staff())

    # The fold is incremental: the landing manifest's entries go onto the spine
    # the composition already holds, not onto a rebuilt one.
    calls = _count_scans(service, monkeypatch)
    service.compose_skills()
    assert calls[0] == 0

    record = _record(service)
    assert record["manifest_id"] == service.store.newest_provider_artifact_manifest_id()
    assert sorted(record["entries"]) == [
        "assistant",
        "orchestrator",
        "orchestrator--assistant",
    ]

    # The key the current composition dropped still resolves against the record,
    # which is what a wind-down thread reads.
    fresh = BackendService(project_root)
    fresh_calls = _count_scans(fresh, monkeypatch)
    assert fresh._roles_for_role_set_key("orchestrator") == ["orchestrator"]
    assert sorted(fresh._roles_for_role_set_key("orchestrator--assistant")) == [
        "assistant",
        "orchestrator",
    ]
    assert fresh_calls[0] == 0


def test_composition_in_a_fresh_process_extends_without_scanning(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _composed(project_root)

    # The restart case: the composition reads its base off the record, folds its
    # own entries in, and re-stamps — the manifest table is never scanned.
    restarted = BackendService(project_root)
    _restaff(restarted, _joint_staff())
    calls = _count_scans(restarted, monkeypatch)
    restarted.compose_skills()
    assert calls[0] == 0

    record = _record(restarted)
    assert record["manifest_id"] == restarted.store.newest_provider_artifact_manifest_id()
    assert sorted(record["entries"]) == [
        "assistant",
        "orchestrator",
        "orchestrator--assistant",
    ]


def _staff_override(
    service: BackendService, staff: list[dict[str, object]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Compose ``staff`` from this service without touching the shared config."""
    settings = service.get_settings()
    settings["staff"] = staff
    monkeypatch.setattr(service, "get_settings", lambda *a, **k: settings)


def test_overlapping_compositions_both_reach_the_record(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two compositions racing to land keep both of their keys.

    Both read the spine at the same epoch, the first inserts its manifest, the
    second inserts a newer one and folds first. The fold runs in the insert's
    own transaction, so fold order is insert order and the later manifest's
    fold already carries the earlier one — the store-side invariant this pins.

    Driven through ``_compose_skills_locked``, the body beneath the compose
    mutex: the mutex serializes ``compose_skills`` itself, so the two threads
    would otherwise queue instead of interleaving and never reach the insert
    together.
    """
    _composed(project_root)

    first = BackendService(project_root)
    second = BackendService(project_root)
    _staff_override(first, _joint_staff(), monkeypatch)
    _staff_override(second, _split_staff(), monkeypatch)

    first_at_insert = threading.Event()
    second_at_insert = threading.Event()
    first_inserted = threading.Event()
    second_done = threading.Event()

    first_insert = first.store.record_provider_artifact_manifest
    second_insert = second.store.record_provider_artifact_manifest

    def sequenced_first(**kwargs: Any) -> dict[str, Any]:
        # The spine base is read; hold until the other composition has read it
        # at the same epoch.
        first_at_insert.set()
        assert second_at_insert.wait(60)
        stored = first_insert(**kwargs)
        # Let the other land its newer manifest and fold, then fold this one.
        first_inserted.set()
        assert second_done.wait(60)
        return stored

    def sequenced_second(**kwargs: Any) -> dict[str, Any]:
        second_at_insert.set()
        assert first_inserted.wait(60)
        return second_insert(**kwargs)

    monkeypatch.setattr(
        first.store, "record_provider_artifact_manifest", sequenced_first
    )
    monkeypatch.setattr(
        second.store, "record_provider_artifact_manifest", sequenced_second
    )

    failures: list[BaseException] = []

    def compose(service: BackendService, done: threading.Event | None = None) -> None:
        try:
            service._compose_skills_locked()
        except BaseException as exc:  # surfaced by the assertion below
            failures.append(exc)
        finally:
            if done is not None:
                done.set()

    first_thread = threading.Thread(target=compose, args=(first,))
    second_thread = threading.Thread(target=compose, args=(second, second_done))
    first_thread.start()
    # The second composition starts once the first has rendered and is holding
    # at its insert, so the two never render over each other.
    assert first_at_insert.wait(60)
    second_thread.start()
    first_thread.join(120)
    second_thread.join(120)
    assert not failures
    assert not first_thread.is_alive() and not second_thread.is_alive()

    record = _record(second)
    assert record["manifest_id"] == second.store.newest_provider_artifact_manifest_id()
    assert sorted(record["entries"]) == [
        "assistant",
        "orchestrator",
        "orchestrator--assistant",
    ]

    # The key the first composition staffed is dispatchable, and the record a
    # fresh reader takes says so without a scan.
    fresh = BackendService(project_root)
    calls = _count_scans(fresh, monkeypatch)
    assert sorted(fresh._roles_for_role_set_key("orchestrator--assistant")) == [
        "assistant",
        "orchestrator",
    ]
    assert fresh._role_set_key_ever_composed("orchestrator--assistant")
    assert calls[0] == 0


def test_store_direct_manifest_folds_without_the_service(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A manifest recorded through the store alone still reaches the record.

    The fold belongs to the insert, so there is no path that lands a manifest
    row the record does not account for.
    """
    service = _composed(project_root)
    service.store.record_provider_artifact_manifest(
        provider="claude_code",
        provider_adapter_version="claude_code:0.1",
        staffing_snapshot=[],
        settings_snapshot={},
        capability_snapshot={},
        source_inputs_hash="source",
        provider_inputs_hash="provider",
        stale_check_hash="stale",
        diagnostics=[],
        manifest={
            "manifest_version": 2,
            "composition": {
                "bundle_subscriptions": [
                    {"key": "coder--coder-critic", "roles": ["coder", "coder-critic"]}
                ]
            },
        },
    )

    reader = BackendService(project_root)
    calls = _count_scans(reader, monkeypatch)
    assert reader._roles_for_role_set_key("coder--coder-critic") == [
        "coder",
        "coder-critic",
    ]
    assert reader._roles_for_role_set_key("orchestrator") == ["orchestrator"]
    assert calls[0] == 0


def test_record_survives_manifest_slimming_and_a_deletion(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Nothing prunes `project_state_values`; the retention that does run over
    # this data is manifest slimming, which keeps `bundle_subscriptions` — so
    # both the record and the scan behind it span the slimmed rows.
    service = _composed(project_root)
    for staff in (_joint_staff(), _split_staff(), _joint_staff(), _split_staff()):
        _restaff(service, staff)
        service.compose_skills()

    rows = service.store.list_provider_artifact_manifests(limit=20)
    assert any(row["manifest"].get("slimmed") for row in rows)

    expected = _record(service)
    assert sorted(expected["entries"]) == [
        "assistant",
        "orchestrator",
        "orchestrator--assistant",
    ]

    _delete_record(service)
    assert _record(service) is None

    rebuilt_reader = BackendService(project_root)
    calls = _count_scans(rebuilt_reader, monkeypatch)
    assert rebuilt_reader._roles_for_role_set_key("orchestrator") == ["orchestrator"]
    assert calls[0] == 1
    assert _record(rebuilt_reader) == expected
