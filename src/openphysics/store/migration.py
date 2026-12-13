"""Schema bootstrap for the OpenPhysics store.

Owns SCHEMA_VERSION, SCHEMA_SQL, and the migration mixin (`ensure_project`).
Fresh projects use one canonical schema; older released schemas migrate forward.
No predecessor-project importer surface ships.

Full-vocabulary ``CHECK`` constraints are projected from the registry
(:mod:`openphysics.vocab`): the schema template carries a ``$<name>_check``
placeholder at each such column and :data:`SCHEMA_SQL` substitutes the rendered
clause. Subset constraints (``reviewed_by``, ``node_annotations.actor``) and the
``flag_history.action`` constraint are written inline because they are not a full
vocabulary.
"""

from __future__ import annotations

import os
import re
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from contextvars import ContextVar
from string import Template
from pathlib import Path

from ..logging import ProjectLogger
from ..errors import InstallInProgressError, SchemaVersionMismatchError
from ..oscompat.locks import FileLock
from ..oscompat.security import enforce_owner_only_file, open_owner_only_file
from ..project import MIGRATION_LOCK_WAIT_S, ProjectPaths
from .flag_state import FlagState, read_stored_v5_flags
from ..vocab import (
    ACTOR,
    ARTIFACT_KIND,
    ATTRIBUTION_CONFIDENCE,
    COMMUNICATIONS_KIND,
    DRAFT_RESOLUTION,
    NODE_STATUS,
    NODE_VARIABLE_ROLE,
    PRODUCT_KIND,
    PROJECT_STATE_SOURCE,
    REVIEW_STATE,
    SESSION_KIND,
    TARGET_KIND,
    TARGET_STATE,
    TARGET_TYPE,
    VERDICT,
)


# ``SCHEMA_SQL`` is the canonical schema for a fresh database and
# ``SCHEMA_VERSION`` is the compatibility stamp in ``PRAGMA user_version``.
# Persisted databases move forward through the matching steps in
# ``store/migrations.py``. Day-to-day development still edits the canonical
# schema directly; the release build requires a version bump and migrator when
# that schema has changed since the preceding release.
SCHEMA_VERSION = 6

