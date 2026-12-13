"""The loop's reports are read from the whole revision, however many it holds.

A loop whose author has no Critic has no round cap, and an Analyst's reports
sit on the same revision, so a revision can hold more reports than any fixed
window: the closing report is still the newest of them.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.service import BackendService


def test_the_closing_report_of_a_revision_of_201_reports_is_its_newest(
    tmp_path: Path,
) -> None:
    service = BackendService(tmp_path / "proj")
    service.initialize_project()
    service.compose_skills()
    target_id = str(
        service.store.target_create(
            label="LONG_LOOP", type="essential", deliverables=["x"],
            actor="human", state="ready",
        )["id"]
    )
    ids = []
    for round_ in range(201):
        brief_id = service.store.upsert_communication(
            kind="brief", role_set="scout", target_id=target_id,
            revision=0, round=round_, payload={"objective": "survey"},
        )["id"]
        ids.append(
            service.store.upsert_communication(
                kind="report", role_set="scout", target_id=target_id,
                revision=0, round=round_, brief_id=brief_id,
                payload={"summary": f"scout r{round_}"},
            )["id"]
        )

    assert len(service._loop_reports(target_id)) == 201
    assert service._closing_report(target_id, None)["id"] == ids[-1]
