"""A project whose database is at schema version 3.

The project is initialized as any other, and its database is then replaced by
one made from the frozen v3 schema (``tests/unit/store/fixtures/schema_v3.sql``)
holding a Goal and two nodes, one depending on the other, stamped 3: the
database an update of OpenPhysics finds where the project was last opened by a
release of schema version 3. With ``orphan`` the database also holds a
dependency on a node that does not exist, which the v3 to v4 step refuses to
carry, so its migration fails and the stamp stays 3.

The Wolfram and Maple routes in the project's settings are stand-ins that
refuse, so a server or an engine started on the project starts no kernel; a
test that starts one also requests ``hermetic_identity_env``.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from openphysics.service import BackendService

#: The frozen v3 schema.
V3_SCHEMA_SQL = (
    Path(__file__).resolve().parents[2] / "unit" / "store" / "fixtures" / "schema_v3.sql"
)

_NOW = "2026-09-01T10:00:00Z"


def write_v3_database(db_path: Path, *, orphan: bool = False) -> None:
    """Replace whatever is at ``db_path`` by a v3 database with a few rows."""
    for suffix in ("", "-wal", "-shm"):
        Path(f"{db_path}{suffix}").unlink(missing_ok=True)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(V3_SCHEMA_SQL.read_text(encoding="utf-8"))
        conn.execute(
            "INSERT INTO targets (id, label, label_key, state, revision, created_at, "
            "last_modified_at) VALUES ('target-one', 'One loop', 'one loop', 'draft', "
            "0, ?, ?)",
            (_NOW, _NOW),
        )
        for node_id, label in ((1, "BASE_RESULT"), (2, "DERIVED_RESULT")):
            conn.execute(
                "INSERT INTO nodes (node_id, uid, label, description, content, status, "
                "created_at, created_by, updated_at, status_changed_at, "
                "status_changed_by, paper_references, target_id, revision) VALUES "
                "(?, ?, ?, 'd', 'c', 'provisional', ?, 'agent', ?, ?, 'agent', '[]', "
                "'target-one', 0)",
                (node_id, f"node-{node_id:016x}", label, _NOW, _NOW, _NOW),
            )
        conn.execute("INSERT INTO dependencies (node_id, depends_on_node_id) VALUES (2, 1)")
        if orphan:
            conn.execute("PRAGMA foreign_keys = OFF")
            conn.execute(
                "INSERT INTO dependencies (node_id, depends_on_node_id) VALUES (2, 999)"
            )
        conn.execute("PRAGMA user_version = 3")
        conn.commit()


def _refusing_stand_in(path: Path) -> Path:
    path.write_text("#!/bin/sh\necho 'stand-in kernel, not run here' >&2\nexit 97\n")
    path.chmod(0o755)
    return path


def make_v3_project(root: Path, stand_in_dir: Path, *, orphan: bool = False) -> Path:
    """Initialize a project at ``root``, name refusing kernel stand-ins (written
    under ``stand_in_dir``) in its settings, and replace its database by a v3
    one. Returns ``root``."""
    BackendService(root).initialize_project()
    stand_in_dir.mkdir(parents=True, exist_ok=True)
    stand_in = _refusing_stand_in(stand_in_dir / "stand-in-kernel")
    config_path = root / ".openphysics" / "config.json"
    config = json.loads(config_path.read_text())
    capabilities = config.setdefault("capabilities", {})
    capabilities.setdefault("mathematica", {}).update(
        {"operating_mode": "binary", "wolframscript_path": str(stand_in)}
    )
    capabilities.setdefault("maple", {}).update(
        {"operating_mode": "script", "maple_command": [str(stand_in)]}
    )
    config_path.write_text(json.dumps(config, indent=2))
    write_v3_database(root / ".openphysics" / "graph.db", orphan=orphan)
    return root


def stamp(db_path: Path) -> int:
    """The database's stamp, read on a connection of its own."""
    with closing(sqlite3.connect(db_path)) as conn:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])