_SCHEMA_TEMPLATE = Template("""
CREATE TABLE IF NOT EXISTS nodes (
    node_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    -- Travel identity: replica-portable row id, minted at INSERT.
    -- Integer PKs stay replica-local plumbing and never
    -- cross a replica boundary.
    uid             TEXT NOT NULL UNIQUE,
    label           TEXT NOT NULL UNIQUE,
    description     TEXT NOT NULL,
    content         TEXT NOT NULL,
    status          TEXT NOT NULL
                    $status_check,
    review_state    TEXT NOT NULL DEFAULT 'unreviewed'
                    $review_state_check,
    reviewed_at     TEXT,
    reviewed_by     TEXT CHECK (reviewed_by IN ('agent', 'human')),
    flagged         INTEGER NOT NULL DEFAULT 0 CHECK (flagged IN (0, 1)),
    flag_reason     TEXT,
    created_at      TEXT NOT NULL,
    created_by      TEXT NOT NULL $created_by_check,
    -- Reserved research-attribution field. Sharing publisher names belong to
    -- history-point metadata and do not populate this column.
    author_user     TEXT NOT NULL DEFAULT '',
    updated_at      TEXT NOT NULL,
    status_changed_at TEXT NOT NULL,
    status_changed_by TEXT NOT NULL $status_changed_by_check,
    notes           TEXT NOT NULL DEFAULT '',
    paper_references TEXT NOT NULL DEFAULT '[]',
    -- Producing report: the report of whoever minted THIS row (backfilled by
    -- comm.write_report). For a curated stable node this is the Curator's own
    -- closing report; for a prenode it is the author's report.
    provenance_report_id TEXT REFERENCES communications(id) ON DELETE SET NULL,
    -- Author-origin (derivation-evidence) report: carried from the origin
    -- prenode onto its resolution targets at curation, so a curated node keeps
    -- a link to the author's report while provenance_report_id is freed for the
    -- producing (Curator's) report. Write-once.
    origin_report_id TEXT REFERENCES communications(id) ON DELETE SET NULL,
    -- Every node and prenode belongs to a target. RESTRICT rather than SET NULL:
    -- the target is the record of which loop produced the row, and the
    -- target-deletion guard refuses a target that still carries one.
    target_id       TEXT NOT NULL REFERENCES targets(id) ON DELETE RESTRICT,
    -- Target-revision of the loop the (pre)node's current content was produced
    -- under. Distinct from the project_state_revisions SSE counter; see
    -- targets.revision.
    revision        INTEGER NOT NULL,
    -- Emission-time originating author role-set key (the loop's owner). It
    -- identifies the loop that produced a prenode; store_prenode rejects a
    -- re-emission from a different origin_role_set.
    -- Frozen once set; NULL for human emission and for stable nodes.
    origin_role_set TEXT
);
CREATE INDEX IF NOT EXISTS idx_nodes_target ON nodes(target_id);

CREATE TABLE IF NOT EXISTS tags (
    node_id INTEGER NOT NULL REFERENCES nodes(node_id) ON DELETE CASCADE,
    tag     TEXT NOT NULL,
    UNIQUE(node_id, tag)
);
CREATE INDEX IF NOT EXISTS idx_tags_tag ON tags(tag);

CREATE TABLE IF NOT EXISTS dependencies (
    node_id            INTEGER NOT NULL REFERENCES nodes(node_id) ON DELETE CASCADE,
    depends_on_node_id INTEGER NOT NULL REFERENCES nodes(node_id) ON DELETE RESTRICT,
    UNIQUE(node_id, depends_on_node_id)
);
CREATE INDEX IF NOT EXISTS idx_deps_depends_on ON dependencies(depends_on_node_id);

CREATE TABLE IF NOT EXISTS node_variables (
    node_id     INTEGER NOT NULL REFERENCES nodes(node_id) ON DELETE CASCADE,
    variable    TEXT NOT NULL,
    role        TEXT NOT NULL $node_variable_role_check,
    UNIQUE(node_id, variable, role)
);
CREATE INDEX IF NOT EXISTS idx_vars_node ON node_variables(node_id);

CREATE TABLE IF NOT EXISTS node_assumptions (
    node_id     INTEGER NOT NULL REFERENCES nodes(node_id) ON DELETE CASCADE,
    assumption  TEXT NOT NULL,
    UNIQUE(node_id, assumption)
);
CREATE INDEX IF NOT EXISTS idx_assumptions_node ON node_assumptions(node_id);

CREATE TABLE IF NOT EXISTS provenance (
    provenance_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    uid             TEXT NOT NULL UNIQUE,
    node_id         INTEGER NOT NULL REFERENCES nodes(node_id) ON DELETE CASCADE,
    backend         TEXT NOT NULL,
    input           TEXT NOT NULL,
    output          TEXT NOT NULL,
    libraries_json  TEXT NOT NULL DEFAULT '[]',
    session_id      TEXT,
    created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_provenance_node ON provenance(node_id);
CREATE INDEX IF NOT EXISTS idx_provenance_session ON provenance(session_id);

CREATE TABLE IF NOT EXISTS flag_history (
    flag_event_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    uid             TEXT NOT NULL UNIQUE,
    node_id         INTEGER NOT NULL REFERENCES nodes(node_id) ON DELETE CASCADE,
    action          TEXT NOT NULL CHECK (action IN ('flagged', 'unflagged')),
    reason          TEXT,
    source_node_id  INTEGER REFERENCES nodes(node_id) ON DELETE SET NULL,
    actor           TEXT NOT NULL $flag_history_actor_check,
    author_user     TEXT NOT NULL DEFAULT '',
    -- The review judgment this flag event derives from (judge_node's flag /
    -- unflag arms and the settings sweep). NULL for flags and clears without
    -- a judgment, so readers can tell judgment-backed events from the rest.
    judgment_id     TEXT REFERENCES node_review_judgments(judgment_id) ON DELETE SET NULL,
    created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_flag_history_node ON flag_history(node_id);
CREATE INDEX IF NOT EXISTS idx_flag_history_source ON flag_history(source_node_id);
CREATE INDEX IF NOT EXISTS idx_flag_history_judgment ON flag_history(judgment_id);

CREATE TABLE IF NOT EXISTS draft_handles (
    draft_handle           TEXT PRIMARY KEY CHECK (draft_handle LIKE 'draft:%'),
    -- Travel identity: the Stage's replica-portable id, minted at INSERT.
    uid                    TEXT NOT NULL UNIQUE,
    origin_node_id         INTEGER REFERENCES nodes(node_id) ON DELETE SET NULL,
    -- The Stage's own stored loop, written at mint from the prenode the Stage is
    -- minted for and advanced with it, so the pair outlives the prenode row.
    target_id              TEXT NOT NULL REFERENCES targets(id) ON DELETE RESTRICT,
    revision               INTEGER NOT NULL,
    resolution_state       TEXT NOT NULL DEFAULT 'open'
                           $resolution_state_check,
    description            TEXT NOT NULL DEFAULT '',
    declared_dependencies  TEXT NOT NULL DEFAULT '[]',
    resolution_note        TEXT,
    created_at             TEXT NOT NULL,
    updated_at             TEXT,
    resolved_at            TEXT,
    resolved_by            TEXT $resolved_by_check
);
CREATE INDEX IF NOT EXISTS idx_draft_handles_target ON draft_handles(target_id);

CREATE TABLE IF NOT EXISTS draft_resolution_targets (
    draft_handle            TEXT NOT NULL REFERENCES draft_handles(draft_handle) ON DELETE CASCADE,
    resolved_node_id        INTEGER REFERENCES nodes(node_id) ON DELETE SET NULL,
    -- The product node's travel identity, stored as a value rather than a
    -- foreign key, so the row still names the node after that node is deleted.
    resolved_node_uid       TEXT NOT NULL,
    resolved_label_snapshot TEXT NOT NULL,
    sort_order              INTEGER NOT NULL DEFAULT 0,
    -- The product node's unchained hash saved at resolution and carried through
    -- sharing. Narrative freshness uses the separate content_dirty marker.
    resolved_hash           TEXT,
    -- Set when a resolved product's content changes or it is deleted. The
    -- resolved_hash remains the resolution-time watermark.
    content_dirty           INTEGER NOT NULL DEFAULT 0 CHECK (content_dirty IN (0, 1)),
    PRIMARY KEY (draft_handle, resolved_label_snapshot),
    UNIQUE (draft_handle, resolved_node_uid)
);
CREATE INDEX IF NOT EXISTS idx_draft_resolution_targets_node
    ON draft_resolution_targets(resolved_node_id);

CREATE TABLE IF NOT EXISTS project_guidance (
    guidance_id             TEXT PRIMARY KEY CHECK (guidance_id = 'default'),
    rendered_path           TEXT NOT NULL,
    updated_at              TEXT NOT NULL,
    updated_by              TEXT NOT NULL $guidance_updated_by_check
);

CREATE TABLE IF NOT EXISTS project_guidance_entries (
    id                      TEXT PRIMARY KEY,
    title                   TEXT,
    content                 TEXT NOT NULL,
    enabled                 INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    ordering                INTEGER NOT NULL,
    author_kind             TEXT NOT NULL DEFAULT 'human'
                            $author_kind_check,
    author_role             TEXT,
    author_user             TEXT NOT NULL DEFAULT '',
    tags                    TEXT NOT NULL DEFAULT '[]',
    created_at              TEXT NOT NULL,
    updated_at              TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_project_guidance_entries_enabled
    ON project_guidance_entries(enabled, ordering);

CREATE TABLE IF NOT EXISTS project_state_revisions (
    revision_key            TEXT PRIMARY KEY,
    revision                INTEGER NOT NULL,
    updated_at              TEXT NOT NULL,
    updated_by              TEXT NOT NULL $revisions_updated_by_check
);

CREATE TABLE IF NOT EXISTS project_state_values (
    key                     TEXT PRIMARY KEY,
    value_json              TEXT NOT NULL,
    source                  TEXT NOT NULL
                            $state_source_check,
    updated_at              TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS version_transitions (
    id                        INTEGER PRIMARY KEY AUTOINCREMENT,
    backend_version           TEXT NOT NULL,
    frontend_version          TEXT,
    previous_backend_version  TEXT,
    previous_frontend_version TEXT,
    changed                   TEXT NOT NULL
                              CHECK(changed IN ('initial','backend','frontend','both')),
    recorded_at               TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS provider_artifact_manifests (
    manifest_id             TEXT PRIMARY KEY,
    manifest_version        INTEGER NOT NULL,
    provider                TEXT NOT NULL,
    provider_adapter_version TEXT NOT NULL,
    project_fingerprint     TEXT,
    staffing_snapshot       TEXT NOT NULL,
    settings_snapshot       TEXT NOT NULL,
    capability_snapshot     TEXT NOT NULL,
    source_inputs_hash      TEXT NOT NULL,
    provider_inputs_hash    TEXT NOT NULL,
    stale_check_hash        TEXT NOT NULL,
    diagnostics_json        TEXT,
    manifest_json           TEXT NOT NULL,
    generated_at            TEXT NOT NULL
);
-- Provider alone: an index entry's payload is the rowid, so a provider-scoped
-- range already comes out in the newest-first order every read here asks for.
CREATE INDEX IF NOT EXISTS idx_provider_artifact_manifests_provider
    ON provider_artifact_manifests(provider);

CREATE TABLE IF NOT EXISTS staffing_snapshots (
    -- Content address of the serialized roster: every session row binds the
    -- staffing it started under, and an unchanged roster is one row here.
    snapshot_hash       TEXT PRIMARY KEY,
    snapshot_json       TEXT NOT NULL,
    first_recorded_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_sessions (
    session_id      TEXT PRIMARY KEY,
    display_name    TEXT,
    session_kind    TEXT NOT NULL $session_kind_check,
    brief_id        TEXT REFERENCES communications(id) ON DELETE SET NULL,
    staffing_snapshot_hash TEXT NOT NULL REFERENCES staffing_snapshots(snapshot_hash),
    role_attribution TEXT,
    role_attribution_confidence TEXT NOT NULL DEFAULT 'unattributed'
                    $role_attribution_confidence_check,
    provider        TEXT,
    model           TEXT,
    transcript_path TEXT,
    started_at      TEXT NOT NULL,
    ended_at        TEXT,
    session_id_from_transcript TEXT,
    role_attribution_from_transcript TEXT,
    attribution_drift_diagnostic TEXT,
    current_turn_started_at TEXT,
    full_snapshot_served_at TEXT,
    composed_bundle_hash TEXT,
    last_served_revisions TEXT,
    last_served_settings TEXT,
    last_served_at  TEXT,
    last_served_instructions TEXT,
    last_served_digest TEXT
);

CREATE TABLE IF NOT EXISTS delegation_events (
    delegation_event_id      TEXT PRIMARY KEY,
    provider                 TEXT NOT NULL,
    parent_session_id        TEXT REFERENCES agent_sessions(session_id),
    child_session_id         TEXT REFERENCES agent_sessions(session_id),
    spawn_at                 TEXT,
    observed_at              TEXT NOT NULL,
    provider_action          TEXT,
    prompt_hash              TEXT,
    requested_model          TEXT,
    requested_effort         TEXT,
    requested_context_policy TEXT,
    inferred_roles           TEXT,
    inferred_targets         TEXT,
    inferred_deliverables    TEXT,
    confidence               TEXT NOT NULL DEFAULT 'unattributed'
                    $delegation_confidence_check,
    evidence_note            TEXT,
    child_session_id_from_transcript TEXT,
    attribution_drift_diagnostic TEXT
);
CREATE INDEX IF NOT EXISTS idx_delegation_events_parent ON delegation_events(parent_session_id);
CREATE INDEX IF NOT EXISTS idx_delegation_events_child ON delegation_events(child_session_id);

CREATE TABLE IF NOT EXISTS turns (
    turn_id         TEXT PRIMARY KEY,
    session_id      TEXT NOT NULL REFERENCES agent_sessions(session_id),
    turn_index      INTEGER NOT NULL,
    started_at      TEXT NOT NULL,
    ended_at        TEXT,
    tool_calls      INTEGER NOT NULL DEFAULT 0,
    openphysics_writes  INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_turns_session ON turns(session_id);

CREATE TABLE IF NOT EXISTS change_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    uid         TEXT NOT NULL UNIQUE,
    session_id  TEXT REFERENCES agent_sessions(session_id) ON DELETE SET NULL,
    turn_id     TEXT REFERENCES turns(turn_id) ON DELETE SET NULL,
    attribution_status TEXT NOT NULL DEFAULT 'unattributed'
                    $attribution_status_check,
    node_id     INTEGER REFERENCES nodes(node_id) ON DELETE SET NULL,
    node_label_snapshot TEXT,
    cascade_id  TEXT,
    cascade_anchor_label TEXT,
    target_kind TEXT NOT NULL DEFAULT 'node' $change_log_target_kind_check,
    target_id   TEXT,
    target_label_snapshot TEXT,
    operation   TEXT NOT NULL,
    actor       TEXT NOT NULL $change_log_actor_check,
    author_user TEXT NOT NULL DEFAULT '',
    field       TEXT,
    old_value   TEXT,
    new_value   TEXT,
    reason      TEXT,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_changelog_session ON change_log(session_id);
CREATE INDEX IF NOT EXISTS idx_changelog_turn ON change_log(turn_id);
CREATE INDEX IF NOT EXISTS idx_changelog_node ON change_log(node_id);
CREATE INDEX IF NOT EXISTS idx_changelog_target ON change_log(target_kind, target_id);
CREATE INDEX IF NOT EXISTS idx_changelog_time ON change_log(created_at);
CREATE INDEX IF NOT EXISTS idx_changelog_operation ON change_log(operation);
CREATE INDEX IF NOT EXISTS idx_changelog_actor ON change_log(actor);
-- The attribution sweep selects the queue by status. Without this the sweep
-- scans the whole change log, so its cost tracks total history rather than
-- the queue it reads.
CREATE INDEX IF NOT EXISTS idx_changelog_attribution ON change_log(attribution_status);

CREATE TABLE IF NOT EXISTS node_edit_proposals (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    -- Travel identity: replica-portable row id, minted at INSERT. A pending
    -- proposal is published research state (the incoming side must be able to
    -- name the same proposal), so the queue carries one like every other
    -- travelling row.
    uid                     TEXT NOT NULL UNIQUE,
    -- The subject is a `nodes` row: a stable node or a prenode husk. A deleted
    -- subject makes its proposals moot, so they go with it.
    subject_node_id         INTEGER NOT NULL REFERENCES nodes(node_id) ON DELETE CASCADE,
    -- Propose-time label (stable label, or the `draft:` handle for a prenode).
    subject_label_snapshot  TEXT NOT NULL,
    -- Proposed values; NULL means "not proposed". The list-valued fields carry
    -- canonical JSON arrays.
    content                 TEXT,
    description             TEXT,
    dependencies            TEXT,
    variables_introduced    TEXT,
    variables_used          TEXT,
    assumptions             TEXT,
    -- Digest of the subject's proposable-field values at propose time; accept
    -- refuses when it no longer matches.
    base_hash               TEXT NOT NULL,
    rationale               TEXT NOT NULL,
    proposer                TEXT NOT NULL,
    created_at              TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_node_edit_proposals_subject
    ON node_edit_proposals(subject_node_id);

CREATE TABLE IF NOT EXISTS attention_acks (
    item_id     TEXT PRIMARY KEY
);

CREATE TABLE IF NOT EXISTS targets (
    id                              TEXT PRIMARY KEY,
    label                           TEXT NOT NULL,
    -- Normalized uniqueness key derived from `label` (trimmed, internal
    -- whitespace collapsed, case-folded). `label` keeps its authored form for
    -- display; `label_key` carries the case/spacing-insensitive uniqueness form
    -- so a target can be referenced by label without exposing the internal id.
    label_key                       TEXT NOT NULL,
    type                            TEXT NOT NULL DEFAULT 'essential'
                                    $target_type_check,
    deliverables                    TEXT NOT NULL DEFAULT '[]',
    suggested_stages                TEXT NOT NULL DEFAULT '[]',
    suggested_nodes                 TEXT NOT NULL DEFAULT '[]',
    suggested_artifacts             TEXT NOT NULL DEFAULT '[]',
    one_off_instructions            TEXT NOT NULL DEFAULT '[]',
    make_plan_if_none_present       INTEGER NOT NULL DEFAULT 1 CHECK (make_plan_if_none_present IN (0, 1)),
    state                           TEXT NOT NULL DEFAULT 'draft'
                                    $target_state_check,
    active                          INTEGER NOT NULL DEFAULT 0 CHECK (active IN (0, 1)),
    dependencies                    TEXT NOT NULL DEFAULT '[]',
    -- Per-target revision epoch ("target-revision"). Bumps on exactly one
    -- event: a substantive content edit landing while the current revision has
    -- produced work to supersede. Lifecycle transitions never bump. Separates the
    -- brief/report/judgment correlation tuple across revisions so an edited
    -- target never collides with its prior loop. DISTINCT from the
    -- project_state_revisions "targets" SSE change-cursor (a global counter for
    -- "did the targets domain change", bumped by _bump_revision_in_conn).
    revision                        INTEGER NOT NULL DEFAULT 0,
    -- Staged agent patch awaiting user review (JSON {fields, proposed_at,
    -- actor}), or NULL.
    pending_edit                    TEXT,
    author_user                     TEXT NOT NULL DEFAULT '',
    created_at                      TEXT NOT NULL,
    last_modified_at                TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_targets_state ON targets(state);
CREATE INDEX IF NOT EXISTS idx_targets_active ON targets(active);
CREATE UNIQUE INDEX IF NOT EXISTS uq_targets_label_key ON targets(label_key);

CREATE TABLE IF NOT EXISTS communications (
    id                    TEXT PRIMARY KEY,
    kind                  TEXT NOT NULL $communications_kind_check,
    target_id             TEXT REFERENCES targets(id) ON DELETE SET NULL,
    -- Target-revision the brief was dispatched under (immutable snapshot from
    -- targets.revision at write time). Scopes a brief to the loop (target_id,
    -- revision) so an edited target's fresh loop is isolated from its prior one.
    -- NULL for round-less / target-less rows (relays).
    revision              INTEGER,
    round                 INTEGER,
    role_set              TEXT NOT NULL,
    author_user           TEXT NOT NULL DEFAULT '',
    payload_json          TEXT NOT NULL DEFAULT '{}',
    provenance_ids_json   TEXT NOT NULL DEFAULT '[]',
    -- Correlation FK on a report row -> the brief it answers (kind='brief').
    -- The report carries ONLY this reference; target_id/revision/round are
    -- computed by joining to the brief (compute-over-store). NULL on brief and
    -- relay rows.
    brief_id              TEXT REFERENCES communications(id) ON DELETE SET NULL,
    created_at            TEXT NOT NULL
    -- No uniqueness constraint: row identity is `id`. A targeted brief's open-row
    -- lookup + pin-gate (store `upsert_communication`) governs targeted overwrite;
    -- targetless briefs and relays are append-only; a report keys on `brief_id`.
);
CREATE INDEX IF NOT EXISTS idx_communications_target ON communications(target_id);
CREATE INDEX IF NOT EXISTS idx_communications_kind ON communications(kind);
CREATE INDEX IF NOT EXISTS idx_communications_brief ON communications(brief_id);

CREATE TABLE IF NOT EXISTS product_judgments (
    judgment_id            TEXT PRIMARY KEY,
    -- The kind of product this verdict was cast against. `node_id` is NULL for
    -- every kind but `prenode`, so the node-keyed reads exclude file,
    -- directory and target-completion rows without a filter of their own.
    product_kind           TEXT NOT NULL DEFAULT 'prenode'
                           $product_kind_check,
    -- The product's identity at judgment time: a draft handle for a prenode, a
    -- project-relative posix path for a file or a directory, the target id for
    -- its target completion.
    product_ref            TEXT NOT NULL,
    node_id                INTEGER REFERENCES nodes(node_id) ON DELETE SET NULL,
    -- A prenode verdict's Stage: the `draft_handles.uid` of the Stage it was
    -- cast on. A stored value, not a foreign key, so it outlives the Stage and
    -- names no Stage that later takes its handle. NULL for every other kind.
    stage_uid              TEXT,
    node_label_snapshot    TEXT NOT NULL,
    -- The product's live hash when the verdict was cast. The write path
    -- requires it; NULL never counts, and exists only on rows the v3 -> v4
    -- migration could not bind to a hash.
    judged_hash            TEXT,
    round                  INTEGER,
    target_id              TEXT REFERENCES targets(id) ON DELETE SET NULL,
    -- Target-revision of the loop this verdict was cast in: the critic brief's,
    -- or the subject prenode's own where the writer names no loop. round +
    -- target_id + revision stay on-row so the APPROVED / loop-exhaustion
    -- derivation is join-free (its deliberate design).
    revision               INTEGER,
    -- Correlation FK -> the critic brief this judgment was cast under.
    brief_id               TEXT REFERENCES communications(id) ON DELETE SET NULL,
    report_id              TEXT REFERENCES communications(id) ON DELETE SET NULL,
    critic_role_set        TEXT NOT NULL,
    author_user            TEXT NOT NULL DEFAULT '',
    verdict                TEXT NOT NULL
                           $verdict_check,
    suggested_diff         TEXT,
    feedback               TEXT NOT NULL,
    created_at             TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_product_judgments_node ON product_judgments(node_id);
CREATE INDEX IF NOT EXISTS idx_product_judgments_report ON product_judgments(report_id);
CREATE INDEX IF NOT EXISTS idx_product_judgments_round ON product_judgments(round);
CREATE INDEX IF NOT EXISTS idx_product_judgments_brief ON product_judgments(brief_id);
CREATE INDEX IF NOT EXISTS idx_product_judgments_created ON product_judgments(created_at);

CREATE TABLE IF NOT EXISTS node_review_judgments (
    judgment_id            TEXT PRIMARY KEY,
    node_id                INTEGER REFERENCES nodes(node_id) ON DELETE SET NULL,
    node_label_snapshot    TEXT NOT NULL,
    -- The judging role-set (from the reviewer's active brief); NULL for a
    -- brief-less judgment (human via the daemon, or a main-agent review).
    role_set               TEXT,
    actor                  TEXT NOT NULL $node_review_actor_check,
    author_user            TEXT NOT NULL DEFAULT '',
    -- Why the verdict was cast: 'review' is the reviewer's pass over the node
    -- (`graph.judge_node`, the daemon judge route, the CLI verb), 'incidental'
    -- is a defect noticed outside a review pass (`graph.flag_node`). The
    -- blocking arm is common to both; below the threshold only a review-origin
    -- verdict moves review state or clears a flag.
    origin                 TEXT NOT NULL DEFAULT 'review'
                           CHECK (origin IN ('review','incidental')),
    verdict                TEXT NOT NULL
                           $verdict_check,
    suggested_diff         TEXT,
    feedback               TEXT NOT NULL,
    created_at             TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_node_review_judgments_node ON node_review_judgments(node_id);
CREATE INDEX IF NOT EXISTS idx_node_review_judgments_created ON node_review_judgments(created_at);

CREATE TABLE IF NOT EXISTS papers (
    paper_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    inspire_texkey   TEXT UNIQUE,
    arxiv_id         TEXT UNIQUE,
    doi              TEXT UNIQUE,
    folder           TEXT NOT NULL UNIQUE,
    title            TEXT NOT NULL,
    authors_json     TEXT NOT NULL,
    abstract         TEXT NOT NULL DEFAULT '',
    publication_year INTEGER,
    bibtex           TEXT NOT NULL DEFAULT '',
    relevance        TEXT,
    tier             INTEGER NOT NULL DEFAULT 1 CHECK (tier IN (1, 2)),
    build_policy     TEXT NOT NULL DEFAULT 'buildable' CHECK (build_policy IN ('buildable', 'do_not_build')),
    main_tex         TEXT,
    -- Whether this paper's equation numbers can be indexed, decided once at
    -- source-fetch time: 'ready', a closed reason ('no_tex_source',
    -- 'latex_unavailable'), or 'compile_failed:<cause>'. NULL until a source
    -- fetch has run. Free text, so no CHECK: the compile cause is open-ended.
    eq_index_status  TEXT,
    added_at         TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    CHECK (inspire_texkey IS NOT NULL OR arxiv_id IS NOT NULL OR doi IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS idx_papers_year ON papers(publication_year);

CREATE TABLE IF NOT EXISTS paper_authors (
    paper_id         INTEGER NOT NULL REFERENCES papers(paper_id) ON DELETE CASCADE,
    position         INTEGER NOT NULL,
    name             TEXT NOT NULL,
    name_normalized  TEXT NOT NULL,
    PRIMARY KEY (paper_id, position)
);
CREATE INDEX IF NOT EXISTS idx_paper_authors_name ON paper_authors(name_normalized);

CREATE TABLE IF NOT EXISTS paper_tags (
    paper_id INTEGER NOT NULL REFERENCES papers(paper_id) ON DELETE CASCADE,
    tag      TEXT NOT NULL,
    PRIMARY KEY (paper_id, tag)
);

CREATE TABLE IF NOT EXISTS paper_old_folders (
    paper_id   INTEGER NOT NULL REFERENCES papers(paper_id) ON DELETE CASCADE,
    old_folder TEXT NOT NULL UNIQUE,
    PRIMARY KEY (paper_id, old_folder)
);

CREATE TABLE IF NOT EXISTS paper_notes (
    note_id         TEXT PRIMARY KEY,
    paper_id        INTEGER NOT NULL REFERENCES papers(paper_id) ON DELETE CASCADE,
    author_role     TEXT NOT NULL,
    author_user     TEXT NOT NULL DEFAULT '',
    file_path       TEXT NOT NULL,
    target_id       TEXT REFERENCES targets(id) ON DELETE SET NULL,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_paper_notes_paper ON paper_notes(paper_id);
CREATE INDEX IF NOT EXISTS idx_paper_notes_target ON paper_notes(target_id);

CREATE TABLE IF NOT EXISTS node_annotations (
    annotation_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    uid             TEXT NOT NULL UNIQUE,
    node_id         INTEGER NOT NULL REFERENCES nodes(node_id) ON DELETE CASCADE,
    content         TEXT NOT NULL,
    actor           TEXT NOT NULL CHECK (actor IN ('human', 'system')),
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_annotations_node ON node_annotations(node_id);

CREATE TABLE IF NOT EXISTS node_layout (
    node_id     INTEGER PRIMARY KEY REFERENCES nodes(node_id) ON DELETE CASCADE,
    x           REAL NOT NULL,
    y           REAL NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS session_artifact_records (
    record_id              INTEGER PRIMARY KEY AUTOINCREMENT,
    uid                    TEXT NOT NULL UNIQUE,
    subagent_session_id    TEXT NOT NULL,
    artifact_kind          TEXT NOT NULL
                           $artifact_kind_check,
    artifact_ref           TEXT NOT NULL,
    recorded_at            TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_session_artifact_records_session
    ON session_artifact_records(subagent_session_id);

-- Cartographer cluster-graph state.
CREATE TABLE IF NOT EXISTS cluster_graphs (
    cluster_graph_id    TEXT PRIMARY KEY,
    -- Travel identity: replica-portable row id, minted at INSERT. The
    -- ``cluster_graph:<slug>`` key is a local naming convention, not an
    -- identity across replicas.
    uid                 TEXT NOT NULL UNIQUE,
    label               TEXT NOT NULL,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cluster_nodes (
    cluster_id          TEXT PRIMARY KEY,
    -- Travel identity: replica-portable row id, minted at INSERT. The
    -- ``cluster:<slug>`` key is a local naming convention, not an identity
    -- across replicas.
    uid                 TEXT NOT NULL UNIQUE,
    cluster_graph_id    TEXT NOT NULL REFERENCES cluster_graphs(cluster_graph_id)
                                       ON DELETE CASCADE,
    label               TEXT NOT NULL,
    summary             TEXT NOT NULL DEFAULT '',
    -- Authored membership, stored by identity: node ``uid``s and the ``uid``s of
    -- nested cluster rows. Labels and ``cluster:<slug>`` ids are the read
    -- surface, resolved in ``store/clusters.py``.
    member_ids          TEXT NOT NULL DEFAULT '[]',
    parent_cluster_id   TEXT REFERENCES cluster_nodes(cluster_id) ON DELETE SET NULL,
    quality_warnings    TEXT NOT NULL DEFAULT '[]',
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cluster_nodes_graph
    ON cluster_nodes(cluster_graph_id);
CREATE INDEX IF NOT EXISTS idx_cluster_nodes_parent
    ON cluster_nodes(parent_cluster_id);

-- Per-origin sharing bookkeeping. One mutable workspace, one draft per
-- attached origin: its base, its selected scope, and the sources considered
-- since. Owned by ``store/sharing.py``; ``sharing.md`` fixes every column.
CREATE TABLE IF NOT EXISTS sharing_origins (
    origin_id           TEXT PRIMARY KEY,
    label               TEXT NOT NULL,
    audience            TEXT NOT NULL
                        CHECK (audience IN ('personal', 'collaborators')),
    format_version      INTEGER NOT NULL,
    -- The machine-local binding, NULL while the folder is not bound. An
    -- origin identity is portable; where its folder sits on this machine is
    -- not.
    folder_path         TEXT,
    attached_at         TEXT NOT NULL,
    last_seen_at        TEXT
);

CREATE TABLE IF NOT EXISTS sharing_drafts (
    origin_id        TEXT PRIMARY KEY REFERENCES sharing_origins(origin_id)
                                      ON DELETE CASCADE,
    base_checkpoint  TEXT,
    base_adopted_at  TEXT,
    -- The effective scope the base was adopted under. Its provenance entry
    -- carries that scope intersected with the publishing checkpoint's own.
    base_scope_json  TEXT NOT NULL DEFAULT '[]',
    scope_json       TEXT NOT NULL DEFAULT '[]',
    updated_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sharing_pending_sources (
    pending_source_id TEXT PRIMARY KEY,
    origin_id         TEXT NOT NULL REFERENCES sharing_origins(origin_id)
                                    ON DELETE CASCADE,
    source_checkpoint TEXT NOT NULL,
    kind              TEXT NOT NULL CHECK (kind IN ('full', 'units')),
    scope_json        TEXT NOT NULL DEFAULT '[]',
    revisit           INTEGER NOT NULL DEFAULT 0 CHECK (revisit IN (0, 1)),
    considered_at     TEXT NOT NULL,
    -- The origin's order of consideration: a consideration or
    -- re-consideration takes one more than the largest its origin's rows hold.
    consideration_seq INTEGER NOT NULL,
    -- 1 once a Push published the source's research state under a narrower
    -- scope and kept the row for the scope keys it left unpublished.
    research_published INTEGER NOT NULL DEFAULT 0
                      CHECK (research_published IN (0, 1)),
    -- A source is considered once per origin: a second consideration is the
    -- upsert `sharing.md` §"Re-considering a source" defines.
    UNIQUE (origin_id, source_checkpoint)
);
CREATE INDEX IF NOT EXISTS idx_sharing_pending_sources_origin
    ON sharing_pending_sources(origin_id);

CREATE TABLE IF NOT EXISTS sharing_source_units (
    pending_source_id TEXT NOT NULL
                      REFERENCES sharing_pending_sources(pending_source_id)
                      ON DELETE CASCADE,
    -- The contribution-unit families, which `families/__init__.py` exports as
    -- CONTRIBUTION_UNIT_FAMILIES.
    family            TEXT NOT NULL CHECK (family IN (
                          'goal', 'guidance_entry', 'research_context',
                          'literature_entry', 'restricted_literature_entry',
                          'cluster_graph', 'record_directory',
                          'imported_material', 'research_file',
                          'user_note_file', 'main_agent_file')),
    unit_id           TEXT NOT NULL,
    disposition       TEXT NOT NULL
                      CHECK (disposition IN ('retained', 'rejected')),
    decided_at        TEXT NOT NULL,
    PRIMARY KEY (pending_source_id, family, unit_id)
);

CREATE TABLE IF NOT EXISTS sharing_identity_events (
    event_id          TEXT PRIMARY KEY,
    pending_source_id TEXT NOT NULL
                      REFERENCES sharing_pending_sources(pending_source_id)
                      ON DELETE CASCADE,
    unit_family       TEXT NOT NULL,
    unit_id           TEXT NOT NULL,
    kind              TEXT NOT NULL
                      CHECK (kind IN ('substitution', 'removal')),
    member_family     TEXT NOT NULL,
    source_ref        TEXT NOT NULL,
    local_ref         TEXT,
    decision          TEXT CHECK (decision IN ('kept_flagged', 'deleted')),
    decided_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sharing_identity_events_unit
    ON sharing_identity_events(pending_source_id, unit_family, unit_id);

CREATE TABLE IF NOT EXISTS sharing_publish_attempts (
    attempt_id      TEXT PRIMARY KEY,
    origin_id       TEXT NOT NULL REFERENCES sharing_origins(origin_id)
                                  ON DELETE CASCADE,
    -- The prepared identity a retry republishes, with the manifest bytes it
    -- hashes to, so two payloads claiming one identity are separated by
    -- verification against this row.
    checkpoint_id   TEXT NOT NULL,
    manifest_json   TEXT NOT NULL,
    state           TEXT NOT NULL CHECK (state IN (
                        'previewed', 'prepared', 'objects_written',
                        'published', 'recorded', 'abandoned')),
    detail          TEXT,
    started_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sharing_publish_attempts_origin_state
    ON sharing_publish_attempts(origin_id, state);

-- The install-in-progress marker, at most one row. `store/_internal.py`
-- checks it when a read connection opens and when a transaction begins.
CREATE TABLE IF NOT EXISTS sharing_install_state (
    marker_id     TEXT PRIMARY KEY CHECK (marker_id = 'default'),
    operation     TEXT NOT NULL
                  CHECK (operation IN ('pull', 'move_base', 'restore')),
    origin_id     TEXT NOT NULL,
    checkpoint_id TEXT NOT NULL,
    phase         TEXT NOT NULL
                  CHECK (phase IN ('staging', 'committing', 'finishing')),
    holder_token  TEXT NOT NULL,
    staging_dir   TEXT NOT NULL,
    journal_path  TEXT NOT NULL,
    started_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);

-- A checkpoint's database: what the families carry that is not a live table
-- row. Empty in a project database; a checkpoint's database and a
-- materialization of it fill them. Owned by ``store/sharing.py``.
CREATE TABLE IF NOT EXISTS checkpoint_files (
    family      TEXT NOT NULL,
    -- The file's anchor as the canonical JSON `anchor_to_json` writes.
    anchor      TEXT NOT NULL,
    path        TEXT NOT NULL,
    object_hash TEXT NOT NULL,
    PRIMARY KEY (family, anchor, path)
);

CREATE TABLE IF NOT EXISTS checkpoint_directory_members (
    family      TEXT NOT NULL,
    unit_id     TEXT NOT NULL,
    -- Relative to the unit's root; the empty path is the root itself, whose
    -- object is null for a directory root and the file's for a file root.
    path        TEXT NOT NULL,
    object_hash TEXT,
    PRIMARY KEY (family, unit_id, path)
);

""")


