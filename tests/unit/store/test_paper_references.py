"""paper_references field-shape tests.

Covers the JSON list shape on nodes/prenodes, the left-to-right reading of a
`paperKEY:fileName:lineNumber[:eqLabel]` entry, the warn-don't-reject behavior
for an entry with no reading, and the mixed-valid/invalid list write.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from openphysics.common import paper_reference_readings
from openphysics.store import ensure_project


def test_paper_references_round_trip_on_stable_node(project_root: Path) -> None:
    store = ensure_project(project_root)
    result = store.store_node(
        label="lagrangian.SM",
        description="Standard model lagrangian",
        content="L = -1/4 F F",
        variables_introduced=["L"],
        variables_used=[],
        assumptions=[],
        paper_references=["weinberg:gauge.tex:42", "peskin:qft.tex:108:eq:7"],
    )
    assert result.warnings == []
    assert result.node is not None
    assert result.node.paper_references == [
        "weinberg:gauge.tex:42",
        "peskin:qft.tex:108:eq:7",
    ]


def test_paper_references_warn_not_reject_on_malformed(project_root: Path) -> None:
    """Malformed entries warn-but-keep; the agent's work-product is preserved."""
    store = ensure_project(project_root)
    result = store.store_node(
        label="mixed.refs",
        description="Mixed-shape refs",
        content="content",
        variables_introduced=["x"],
        variables_used=[],
        assumptions=[],
        paper_references=[
            "good:file.tex:42",
            "bogus-no-colons",
            "missing:lineno:notanint",
        ],
    )
    assert result.node is not None
    # All entries persisted verbatim.
    assert result.node.paper_references == [
        "good:file.tex:42",
        "bogus-no-colons",
        "missing:lineno:notanint",
    ]
    # Warnings emitted for the malformed ones.
    malformed_warnings = [w for w in result.warnings if "paper_references" in w]
    assert len(malformed_warnings) == 2


def test_paper_references_accepts_inspire_texkey(project_root: Path) -> None:
    """INSPIRE texkeys carry an internal colon (Author:YYYYxxx); the canonical
    `papers.paper_key` form must pass the validator unwarned."""
    store = ensure_project(project_root)
    result = store.store_prenode(
        label_stem="texkey refs",
        description="Refs keyed on INSPIRE texkeys",
        content="content",
        paper_references=[
            "Callebaut:2025uye:main.tex:309:action",
            "ATLAS:2012yve:foo.pdf:5",
        ],
    )
    assert result.node is not None
    assert result.node.paper_references == [
        "Callebaut:2025uye:main.tex:309:action",
        "ATLAS:2012yve:foo.pdf:5",
    ]
    malformed_warnings = [w for w in result.warnings if "paper_references" in w]
    assert malformed_warnings == []


def _read(reference: str) -> list[tuple[str, str, str, str | None]]:
    return [
        (reading.paper_key, reading.file, reading.line, reading.eq_label)
        for reading in paper_reference_readings(reference)
    ]


def test_a_reference_is_read_left_to_right() -> None:
    """The first line-shaped field with a key and a file before it is the line,
    so the key may carry colons and the label may too."""
    assert _read("Callebaut:2025uye:main.tex:309:action") == [
        ("Callebaut:2025uye", "main.tex", "309", "action"),
    ]
    assert _read("ATLAS:2012yve:main.tex:5:eq:foo") == [
        ("ATLAS:2012yve", "main.tex", "5", "eq:foo"),
    ]
    assert _read("ATLAS:2012yve:foo.pdf:5") == [("ATLAS:2012yve", "foo.pdf", "5", None)]


def test_a_numeric_a_lettered_and_a_dotted_label_after_the_line() -> None:
    """A numeric label is a later line-shaped field: the string reads two ways,
    and the first reading takes the real line."""
    assert _read("Dvali:2000hr:ind.tex:168:1") == [
        ("Dvali:2000hr", "ind.tex", "168", "1"),
        ("Dvali:2000hr:ind.tex", "168", "1", None),
    ]
    assert _read("Dvali:2000hr:ind.tex:168:eq1") == [
        ("Dvali:2000hr", "ind.tex", "168", "eq1"),
    ]
    assert _read("Dvali:2000hr:ind.tex:168:2.3") == [
        ("Dvali:2000hr", "ind.tex", "168", "2.3"),
    ]


def test_a_label_that_ends_in_a_number_after_a_colon() -> None:
    assert _read("weinberg:gauge.tex:42:eq:1") == [
        ("weinberg", "gauge.tex", "42", "eq:1"),
        ("weinberg:gauge.tex:42", "eq", "1", None),
    ]


