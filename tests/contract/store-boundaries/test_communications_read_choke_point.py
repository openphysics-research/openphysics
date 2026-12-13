"""Every enumerating read of `communications` routes through its owner module.

Revision-scoping and abandonment-scoping are both choke-point disciplines: the
filtered enumeration (`current_revision_communications`) and the two named
devices beside it (`brief_payload_is_abandoned`, `abandoned_lineage_exclusion`)
live in `store/communications.py`, and every consumer is supposed to take one of
them. Hand-audited consumer lists do not converge — a fresh query site forgets
the filter, and a zombie report on a declared-dead dispatch silently re-enters a
loop derivation.

So the discipline is a gate rather than a habit: a raw `FROM communications`
outside the owner module either carries the abandoned-lineage clause or is on
the allowlist below with the reason it does not need one. Adding a query site
means deciding, in this file, which it is.
"""

from __future__ import annotations

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[3] / "src" / "openphysics"

# The table's owner module defines the devices; the schema module is DDL.
_OWNER_FILES = {"store/communications.py", "store/migration.py"}

_FROM_COMMUNICATIONS = re.compile(r"FROM\s+communications\b", re.IGNORECASE)
# The SQL half of the abandoned-lineage filter, spliced by name.
_CARRIES_FILTER = re.compile(r"abandoned_lineage_exclusion\s*\(")
# How far after the `FROM communications` line the splice may sit: far enough
# for a WHERE clause of several conditions, short enough not to reach the next
# statement.
_CLAUSE_WINDOW = 14

# Reads that legitimately need no abandoned-lineage filter. Each entry is
# (relative path, a distinctive fragment of the read, why it is exempt).
_ALLOWLIST: tuple[tuple[str, str, str], ...] = (
    (
        "store/node_repository.py",
        "SELECT target_id, revision FROM communications WHERE id = ?",
        "Point lookup by primary key: reads one named report's target/revision "
        "to validate a back-link. Not an enumeration, and the caller already "
        "holds the report id — whether its lineage was abandoned is the loop "
        "derivations' question, not the FK guard's.",
    ),
    (
        "store/node_repository.py",
        "SELECT kind FROM communications WHERE id = ?",
        "Point lookup by primary key: validates that a supplied id names a "
        "report row at all. A referential check, not a loop read.",
    ),
    (
        "store/product_judgments.py",
        "SELECT id, kind FROM communications WHERE id = ?",
        "Point lookup by primary key: the same referential check for a "
        "judgment's report_id.",
    ),
    (
        "store/sessions.py",
        "SELECT 1 FROM communications r",
        "Correlated EXISTS from `agent_sessions`: marks an open active-brief "
        "binding as reported for the reap surface. Session attribution, not a "
        "loop derivation — a binding is reapable on the same evidence whether "
        "or not its dispatch was later declared dead.",
    ),
    (
        "store/sessions.py",
        "SELECT 1 FROM communications AS answer",
        "Correlated EXISTS from the file records of the dispatches at work: "
        "whether a report answers the bound brief. The read's join already "
        "passes over a binding whose brief is abandoned, and a report is "
        "abandoned lineage only through that brief, so the clause here would "
        "change nothing.",
    ),
    (
        "sharing/closure.py",
        "SELECT target_id FROM communications",
        "Keyed `IN` list over the primary key: resolves the contribution "
        "seeds naming a `communication` unit to the Goal each unit follows. "
        "The family publishes every `communications` row, an abandoned "
        "dispatch's included — it is part of the record the checkpoint "
        "carries — so the lineage filter would drop a unit the contribution "
        "must still cover.",
    ),
    (
        "sharing/families/communication.py",
        "SELECT id FROM communications ORDER BY id",
        "The `communication` family's capture enumeration. Every row is "
        "published research state: an abandoned dispatch is still history the "
        "receiving side needs to interpret earlier work, and the judgment, "
        "session and node units that name a brief or report by id must resolve "
        "against it. Filtering the lineage here would drop history and dangle "
        "those references.",
    ),
    (
        "sharing/families/communication.py",
        "SELECT * FROM communications WHERE id = ?",
        "Point lookup by primary key: serializes the one unit the enumeration "
        "above already selected.",
    ),
    (
        "store/targets.py",
        "SELECT 1 FROM communications WHERE target_id = ? LIMIT 1",
        "Existence check behind `target_is_untouched_seed`: whether anything "
        "was ever addressed to the target. An abandoned brief is still a "
        "dispatch that happened, which is exactly the history the check asks "
        "about, so the lineage filter would answer the wrong question.",
    ),
)