# Full-vocabulary CHECK clauses projected from the registry. Subset CHECKs
# (reviewed_by, node_annotations.actor) and the separately maintained
# flag_history.action CHECK are written inline in the template above.
_VOCAB_CHECKS: dict[str, str] = {
    "status_check": NODE_STATUS.sql_check("status"),
    "review_state_check": REVIEW_STATE.sql_check("review_state"),
    "created_by_check": ACTOR.sql_check("created_by"),
    "status_changed_by_check": ACTOR.sql_check("status_changed_by"),
    "node_variable_role_check": NODE_VARIABLE_ROLE.sql_check("role"),
    "flag_history_actor_check": ACTOR.sql_check("actor"),
    "resolution_state_check": DRAFT_RESOLUTION.sql_check("resolution_state"),
    "resolved_by_check": ACTOR.sql_check("resolved_by"),
    "guidance_updated_by_check": ACTOR.sql_check("updated_by"),
    "author_kind_check": ACTOR.sql_check("author_kind"),
    "revisions_updated_by_check": ACTOR.sql_check("updated_by"),
    "state_source_check": PROJECT_STATE_SOURCE.sql_check("source"),
    "session_kind_check": SESSION_KIND.sql_check("session_kind"),
    "role_attribution_confidence_check": ATTRIBUTION_CONFIDENCE.sql_check(
        "role_attribution_confidence"
    ),
    "delegation_confidence_check": ATTRIBUTION_CONFIDENCE.sql_check("confidence"),
    "attribution_status_check": ATTRIBUTION_CONFIDENCE.sql_check("attribution_status"),
    "change_log_actor_check": ACTOR.sql_check("actor"),
    "change_log_target_kind_check": TARGET_KIND.sql_check("target_kind"),
    "target_type_check": TARGET_TYPE.sql_check("type"),
    "target_state_check": TARGET_STATE.sql_check("state"),
    "communications_kind_check": COMMUNICATIONS_KIND.sql_check("kind"),
    "verdict_check": VERDICT.sql_check("verdict"),
    "product_kind_check": PRODUCT_KIND.sql_check("product_kind"),
    "node_review_actor_check": ACTOR.sql_check("actor"),
    "artifact_kind_check": ARTIFACT_KIND.sql_check("artifact_kind"),
}

