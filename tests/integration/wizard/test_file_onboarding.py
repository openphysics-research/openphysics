"""Document import: the wizard's page-2 list and the Literature panel copy
user-selected files into the project's import folder through
``POST /literature/import``, record them in the onboarded-files manifest, and
seed one draft target per imported root. ``POST /literature/material-remove``
is the only path that deletes an import: one confirmed row at a time, its copy
and — while still the untouched seed — its target.

The copy is always a copy (never a move), so the user's originals are
untouched, and initialization itself brings nothing in.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.service import BackendService


STEP1 = {"provider": "claude_code", "assistant_orchestrator": "split"}
SEED_PREFIX = "Integrate onboarded material: "


def _initialized(project_root: Path) -> tuple[BackendService, TestClient]:
    backend = BackendService(project_root, process="daemon")
    client = TestClient(create_app(service=backend))
    response = client.post("/project/initialize", json=STEP1)
    assert response.status_code == 200, response.text
    return backend, client


def _import(client: TestClient, *paths: str | dict) -> dict:
    response = client.post("/literature/import", json={"paths": list(paths)})
    assert response.status_code == 200, response.text
    return response.json()


def _seeds(client: TestClient) -> dict[str, dict]:
    return {
        t["label"]: t
        for t in client.get("/targets").json()
        if t["label"].startswith(SEED_PREFIX)
    }


def _without_import_ids(rows: list[dict]) -> list[dict]:
    """The manifest rows with their born-with ``import_id`` projected away.

    Every row carries one (`contracts/sharing.md`, the `imported_material`
    family); these assertions are about the path and the stance.
    """
    for row in rows:
        assert row["import_id"].startswith("imp-"), row
    return [{k: v for k, v in row.items() if k != "import_id"} for row in rows]


def test_import_records_source_paths_in_log(
    project_root: Path, tmp_path: Path, monkeypatch
) -> None:
    """An import stages arbitrary host files into the agent-readable import
    folder. The destination manifest keeps only basenames, so the source paths
    are recorded in the log — a confused-caller copy of sensitive files is then
    auditable."""
    source = tmp_path / "secret_notes.md"
    source.write_text("sensitive")
    backend = BackendService(project_root, process="daemon")

    calls: list[tuple] = []
    monkeypatch.setattr(backend.logger, "info", lambda *a, **k: calls.append((a, k)))

    copied, skipped = backend._copy_onboard_paths([(str(source), "do_not_build")])
    assert _without_import_ids(copied) == [
        {"path": "openphysics-imports/secret_notes.md", "build_policy": "do_not_build"}
    ]
    assert skipped == []

    onboard_ctx = [
        k.get("context", {})
        for a, k in calls
        if len(a) >= 2 and a[1] == "onboard_paths_copied"
    ]
    assert onboard_ctx and str(source) in onboard_ctx[0]["sources"]


@pytest.mark.parametrize("kind", ["locked", "long"])
def test_inaccessible_onboarding_path_leaves_the_readable_sources_available(
    project_root: Path, tmp_path: Path, chmod, kind: str,
) -> None:
    backend = BackendService(project_root, process="daemon")
    locked = tmp_path / "locked"
    locked.mkdir()
    inaccessible = locked / "hidden.txt"
    inaccessible.write_text("hidden")
    if kind == "locked":
        chmod(locked, 0)
        reason = "Permission denied"
    else:
        inaccessible = tmp_path / ("x" * 300)
        reason = "File name too long"
    visible = tmp_path / "visible.txt"
    visible.write_text("visible")
    items = [(str(path), "do_not_build") for path in (inaccessible, visible)]

    assert backend._count_onboard_files(items) == 1
    copied, skipped = backend._copy_onboard_paths(items)

    assert [row["path"] for row in copied] == ["openphysics-imports/visible.txt"]
    assert skipped == [{
        "path": str(inaccessible),
        "error": f"The source path could not be accessed ({reason}).",
    }]


def test_inaccessible_import_destination_is_left_alone(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import errno
    import os

    backend = BackendService(project_root, process="daemon")
    source = tmp_path / "source.txt"
    source.write_text("source")
    destination = project_root / "openphysics-imports" / source.name
    destination.parent.mkdir()
    destination.write_text("previous import")
    original_lstat = os.lstat

    def lstat(path, *args, **kwargs):
        if os.fspath(path) == str(destination):
            raise OSError(errno.EIO, "Input/output error", str(destination))
        return original_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat)
    copied, skipped = backend._copy_onboard_paths([(str(source), "do_not_build")])

    assert copied == []
    assert skipped == [{
        "path": str(source),
        "error": (
            "The import destination 'openphysics-imports/source.txt' could not be accessed "
            "(Input/output error)."
        ),
    }]
    assert destination.read_text() == "previous import"


@pytest.mark.parametrize("blocked", ["file", "listing", "destination-root"])
def test_onboarding_names_the_access_failure_at_copy_time(
    project_root: Path, tmp_path: Path, chmod, blocked: str,
) -> None:
    backend = BackendService(project_root, process="daemon")
    source = tmp_path / "source"
    if blocked == "listing":
        source.mkdir()
        (source / "notes.txt").touch()
        chmod(source, 0o311)
    else:
        source.write_text("notes")
    expected = "The source path could not be accessed (Permission denied)."
    if blocked == "file":
        chmod(source, 0)
    elif blocked == "destination-root":
        parent = tmp_path / "sealed"
        target = parent / "nested"
        target.mkdir(parents=True)
        (project_root / "openphysics-imports").symlink_to(target, target_is_directory=True)
        chmod(parent, 0)
        expected = "The import destination 'openphysics-imports' could not be accessed (Permission denied)."

    copied, skipped = backend._copy_onboard_paths([(str(source), "do_not_build")])

    assert copied == []
    assert skipped == [{"path": str(source), "error": expected}]


def test_imported_file_is_copied_manifested_and_seeds_a_draft_target(
    project_root: Path, tmp_path: Path
) -> None:
    source = tmp_path / "my_notes.md"
    source.write_text("# Existing notes\nSome physics I already wrote.\n")
    _, client = _initialized(project_root)

    outcome = _import(client, {"path": str(source), "build_policy": "buildable"})
    assert _without_import_ids(outcome["files"]) == [
        {"path": "openphysics-imports/my_notes.md", "build_policy": "buildable"}
    ]
    assert outcome["skipped"] == []

    # Always copy: the file lands under openphysics-imports/, original intact.
    copied = project_root / "openphysics-imports" / "my_notes.md"
    assert copied.is_file()
    assert copied.read_text() == source.read_text()
    assert source.is_file()

    # The manifest is surfaced by the wizard state-read, stance included.
    payload = client.get("/project/wizard-state").json()
    assert _without_import_ids(payload["onboarded_files"]) == [
        {"path": "openphysics-imports/my_notes.md", "build_policy": "buildable"}
    ]

    # One draft target per imported root, labeled by basename, carrying a
    # deliverable so the user can accept it without an edit.
    seeds = _seeds(client)
    assert list(seeds) == [f"{SEED_PREFIX}my_notes.md"]
    seed = seeds[f"{SEED_PREFIX}my_notes.md"]
    assert seed["state"] == "draft"
    assert seed["deliverables"]
    # The imported path lives in the structured suggested_artifacts field, not
    # embedded in the instruction prose.
    assert seed["suggested_artifacts"] == ["openphysics-imports/my_notes.md"]
    assert "openphysics-imports/my_notes.md" not in " ".join(
        seed["one_off_instructions"]
    )


def test_each_imported_root_gets_its_own_target(
    project_root: Path, tmp_path: Path
) -> None:
    notes = tmp_path / "notes.md"
    notes.write_text("alpha")
    folder = tmp_path / "derivations"
    folder.mkdir()
    (folder / "one.tex").write_text("x")
    _, client = _initialized(project_root)

    _import(client, str(notes), str(folder))

    seeds = _seeds(client)
    assert set(seeds) == {f"{SEED_PREFIX}notes.md", f"{SEED_PREFIX}derivations"}
    # A directory root seeds ONE target for the directory, not one per file.
    assert seeds[f"{SEED_PREFIX}derivations"]["suggested_artifacts"] == [
        "openphysics-imports/derivations"
    ]


def test_initialization_brings_nothing_in(project_root: Path) -> None:
    """Initialize creates the project and nothing else: no import folder, an
    empty manifest, no seed — and the retired onboarding fields on its payload
    are refused as the unknown fields they now are."""
    backend = BackendService(project_root, process="daemon")
    client = TestClient(create_app(service=backend))
    response = client.post("/project/initialize", json=STEP1)
    assert response.status_code == 200
    assert "onboarding" not in response.json()
    assert not (project_root / "openphysics-imports").exists()
    assert client.get("/project/wizard-state").json()["onboarded_files"] == []
    assert _seeds(client) == {}

    refused = client.post(
        "/project/initialize", json={**STEP1, "onboard_paths": ["/tmp/x"]}
    ).json()
    assert refused["ok"] is False
    assert [e["field"] for e in refused["errors"]] == ["onboard_paths"]


def test_import_disambiguates_basename_collisions(
    project_root: Path, tmp_path: Path
) -> None:
    """Two selected files sharing a basename (from different directories) must
    both survive — the second is renamed, not clobbered, and the manifest has
    no dup."""
    (tmp_path / "x").mkdir()
    (tmp_path / "y").mkdir()
    first = tmp_path / "x" / "notes.md"
    first.write_text("from x")
    second = tmp_path / "y" / "notes.md"
    second.write_text("from y")
    _, client = _initialized(project_root)

    _import(client, str(first), str(second))

    manifest = client.get("/project/wizard-state").json()["onboarded_files"]
    assert len(manifest) == 2  # neither dropped
    paths = [entry["path"] for entry in manifest]
    assert len(set(paths)) == 2  # distinct destinations (no duplicate entry)
    contents = {(project_root / rel).read_text() for rel in paths}
    assert contents == {"from x", "from y"}  # both preserved, no clobber
    assert len(_seeds(client)) == 2  # both roots seed their own target


def test_removing_an_untouched_import_deletes_its_copy_and_seed(
    project_root: Path, tmp_path: Path
) -> None:
    a = tmp_path / "a.md"
    a.write_text("alpha")
    b = tmp_path / "b.md"
    b.write_text("beta")
    backend, client = _initialized(project_root)
    _import(client, str(a), str(b))

    response = client.post(
        "/literature/material-remove",
        json={"kind": "document", "key": "openphysics-imports/a.md"},
    )
    assert response.status_code == 200, response.text
    assert response.json() == {
        "kind": "document",
        "key": "openphysics-imports/a.md",
        "target": "deleted",
    }

    imports = project_root / "openphysics-imports"
    assert not (imports / "a.md").exists()
    assert (imports / "b.md").read_text() == "beta"
    assert a.read_text() == "alpha"  # the original was never in scope
    assert _without_import_ids(
        client.get("/project/wizard-state").json()["onboarded_files"]
    ) == [{"path": "openphysics-imports/b.md", "build_policy": "do_not_build"}]
    assert list(_seeds(client)) == [f"{SEED_PREFIX}b.md"]
    # The delete is on the record like any other target delete.
    deletes = [
        entry
        for entry in backend.store.get_change_log(operations=["delete"])
        if entry.target_label_snapshot == f"{SEED_PREFIX}a.md"
    ]
    assert len(deletes) == 1


def test_removing_an_import_keeps_a_target_the_user_edited(
    project_root: Path, tmp_path: Path
) -> None:
    """A target with history past its seeding is the user's, whatever the
    material it started from: it stays, and only the reference to the deleted
    artifact is cleared."""
    a = tmp_path / "a.md"
    a.write_text("alpha")
    backend, client = _initialized(project_root)
    _import(client, str(a))
    seed = _seeds(client)[f"{SEED_PREFIX}a.md"]
    backend.store.target_update(seed["id"], actor="human", label="Carry a.md forward")

    response = client.post(
        "/literature/material-remove",
        json={"kind": "document", "key": "openphysics-imports/a.md"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["target"] == "unlinked"

    assert not (project_root / "openphysics-imports" / "a.md").exists()
    kept = backend.store.target_get(seed["id"])
    assert kept["label"] == "Carry a.md forward"
    assert kept["state"] == "draft"
    assert kept["suggested_artifacts"] == []


def test_removing_an_import_keeps_a_target_that_moved_on(
    project_root: Path, tmp_path: Path
) -> None:
    """Accepting the seed is history too: a readied target survives its
    material's removal."""
    a = tmp_path / "a.md"
    a.write_text("alpha")
    backend, client = _initialized(project_root)
    _import(client, str(a))
    seed = _seeds(client)[f"{SEED_PREFIX}a.md"]
    backend.target_transition(seed["id"], to_state="ready", actor="human")

    response = client.post(
        "/literature/material-remove",
        json={"kind": "document", "key": "openphysics-imports/a.md"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["target"] == "unlinked"
    kept = backend.store.target_get(seed["id"])
    assert kept["state"] == "ready"
    assert kept["suggested_artifacts"] == []


def test_removing_an_import_clears_only_its_own_reference(
    project_root: Path, tmp_path: Path
) -> None:
    """A target that cites the removed artifact beside others keeps the
    others."""
    a = tmp_path / "a.md"
    a.write_text("alpha")
    backend, client = _initialized(project_root)
    _import(client, str(a))
    seed = _seeds(client)[f"{SEED_PREFIX}a.md"]
    backend.store.target_update(
        seed["id"],
        actor="human",
        suggested_artifacts=["openphysics-imports/a.md", "arXiv:2401.00001"],
    )

    response = client.post(
        "/literature/material-remove",
        json={"kind": "document", "key": "openphysics-imports/a.md"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["target"] == "unlinked"
    assert backend.store.target_get(seed["id"])["suggested_artifacts"] == [
        "arXiv:2401.00001"
    ]


def test_removing_a_folder_import_deletes_its_tree_and_seed(
    project_root: Path, tmp_path: Path
) -> None:
    folder = tmp_path / "derivations"
    folder.mkdir()
    (folder / "one.tex").write_text("x")
    (folder / "nested").mkdir()
    (folder / "nested" / "two.tex").write_text("y")
    _, client = _initialized(project_root)
    _import(client, str(folder))
    assert (project_root / "openphysics-imports" / "derivations" / "nested" / "two.tex").is_file()

    response = client.post(
        "/literature/material-remove",
        json={"kind": "document", "key": "openphysics-imports/derivations"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["target"] == "deleted"
    assert not (project_root / "openphysics-imports" / "derivations").exists()
    assert (folder / "nested" / "two.tex").read_text() == "y"  # the original stays
    assert _seeds(client) == {}
    assert client.get("/project/wizard-state").json()["onboarded_files"] == []


def test_removing_an_import_keeps_the_assistants_refinement(
    project_root: Path, tmp_path: Path
) -> None:
    """The Assistant refines a seed by proposing targets that cite the same
    artifact. Removing the material deletes the untouched seed and leaves the
    proposals standing with the reference cleared."""
    a = tmp_path / "a.md"
    a.write_text("alpha")
    backend, client = _initialized(project_root)
    _import(client, str(a))
    proposed = backend.store.target_propose(
        label="Section 2 of a.md: the one-loop integral",
        deliverables=["The integral as a prenode."],
        suggested_artifacts=["openphysics-imports/a.md"],
    )

    response = client.post(
        "/literature/material-remove",
        json={"kind": "document", "key": "openphysics-imports/a.md"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["target"] == "deleted"
    assert _seeds(client) == {}
    kept = backend.store.target_get(proposed["id"])
    assert kept["state"] == "draft"
    assert kept["suggested_artifacts"] == []


def test_removal_never_touches_the_folder_or_hand_placed_files(
    project_root: Path, tmp_path: Path
) -> None:
    a = tmp_path / "a.md"
    a.write_text("alpha")
    _, client = _initialized(project_root)
    _import(client, str(a))
    imports = project_root / "openphysics-imports"
    (imports / "handmade.md").write_text("mine")

    response = client.post(
        "/literature/material-remove",
        json={"kind": "document", "key": "openphysics-imports/a.md"},
    )
    assert response.status_code == 200, response.text
    assert imports.is_dir()
    assert (imports / "handmade.md").read_text() == "mine"


def test_removal_refuses_an_unknown_row_and_a_malformed_request(
    project_root: Path,
) -> None:
    _, client = _initialized(project_root)
    assert (
        client.post(
            "/literature/material-remove",
            json={"kind": "document", "key": "openphysics-imports/absent.md"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/literature/material-remove", json={"kind": "paper", "key": "x"}
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/literature/material-remove", json={"kind": "document", "key": ""}
        ).status_code
        == 422
    )
