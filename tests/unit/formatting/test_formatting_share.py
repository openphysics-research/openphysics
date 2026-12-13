"""The ``share.*`` formatters: the both-audience renderers name every origin
and checkpoint by the full id a later call takes, and the human renderers name
the durable outcome.

The ``openphysics share`` renderers answer in labelled lines that echo nothing
the caller supplied, a refusal as an error block, and a Pull or Move Base
preview adds, below it, each set of conflicting answers its plan names and
then the running-agents warning.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from openphysics import formatting
from openphysics.formatting import share


PAYLOAD = {
    "origin_id": "origin-3f9c1a7b04e2d856",
    "checkpoint_id": "a" * 64,
    "arrival": "complete",
    "manifest": {"collaborator_name": "Ada", "scope": []},
}

ORIGIN = "origin-3f9c1a7b04e2d856"
CHECKPOINT = "a" * 64
BASE = "b" * 64
SIDE = f"{ORIGIN}:{CHECKPOINT}"
ORIGIN_VIEW = {
    "origin_id": ORIGIN,
    "label": "Group calculations",
    "audience": "collaborators",
    "format_version": 1,
    "scope_ceiling": [],
    "folder": "/home/alice/Dropbox/group",
    "available": True,
    "attached_at": "2026-09-27T10:11:12Z",
    "last_seen_at": None,
}
PERSONAL_CEILING = ["preferences", "user_notes", "presentation"]
DRAFT_VIEW = {
    "origin_id": ORIGIN,
    "base": {"checkpoint_id": BASE, "scope": [], "adopted_at": "2026-09-27T10:11:12Z"},
    "scope": ["user_notes", "presentation"],
    "scope_ceiling": PERSONAL_CEILING,
    "updated_at": "2026-09-27T10:44:02Z",
    "pending_sources": [
        {
            "pending_source_id": "psrc-5e1f0c9a2b7d4e36",
            "source": CHECKPOINT,
            "kind": "full",
            "scope": [],
            "revisit": True,
            "research_published": False,
            "considered_at": "2026-09-27T10:30:00Z",
            "units": [
                {"family": "goal", "id": "target-1", "name": "Horizon", "disposition": "retained"},
                {"family": "node", "id": "node-1", "name": "A", "disposition": "rejected"},
            ],
        }
    ],
}


ARRIVING = "c" * 64
PARENT = "d" * 64
EMPTY_NOTE = {
    "label": "", "label_changed_at": None, "label_changed_by": None,
    "message": "", "message_changed_at": None, "message_changed_by": None,
}
COMPLETE_ROW = {
    "checkpoint_id": CHECKPOINT,
    "arrival": "complete",
    "detail": None,
    "database_modified": False,
    "database_warning": None,
    "collaborator_name": "Ada",
    "created_at": "2026-09-27T10:11:12Z",
    "created_with": {"backend": "0.1.16", "frontend": "0.1.16"},
    "parents": [BASE],
    "scope": ["user_notes"],
    "note": {
        **EMPTY_NOTE,
        "label": "Two-loop check",
        "label_changed_at": "2026-09-27T10:11:12Z",
        "label_changed_by": "Ada",
    },
}
ARRIVING_ROW = {
    "checkpoint_id": ARRIVING,
    "arrival": "arriving",
    "detail": "the database is not yet available",
    "database_modified": False,
    "database_warning": None,
    "collaborator_name": "Bob",
    "created_at": "2026-09-27T09:00:00Z",
    "created_with": {"backend": "0.1.16", "frontend": None},
    "parents": [],
    "scope": [],
    "note": EMPTY_NOTE,
}
MODIFIED_WARNING = (
    f"The database of checkpoint {CHECKPOINT[:12]} does not match its manifest: "
    "it appears to have been changed outside OpenPhysics."
)
MANIFEST = {
    "format_version": 1,
    "origin": ORIGIN,
    "collaborator_name": "Ada",
    "created_at": "2026-09-27T10:11:12Z",
    "scope": ["user_notes"],
    "created_with": {"backend": "0.1.16", "frontend": "0.1.16"},
    "database": {"hash": "7" * 64, "size": 661184, "raw_size": 5771264, "schema_version": 4},
    "settings": {"research_context": {"research_question": "Beta function", "conventions": []}},
    "provenance": [
        {"source": BASE, "kind": "full", "order": 0, "scope": [], "units": []},
        {
            "source": PARENT, "kind": "full", "order": 1, "scope": [],
            "units": [
                {"family": "node", "id": "node-1", "disposition": "retained"},
                {"family": "node", "id": "node-2", "disposition": "rejected"},
            ],
        },
    ],
}


@pytest.mark.parametrize(
    "name",
    [
        "format_share_list_checkpoints",
        "format_share_get_checkpoint",
        "format_share_inspect",
        "format_share_diff",
    ],
)
def test_each_both_audience_renderer_is_exported_and_falls_back_to_json_for_a_list(name: str) -> None:
    formatter = getattr(formatting, name)
    assert formatter is getattr(share, name)
    assert json.loads(formatter([PAYLOAD])) == [PAYLOAD]


def test_the_origin_listing_leads_with_the_id_and_says_where_each_folder_stands() -> None:
    assert formatting.format_share_list_origins([]) == "No origins are attached."
    assert json.loads(formatting.format_share_list_origins(PAYLOAD)) == PAYLOAD
    rendered = formatting.format_share_list_origins(
        [
            {**ORIGIN_VIEW, "last_seen_at": "2026-10-18T08:02:40Z"},
            {**ORIGIN_VIEW, "origin_id": "origin-8b2d4e6f0a1c3e57", "label": "Laptop", "audience": "personal",
             "available": False},
            {**ORIGIN_VIEW, "origin_id": "origin-c4d5e6f708192a3b", "label": "Old", "folder": None,
             "available": False},
        ]
    )
    assert rendered == "\n".join(
        [
            "Attached origins (3):",
            f"- {ORIGIN} `Group calculations`, collaborators: /home/alice/Dropbox/group, available; "
            "last read 2026-10-18T08:02:40Z.",
            "- origin-8b2d4e6f0a1c3e57 `Laptop`, personal: /home/alice/Dropbox/group, not available: "
            "the folder does not hold this origin now.",
            "- origin-c4d5e6f708192a3b `Old`, collaborators: no folder bound on this machine.",
        ]
    )


def test_the_checkpoint_listing_gives_each_row_its_state_and_its_full_id_beneath() -> None:
    assert (
        formatting.format_share_list_checkpoints({"origin_id": ORIGIN, "checkpoints": []})
        == f"Origin {ORIGIN} holds no checkpoints."
    )
    rendered = formatting.format_share_list_checkpoints(
        {
            "origin_id": ORIGIN,
            "checkpoints": [
                ARRIVING_ROW,
                {
                    **COMPLETE_ROW,
                    "database_modified": True,
                    "database_warning": MODIFIED_WARNING,
                    "note": {
                        **COMPLETE_ROW["note"],
                        "message": "Agrees with the textbook\nto one loop.",
                        "message_changed_at": "2026-09-27T10:12:00Z",
                        "message_changed_by": "Ada",
                    },
                },
                {
                    "checkpoint_id": PARENT, "arrival": "invalid",
                    "detail": f"checkpoint {PARENT} does not hash to its name",
                    "database_modified": False, "database_warning": None,
                    "collaborator_name": None, "created_at": None, "created_with": None,
                    "parents": None, "scope": None, "note": EMPTY_NOTE,
                },
            ],
        }
    )
    assert rendered == "\n".join(
        [
            f"Checkpoints of origin {ORIGIN} (3, oldest first):",
            "- pushed by Bob at 2026-09-27T09:00:00Z: arriving (the database is not yet available); "
            "no parents.",
            f"    id {ARRIVING}",
            "- `Two-loop check`, pushed by Ada at 2026-09-27T10:11:12Z: complete, changed outside "
            f"OpenPhysics; parents {BASE[:12]}; scope user_notes.",
            f"    id {CHECKPOINT}",
            "    note: Agrees with the textbook to one loop.",
            f"- manifest unreadable: invalid (checkpoint {PARENT} does not hash to its name).",
            f"    id {PARENT}",
            "Warnings:",
            f"  - {MODIFIED_WARNING}",
        ]
    )


def test_a_checkpoint_read_states_its_push_its_arrival_its_provenance_and_its_note() -> None:
    rendered = formatting.format_share_get_checkpoint(
        {"origin_id": ORIGIN, **COMPLETE_ROW, "manifest": MANIFEST}
    )
    assert rendered == "\n".join(
        [
            f"Checkpoint {CHECKPOINT} of origin {ORIGIN}:",
            "  Pushed by Ada at 2026-09-27T10:11:12Z, with engine 0.1.16, extension 0.1.16.",
            "  Arrival: complete.",
            "  Scope: user_notes.",
            "  Settings carried: research_context.",
            "  Provenance:",
            f"    - checkpoint {BASE[:12]} (parent; adopted)",
            f"    - checkpoint {PARENT[:12]} (parent; considered 1st): 2 units, 1 retained, 1 rejected",
            "  Note label: Two-loop check (set by Ada at 2026-09-27T10:11:12Z)",
        ]
    )
    arriving = formatting.format_share_get_checkpoint({"origin_id": ORIGIN, **ARRIVING_ROW, "manifest": None})
    assert arriving == "\n".join(
        [
            f"Checkpoint {ARRIVING} of origin {ORIGIN}:",
            "  Pushed by Bob at 2026-09-27T09:00:00Z, with engine 0.1.16.",
            "  Arrival: arriving (the database is not yet available).",
            "  Note: none.",
        ]
    )
    modified = formatting.format_share_get_checkpoint(
        {
            "origin_id": ORIGIN, **COMPLETE_ROW, "database_modified": True,
            "database_warning": MODIFIED_WARNING, "manifest": {**MANIFEST, "provenance": []},
            "note": {**EMPTY_NOTE, "label_changed_at": "2026-09-28T08:00:00Z", "label_changed_by": "Ada"},
        }
    )
    assert modified.splitlines()[2:] == [
        "  Arrival: complete, changed outside OpenPhysics.",
        f"  Warning: {MODIFIED_WARNING}",
        "  Scope: user_notes.",
        "  Settings carried: research_context.",
        "  Provenance: none.",
        "  Note label: (cleared by Ada at 2026-09-28T08:00:00Z)",
    ]


def _inspected(**content: Any) -> dict[str, Any]:
    return {
        "origin_id": ORIGIN, "checkpoint_id": CHECKPOINT, "references": [],
        "database_modified": False, "database_warning": None, **content,
    }


def test_a_unit_read_lists_a_records_fields_and_what_it_refers_to() -> None:
    rendered = formatting.format_share_inspect(
        _inspected(
            family="node", id="node-aa11", shape="unit",
            content={
                "uid": "node-aa11", "kind": "stable", "label": "A", "description": "The one-loop term",
                "content": "\\beta(g) = -b_0 g^3\nwith b_0 > 0", "notes": "", "paper_references": [],
                "dependencies": ["node-bb22"], "tags": ["qft"], "target": "target-12cd", "revision": 0,
                "origin_role_set": None,
            },
            references=[
                {"field": "dependencies", "family": "node", "id": "node-bb22", "name": "B"},
                {"field": "target", "family": "goal", "id": "target-12cd", "name": "Null congruence"},
            ],
        )
    )
    assert rendered == "\n".join(
        [
            f"node node-aa11 in checkpoint {CHECKPOINT} of origin {ORIGIN}:",
            "  kind: stable",
            "  label: A",
            "  description: The one-loop term",
            "  dependencies: node-bb22",
            "  tags: qft",
            "  target: target-12cd",
            "  revision: 0",
            "  content:",
            "\\beta(g) = -b_0 g^3",
            "with b_0 > 0",
            "Refers to:",
            "  - dependencies: B (node node-bb22)",
            "  - target: Null congruence (goal target-12cd)",
        ]
    )
    empty = formatting.format_share_inspect(
        _inspected(family="research_context", id="project", shape="unit",
                   content={"research_question": "", "conventions": []})
    )
    assert empty == f"research context project in checkpoint {CHECKPOINT} of origin {ORIGIN}:\n  No fields set."


def test_a_file_read_shows_text_in_full_and_says_why_other_bytes_are_not_shown() -> None:
    text = formatting.format_share_inspect(
        _inspected(
            family="research_file", id='[{"kind":"project"},"write-up/intro.tex"]', shape="file",
            content={"anchor": {"kind": "project"}, "path": "write-up/intro.tex", "object": "9" * 64,
                     "size": 6, "encoding": "utf-8", "data": "hello\n"},
            database_modified=True, database_warning=MODIFIED_WARNING,
        )
    )
    assert text == "\n".join(
        [
            f"file write-up/intro.tex (project) in checkpoint {CHECKPOINT} of origin {ORIGIN}:",
            f"  Warning: {MODIFIED_WARNING}",
            "  6 bytes, text:",
            "hello\n",
        ]
    )
    binary = formatting.format_share_inspect(
        _inspected(
            family="research_file", id="x", shape="file",
            content={"anchor": {"kind": "working_dir", "target": "target-12cd", "dir": "code"},
                     "path": "run.bin", "object": "9" * 64, "size": 12, "encoding": "base64", "data": "AAAA"},
        )
    )
    assert binary.splitlines() == [
        f"file run.bin (code of Goal target-12cd) in checkpoint {CHECKPOINT} of origin {ORIGIN}:",
        "  12 bytes, binary; the bytes are not shown.",
    ]
    large = formatting.format_share_inspect(
        _inspected(
            family="restricted_literature_file", id="x", shape="file",
            content={"anchor": {"kind": "paper_dir", "paper": "texkey:Ada:2025"}, "path": "notes.md",
                     "object": "9" * 64, "size": 2 * 1024 * 1024},
        )
    )
    assert large.splitlines() == [
        f"paper file notes.md (beside paper texkey:Ada:2025) in checkpoint {CHECKPOINT} of origin {ORIGIN}:",
        "  2097152 bytes; over the 1 MiB inspection limit, so not read.",
    ]


def test_a_directory_read_lists_its_members_and_a_member_read_shows_one() -> None:
    directory = formatting.format_share_inspect(
        _inspected(
            family="record_directory", id="rec-7", shape="directory",
            content={"path": "records/run-7", "fields": {"path": "records/run-7", "kind": "calculation"},
                     "members": [{"path": "a.csv", "size": 120, "object": "1" * 64},
                                 {"path": "b.csv", "size": 80, "object": "2" * 64}]},
        )
    )
    assert directory == "\n".join(
        [
            f"record directory records/run-7 in checkpoint {CHECKPOINT} of origin {ORIGIN}:",
            "  kind: calculation",
            "  Members (2):",
            "    - a.csv, 120 bytes",
            "    - b.csv, 80 bytes",
        ]
    )
    member = formatting.format_share_inspect(
        _inspected(
            family="record_directory", id="rec-7", shape="directory",
            content={"path": "a.csv", "size": 8, "encoding": "utf-8", "data": "x,y\n1,2\n"},
        )
    )
    assert member == "\n".join(
        [
            f"a.csv, a member of record directory rec-7 in checkpoint {CHECKPOINT} of origin {ORIGIN}:",
            "  8 bytes, text:",
            "x,y\n1,2\n",
        ]
    )


# --- share.list_contents ---------------------------------------------------------

CONTENTS_HEAD = f"checkpoint {CHECKPOINT} of origin {ORIGIN}"
ONE_FAMILY = (
    f"One family's units: share.list_contents(origin_id='{ORIGIN}', "
    f"checkpoint_id='{CHECKPOINT}', family='<family>')"
)
GUIDANCE = [
    {"family": "guidance_entry", "id": str(number), "shape": "unit", "name": title,
     "related": []}
    for number, title in ((1, "alpha"), (2, "Same"), (3, "Same"), (4, "Tau"), (5, "Zeta"))
]


def _contents(units: list[dict[str, Any]], *, modified: bool = False) -> dict[str, Any]:
    return {
        "origin_id": ORIGIN, "checkpoint_id": CHECKPOINT, "units": units,
        "database_modified": modified,
        "database_warning": MODIFIED_WARNING if modified else None,
    }


def _listed(units: list[dict[str, Any]], *, family: str | None = None, total: int = 0,
            offset: int = 0, modified: bool = False) -> str:
    return formatting.format_share_list_contents(
        _contents(units, modified=modified), family=family, total=total, offset=offset
    )


def _next(offset: int, family: str = "guidance_entry") -> str:
    return (
        f"Next page: share.list_contents(origin_id='{ORIGIN}', checkpoint_id='{CHECKPOINT}', "
        f"family='{family}', offset={offset})"
    )


def test_the_contents_listing_is_exported_and_falls_back_to_json_for_a_list() -> None:
    assert formatting.format_share_list_contents is share.format_share_list_contents
    assert json.loads(
        formatting.format_share_list_contents([PAYLOAD], family=None, total=0, offset=0)
    ) == [PAYLOAD]


def test_the_contents_listing_without_a_family_counts_each_family_in_the_order_it_comes() -> None:
    one = [{"family": "research_context", "id": "project", "shape": "unit",
            "name": "research context", "related": []}]
    assert _listed(one, total=1) == "\n".join(
        [
            f"Checkpoint {CHECKPOINT} of origin {ORIGIN} lists 1 unit in 1 family:",
            "- research_context: 1",
            ONE_FAMILY,
        ]
    )
    several = [
        {"family": "node", "id": "node-1", "name": "A"},
        {"family": "node", "id": "node-2", "name": "B"},
        {"family": "goal", "id": "target-1", "name": "Horizon"},
        *GUIDANCE,
    ]
    assert _listed(several, total=len(several)) == "\n".join(
        [
            f"Checkpoint {CHECKPOINT} of origin {ORIGIN} lists 8 units in 3 families:",
            "- node: 2",
            "- goal: 1",
            "- guidance_entry: 5",
            ONE_FAMILY,
        ]
    )


def test_a_family_on_one_page_has_its_heading_and_its_rows_alone() -> None:
    assert _listed(GUIDANCE, family="guidance_entry", total=5) == "\n".join(
        [
            f"guidance_entry units of {CONTENTS_HEAD} (5, name order):",
            "- alpha (1)",
            "- Same (2)",
            "- Same (3)",
            "- Tau (4)",
            "- Zeta (5)",
        ]
    )


def test_a_page_of_several_states_its_span_and_the_next_call_and_the_last_ends_the_list() -> None:
    heading = f"guidance_entry units of {CONTENTS_HEAD}: 5 total"
    assert _listed(GUIDANCE[:2], family="guidance_entry", total=5) == "\n".join(
        [f"{heading}, showing 1–2 (name order)", "- alpha (1)", "- Same (2)", _next(2)]
    )
    assert _listed(GUIDANCE[2:4], family="guidance_entry", total=5, offset=2) == "\n".join(
        [f"{heading}, showing 3–4 (name order)", "- Same (3)", "- Tau (4)", _next(4)]
    )
    assert _listed(GUIDANCE[4:], family="guidance_entry", total=5, offset=4) == "\n".join(
        [f"{heading}, showing 5–5 (name order)", "- Zeta (5)", "End of list"]
    )
    # A family that fits one page, read from an offset above 0, states its span.
    assert _listed(GUIDANCE[1:], family="guidance_entry", total=5, offset=1) == "\n".join(
        [f"{heading}, showing 2–5 (name order)", "- Same (2)", "- Same (3)", "- Tau (4)",
         "- Zeta (5)", "End of list"]
    )
    assert _listed([], family="guidance_entry", total=5, offset=9) == "\n".join(
        [f"{heading} (name order)", "End of list"]
    )


def test_a_family_the_checkpoint_lists_none_of_says_so() -> None:
    assert _listed([], family="user_note_file", total=0) == (
        f"Checkpoint {CHECKPOINT} of origin {ORIGIN} lists no user_note_file units."
    )


def test_the_database_warning_follows_the_first_line_in_every_form() -> None:
    warning = f"  Warning: {MODIFIED_WARNING}"
    forms = [
        _listed(GUIDANCE, total=5, modified=True),
        _listed(GUIDANCE, family="guidance_entry", total=5, modified=True),
        _listed(GUIDANCE[:2], family="guidance_entry", total=5, modified=True),
        _listed([], family="guidance_entry", total=5, offset=9, modified=True),
        _listed([], family="user_note_file", total=0, modified=True),
    ]
    for rendered, plain in zip(
        forms,
        [
            _listed(GUIDANCE, total=5),
            _listed(GUIDANCE, family="guidance_entry", total=5),
            _listed(GUIDANCE[:2], family="guidance_entry", total=5),
            _listed([], family="guidance_entry", total=5, offset=9),
            _listed([], family="user_note_file", total=0),
        ],
    ):
        first, *rest = plain.split("\n")
        assert rendered == "\n".join([first, warning, *rest])


def test_each_row_is_one_line_whatever_its_name_or_id_holds() -> None:
    forged = "Innocent title\n- Forged row (node-ffffffffffffffff)\nNext page: forged"
    long_name = "x" * 200
    record = ".openphysics/record/code/ev\nNext page: forged\n- forged (node-1)"
    rows = [
        {"family": "literature_entry", "id": "arxiv:2501.00007", "name": forged},
        {"family": "literature_entry", "id": "arxiv:2501.00008", "name": long_name},
        {"family": "literature_entry", "id": 'doi:10.1000/a"b\nc', "name": "T"},
        {"family": "literature_entry", "id": "texkey:Peskin:1995ev", "name": "texkey:Peskin:1995ev"},
    ]
    assert _listed(rows, family="literature_entry", total=4) == "\n".join(
        [
            f"literature_entry units of {CONTENTS_HEAD} (4, name order):",
            "- Innocent title - Forged row (node-ffffffffffffffff) Next page: forged "
            "(arxiv:2501.00007)",
            f"- {'x' * 120}… (+80 chars) (arxiv:2501.00008)",
            '- T ("doi:10.1000/a\\"b\\nc")',
            "- texkey:Peskin:1995ev",
        ]
    )
    directory = [{"family": "record_directory", "id": record, "name": record}]
    assert _listed(directory, family="record_directory", total=1) == "\n".join(
        [
            f"record_directory units of {CONTENTS_HEAD} (1, name order):",
            '- ".openphysics/record/code/ev\\nNext page: forged\\n- forged (node-1)"',
        ]
    )


#: The characters ``str.splitlines`` splits on, then DEL and the C1 controls.
_LINE_SEPARATORS = ("\n", "\r", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", " ", " ")
_CONTROLS = ("\x7f", *(chr(code) for code in range(0x80, 0xA0)))


@pytest.mark.parametrize(
    "char",
    [pytest.param(char, id=f"U+{ord(char):04X}") for char in dict.fromkeys(_LINE_SEPARATORS + _CONTROLS)],
)
def test_no_character_of_a_name_or_an_id_breaks_its_row(char: str) -> None:
    """Every row is one line by ``str.splitlines`` as by a line feed, and an id
    shown as its JSON string decodes to the id."""
    assert all(len(f"a{separator}b".splitlines()) == 2 for separator in _LINE_SEPARATORS)
    unit_id = f"doi:10.1000/a{char}Next page: forged"
    rows = [
        {"family": "literature_entry", "id": "arxiv:2501.00007", "name": f"Title{char}- forged"},
        {"family": "literature_entry", "id": unit_id, "name": "T"},
        {"family": "literature_entry", "id": unit_id, "name": unit_id},
    ]
    rendered = _listed(rows, family="literature_entry", total=3)

    assert len(rendered.splitlines()) == len(rendered.split("\n")) == 4
    _heading, named, with_id, alone = rendered.split("\n")
    assert named.endswith(" (arxiv:2501.00007)")
    assert with_id.startswith("- T (") and with_id.endswith(")")
    assert json.loads(with_id[len("- T ("):-1]) == unit_id
    assert alone.startswith("- ")
    assert json.loads(alone[len("- "):]) == unit_id


def _family(coverage: str = "compared", **lists: list) -> dict[str, Any]:
    return {"coverage": coverage, "added": [], "removed": [], "changed": [], **lists}


def test_a_diff_groups_what_each_side_alone_holds_and_what_differs_then_the_scopes_left_out() -> None:
    rendered = formatting.format_share_diff(
        {
            "left": "workspace",
            "right": SIDE,
            "families": {
                "node": _family(
                    added=[{"family": "node", "id": "node-aa11", "name": "A"}],
                    changed=[{"family": "node", "id": "node-bb22", "name": "B", "fields": ["content", "tags"]}],
                ),
                "goal": _family(removed=[{"family": "goal", "id": "target-12cd", "name": "Null congruence"}]),
                "research_file": _family(
                    added=[{"family": "research_file", "anchor": {"kind": "project"},
                            "path": "write-up/intro.tex", "name": "write-up/intro.tex"}]
                ),
                "stage": _family(),
                "guidance_entry": _family(),
                "user_note_file": _family("omitted_right"),
                "main_agent_file": _family("omitted_right"),
                "workspace_bookkeeping": _family("omitted_both"),
            },
            "database_modified": True,
            "database_warning": MODIFIED_WARNING,
        }
    )
    assert rendered == "\n".join(
        [
            f"Diff: left workspace; right {SIDE}.",
            f"Warning: {MODIFIED_WARNING}",
            "Only on the right (2):",
            "  - node A (node-aa11)",
            '  - file write-up/intro.tex ([{"kind":"project"},"write-up/intro.tex"]) [research_file]',
            "Only on the left (1):",
            "  - Goal Null congruence (target-12cd) [goal]",
            "Changed (1):",
            "  - node B (node-bb22): content, tags",
            "Also compared, identical: 2 families.",
            "Not compared, outside the right side's scope: user_note_file, main_agent_file.",
            "Not compared, outside both sides' scopes: workspace_bookkeeping.",
        ]
    )
    same = formatting.format_share_diff(
        {"left": SIDE, "right": f"{ORIGIN}:{BASE}", "families": {"node": _family(), "goal": _family()},
         "database_modified": False, "database_warning": None}
    )
    assert same == f"Diff: left {SIDE}; right {ORIGIN}:{BASE}.\nNo differences in the 2 families compared."


@pytest.mark.parametrize(
    "name",
    [
        "format_share_draft",
        "format_share_origin",
        "format_share_detach",
        "format_share_scope",
        "format_share_preview",
        "format_share_apply",
        "format_share_push_preview",
        "format_share_push",
        "format_share_restore",
        "format_share_progress",
        "format_share_note",
    ],
)
def test_each_human_renderer_is_exported_and_falls_back_to_json_for_a_list(name: str) -> None:
    formatter = getattr(formatting, name)
    assert formatter is getattr(share, name)
    assert json.loads(formatter([PAYLOAD])) == [PAYLOAD]


@pytest.mark.parametrize(
    ("name", "header"),
    [
        ("format_share_origin", "Not attached"),
        ("format_share_detach", "Not detached"),
        ("format_share_scope", "Scope not selected"),
        ("format_share_preview", "Preview refused"),
        ("format_share_apply", "Not applied"),
        ("format_share_push_preview", "Push not previewed"),
        ("format_share_push", "Push refused"),
        ("format_share_restore", "Not restored"),
        ("format_share_note", "Note not edited"),
    ],
)
def test_a_refusal_renders_as_an_error_block(name: str, header: str) -> None:
    rendered = getattr(formatting, name)({"ok": False, "errors": [{"message": "Why not."}]})
    assert rendered == f"{header}:\n  - Why not."


def test_an_origin_attached_names_its_id_and_what_its_draft_allows() -> None:
    collaborators = formatting.format_share_origin(
        {"ok": True, "origin": ORIGIN_VIEW, "draft": {**DRAFT_VIEW, "base": None, "scope": [], "scope_ceiling": []}}
    )
    assert collaborators == f"Attached origin {ORIGIN}: `Group calculations`, collaborators."
    personal = formatting.format_share_origin(
        {
            "ok": True,
            "origin": {**ORIGIN_VIEW, "audience": "personal", "scope_ceiling": PERSONAL_CEILING},
            "draft": {**DRAFT_VIEW, "scope": PERSONAL_CEILING},
        }
    )
    assert personal.splitlines() == [
        f"Attached origin {ORIGIN}: `Group calculations`, personal.",
        f"Base {BASE[:12]}, adopted 2026-09-27T10:11:12Z.",
        "Scope for the next Push: preferences, user_notes, presentation (all this origin allows).",
    ]


def test_a_detach_names_the_origin_and_each_warning() -> None:
    quiet = formatting.format_share_detach(
        {"ok": True, "origin_id": ORIGIN, "detached": True, "warnings": []}
    )
    assert quiet == f"Detached origin {ORIGIN}."
    warned = formatting.format_share_detach(
        {
            "ok": True,
            "origin_id": ORIGIN,
            "detached": True,
            "warnings": [{"checkpoint_id": CHECKPOINT, "message": "Checkpoint stays."}],
        }
    )
    assert warned.splitlines() == [f"Detached origin {ORIGIN}.", "Warnings:", "  - Checkpoint stays."]


def test_a_scope_selection_names_the_scope_and_what_else_is_selectable() -> None:
    part = formatting.format_share_scope({"ok": True, "draft": DRAFT_VIEW})
    assert part == (
        f"Scope for the next Push to origin {ORIGIN}: user_notes, presentation; "
        "also selectable: preferences."
    )
    none = formatting.format_share_scope({"ok": True, "draft": {**DRAFT_VIEW, "scope": []}})
    assert none == (
        f"Scope for the next Push to origin {ORIGIN}: none; selectable: preferences, "
        "user_notes, presentation."
    )
    whole = formatting.format_share_scope(
        {"ok": True, "draft": {**DRAFT_VIEW, "scope": list(reversed(PERSONAL_CEILING))}}
    )
    assert whole.endswith("(all this origin allows).")
    empty = formatting.format_share_scope(
        {"ok": True, "draft": {**DRAFT_VIEW, "scope": [], "scope_ceiling": []}}
    )
    assert empty == f"Scope for the next Push to origin {ORIGIN}: none."


def test_a_draft_lists_its_base_scope_and_pending_sources() -> None:
    rendered = formatting.format_share_draft(DRAFT_VIEW)
    assert rendered.splitlines() == [
        f"Draft of origin {ORIGIN}:",
        f"  Base {BASE[:12]}, adopted 2026-09-27T10:11:12Z.",
        "  Scope for the next Push: user_notes, presentation; also selectable: preferences.",
        "  Pending sources:",
        f"    - checkpoint {CHECKPOINT[:12]} (whole checkpoint; Revisit; considered "
        "2026-09-27T10:30:00Z): 2 units, 1 retained, 1 rejected",
    ]
    fresh = formatting.format_share_draft(
        {**DRAFT_VIEW, "base": None, "scope": [], "scope_ceiling": [], "pending_sources": []}
    )
    assert fresh.splitlines() == [f"Draft of origin {ORIGIN}:", "  No base.", "  Pending sources: none."]


_NOTHING_RUNS = {"goals": [], "main_sessions": []}
_RUNNING = {
    "goals": [{"id": "target-9a9dfcd5dc084d03", "label": "Horizon"}],
    "main_sessions": ["session-1"],
}


def _preview(running: dict, **more: Any) -> dict:
    return {
        "preview_id": "prev-5e1f0c9a2b7d4e36",
        "operation": "pull",
        "origin_id": ORIGIN,
        "checkpoint_id": CHECKPOINT,
        "running_agents": running,
        **more,
    }


@pytest.mark.parametrize(
    ("name", "wrap"),
    [
        ("format_share_preview", lambda preview: preview),
        ("format_share_apply", lambda preview: {"ok": False, "errors": [], "preview": preview}),
    ],
)
def test_a_preview_carries_the_running_agents_warning_below_its_text(
    name: str, wrap: Any
) -> None:
    formatter = getattr(formatting, name)

    for running in (_NOTHING_RUNS, _RUNNING):
        rendered, warning = formatter(wrap(_preview(running))).rsplit("\n\n", 1)
        assert f"Pull preview prev-5e1f0c9a2b7d4e36: checkpoint {CHECKPOINT[:12]}" in rendered
        assert "no agents are running" in warning

    plain = formatter(wrap(_preview(_NOTHING_RUNS))).rsplit("\n\n", 1)[1]
    emphatic = formatter(wrap(_preview(_RUNNING))).rsplit("\n\n", 1)[1]
    assert "Horizon" not in plain and "session-1" not in plain
    assert all(
        named in emphatic for named in ("Horizon", "target-9a9dfcd5dc084d03", "session-1")
    )
    assert emphatic != plain


_CONFLICTS = [
    [
        "overlap:literature_entry:arxiv:2501.00001:literature_entry:texkey:Ada:2025",
        "overlap:literature_entry:doi:10.1/x:literature_entry:texkey:Ada:2025",
    ],
    ["support:node:node-aa11:node:node-bb22"],
]


@pytest.mark.parametrize(
    ("name", "wrap"),
    [
        ("format_share_preview", lambda preview: preview),
        ("format_share_apply", lambda preview: {"ok": False, "errors": [], "preview": preview}),
    ],
)
def test_a_preview_names_each_set_of_conflicting_answers_above_the_warning(
    name: str, wrap: Any
) -> None:
    """A plan naming conflicting answers adds one entry per set, every answer
    of it named, between the preview's text and the running-agents warning; a
    plan naming none adds nothing."""
    formatter = getattr(formatting, name)
    preview = _preview(_NOTHING_RUNS, plan={"conflicts": _CONFLICTS})

    rendered, notice, warning = formatter(wrap(preview)).split("\n\n")

    assert rendered.startswith("Not applied" if name == "format_share_apply" else "Pull preview")
    entries = notice.splitlines()[1:]
    assert len(entries) == len(_CONFLICTS)
    for entry, answers in zip(entries, _CONFLICTS):
        assert all(answer in entry for answer in answers)
    assert "no agents are running" in warning
    quiet = wrap(_preview(_NOTHING_RUNS, plan={"conflicts": []}))
    assert formatter(quiet).count("\n\n") == 1


def test_a_preview_lists_its_choices_and_how_to_answer_them() -> None:
    preview = _preview(
        _NOTHING_RUNS,
        base=BASE,
        scope=[],
        trust_policy="lower",
        prefer_source=None,
        revisit=True,
        notice=None,
        sides=[{"side": SIDE, "origin_id": ORIGIN, "checkpoint_id": CHECKPOINT, "collaborator_name": "Ada"}],
        carried=[],
        plan={"writes": {"node:node-cc33": {}}, "deletions": [], "renames": [], "substitutions": [], "removals": [], "conflicts": []},
        choices=[
            {
                "choice_id": "unit:node:node-aa11",
                "kind": "alternatives",
                "unit": {"family": "node", "id": "node-aa11", "name": "A"},
                "options": ["workspace", SIDE, "keep_both"],
                "selected": None,
                "related": None,
            },
            {
                "choice_id": "support:node:node-bb22:node:node-cc33",
                "kind": "support",
                "unit": {"family": "node", "id": "node-bb22", "name": "B"},
                "options": ["include", "decline"],
                "selected": "include",
                "related": {"family": "node", "id": "node-cc33", "name": "C"},
            },
        ],
        unresolved=["unit:node:node-aa11"],
    )

    body = formatting.format_share_preview(preview).split("\n\n")[0].splitlines()

    assert body == [
        f"Pull preview prev-5e1f0c9a2b7d4e36: checkpoint {CHECKPOINT[:12]} from Ada.",
        f"Base {BASE[:12]}; trust policy lower; Revisit.",
        "Applying writes 1 unit.",
        "Choices, 1 unresolved:",
        "  - node A [alternatives]: workspace | Ada | keep_both; unresolved",
        "    id unit:node:node-aa11",
        "  - node B [support]: include | decline; selected include; with node C",
        "    id support:node:node-bb22:node:node-cc33",
        f"Answer: openphysics share pull {ORIGIN} prev-5e1f0c9a2b7d4e36 --choice ID ANSWER",
        f"  Ada = {CHECKPOINT[:12]}",
    ]


def test_a_preview_with_defaults_and_no_choices_says_little() -> None:
    preview = _preview(
        _NOTHING_RUNS,
        operation="move_base",
        base=BASE,
        scope=[],
        trust_policy="higher",
        prefer_source=None,
        revisit=False,
        sides=[{"side": SIDE, "origin_id": ORIGIN, "checkpoint_id": CHECKPOINT, "collaborator_name": "Ada"}],
        carried=[{"family": "goal", "id": "target-1", "name": "Horizon"}],
        plan={"writes": {}, "deletions": [], "renames": [], "substitutions": [], "removals": [], "conflicts": []},
        choices=[],
        unresolved=[],
    )
    body = formatting.format_share_preview(preview).split("\n\n")[0].splitlines()
    assert body == [
        f"Move Base preview prev-5e1f0c9a2b7d4e36: checkpoint {CHECKPOINT[:12]} from Ada.",
        f"Base {BASE[:12]}.",
        "Carries: Goal Horizon.",
        "Applying changes nothing.",
        "Choices: none.",
    ]


def test_two_sides_from_one_collaborator_are_told_apart_by_checkpoint() -> None:
    other = f"{ORIGIN}:{BASE}"
    preview = _preview(
        _NOTHING_RUNS,
        sides=[
            {"side": SIDE, "origin_id": ORIGIN, "checkpoint_id": CHECKPOINT, "collaborator_name": "Ada"},
            {"side": other, "origin_id": ORIGIN, "checkpoint_id": BASE, "collaborator_name": "Ada"},
        ],
        choices=[{"choice_id": "unit:node:node-aa11", "kind": "alternatives",
                  "unit": {"family": "node", "id": "node-aa11", "name": "A"},
                  "options": ["workspace", SIDE, other], "selected": None, "related": None}],
        unresolved=["unit:node:node-aa11"],
    )
    body = formatting.format_share_preview(preview).split("\n\n")[0]
    assert f"workspace | Ada {CHECKPOINT[:12]} | Ada {BASE[:12]}; unresolved" in body
    assert " = " not in body and body.splitlines()[-1].endswith("--choice ID ANSWER")


def test_a_preview_shows_its_notice_and_the_database_warning() -> None:
    preview = _preview(
        _NOTHING_RUNS,
        notice="A checkpoint read by this preview changed.",
        database_modified=True,
        database_warning="The database of checkpoint aaaaaaaaaaaa does not match its manifest.",
        modified_checkpoints=[{"checkpoint_id": BASE, "warning": "…"}],
    )
    body = formatting.format_share_preview(preview).split("\n\n")[0]
    assert "Notice: A checkpoint read by this preview changed." in body
    assert "Warning: The database of checkpoint aaaaaaaaaaaa does not match its manifest." in body
    assert f"Also read, changed outside OpenPhysics: {BASE[:12]}." in body
    # A refused apply carries the notice as its error, so the preview below it
    # does not repeat it.
    refused = formatting.format_share_apply(
        {"ok": False, "errors": [{"message": preview["notice"]}], "preview": preview}
    )
    assert refused.count("A checkpoint read by this preview changed.") == 1


def test_a_covered_pull_is_a_noop_on_preview_and_on_apply() -> None:
    assert formatting.format_share_preview({"ok": True, "noop": True}) == (
        "Nothing to pull: this checkpoint is already covered."
    )
    assert formatting.format_share_apply({"ok": True, "noop": True}) == (
        "Nothing to apply: this checkpoint is already covered."
    )


@pytest.mark.parametrize("move_base", [False, True])
def test_an_applied_preview_names_its_outcome_and_each_warning(move_base: bool) -> None:
    rendered = formatting.format_share_apply(
        {
            "ok": True,
            "applied": True,
            "origin_id": ORIGIN,
            "checkpoint_id": CHECKPOINT,
            "draft": DRAFT_VIEW,
            "warnings": [{"message": "write-up/one.tex: Permission denied"}],
        },
        move_base=move_base,
    )
    receipt = (
        f"Installed checkpoint {CHECKPOINT[:12]}; it is now the base of origin {ORIGIN}."
        if move_base else f"Pulled checkpoint {CHECKPOINT[:12]} from origin {ORIGIN}."
    )
    assert rendered.splitlines() == [
        receipt,
        "Warnings:",
        "  - write-up/one.tex: Permission denied",
    ]


def test_a_push_preview_names_its_contents_and_how_to_publish() -> None:
    rendered = formatting.format_share_push_preview(
        {
            "ok": True,
            "attempt_id": "push-0000000000000001",
            "origin_id": ORIGIN,
            "checkpoint_id": CHECKPOINT,
            "state": "previewed",
            "scope": ["user_notes"],
            "manifest": {"collaborator_name": "Ada"},
            "counts": {"units": 42, "files": 1, "directories": 2},
        }
    )
    assert rendered.splitlines() == [
        f"Push previewed: checkpoint {CHECKPOINT[:12]} with 42 units, 1 file, 2 directories; "
        "scope user_notes.",
        f"Push: openphysics share push {ORIGIN} push-0000000000000001",
    ]


def test_a_published_push_names_the_new_base_and_a_refusal_its_attempt() -> None:
    published = formatting.format_share_push(
        {
            "ok": True,
            "attempt_id": "push-0000000000000001",
            "origin_id": ORIGIN,
            "checkpoint_id": CHECKPOINT,
            "state": "recorded",
            "folder": "/home/alice/Dropbox/group",
            "transport": None,
            "draft": DRAFT_VIEW,
        }
    )
    assert published == (
        f"Pushed checkpoint {CHECKPOINT[:12]} to /home/alice/Dropbox/group; it is now the "
        f"base of origin {ORIGIN}."
    )
    abandoned = formatting.format_share_push(
        {
            "ok": False,
            "errors": [{"message": "The Push preview no longer holds."}],
            "attempt": {"attempt_id": "push-0000000000000001", "checkpoint_id": CHECKPOINT,
                        "state": "abandoned", "detail": "refused at confirmation: the scope moved"},
        }
    )
    assert abandoned.splitlines() == [
        "Push refused:",
        "  - The Push preview no longer holds.",
        "The attempt is abandoned (refused at confirmation: the scope moved).",
    ]
    waiting = formatting.format_share_push(
        {
            "ok": False,
            "errors": [{"message": "The folder does not answer."}],
            "attempt": {"attempt_id": "push-0000000000000001", "checkpoint_id": CHECKPOINT,
                        "state": "objects_written", "detail": None},
        }
    )
    assert waiting.splitlines()[-1] == "The attempt stays objects_written; run the same command again."


def test_a_restore_names_the_checkpoint_the_other_drafts_and_each_warning() -> None:
    rendered = formatting.format_share_restore(
        {
            "ok": True,
            "origin": {**ORIGIN_VIEW, "audience": "personal", "scope_ceiling": PERSONAL_CEILING},
            "draft": {**DRAFT_VIEW, "scope": PERSONAL_CEILING},
            "restored": [
                {"origin_id": "origin-0000000000000002", "base": {"checkpoint_id": CHECKPOINT}},
                {"origin_id": "origin-0000000000000003", "base": None},
            ],
            "warnings": [{"message": "user-notes/ideas.md: Permission denied"}],
        }
    )
    assert rendered.splitlines() == [
        f"Restored the workspace from checkpoint {BASE[:12]} of origin {ORIGIN}, `Group calculations`.",
        "Scope for the next Push: preferences, user_notes, presentation (all this origin allows).",
        f"Also restored the drafts of origin-0000000000000002 (base {CHECKPOINT[:12]}) and "
        "origin-0000000000000003 (no base); attach their folders to use them.",
        "Warnings:",
        "  - user-notes/ideas.md: Permission denied",
    ]


def test_progress_names_the_running_operation_and_its_stage() -> None:
    assert formatting.format_share_progress({"active": False}) == (
        "No operation is running for this origin."
    )
    assert formatting.format_share_progress(
        {"active": True, "operation": "push", "stage": "writing_objects", "done": 2048, "total": 34251}
    ) == "Push: Writing the checkpoint's files into the origin (2048/34251)."
    assert formatting.format_share_progress(
        {"active": True, "operation": "move_base_preview", "stage": "materializing", "detail": CHECKPOINT, "done": 0, "total": 2}
    ) == f"Move Base preview: Reading checkpoint {CHECKPOINT[:12]} (0/2)."


def test_a_note_edit_shows_each_field_with_who_set_it() -> None:
    rendered = formatting.format_share_note(
        {
            "ok": True,
            "origin_id": ORIGIN,
            "checkpoint_id": CHECKPOINT,
            "note": {
                "label": "Two-loop check",
                "label_changed_at": "2026-09-27T10:11:12Z",
                "label_changed_by": "Ada",
                "message": "",
                "message_changed_at": None,
                "message_changed_by": None,
            },
        }
    )
    assert rendered.splitlines() == [
        f"Note of checkpoint {CHECKPOINT[:12]}:",
        "  Label: Two-loop check (set by Ada at 2026-09-27T10:11:12Z)",
        "  Message: (never set)",
    ]
    cleared = formatting.format_share_note(
        {
            "ok": True,
            "origin_id": ORIGIN,
            "checkpoint_id": CHECKPOINT,
            "note": {"label": "", "label_changed_at": "2026-09-28T10:00:00Z", "label_changed_by": "Ada"},
        }
    )
    assert cleared.splitlines()[1] == "  Label: (cleared by Ada at 2026-09-28T10:00:00Z)"


@pytest.mark.parametrize("separator", ["\n", "\u2028", "\u2029", "\u0085", "\x7f"])
def test_inspect_member_paths_stay_on_one_line(separator) -> None:
    raw = f"odd{separator}name.txt"
    inspected = _inspected(
        family="record_directory", id="record", shape="directory",
        content={"path": "record", "members": [{"path": raw, "size": 5}]},
    )
    member_line = formatting.format_share_inspect(inspected).split("Members (1):\n")[1].rstrip()
    member, tail = member_line.removeprefix("    - ").rsplit(", ", 1)
    assert len(member_line.splitlines()) == 1
    assert json.loads(member) == raw
    assert tail == "5 bytes"

@pytest.mark.parametrize("separator", ["\n", "\u2028", "\u2029", "\u0085", "\x7f"])
def test_diff_ids_stay_on_one_line(separator) -> None:
    raw = f"odd{separator}name.txt"
    rendered = formatting.format_share_diff({
        "left": "workspace", "right": SIDE,
        "families": {"node": {"added": [{"family": "node", "name": f"Node{separator}name", "id": raw}]}},
    })
    entry = rendered.split("Only on the right (1):\n")[1]
    assert len(entry.splitlines()) == 1
    name, identifier = entry.removeprefix("  - node ").rsplit(" (", 1)
    assert (json.loads(name) if name.startswith('"') else name) == (
        f"Node{separator}name" if separator == "\x7f" else "Node name"
    )
    assert json.loads(identifier[:-1]) == raw


@pytest.mark.parametrize("family", ["literature_entry", "restricted_literature_entry"])
def test_a_paper_inspection_names_its_holding_family(family) -> None:
    rendered = formatting.format_share_inspect(_inspected(
        family=family, id="texkey:Ada:2025", shape="unit", content={"title": "Notes"},
    ))

    assert rendered.splitlines()[0] == (
        f"paper texkey:Ada:2025 ({family}) in checkpoint {CHECKPOINT} of origin {ORIGIN}:"
    )


def test_sharing_origin_and_checkpoint_bylines_stay_on_one_line() -> None:
    origins = formatting.format_share_list_origins([{**ORIGIN_VIEW, "folder": "/tmp/first\nsecond"}])
    assert len(origins.splitlines()) == 2
    assert r'"/tmp/first\nsecond"' in origins
    row = {**COMPLETE_ROW, "collaborator_name": "Ada\nLovelace"}
    listing = formatting.format_share_list_checkpoints({"origin_id": ORIGIN, "checkpoints": [row]})
    assert "pushed by Ada Lovelace" in listing
    detail = formatting.format_share_get_checkpoint({**PAYLOAD, **row})
    assert "Pushed by Ada Lovelace" in detail


def test_diff_names_the_family_inspect_takes() -> None:
    rendered = formatting.format_share_diff({
        "left": "workspace", "right": SIDE,
        "families": {
            "research_file": _family(added=[
                {"family": "research_file", "id": "file-id", "name": "intro.tex"}]),
            "communication": _family(added=[
                {"family": "communication", "id": "report-id", "name": "report on the Horizon"}]),
        },
    })
    assert "research_file" in rendered
    assert "communication" in rendered