SCHEMA_SQL = _SCHEMA_TEMPLATE.substitute(_VOCAB_CHECKS)

#: One ``CREATE INDEX`` statement of :data:`SCHEMA_SQL`: its table and columns.
_INDEX_STATEMENT = re.compile(
    r"CREATE\s+(?:UNIQUE\s+)?INDEX\s+IF\s+NOT\s+EXISTS\s+\w+\s+"
    r"ON\s+(\w+)\s*\(([^)]*)\)\s*;"
)


def _bootstrap_sql(conn: sqlite3.Connection) -> str:
    """:data:`SCHEMA_SQL` less each index over a column its existing table lacks.

    The bootstrap runs before an older database's migration chain, which is what
    gives a step the tables and indexes its release added. An index over a column
    the chain has yet to add to an existing table cannot be created then; the
    full :data:`SCHEMA_SQL` run after the chain creates it.
    """

    def kept(match: re.Match[str]) -> str:
        existing = {
            str(row[1])
            for row in conn.execute(f"PRAGMA table_info({match.group(1)})")
        }
        columns = {part.split()[0] for part in match.group(2).split(",")}
        return match.group(0) if not existing or columns <= existing else ""

    return _INDEX_STATEMENT.sub(kept, SCHEMA_SQL)


def create_schema(conn: sqlite3.Connection) -> None:
    """A fresh database's schema: :data:`SCHEMA_SQL`, stamped at
    :data:`SCHEMA_VERSION`, and nothing else."""
    conn.executescript(SCHEMA_SQL)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