def test_a_range_as_the_line_and_a_label_shaped_like_a_range() -> None:
    assert _read("Callebaut:2025uye:main.tex:309-312:action") == [
        ("Callebaut:2025uye", "main.tex", "309-312", "action"),
    ]
    assert _read("weinberg:gauge.tex:40-42") == [("weinberg", "gauge.tex", "40-42", None)]
    assert _read("weinberg:gauge.tex:42:1-2") == [
        ("weinberg", "gauge.tex", "42", "1-2"),
        ("weinberg:gauge.tex", "42", "1-2", None),
    ]


def test_a_bare_trailing_colon_is_an_empty_label() -> None:
    assert _read("weinberg:gauge.tex:42:") == [("weinberg", "gauge.tex", "42", "")]


def test_an_arxiv_id_as_key() -> None:
    assert _read("2404.01234:main.tex:7:eq3") == [("2404.01234", "main.tex", "7", "eq3")]
    assert _read("hep-th/9901001:main.tex:7") == [("hep-th/9901001", "main.tex", "7", None)]


def test_three_readings_in_order() -> None:
    assert _read("Lee:2020ab:main.txt:12:5:7") == [
        ("Lee:2020ab", "main.txt", "12", "5:7"),
        ("Lee:2020ab:main.txt", "12", "5", "7"),
        ("Lee:2020ab:main.txt:12", "5", "7", None),
    ]


@pytest.mark.parametrize(
    "reference",
    [
        "bogus-no-colons",
        "missing:lineno:notanint",
        "file.tex:12",
        "weinberg::12",
        ":gauge.tex:12",
        "weinberg:gauge.tex:4-",
        "weinberg:gauge.tex:-4",
        "weinberg:gauge.tex:1-2-3",
        "weinberg:gauge.tex:٤٢",
        "",
    ],
)
def test_a_string_with_no_reading(reference: str) -> None:
    assert list(paper_reference_readings(reference)) == []


@pytest.mark.parametrize(
    "reference",
    [
        "weinberg:gauge.tex:42:eq\n1",
        "weinberg:gauge\n.tex:42",
        "weinberg:gauge.tex:42:eq\r1",
        "weinberg:gauge\r.tex:42",
    ],
)
def test_a_string_with_a_line_break_has_no_reading(reference: str) -> None:
    assert list(paper_reference_readings(reference)) == []


#: 200,000 characters, every field after the file shaped like a line: a reading
#: at each of them.
_LONG_REFERENCE = "Lee:2020ab:main.tex:" + "12:" * 66_660


def test_the_first_reading_of_a_long_string_is_had_without_the_others() -> None:
    assert len(_LONG_REFERENCE) == 200_000
    first = next(paper_reference_readings(_LONG_REFERENCE))
    assert (first.paper_key, first.file, first.line) == ("Lee:2020ab", "main.tex", "12")


def test_a_write_of_a_long_reference_returns(project_root: Path) -> None:
    store = ensure_project(project_root)
    result = store.store_prenode(
        label_stem="long reference",
        description="One reference with a line-shaped field in every place",
        content="content",
        paper_references=[_LONG_REFERENCE],
    )
    assert result.node is not None
    assert result.node.paper_references == [_LONG_REFERENCE]
    assert [w for w in result.warnings if "paper_references" in w] == []


#: Reference strings with their readings, read by this module and by the
#: extension's own test of its reader.
_CORPUS = json.loads(
    (
        Path(__file__).resolve().parents[2]
        / "fixtures"
        / "paper_references"
        / "readings.json"
    ).read_text(encoding="utf-8")
)["cases"]


@pytest.mark.parametrize("case", _CORPUS, ids=[case["name"] for case in _CORPUS])
def test_the_corpus_of_references_reads_as_written(case: dict) -> None:
    assert [
        {
            "key": reading.paper_key,
            "file": reading.file,
            "line": reading.line,
            "label": reading.eq_label,
        }
        for reading in paper_reference_readings(case["reference"])
    ] == case["readings"]


def test_paper_references_default_empty_list(project_root: Path) -> None:
    store = ensure_project(project_root)
    result = store.store_node(
        label="no.refs",
        description="No refs",
        content="content",
        variables_introduced=["x"],
        variables_used=[],
        assumptions=[],
    )
    assert result.node is not None
    assert result.node.paper_references == []


