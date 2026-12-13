"""No-legacy-shape-tolerance contract: no predecessor-project importer ships.

Per the data-model contract (data-model.md):
no `migrate_v1_database`, no daemon `/migrate` route, no `_migrate_*` legacy
helpers on the migration mixin, and no `session_briefs`-aware schema upgrade.
Forward steps between released OpenPhysics schemas live separately in
`store/migrations.py` and do not revive that importer surface.
"""
from __future__ import annotations

from pathlib import Path

from openphysics.daemon import create_app
from openphysics.store.migration import SCHEMA_SQL, _MigrationMixin


REPO_ROOT = Path(__file__).resolve().parents[3]


def test_no_migrate_v1_database_on_migration_mixin() -> None:
    assert not hasattr(_MigrationMixin, "migrate_v1_database"), (
        "_MigrationMixin must not expose migrate_v1_database in v0.1"
    )


def test_no_underscore_migrate_helpers_on_migration_mixin() -> None:
    legacy_helpers = [
        name
        for name in dir(_MigrationMixin)
        if name.startswith("_migrate_") and not name.startswith("__")
    ]
    assert not legacy_helpers, (
        f"_MigrationMixin must not carry legacy _migrate_* helpers; found {legacy_helpers}"
    )


def test_schema_sql_remains_idempotent_bootstrap_ddl() -> None:
    # Forward migration steps stay in `store/migrations.py`; SCHEMA_SQL remains
    # the idempotent fresh-database bootstrap and carries no in-place changes.
    upper = SCHEMA_SQL.upper()
    assert "ALTER TABLE" not in upper, (
        "SCHEMA_SQL must not carry an in-place migration step; ALTER TABLE found"
    )
    assert "DROP TABLE" not in upper, (
        "SCHEMA_SQL must not carry an in-place migration step; DROP TABLE found"
    )
    non_idempotent = [
        statement.splitlines()[0].strip()
        for statement in SCHEMA_SQL.split(";")
        if statement.strip().upper().startswith("CREATE")
        and "IF NOT EXISTS" not in statement.upper()
    ]
    assert not non_idempotent, (
        "every CREATE in SCHEMA_SQL must use IF NOT EXISTS so bootstrap is "
        f"idempotent; found non-idempotent DDL: {non_idempotent}"
    )


def test_schema_sql_does_not_mention_session_briefs() -> None:
    assert "session_briefs" not in SCHEMA_SQL, (
        "session_briefs is retired in favor of communications; SCHEMA_SQL must not reference it"
    )


def test_migration_module_has_no_legacy_session_briefs_logic() -> None:
    source = (REPO_ROOT / "src" / "openphysics" / "store" / "migration.py").read_text(encoding="utf-8")
    forbidden = ("session_briefs", "migrate_v1_database")
    matches = [token for token in forbidden if token in source]
    assert not matches, (
        f"src/openphysics/store/migration.py must not reference legacy importer symbols; found {matches}"
    )


def test_daemon_app_has_no_reserved_but_not_shipping_routes(tmp_path: Path) -> None:
    """Per `daemon-api-contract.md`: endpoint slots reserved but not shipping.

    ``/blocker-report`` and ``/migrate`` remain forbidden in v0.1 (blocker
    handoffs ride the ``report.write`` payload; no legacy importer ships).
    """
    project_root = tmp_path / "reserved-routes-project"
    project_root.mkdir()
    app = create_app(str(project_root))
    paths = [route.path for route in app.routes]
    for forbidden in ("/blocker-report", "/migrate"):
        assert forbidden not in paths, (
            f"daemon must not expose {forbidden} in v0.1 (reserved-but-not-shipping)"
        )


def test_no_blocker_reports_table_in_schema() -> None:
    """Per `daemon-api-contract.md`, blocker reports are expressed via report.write payload fields."""
    assert "blocker_reports" not in SCHEMA_SQL, (
        "blocker_reports table is reserved-but-not-shipping at v0.1; "
        "blocked work is expressed via communications(kind='report') payload fields."
    )


def test_no_record_blocker_report_in_service_module() -> None:
    """BackendService must not expose record_blocker_report in v0.1 — blocker
    handoffs ride the report.write payload (``blocked`` / ``blocked_on`` /
    ``what_was_tried`` / ``proposed_recovery_options``).

    The legacy ``src/openphysics/server.py`` was retired; the
    BackendService lives in ``src/openphysics/service.py``.
    """

    source = (REPO_ROOT / "src" / "openphysics" / "service.py").read_text(encoding="utf-8")
    assert "def record_blocker_report" not in source, (
        "BackendService must not expose record_blocker_report in v0.1"
    )