def upgrade_schema(
    conn: sqlite3.Connection, stamped: int, *, logger: ProjectLogger | None = None,
    finish_workspace: Callable[[sqlite3.Connection, dict[int, FlagState]], None] | None = None,
    check_workspace_install: Callable[[sqlite3.Connection], None] | None = None,
) -> None:
    """Bring a database stamped ``stamped`` to this build's schema, and stamp it.

    The chain ``ensure_project`` runs, without a project's initialization rows:
    for a database below :data:`SCHEMA_VERSION`, :data:`SCHEMA_SQL` less each
    index over a column the chain has yet to add, each step from ``stamped``,
    the columns that entered the schema with no version bump where the database
    lacks them, then :data:`SCHEMA_SQL` again; for a fresh one or one at the current
    version, :data:`SCHEMA_SQL`, whose statements create only what is not
    there. This is the complete conversion path for a checkpoint database.
    """
    if stamped > SCHEMA_VERSION:
        raise ValueError(f"Cannot upgrade schema v{stamped} with a v{SCHEMA_VERSION} build.")
    if stamped <= 0:
        # Publish the entire schema and stamp together. A failed setup leaves
        # an empty database that the next setup can safely retry. Check the
        # empty schema under the same writer reservation as the creation.
        conn.execute("BEGIN IMMEDIATE")
        try:
            current = conn.execute("PRAGMA user_version").fetchone()[0]
            if current == SCHEMA_VERSION:
                conn.commit()
                return
            if current != 0 or not empty_setup_database(conn):
                raise SchemaVersionMismatchError(current, SCHEMA_VERSION)
            statement = ""
            for line in SCHEMA_SQL.splitlines(keepends=True):
                statement += line
                if sqlite3.complete_statement(statement):
                    conn.execute(statement)
                    statement = ""
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        return
    migrating = 0 < stamped < SCHEMA_VERSION
    conn.executescript(_bootstrap_sql(conn) if migrating else SCHEMA_SQL)
    if migrating:
        from .migrations import (
            _foreign_keys_checked_at_the_end,
            add_unversioned_columns,
            apply_migrations,
        )

        # Older steps have their own rebuild transaction. Publish the final
        # stamp only with its v6 changes and any workspace promotions.
        apply_migrations(conn, from_version=stamped, to_version=5, logger=logger)
        add_unversioned_columns(conn)
        conn.executescript(SCHEMA_SQL)
        with _foreign_keys_checked_at_the_end(conn, step="v5 -> v6"):
            if check_workspace_install is not None:
                check_workspace_install(conn)
            before = read_stored_v5_flags(conn) if finish_workspace is not None else {}
            apply_migrations(conn, from_version=5, to_version=6, logger=logger)
            if finish_workspace is not None:
                finish_workspace(conn, before)
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        return
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


