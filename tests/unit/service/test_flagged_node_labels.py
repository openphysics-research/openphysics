"""`list_flagged_node_labels` — the targets-board suggested-node warning source."""

from __future__ import annotations

from pathlib import Path

from openphysics.service import BackendService


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    return service


def test_lists_only_flagged_node_labels(project_root: Path) -> None:
    service = _service(project_root)
    for label in ("A", "B", "C"):
        service.store.store_node(
            label=label,
            description=label.lower(),
            content=rf"${label.lower()}$",
            variables_introduced=[label.lower()],
            variables_used=[],
            assumptions=[],
        )
    # Nothing flagged → empty, so the warning never fires.
    assert service.list_flagged_node_labels() == []
    service.store.flag_node(label="B", reason="units off", actor="human")
    assert service.list_flagged_node_labels() == ["B"]
    # Clearing the flag drops it back out.
    service.store.flag_node(label="B", flagged=False, actor="human")
    assert service.list_flagged_node_labels() == []
