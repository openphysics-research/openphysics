CREATE TABLE IF NOT EXISTS nodes (
    node_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    uid             TEXT NOT NULL UNIQUE,
    label           TEXT NOT NULL UNIQUE,
    description     TEXT NOT NULL,
    content         TEXT NOT NULL,
    status          TEXT NOT NULL
                    CHECK (status IN ('prenode', 'provisional', 'verified', 'locked')),
    review_state    TEXT NOT NULL DEFAULT 'unreviewed'
                    CHECK (review_state IN ('unreviewed', 'local_verified')),
    reviewed_at     TEXT,
    reviewed_by     TEXT CHECK (reviewed_by IN ('agent', 'human')),
    flagged         INTEGER NOT NULL DEFAULT 0 CHECK (flagged IN (0, 1)),
    flag_reason     TEXT,
    flag_source_node_id INTEGER REFERENCES nodes(node_id) ON DELETE SET NULL,
    created_at      TEXT NOT NULL,
    created_by      TEXT NOT NULL CHECK (created_by IN ('agent', 'human', 'system')),
    author_user     TEXT NOT NULL DEFAULT '',
    updated_at      TEXT NOT NULL,
    status_changed_at TEXT NOT NULL,
    status_changed_by TEXT NOT NULL CHECK (status_changed_by IN ('agent', 'human', 'system')),
    notes           TEXT NOT NULL DEFAULT '',
    paper_references TEXT NOT NULL DEFAULT '[]',
    provenance_report_id TEXT REFERENCES communications(id) ON DELETE SET NULL,
    origin_report_id TEXT REFERENCES communications(id) ON DELETE SET NULL,
    target_id       TEXT REFERENCES targets(id) ON DELETE SET NULL,
    revision        INTEGER,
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
    role        TEXT NOT NULL CHECK (role IN ('introduced', 'used')),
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
    actor           TEXT NOT NULL CHECK (actor IN ('agent', 'human', 'system')),
    author_user     TEXT NOT NULL DEFAULT '',
    judgment_id     TEXT REFERENCES node_review_judgments(judgment_id) ON DELETE SET NULL,
    created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_flag_history_node ON flag_history(node_id);
CREATE INDEX IF NOT EXISTS idx_flag_history_source ON flag_history(source_node_id);
CREATE INDEX IF NOT EXISTS idx_flag_history_judgment ON flag_history(judgment_id);
CREATE INDEX IF NOT EXISTS idx_nodes_flag_source ON nodes(flag_source_node_id);

CREATE TABLE IF NOT EXISTS label_renames (
    rename_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    node_id         INTEGER NOT NULL REFERENCES nodes(node_id) ON DELETE CASCADE,
    old_label       TEXT NOT NULL,
    new_label       TEXT NOT NULL,
    renamed_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS draft_handles (
    draft_handle           TEXT PRIMARY KEY CHECK (draft_handle LIKE 'draft:%'),
    origin_node_id         INTEGER REFERENCES nodes(node_id) ON DELETE SET NULL,
    resolution_state       TEXT NOT NULL DEFAULT 'open'
                           CHECK (resolution_state IN ('open', 'resolved', 'abandoned')),
    description            TEXT NOT NULL DEFAULT '',
    declared_dependencies  TEXT NOT NULL DEFAULT '[]',
    resolution_note        TEXT,
    created_at             TEXT NOT NULL,
    updated_at             TEXT,
    resolved_at            TEXT,
    resolved_by            TEXT CHECK (resolved_by IN ('agent', 'human', 'system'))
);

CREATE TABLE IF NOT EXISTS draft_resolution_targets (
    draft_handle            TEXT NOT NULL REFERENCES draft_handles(draft_handle) ON DELETE CASCADE,
    resolved_node_id        INTEGER REFERENCES nodes(node_id) ON DELETE SET NULL,
    resolved_label_snapshot TEXT NOT NULL,
    sort_order              INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (draft_handle, resolved_label_snapshot)
);
CREATE INDEX IF NOT EXISTS idx_draft_resolution_targets_node
    ON draft_resolution_targets(resolved_node_id);

CREATE TABLE IF NOT EXISTS project_guidance (
    guidance_id             TEXT PRIMARY KEY CHECK (guidance_id = 'default'),
    rendered_path           TEXT NOT NULL,
    updated_at              TEXT NOT NULL,
    updated_by              TEXT NOT NULL CHECK (updated_by IN ('agent', 'human', 'system'))
);

CREATE TABLE IF NOT EXISTS project_guidance_entries (
    id                      TEXT PRIMARY KEY,
    title                   TEXT,
    content                 TEXT NOT NULL,
    enabled                 INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    ordering                INTEGER NOT NULL,
    author_kind             TEXT NOT NULL DEFAULT 'human'
                            CHECK (author_kind IN ('agent', 'human', 'system')),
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
    updated_by              TEXT NOT NULL CHECK (updated_by IN ('agent', 'human', 'system'))
);

CREATE TABLE IF NOT EXISTS project_state_values (
    key                     TEXT PRIMARY KEY,
    value_json              TEXT NOT NULL,
    source                  TEXT NOT NULL
                            CHECK (source IN ('config', 'wizard', 'dashboard', 'system', 'importer', 'extension')),
    updated_at              TEXT NOT NULL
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
CREATE INDEX IF NOT EXISTS idx_provider_artifact_manifests_provider
    ON provider_artifact_manifests(provider, generated_at);

CREATE TABLE IF NOT EXISTS agent_sessions (
    session_id      TEXT PRIMARY KEY,
    display_name    TEXT,
    session_kind    TEXT NOT NULL CHECK (session_kind IN ('main', 'subagent', 'unknown')),
    brief_id        TEXT REFERENCES communications(id) ON DELETE SET NULL,
    staffing_snapshot TEXT NOT NULL,
    role_attribution TEXT,
    role_attribution_confidence TEXT NOT NULL DEFAULT 'unattributed'
                    CHECK (role_attribution_confidence IN ('certain', 'probable', 'ambiguous', 'unattributed')),
    role_attribution_note TEXT,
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
    last_served_instructions TEXT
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
    prompt_snapshot          TEXT,
    requested_model          TEXT,
    requested_effort         TEXT,
    requested_context_policy TEXT,
    inferred_roles           TEXT,
    inferred_targets         TEXT,
    inferred_deliverables    TEXT,
    confidence               TEXT NOT NULL DEFAULT 'unattributed'
                    CHECK (confidence IN ('certain', 'probable', 'ambiguous', 'unattributed')),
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
                    CHECK (attribution_status IN ('certain', 'probable', 'ambiguous', 'unattributed')),
    attribution_note TEXT,
    node_id     INTEGER REFERENCES nodes(node_id) ON DELETE SET NULL,
    node_label_snapshot TEXT,
    cascade_id  TEXT,
    cascade_anchor_label TEXT,
    target_kind TEXT NOT NULL DEFAULT 'node' CHECK (target_kind IN ('node', 'target', 'paper', 'config')),
    target_id   TEXT,
    target_label_snapshot TEXT,
    operation   TEXT NOT NULL,
    actor       TEXT NOT NULL CHECK (actor IN ('agent', 'human', 'system')),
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

CREATE TABLE IF NOT EXISTS attention_acks (
    item_id     TEXT PRIMARY KEY,
    acked_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS targets (
    id                              TEXT PRIMARY KEY,
    label                           TEXT NOT NULL,
    label_key                       TEXT NOT NULL,
    type                            TEXT NOT NULL DEFAULT 'essential'
                                    CHECK (type IN ('essential', 'stretch')),
    deliverables                    TEXT NOT NULL DEFAULT '[]',
    suggested_stages                TEXT NOT NULL DEFAULT '[]',
    suggested_nodes                 TEXT NOT NULL DEFAULT '[]',
    suggested_artifacts             TEXT NOT NULL DEFAULT '[]',
    one_off_instructions            TEXT NOT NULL DEFAULT '[]',
    make_plan_if_none_present       INTEGER NOT NULL DEFAULT 1 CHECK (make_plan_if_none_present IN (0, 1)),
    state                           TEXT NOT NULL DEFAULT 'draft'
                                    CHECK (state IN ('draft', 'ready', 'queued', 'inflight', 'blocked', 'completed')),
    active                          INTEGER NOT NULL DEFAULT 0 CHECK (active IN (0, 1)),
    dependencies                    TEXT NOT NULL DEFAULT '[]',
    revision                        INTEGER NOT NULL DEFAULT 0,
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
    kind                  TEXT NOT NULL CHECK (kind IN ('brief', 'report', 'relay')),
    target_id             TEXT REFERENCES targets(id) ON DELETE SET NULL,
    revision              INTEGER,
    round                 INTEGER,
    role_set              TEXT NOT NULL,
    author_user           TEXT NOT NULL DEFAULT '',
    payload_json          TEXT NOT NULL DEFAULT '{}',
    provenance_ids_json   TEXT NOT NULL DEFAULT '[]',
    brief_id              TEXT REFERENCES communications(id) ON DELETE SET NULL,
    created_at            TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_communications_target ON communications(target_id);
CREATE INDEX IF NOT EXISTS idx_communications_kind ON communications(kind);
CREATE INDEX IF NOT EXISTS idx_communications_brief ON communications(brief_id);

CREATE TABLE IF NOT EXISTS prenode_judgments (
    judgment_id            TEXT PRIMARY KEY,
    node_id                INTEGER REFERENCES nodes(node_id) ON DELETE SET NULL,
    draft_handle_snapshot  TEXT NOT NULL,
    node_label_snapshot    TEXT NOT NULL,
    round                  INTEGER,
    target_id              TEXT REFERENCES targets(id) ON DELETE SET NULL,
    revision               INTEGER,
    brief_id               TEXT REFERENCES communications(id) ON DELETE SET NULL,
    report_id              TEXT REFERENCES communications(id) ON DELETE SET NULL,
    critic_role_set        TEXT NOT NULL,
    author_user            TEXT NOT NULL DEFAULT '',
    verdict                TEXT NOT NULL
                           CHECK (verdict IN ('FATAL', 'SERIOUS', 'WARNING', 'MINOR', 'NOISSUE')),
    suggested_diff         TEXT,
    feedback               TEXT NOT NULL,
    created_at             TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_prenode_judgments_node ON prenode_judgments(node_id);
CREATE INDEX IF NOT EXISTS idx_prenode_judgments_report ON prenode_judgments(report_id);
CREATE INDEX IF NOT EXISTS idx_prenode_judgments_round ON prenode_judgments(round);
CREATE INDEX IF NOT EXISTS idx_prenode_judgments_brief ON prenode_judgments(brief_id);
CREATE INDEX IF NOT EXISTS idx_prenode_judgments_created ON prenode_judgments(created_at);

CREATE TABLE IF NOT EXISTS node_review_judgments (
    judgment_id            TEXT PRIMARY KEY,
    node_id                INTEGER REFERENCES nodes(node_id) ON DELETE SET NULL,
    node_label_snapshot    TEXT NOT NULL,
    role_set               TEXT,
    actor                  TEXT NOT NULL CHECK (actor IN ('agent', 'human', 'system')),
    author_user            TEXT NOT NULL DEFAULT '',
    verdict                TEXT NOT NULL
                           CHECK (verdict IN ('FATAL', 'SERIOUS', 'WARNING', 'MINOR', 'NOISSUE')),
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

CREATE TABLE IF NOT EXISTS paper_relevance_history (
    relevance_id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid          TEXT NOT NULL UNIQUE,
    paper_id     INTEGER NOT NULL REFERENCES papers(paper_id) ON DELETE CASCADE,
    note         TEXT NOT NULL,
    recorded_at  TEXT NOT NULL,
    actor        TEXT NOT NULL CHECK (actor IN ('agent', 'human', 'system')),
    role         TEXT
);
CREATE INDEX IF NOT EXISTS idx_paper_relevance_paper ON paper_relevance_history(paper_id);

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
                           CHECK (artifact_kind IN ('file', 'prenode', 'judgment')),
    artifact_ref           TEXT NOT NULL,
    recorded_at            TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_session_artifact_records_session
    ON session_artifact_records(subagent_session_id);

CREATE TABLE IF NOT EXISTS cluster_graphs (
    cluster_graph_id    TEXT PRIMARY KEY,
    label               TEXT NOT NULL,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cluster_nodes (
    cluster_id          TEXT PRIMARY KEY,
    cluster_graph_id    TEXT NOT NULL REFERENCES cluster_graphs(cluster_graph_id)
                                       ON DELETE CASCADE,
    label               TEXT NOT NULL,
    summary             TEXT NOT NULL DEFAULT '',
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

CREATE TABLE IF NOT EXISTS cluster_graph_review_snapshots (
    snapshot_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    uid                 TEXT NOT NULL UNIQUE,
    cluster_graph_id    TEXT NOT NULL REFERENCES cluster_graphs(cluster_graph_id)
                                       ON DELETE CASCADE,
    from_revision       INTEGER NOT NULL,
    to_revision         INTEGER NOT NULL,
    payload             TEXT NOT NULL DEFAULT '{}',
    provenance          TEXT NOT NULL DEFAULT '{}',
    created_at          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cluster_graph_review_snapshots_graph
    ON cluster_graph_review_snapshots(cluster_graph_id);