#: Seconds a stamp read waits on a database locked against it before it gives up.
_STAMP_READ_TIMEOUT_S = 0.25


def empty_setup_database(conn: sqlite3.Connection) -> bool:
    """Whether this database contains no application schema."""
    return conn.execute(
        "SELECT 1 FROM sqlite_schema WHERE name NOT GLOB 'sqlite_*' LIMIT 1"
    ).fetchone() is None


def database_is_missing(db_path: Path) -> bool:
    """Distinguish a missing file from a path the caller cannot inspect."""
    try:
        db_path.lstat()
    except FileNotFoundError:
        return True
    except OSError:
        pass
    return False


def is_empty_setup_database(db_path: Path) -> bool:
    """Recognize the empty database a first setup can safely initialize."""
    try:
        with closing(sqlite3.connect(
            db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=_STAMP_READ_TIMEOUT_S,
        )) as conn:
            conn.execute("BEGIN")
            return conn.execute("PRAGMA user_version").fetchone()[0] == 0 and empty_setup_database(conn)
    except (sqlite3.Error, OSError, RuntimeError, ValueError):
        return False


def stamped_schema_version(db_path: str | Path) -> int | None:
    """The schema version a database is stamped at (``PRAGMA user_version``),
    read without opening it for writing.

    The read is made on a connection opened read-only by URI, which creates no
    file where none exists, waits at most :data:`_STAMP_READ_TIMEOUT_S` on a
    lock, and is closed before this returns. ``None`` where the path cannot be
    resolved (a symlink loop), the file is missing or the read raises: a file
    that is no database, a lock held past the wait. A database in WAL mode is
    read during another connection's write, and has its side files created
    where they are absent. ``0`` is a database not yet stamped."""
    try:
        resolved = Path(db_path).resolve()
    except Exception:
        return None
    try:
        uri = resolved.as_uri() + "?mode=ro"
        with closing(
            sqlite3.connect(uri, uri=True, timeout=_STAMP_READ_TIMEOUT_S)
        ) as conn:
            return int(conn.execute("PRAGMA user_version").fetchone()[0])
    except (sqlite3.Error, OSError, ValueError, TypeError):
        return None


