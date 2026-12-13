"""Store-boundary contract: per the data-model contract (data-model.md) §"Store Responsibility Map".

Asserts:
- Every declared module exists under `src/openphysics/store/`.
- Each public store method named in the responsibility map is defined in its
  declared module (and not duplicated in another store module).
- The `OpenPhysicsStore` facade (`store/__init__.py`) contains no domain SQL
  (`conn.execute` / `cursor.execute` calls).
- Operation modules don't issue raw SQL on tables they don't coordinate over
  (heuristic check on table names in INSERT/UPDATE/DELETE statements).
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
STORE_DIR = REPO_ROOT / "src" / "openphysics" / "store"


DECLARED_MODULES: tuple[str, ...] = (
    "__init__",
    "_internal",
    "migration",
    "migrations",
    "node_models",
    "node_repository",
    "node_metadata",
    "node_writes",
    "node_lifecycle",
    "node_deletion",
    "node_annotations",
    "node_layout",
    "node_reads",
    "proposals",
    "drafts",
    "communications",
    "product_judgments",
    "node_review_judgments",
    "sessions",
    "clusters",
    "targets",
    "project_guidance",
    "project_state",
    "provenance",
    "flags",
    "provider_manifests",
    "changelog",
    "papers",
    "paper_notes",
    "sharing",
)


# Map: module name -> tuple of public methods declared to live in that module by the
# responsibility map (subset chosen to cover the headline operations per row).
DECLARED_PUBLIC_METHODS: dict[str, tuple[str, ...]] = {
    "_internal": ("atomic_write_batch", "read_transaction"),
    "migration": ("ensure_project",),
    "node_repository": ("rename_node",),
    "node_writes": ("store_node", "store_nodes_batch", "edit_node_tags"),
    "node_lifecycle": (
        "lock_node",
        "unlock_node",
        "apply_shared_derived_state",
    ),
    "node_deletion": ("delete_node", "delete_shared_nodes"),
    "node_annotations": (
        "annotate_node",
        "update_annotation",
        "delete_annotation",
    ),
    "node_layout": ("get_node_layouts", "save_node_layouts"),
    "node_reads": (
        "list_nodes",
        "get_node",
        "get_node_full",
        "get_graph_index",
    ),
    "proposals": (
        "propose_node_edit",
        "list_node_edit_proposals",
        "accept_node_edit_proposal",
        "reject_node_edit_proposal",
        "pending_proposal_ids_by_label",
    ),
    "drafts": (
        "store_prenode",
        "list_drafts",
        "mark_draft_resolved",
        "delete_prenode",
        "list_my_prenodes",
    ),
    "communications": (
        "upsert_communication",
        "get_communication",
        "list_communications",
    ),
    "product_judgments": (
        "judge_product",
        "list_product_judgments",
        "product_refs_for_target",
    ),
    "node_review_judgments": (
        "judge_node",
        "list_node_review_judgments",
        "active_flag_judgment",
        "sweep_agent_clearable_flags",
        "suggest_next_review_node",
    ),
    "sessions": (
        "upsert_session_record",
        "upsert_turn_records",
        "upsert_delegation_events",
        "list_sessions",
        "list_session_delegations",
        "list_session_turns",
        "main_sessions_in_turn",
    ),
    "clusters": (
        "ensure_default_cluster_graph",
        "list_cluster_graph_ids",
        "store_cluster_node",
        "delete_cluster_node",
    ),
    "targets": ("target_create", "target_propose", "target_update", "target_get"),
    "project_guidance": (
        "get_project_guidance",
        "update_project_guidance",
        "propose_guidance_entries",
        "render_project_guidance",
    ),
    "project_state": (
        "get_project_state_revision_snapshot",
        "record_version_transition",
        "list_version_transitions",
        "update_provider_setting",
        "update_staff_setting",
        "update_flag_repair_mode",
        "ensure_import_ids",
        "onboarded_files_in_conn",
        "onboarded_transcripts_in_conn",
        "bump_revisions",
    ),
    "provenance": (
        "record_provenance",
        "record_passive_provenance",
        "get_provenance_count",
    ),
    "flags": ("flag_node",),
    "provider_manifests": (
        "record_provider_artifact_manifest",
        "list_provider_artifact_manifests",
    ),
    "changelog": ("get_change_log", "apply_change_attributions"),
    "papers": ("list_papers", "find_paper", "upsert_paper_metadata", "update_paper"),
    "paper_notes": ("insert_paper_note", "list_paper_notes"),
    "sharing": (
        "attach_sharing_origin",
        "detach_sharing_origin",
        "list_sharing_origins",
        "ensure_sharing_draft",
        "set_sharing_draft_base",
        "set_sharing_draft_scope",
        "upsert_sharing_pending_source",
        "merge_sharing_source_units",
        "replace_sharing_identity_events",
        "merge_sharing_identity_events",
        "create_sharing_publish_attempt",
        "set_sharing_publish_attempt_state",
        "fenced_sharing_write",
        "begin_sharing_install",
        "set_sharing_install_phase",
        "clear_sharing_install",
        "resume_sharing_install",
        "write_checkpoint_files",
        "write_checkpoint_directory_members",
        "list_checkpoint_files",
    ),
}


def _module_path(module: str) -> Path:
    return STORE_DIR / f"{module}.py"


def _public_methods_defined_in(module: str) -> set[str]:
    """Return the set of public (non-underscore) method names defined in any class in the module."""
    source = _module_path(module).read_text(encoding="utf-8")
    tree = ast.parse(source)
    found: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and not item.name.startswith("_"):
                    found.add(item.name)
    return found


def test_every_declared_module_exists() -> None:
    missing = [m for m in DECLARED_MODULES if not _module_path(m).exists()]
    assert not missing, f"missing store modules per responsibility map: {missing}"


@pytest.mark.parametrize("module,methods", list(DECLARED_PUBLIC_METHODS.items()))
def test_public_methods_live_in_declared_module(module: str, methods: tuple[str, ...]) -> None:
    defined_here = _public_methods_defined_in(module)
    missing_here = [m for m in methods if m not in defined_here]
    assert not missing_here, (
        f"responsibility map says {module}.py owns {missing_here} but they are not defined there"
    )


def test_declared_public_methods_are_not_duplicated_across_store_modules() -> None:
    """No public method declared in the responsibility map is defined in more than one store module."""
    flat: dict[str, list[str]] = {}
    for module in DECLARED_MODULES:
        if module == "__init__":
            continue
        path = _module_path(module)
        if not path.exists():
            continue
        for name in _public_methods_defined_in(module):
            flat.setdefault(name, []).append(module)
    expected = {
        method: declared_module
        for declared_module, methods in DECLARED_PUBLIC_METHODS.items()
        for method in methods
    }
    duplicates: list[tuple[str, list[str]]] = []
    for method, declared_module in expected.items():
        homes = flat.get(method, [])
        if len(homes) > 1:
            duplicates.append((method, homes))
        elif homes and homes[0] != declared_module:
            duplicates.append((method, homes))
    assert not duplicates, f"public-method placement violations: {duplicates}"


def test_facade_has_no_domain_sql() -> None:
    """`store/__init__.py` should not call `conn.execute` / `cursor.execute`."""
    source = _module_path("__init__").read_text(encoding="utf-8")
    assert not re.search(r"\b(conn|cursor)\s*\.\s*execute\b", source), (
        "OpenPhysicsStore facade must not contain domain SQL"
    )


# Per `data-model.md` §"Store Responsibility Map": each table has exactly one
# owner module. INSERT/UPDATE/DELETE for a given table may only appear inside
# that table's owner module. Operation modules (`node_writes`, `node_lifecycle`,
# `node_deletion`, `node_reads`) own no tables and may not issue any raw SQL
# writes — they coordinate via owner-module helpers.
TABLE_OWNERS: dict[str, str] = {
    "nodes": "node_repository",
    "dependencies": "node_metadata",
    "tags": "node_metadata",
    "node_variables": "node_metadata",
    "node_assumptions": "node_metadata",
    "node_annotations": "node_annotations",
    "node_layout": "node_layout",
    "node_edit_proposals": "proposals",
    "draft_handles": "drafts",
    "draft_resolution_targets": "drafts",
    "communications": "communications",
    "product_judgments": "product_judgments",
    "node_review_judgments": "node_review_judgments",
    "agent_sessions": "sessions",
    "staffing_snapshots": "sessions",
    "delegation_events": "sessions",
    "turns": "sessions",
    "session_artifact_records": "sessions",
    "cluster_graphs": "clusters",
    "cluster_nodes": "clusters",
    "targets": "targets",
    "project_guidance": "project_guidance",
    "project_guidance_entries": "project_guidance",
    "project_state_values": "project_state",
    "project_state_revisions": "project_state",
    "version_transitions": "project_state",
    "provenance": "provenance",
    "flag_history": "flags",
    "provider_artifact_manifests": "provider_manifests",
    "change_log": "changelog",
    "papers": "papers",
    "paper_authors": "papers",
    "paper_tags": "papers",
    "paper_old_folders": "papers",
    "paper_notes": "paper_notes",
    "sharing_origins": "sharing",
    "sharing_drafts": "sharing",
    "sharing_pending_sources": "sharing",
    "sharing_source_units": "sharing",
    "sharing_identity_events": "sharing",
    "sharing_publish_attempts": "sharing",
    "sharing_install_state": "sharing",
    "checkpoint_files": "sharing",
    "checkpoint_directory_members": "sharing",
}

# Raw SQL writes in the two migration modules are bounded to schema creation
# and released-version upgrades, not ordinary domain operations, so both are
# exempt from this gate by construction.
_DOMAIN_MODULES: tuple[str, ...] = tuple(
    m
    for m in DECLARED_MODULES
    if m not in {"__init__", "_internal", "migration", "migrations", "node_models"}
)

_RAW_WRITE_RE = re.compile(
    r"(?P<op>INSERT\s+(?:OR\s+IGNORE\s+)?INTO|UPDATE|DELETE\s+FROM)\s+(?P<table>[a-z_]+)",
    re.IGNORECASE,
)


def _raw_write_tables(module: str) -> set[str]:
    """Return the set of tables that this module writes via raw SQL strings."""
    source = _module_path(module).read_text(encoding="utf-8")
    tables: set[str] = set()
    for match in _RAW_WRITE_RE.finditer(source):
        tables.add(match.group("table").lower())
    return tables


@pytest.mark.parametrize("module", _DOMAIN_MODULES)
def test_raw_sql_writes_stay_within_owner_module(module: str) -> None:
    """A module may only issue raw INSERT/UPDATE/DELETE for tables it owns."""
    writes = _raw_write_tables(module)
    cross_owner_tables = sorted(
        table
        for table in writes
        if table in TABLE_OWNERS and TABLE_OWNERS[table] != module
    )
    assert not cross_owner_tables, (
        f"{module}.py writes to tables it does not own: {cross_owner_tables}. "
        "Operation modules must coordinate through owner-module helpers; "
        "owner modules must not reach into another owner's tables."
    )