def _read_sites() -> list[tuple[str, int, str, bool]]:
    """Every `FROM communications` outside the owner module.

    Returns `(relative path, line number, line text, carries the filter)`.
    """
    sites: list[tuple[str, int, str, bool]] = []
    # The whole package, not a fixed location list: a raw read landing in a
    # new module must be visible to the guard, not merely unfiltered.
    candidates = sorted(SRC.rglob("*.py"))
    for path in candidates:
        rel = path.relative_to(SRC).as_posix()
        if rel in _OWNER_FILES:
            continue
        lines = path.read_text(encoding="utf-8").splitlines()
        for index, line in enumerate(lines):
            if not _FROM_COMMUNICATIONS.search(line):
                continue
            window = "\n".join(lines[index : index + _CLAUSE_WINDOW])
            sites.append((rel, index + 1, line.strip(), bool(_CARRIES_FILTER.search(window))))
    return sites


def _allowlisted(rel: str, line: str) -> bool:
    return any(
        rel == entry_path and fragment in line
        for entry_path, fragment, _reason in _ALLOWLIST
    )


def test_every_raw_communications_read_is_filtered_or_allowlisted() -> None:
    """The gate. A new query site fails here until it is classified."""
    unclassified = [
        (rel, lineno, line)
        for rel, lineno, line, filtered in _read_sites()
        if not filtered and not _allowlisted(rel, line)
    ]
    assert not unclassified, (
        "Raw `FROM communications` reads outside store/communications.py that "
        "neither carry `abandoned_lineage_exclusion(...)` nor appear in this "
        "file's allowlist:\n"
        + "\n".join(f"  {rel}:{lineno}  {line}" for rel, lineno, line in unclassified)
        + "\n\nRoute the read through `current_revision_communications` "
        "(`include_abandoned=False`), splice `abandoned_lineage_exclusion(...)` "
        "into its WHERE clause, or add it to `_ALLOWLIST` with the reason a "
        "declared-dead dispatch's rows may reach it."
    )


def test_the_allowlist_has_no_stale_entries() -> None:
    """An allowlist that outlives its query sites stops describing the tree."""
    sites = _read_sites()
    stale = [
        (entry_path, fragment)
        for entry_path, fragment, _reason in _ALLOWLIST
        if not any(rel == entry_path and fragment in line for rel, _n, line, _f in sites)
    ]
    assert not stale, (
        "Allowlist entries matching no read site — the query moved or gained "
        f"the filter, so the exemption should go: {stale}"
    )


def test_every_allowlist_entry_states_a_reason() -> None:
    """The exemption is the reasoning, not the row."""
    for entry_path, fragment, reason in _ALLOWLIST:
        assert len(reason.split()) >= 8, (
            f"{entry_path} ({fragment!r}) is exempted without a reason that "
            "says why a declared-dead dispatch's rows may reach it."
        )


def test_the_scan_actually_finds_the_filtered_sites() -> None:
    """Guards the guard: a regex that matched nothing would pass vacuously."""
    sites = _read_sites()
    assert len(sites) >= 8, f"expected the known read sites, found {len(sites)}"
    assert any(filtered for *_rest, filtered in sites), (
        "no site read as carrying the abandoned-lineage clause — the splice "
        "detection has drifted from how the clause is spelled"
    )