def schema_shape(conn: sqlite3.Connection) -> dict[str, dict[str, tuple]]:
    """A database's shape read through the pragmas: each table's
    :func:`~openphysics.store.migrations.table_shape` by name, and each index
    by name as its table, whether it is unique or partial, and its key columns
    with their order and collation. SQLite's own tables and automatic indexes
    aside, whose constraints the tables' shapes hold."""
    from .migrations import table_shape

    own = "name NOT LIKE 'sqlite\\_%' ESCAPE '\\'"
    tables = {
        str(name): table_shape(conn, str(name))
        for (name,) in conn.execute(
            f"SELECT name FROM sqlite_master WHERE type = 'table' AND {own}"
        ).fetchall()
    }
    indexes: dict[str, tuple] = {}
    for name, table in conn.execute(
        f"SELECT name, tbl_name FROM sqlite_master WHERE type = 'index' AND {own}"
    ).fetchall():
        listed = {
            str(row[1]): (int(row[2]), int(row[4]))
            for row in conn.execute("SELECT * FROM pragma_index_list(?)", (table,))
        }
        unique, partial = listed.get(str(name), (0, 0))
        columns = tuple(
            (row[2], int(row[3]), str(row[4]))
            for row in conn.execute("SELECT * FROM pragma_index_xinfo(?)", (name,))
            if row[5]
        )
        indexes[str(name)] = (str(table), unique, partial, columns)
    return {"tables": tables, "indexes": indexes}


