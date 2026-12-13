"""change_log write contract: payload-immutable, attribution-refinable, no deletes.

Per data-model.md §Audit And Attribution: payload columns are write-once and
rows are never deleted; the transcript watcher's attribution pulse UPDATEs
exactly `session_id`, `turn_id`, `attribution_status` (refinement sharpens in
place, #85). Preserving the historical research record rests on this
contract, so both directions are pinned: the static shape of every
UPDATE/DELETE statement touching the table, and the runtime behavior of the
attribution refiner.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from openphysics.store import ensure_project

SRC_ROOT = Path(__file__).resolve().parents[3] / "src" / "openphysics"

ATTRIBUTION_COLUMNS = {"session_id", "turn_id", "attribution_status"}

_UPDATE_RE = re.compile(r"UPDATE\s+change_log\s+SET\s+(?P<set>.*?)\s+WHERE", re.S | re.I)
_DELETE_RE = re.compile(r"DELETE\s+FROM\s+change_log", re.I)


def _python_sources() -> list[Path]:
    return sorted(SRC_ROOT.rglob("*.py"))


def test_no_delete_statement_targets_change_log() -> None:
    offenders = [
        path for path in _python_sources() if _DELETE_RE.search(path.read_text(encoding="utf-8"))
    ]
    assert not offenders, f"DELETE FROM change_log found in: {offenders}"


def test_every_update_touches_only_attribution_columns() -> None:
    seen_updates = 0
    for path in _python_sources():
        for match in _UPDATE_RE.finditer(path.read_text(encoding="utf-8")):
            seen_updates += 1
            assignments = match.group("set")
            columns = {
                fragment.split("=", 1)[0].strip()
                for fragment in assignments.split(",")
                if "=" in fragment
            }
            assert columns <= ATTRIBUTION_COLUMNS, (
                f"{path}: UPDATE change_log sets non-attribution columns "
                f"{sorted(columns - ATTRIBUTION_COLUMNS)}"
            )
    # The attribution refiner exists; a rewrite that dropped every UPDATE and
    # re-inserted rows instead would defeat the stable-id contract.
    assert seen_updates >= 1


def test_attribution_refinement_leaves_payload_identical(project_root: Path) -> None:
    store = ensure_project(project_root)
    store.store_node(label="APPEND_ONLY_A", description="d", content="c", variables_introduced=[], variables_used=[], assumptions=[], actor="agent")
    store.store_node(
        label="APPEND_ONLY_B",
        description="d",
        content="c",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        dependencies=["APPEND_ONLY_A"],
        actor="agent",
    )
    store.flag_node(label="APPEND_ONLY_A", reason="contract probe", actor="agent")

    import sqlite3

    def snapshot() -> dict[int, tuple]:
        with sqlite3.connect(store.paths.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT * FROM change_log ORDER BY id").fetchall()
        return {
            row["id"]: tuple(
                row[key] for key in sorted(row.keys()) if key not in ATTRIBUTION_COLUMNS
            )
            for row in rows
        }

    before = snapshot()
    assert before, "expected change_log rows from the writes above"

    updated = store.apply_change_attributions(
        [
            {"change_id": change_id, "status": "ambiguous", "explanation": "contract probe"}
            for change_id in before
        ]
    )
    assert updated == len(before)

    after = snapshot()
    assert after == before, "attribution refinement altered payload columns"

    with sqlite3.connect(store.paths.db_path) as conn:
        statuses = {
            row[0]
            for row in conn.execute("SELECT attribution_status FROM change_log").fetchall()
        }
        uids = [row[0] for row in conn.execute("SELECT uid FROM change_log").fetchall()]
    assert statuses == {"ambiguous"}
    assert all(uid and uid.startswith("chg-") for uid in uids)
    assert len(uids) == len(set(uids))