def test_paper_references_on_prenode(project_root: Path) -> None:
    """Prenodes accept the same paper_references contract."""
    store = ensure_project(project_root)
    result = store.store_prenode(
        label_stem="anomaly sketch",
        description="Working draft",
        content="L_anomaly",
        paper_references=["weinberg:gauge.tex:42:eq:1", "junk_no_colons"],
    )
    assert result.node is not None
    assert result.node.paper_references == [
        "weinberg:gauge.tex:42:eq:1",
        "junk_no_colons",
    ]
    malformed_warnings = [w for w in result.warnings if "paper_references" in w]
    assert len(malformed_warnings) == 1


def test_paper_references_update_clears_when_empty(project_root: Path) -> None:
    store = ensure_project(project_root)
    store.store_node(
        label="lagrangian.SM",
        description="Standard model lagrangian",
        content="L = -1/4 F F",
        variables_introduced=["L"],
        variables_used=[],
        assumptions=[],
        paper_references=["weinberg:gauge.tex:42"],
    )
    updated = store.store_node(
        label="lagrangian.SM",
        paper_references=[],
        may_update=True,
    )
    assert updated.node is not None
    assert updated.node.paper_references == []


def test_paper_references_trailing_colon_does_not_warn(project_root: Path) -> None:
    store = ensure_project(project_root)
    result = store.store_node(
        label="trailing.colon.ref",
        description="Ref with trailing colon and no eqLabel",
        content="content",
        variables_introduced=["x"],
        variables_used=[],
        assumptions=[],
        paper_references=["weinberg:gauge.tex:42:"],
    )
    assert result.node is not None
    assert result.node.paper_references == ["weinberg:gauge.tex:42:"]
    malformed_warnings = [w for w in result.warnings if "paper_references" in w]
    assert malformed_warnings == []


def test_a_write_warns_on_each_entry_with_no_reading_and_keeps_every_entry(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    refs = [
        "Dvali:2000hr:ind.tex:168:1",
        "weinberg:gauge\n.tex:42",
        "weinberg::42",
    ]
    result = store.store_prenode(
        label_stem="numeric label",
        description="A numeric eqLabel and two entries with no reading",
        content="content",
        paper_references=refs,
    )
    assert result.node is not None
    assert result.node.paper_references == refs
    malformed_warnings = [w for w in result.warnings if "paper_references" in w]
    assert len(malformed_warnings) == 2
    assert all("Dvali" not in warning for warning in malformed_warnings)


def test_do_not_build_marker_on_node_and_prenode_reads(project_root: Path) -> None:
    """References citing a do_not_build paper carry the marker on node and
    prenode reads; references to unmarked or unregistered papers do not."""
    from openphysics.formatting import format_node, format_prenode

    store = ensure_project(project_root)
    store.upsert_paper_metadata(
        {
            "inspire_texkey": "Smith:2024ab",
            "title": "Suspect derivation",
            "authors": ["S. Smith"],
        }
    )
    store.update_paper(
        {"inspire_texkey": "Smith:2024ab"}, set_build_policy="do_not_build"
    )
    store.upsert_paper_metadata(
        {
            "inspire_texkey": "Jones:2023xy",
            "title": "Trusted classic",
            "authors": ["J. Jones"],
        }
    )

    store.store_node(
        label="uses.suspect",
        description="Leans on both papers",
        content="x = y",
        variables_introduced=["x"],
        variables_used=[],
        assumptions=[],
        paper_references=[
            "Smith:2024ab:main.tex:12",
            "Jones:2023xy:paper.tex:7",
            "Unregistered:2020zz:file.tex:1",
        ],
    )
    detail = store.get_node("uses.suspect")
    record = detail.node if hasattr(detail, "node") else detail
    assert record.do_not_build_references == ["Smith:2024ab:main.tex:12"]
    rendered = format_node(detail)
    assert "Smith:2024ab:main.tex:12 [do not build upon]" in rendered
    assert "Jones:2023xy:paper.tex:7 [do not build upon]" not in rendered

    store.store_prenode(
        label_stem="suspect_route",
        description="Prenode citing the marked paper",
        content="S1) From Smith eq 12 ...",
        paper_references=["Smith:2024ab:main.tex:12"],
    )
    draft_record = store.get_prenode("draft:SUSPECT_ROUTE")
    assert draft_record.do_not_build_references == ["Smith:2024ab:main.tex:12"]
    assert "Smith:2024ab:main.tex:12 [do not build upon]" in format_prenode(draft_record)