_EXPECTED_SHAPE: dict[str, dict[str, tuple]] | None = None


def expected_schema_shape() -> dict[str, dict[str, tuple]]:
    """The shape of a database created from this build's :data:`SCHEMA_SQL`,
    which a checkpoint's database must have exactly."""
    global _EXPECTED_SHAPE
    if _EXPECTED_SHAPE is None:
        conn = sqlite3.connect(":memory:")
        try:
            create_schema(conn)
            _EXPECTED_SHAPE = schema_shape(conn)
        finally:
            conn.close()
    return {kind: dict(entries) for kind, entries in _EXPECTED_SHAPE.items()}


_HELD_MIGRATION: ContextVar[Path | None] = ContextVar("held_schema_migration", default=None)


@contextmanager
def schema_migration_lock_held(path: Path) -> Iterator[None]:
    token = _HELD_MIGRATION.set(path)
    try:
        yield
    finally:
        _HELD_MIGRATION.reset(token)


class _MigrationMixin:
    """Schema bootstrap for the OpenPhysics store."""

    def ensure_project(self) -> ProjectPaths:
        stamped = stamped_schema_version(self.paths.db_path)
        if stamped is None and not database_is_missing(self.paths.db_path):
            raise SchemaVersionMismatchError(stamped, SCHEMA_VERSION)
        if stamped is not None and 0 <= stamped < SCHEMA_VERSION:
            lock_path = self.paths.migration_lock_path
            if _HELD_MIGRATION.get() == lock_path:
                return self._ensure_workspace_under_lock()
            with FileLock(lock_path, timeout_seconds=MIGRATION_LOCK_WAIT_S).acquire():
                return self._ensure_workspace_under_lock()
        with self._schema_bootstrap():
            return self._ensure_project()

    def _ensure_workspace_under_lock(self) -> ProjectPaths:
        stamped = stamped_schema_version(self.paths.db_path)
        if stamped is None and not database_is_missing(self.paths.db_path):
            raise SchemaVersionMismatchError(stamped, SCHEMA_VERSION)
        if stamped == 0 and not is_empty_setup_database(self.paths.db_path):
            raise SchemaVersionMismatchError(stamped, SCHEMA_VERSION)
        if stamped is not None and 0 < stamped < SCHEMA_VERSION:
            return self._upgrade_workspace()
        with self._schema_bootstrap():
            return self._ensure_project()

    def _upgrade_workspace(self) -> ProjectPaths:
        from ..sharing.install import (
            install_activity_lock,
            recover_install_locked,
            uses_install_activity_lock,
        )

        with install_activity_lock(self.paths).acquire():
            with closing(self._connect(check_install_marker=False)) as conn:
                marker = self._upgrade_install_holder(conn)
            with self._schema_bootstrap():
                if marker is not None:
                    if not uses_install_activity_lock(marker):
                        self._refuse_workspace_install()
                    recover_install_locked(self, self.paths, set_roster=self.update_staff_setting)
                return self._ensure_project()

    @staticmethod
    def _upgrade_install_holder(conn: sqlite3.Connection) -> str | None:
        from .migrations import _table_exists

        if not _table_exists(conn, "sharing_install_state"):
            return None
        row = conn.execute("SELECT holder_token FROM sharing_install_state LIMIT 1").fetchone()
        return None if row is None else str(row[0])

    def _refuse_workspace_install(self) -> None:
        raise InstallInProgressError(
            "The sharing install still holds this project. Finish or recover the install "
            "with the previous OpenPhysics build, then retry the upgrade."
        )

    def _check_workspace_install(self, conn: sqlite3.Connection) -> None:
        if self._upgrade_install_holder(conn) is not None:
            self._refuse_workspace_install()

    def _ensure_project(self) -> ProjectPaths:
        self.paths.ensure_dirs()
        if not self.paths.config_path.exists():
            self.save_config(self.paths.load_config())
        existing = self.paths.db_path.exists()
        with self._connect(allow_missing=True) as conn:
            stamped = (
                int(conn.execute("PRAGMA user_version").fetchone()[0])
                if existing
                else 0
            )
            if stamped > SCHEMA_VERSION:
                raise RuntimeError(
                    f"graph.db schema version {stamped} is newer than this "
                    f"OpenPhysics build (expected at most {SCHEMA_VERSION})"
                )
            if 0 < stamped < SCHEMA_VERSION:
                self._initialize_project_state_after_upgrade(conn, stamped)
            else:
                upgrade_schema(conn, stamped, logger=self.logger)
            self._initialize_project_state(conn)
            conn.commit()
        self.render_project_guidance()
        return self.paths

    def _initialize_project_state_after_upgrade(self, conn: sqlite3.Connection, stamped: int) -> None:
        def finish(snapshot: sqlite3.Connection, before: dict[int, FlagState]) -> None:
            self._initialize_project_state(snapshot)
            self._promote_after_flag_migration(snapshot, before)

        upgrade_schema(
            conn, stamped, logger=self.logger, finish_workspace=finish,
            check_workspace_install=self._check_workspace_install,
        )

    def backup_database(self, destination: str | Path) -> Path:
        """Write one consistent SQLite backup to an exclusively created file.

        Feedback preparation uses this owner surface instead of copying the live
        database/WAL pair or reaching through the store with ad-hoc SQL.
        ``destination`` must not already exist; its parent is chosen and secured
        by the caller's external staging store.
        """

        self._require_initialized()
        target = Path(destination)
        fd = open_owner_only_file(target)
        os.close(fd)
        try:
            with self._connect() as source, closing(sqlite3.connect(target)) as backup:
                source.backup(backup)
            enforce_owner_only_file(target)
            return target
        except Exception:
            target.unlink(missing_ok=True)
            raise
