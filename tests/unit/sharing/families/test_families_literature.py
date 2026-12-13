"""The two literature families: what they publish, and that it round-trips.

Per `data-model.md` §"Published Unit Families" (`literature_entry`,
`restricted_literature_entry`) and §"Reference Classification". The round trip is
the family's own contract: serialize over a workspace, deserialize, apply through
the owner's bulk helper into a fresh database, serialize again, and the canonical
bytes must be identical — otherwise a Push of what a Pull installed would differ
from what it received.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from openphysics.capabilities.literature.catalog import LiteratureCatalog
from openphysics.errors import ConflictError, NotFoundError
from openphysics.sharing.families import (
    ShapeError,
    literature_entry,
    research_file,
    restricted_literature_entry,
)
from openphysics.sharing.types import CaptureContext


def _install(destination: CaptureContext, module, payloads) -> None:
    rows = [module.FAMILY.deserialize(payload) for payload in payloads]
    getattr(destination.store, module.APPLY)(rows)


def test_buildable_papers_are_the_literature_entry_units(fixture_project) -> None:
    family = literature_entry.FAMILY
    assert family.unit_ids(fixture_project.context) == (
        fixture_project.buildable_identity,
    )


def test_restricted_papers_are_their_own_family(fixture_project) -> None:
    family = restricted_literature_entry.FAMILY
    assert family.unit_ids(fixture_project.context) == (
        fixture_project.restricted_identity,
    )
    # The two families partition the catalog: neither serves the other's row.
    with pytest.raises(NotFoundError):
        family.serialize(fixture_project.context, fixture_project.buildable_identity)
    with pytest.raises(NotFoundError):
        literature_entry.FAMILY.serialize(
            fixture_project.context, fixture_project.restricted_identity
        )


def test_the_identity_is_the_highest_priority_identifier(fixture_project) -> None:
    """A row carrying a texkey and a doi publishes the texkey identity."""
    payload = literature_entry.FAMILY.serialize(
        fixture_project.context, fixture_project.buildable_identity
    )
    assert payload["identity"] == "texkey:Weinberg:1973xy"
    assert payload["identifiers"] == {
        "inspire_texkey": "Weinberg:1973xy",
        "doi": "10.1000/xyz",
    }
    # An absent identifier is omitted rather than carried as null.
    assert "arxiv_id" not in payload["identifiers"]


def test_a_texkey_identity_survives_its_own_colon(fixture_project) -> None:
    """The kind is split off at the first colon, so a texkey keeps its own."""
    assert literature_entry.parse_citation_identity("texkey:Weinberg:1973xy") == {
        "inspire_texkey": "Weinberg:1973xy"
    }
    with pytest.raises(NotFoundError):
        literature_entry.parse_citation_identity("isbn:12345")


def test_the_published_object_is_the_contract_field_list(fixture_project) -> None:
    payload = literature_entry.FAMILY.serialize(
        fixture_project.context, fixture_project.buildable_identity
    )
    assert set(payload) == {
        "identity",
        "identifiers",
        "title",
        "authors",
        "abstract",
        "publication_year",
        "bibtex",
        "relevance",
        "build_policy",
        "tags",
        "notes",
        "added_at",
        "updated_at",
    }
    # Authors keep their authored order and carry it explicitly; tags sort.
    assert payload["authors"] == [
        {"position": 0, "name": "Second Author"},
        {"position": 1, "name": "First Author"},
    ]
    assert payload["tags"] == ["entropy", "holography"]
    # A note travels by its name within the paper's folder, never by a path.
    assert payload["notes"] == [
        {
            "note_id": "note-aaaa000000000001",
            "author_role": "digester",
            "author_user": "researcher",
            "name": "initial-read.md",
            "target": fixture_project.target_id,
            "created_at": "2026-01-02T03:04:05Z",
            "updated_at": "2026-01-02T03:04:05Z",
        }
    ]


def test_the_projection_columns_do_not_travel(fixture_project, canonical_bytes) -> None:
    """`folder`, `paper_id`, `authors_json`, `main_tex`, `eq_index_status` and
    `tier` are coverage-table `projection` rows, so no field names them."""
    payload = literature_entry.FAMILY.serialize(
        fixture_project.context, fixture_project.buildable_identity
    )
    assert fixture_project.buildable_folder not in canonical_bytes(payload).decode()
    for absent in ("paper_id", "authors_json", "main_tex", "eq_index_status", "tier", "folder"):
        assert absent not in payload


def _held_identity(fixture_project, module) -> str:
    return (
        fixture_project.buildable_identity
        if module is literature_entry
        else fixture_project.restricted_identity
    )


@pytest.mark.parametrize("module", [literature_entry, restricted_literature_entry])
def test_a_paper_held_at_tier_2_publishes_no_tier(fixture_project, module) -> None:
    """A paper's tier is the workspace's own: one this workspace holds at tier 2
    publishes no `tier` under either family."""
    identity = _held_identity(fixture_project, module)
    held = fixture_project.store.find_paper(
        literature_entry.parse_citation_identity(identity)
    )
    assert held["tier"] == 2

    payload = module.FAMILY.serialize(fixture_project.context, identity)

    assert "tier" not in payload


@pytest.mark.parametrize("module", [literature_entry, restricted_literature_entry])
def test_a_payload_carrying_a_tier_is_refused_naming_the_family_and_the_field(
    fixture_project, module
) -> None:
    """`tier` is a key the field list does not name, refused as any other."""
    payload = {
        **module.FAMILY.serialize(
            fixture_project.context, _held_identity(fixture_project, module)
        ),
        "tier": 2,
    }

    with pytest.raises(ShapeError, match=rf"^{module.FAMILY.name}: 'tier'") as refused:
        module.FAMILY.deserialize(payload)

    assert (refused.value.family, refused.value.field) == (module.FAMILY.name, "tier")


@pytest.mark.parametrize("module", [literature_entry, restricted_literature_entry])
def test_round_trips_to_identical_canonical_bytes(
    fixture_project, empty_project, canonical_bytes, seed_published_target, module
) -> None:
    identity = (
        fixture_project.buildable_identity
        if module is literature_entry
        else fixture_project.restricted_identity
    )
    seed_published_target(
        empty_project.store, fixture_project.target_id, "Horizon thermodynamics"
    )

    published = module.FAMILY.serialize(fixture_project.context, identity)
    _install(empty_project, module, [published])

    assert module.FAMILY.unit_ids(empty_project) == (identity,)
    assert canonical_bytes(module.FAMILY.serialize(empty_project, identity)) == (
        canonical_bytes(published)
    )


def test_a_note_whose_goal_did_not_travel_installs_unbound(
    fixture_project, empty_project
) -> None:
    """The Goal is a live reference; an install that did not carry it leaves the
    note row bound to nothing rather than refusing the paper."""
    published = literature_entry.FAMILY.serialize(
        fixture_project.context, fixture_project.buildable_identity
    )
    _install(empty_project, literature_entry, [published])

    installed = literature_entry.FAMILY.serialize(
        empty_project, fixture_project.buildable_identity
    )
    assert installed["notes"][0]["target"] is None
    assert installed["notes"][0]["name"] == "initial-read.md"


def test_a_row_sharing_one_identifier_is_the_same_object(
    fixture_project, empty_project
) -> None:
    """A destination holding the paper under its doi alone takes the published
    unit as that row: the identifiers merge, the identity rises to the texkey,
    and the projection folder moves with it, the old name recorded."""
    destination = empty_project.store
    destination.upsert_paper_metadata(
        {"doi": "10.1000/xyz", "title": "Known by its doi", "authors": ["Someone"]},
        actor="human",
    )
    before = destination.find_paper({"doi": "10.1000/xyz"})

    published = literature_entry.FAMILY.serialize(
        fixture_project.context, fixture_project.buildable_identity
    )
    _install(empty_project, literature_entry, [published])

    assert literature_entry.FAMILY.unit_ids(empty_project) == (
        fixture_project.buildable_identity,
    )
    after = destination.find_paper({"doi": "10.1000/xyz"})
    assert after["paper_id"] == before["paper_id"]
    assert after["inspire_texkey"] == "Weinberg:1973xy"
    assert after["folder"] != before["folder"]
    assert before["folder"] in after["old_folders"]

    # The note's local path follows the folder the row now holds.
    notes = destination.list_paper_notes(paper_id=int(after["paper_id"]))
    assert notes[0]["file_path"] == f"literature/{after['folder']}/initial-read.md"


def test_the_folder_rename_is_returned_and_the_projection_follows_it(
    fixture_project, empty_project
) -> None:
    """A merge that raises the `paper_key` moves the projection folder, so the
    helper returns the rename for the install's `finishing` phase to perform.

    Without the move the workspace's downloaded material is stranded under a
    name no row points at, and its own note stops being planned for the next
    Push — `paper_note_plans` globs `literature/<papers.folder>/*.md`.
    """
    destination = empty_project.store
    destination.upsert_paper_metadata(
        {"doi": "10.1000/xyz", "title": "Known by its doi", "authors": ["Someone"]},
        actor="human",
    )
    before = destination.find_paper({"doi": "10.1000/xyz"})
    old_folder = str(before["folder"])

    # What the workspace already holds under that folder: a retrieved
    # projection and one locally authored note with its row.
    literature = empty_project.paths.literature_dir
    (literature / old_folder).mkdir(parents=True, exist_ok=True)
    (literature / old_folder / "cite.bib").write_text("@article{x,}\n", encoding="utf-8")
    (literature / old_folder / "my-own-read.md").write_text("# Mine\n", encoding="utf-8")
    destination.insert_paper_note(
        paper_id=int(before["paper_id"]),
        author_role="analyst",
        file_path=f"literature/{old_folder}/my-own-read.md",
        note_id="note-local00000001",
    )

    published = literature_entry.FAMILY.serialize(
        fixture_project.context, fixture_project.buildable_identity
    )
    renames = destination.apply_shared_literature_entries(
        [literature_entry.FAMILY.deserialize(published)]
    )

    after = destination.find_paper({"doi": "10.1000/xyz"})
    new_folder = str(after["folder"])
    assert new_folder != old_folder
    assert renames == ({"old_folder": old_folder, "new_folder": new_folder},)

    # The committed transaction moved the rows; the `finishing` phase moves the
    # directory, through the catalog's own projection move.
    LiteratureCatalog(destination, empty_project.paths).move_projection_folder(
        old_folder, new_folder
    )

    assert not (literature / old_folder).exists()
    assert (literature / new_folder / "cite.bib").is_file()
    assert (literature / new_folder / "my-own-read.md").is_file()

    # The workspace's own note is still planned, under the folder's anchor.
    # The carried note's *file* arrives in the install's file phase, which this
    # test does not run, so only the local one is on disk to plan.
    planned = {
        plan.path
        for plan in research_file.FAMILY.plans(empty_project)
        if plan.anchor.kind == "paper_dir"
    }
    assert planned == {"my-own-read.md"}

    # And the row that names it moved with the folder.
    paths = {
        note["file_path"]
        for note in destination.list_paper_notes(paper_id=int(after["paper_id"]))
    }
    assert paths == {
        f"literature/{new_folder}/my-own-read.md",
        f"literature/{new_folder}/initial-read.md",
    }


def test_a_conflicting_identifier_names_the_unit_it_came_from(
    fixture_project, empty_project
) -> None:
    """The identifier-merge path refuses two rows disagreeing on a second
    identifier; the refusal names the family and the unit so one bad unit in a
    Pull is attributable rather than a bare column name."""
    empty_project.store.upsert_paper_metadata(
        {
            "inspire_texkey": "Weinberg:1973xy",
            "doi": "10.1000/local",
            "title": "Local",
            "authors": ["Someone"],
        },
        actor="human",
    )
    published = literature_entry.FAMILY.serialize(
        fixture_project.context, fixture_project.buildable_identity
    )

    with pytest.raises(ConflictError, match=r"literature_entry 'Weinberg:1973xy'"):
        _install(empty_project, literature_entry, [published])


def test_the_reference_rows_are_the_contract_rows() -> None:
    """`references` is the family's own Reference Classification rows."""
    assert literature_entry.FAMILY.references == {
        "identity": "snapshot",
        "identifiers": "snapshot",
        "title": "prose",
        "authors": "prose",
        "abstract": "prose",
        "bibtex": "prose",
        "relevance": "prose",
        "tags": "prose",
        "notes[].target": "live",
        "notes[].name": "live",
        "notes[].note_id": "snapshot",
        "notes[].author_role": "snapshot",
    }
    # The restricted family is the same field list, so the same rows.
    assert (
        restricted_literature_entry.FAMILY.references
        == literature_entry.FAMILY.references
    )


def test_literature_is_read_on_the_captures_snapshot(fixture_project) -> None:
    """A paper registered and a note written after the capture's snapshot are
    in neither the units it enumerates nor the entry it serializes."""
    store = fixture_project.store
    family = literature_entry.FAMILY
    identities = family.unit_ids(fixture_project.context)
    entry = family.serialize(fixture_project.context, fixture_project.buildable_identity)
    paper = store.find_paper({"inspire_texkey": "Weinberg:1973xy"})
    with store.read_transaction() as conn:
        conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
        store.upsert_paper_metadata(
            {
                "doi": "10.1000/later",
                "title": "A later paper",
                "authors": ["An Author"],
                "build_policy": "buildable",
            },
            actor="human",
        )
        store.insert_paper_note(
            paper_id=int(paper["paper_id"]),
            author_role="digester",
            file_path=f"literature/{fixture_project.buildable_folder}/later-read.md",
            note_id="note-cccc000000000003",
            created_at="2026-01-06T03:04:05Z",
        )
        pinned = replace(fixture_project.context, connection=conn)

        assert family.unit_ids(pinned) == identities
        assert family.serialize(pinned, fixture_project.buildable_identity) == entry

    assert "doi:10.1000/later" in family.unit_ids(fixture_project.context)
