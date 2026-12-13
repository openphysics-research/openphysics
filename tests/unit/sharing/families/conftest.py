"""A fixture project carrying one of everything the U5b families publish.

The families are read-only over the live store and the project tree, so the one
thing their tests need is a workspace that actually holds each path class and
each row shape: two papers under the two build policies with authors, tags and
notes; a stamped working directory of each kind; a write-up, an environment
record and a preamble; the two personal folders; a cited record directory; both
import manifests with their roots on disk; a session with a transcript file; and
the three parts of the presentation state.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, get_args

import pytest

from openphysics.project import ProjectPaths
from openphysics.service import BackendService
from openphysics.sharing.types import CaptureContext, ScopeKey
from openphysics.store import OpenPhysicsStore, ensure_project
from openphysics.store.project_state import GRAPH_FOLD_STATE_KEY


BUILDABLE_IDENTITY = "texkey:Weinberg:1973xy"
RESTRICTED_IDENTITY = "arxiv:2401.00001"

#: Every scope key, so a fixture context admits every optional family.
ALL_SCOPE_KEYS: tuple[ScopeKey, ...] = get_args(ScopeKey)


@dataclass
class FixtureProject:
    """A built fixture project and the identities its assertions name."""

    root: Path
    paths: ProjectPaths
    store: OpenPhysicsStore
    context: CaptureContext
    target_id: str
    node_uid: str
    node_label: str
    buildable_identity: str
    restricted_identity: str
    buildable_folder: str
    restricted_folder: str
    record_dir: str
    file_import_id: str
    share_import_id: str
    transcript_path: Path


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _register_paper(
    store: OpenPhysicsStore, *, identifiers: dict[str, str], **fields: Any
) -> dict[str, Any]:
    payload = {
        **identifiers,
        "authors": ["Second Author", "First Author"],
        "abstract": "An abstract.",
        "publication_year": 1973,
        "bibtex": "@article{x,}",
        "tier": 2,
        **fields,
    }
    return store.upsert_paper_metadata(payload, actor="human")


def build_fixture_project(root: Path) -> FixtureProject:
    """Populate ``root`` and return the handles its assertions need."""
    store = ensure_project(root)
    paths = store.paths

    target = store.target_create(
        label="Horizon thermodynamics",
        deliverables=["a deliverable"],
        actor="human",
    )
    target_id = str(target["id"])

    node = store.store_node(
        label="ENTROPY_BOUND",
        description="A bound.",
        content=r"S \le A/4",
        variables_introduced=["S"],
        variables_used=["A"],
        assumptions=["semiclassical"],
        tags=["holography"],
        actor="human",
        target=target_id,
    )
    node_label = node.node.label
    with store._connect() as conn:
        node_uid = str(
            conn.execute(
                "SELECT uid FROM nodes WHERE label = ?", (node_label,)
            ).fetchone()["uid"]
        )

    # --- literature -------------------------------------------------------
    buildable = _register_paper(
        store,
        identifiers={"inspire_texkey": "Weinberg:1973xy", "doi": "10.1000/xyz"},
        title="A buildable paper",
        relevance="Central to the bound.",
        tags=["holography", "entropy"],
        build_policy="buildable",
    )
    restricted = _register_paper(
        store,
        identifiers={"arxiv_id": "2401.00001"},
        title="A restricted paper",
        relevance="Read but not built upon.",
        tags=["speculative"],
        build_policy="do_not_build",
    )
    buildable_folder = str(buildable["folder"])
    restricted_folder = str(restricted["folder"])

    _write(
        paths.literature_dir / buildable_folder / "initial-read.md",
        "# Initial read\n",
    )
    _write(paths.literature_dir / buildable_folder / "cite.bib", "@article{x,}\n")
    _write(
        paths.literature_dir / restricted_folder / "sceptical-read.md",
        "# Sceptical read\n",
    )
    store.insert_paper_note(
        paper_id=int(buildable["paper_id"]),
        author_role="digester",
        author_user="researcher",
        file_path=f"literature/{buildable_folder}/initial-read.md",
        target_id=target_id,
        note_id="note-aaaa000000000001",
        created_at="2026-01-02T03:04:05Z",
    )
    store.insert_paper_note(
        paper_id=int(restricted["paper_id"]),
        author_role="analyst",
        file_path=f"literature/{restricted_folder}/sceptical-read.md",
        note_id="note-bbbb000000000002",
        created_at="2026-01-03T03:04:05Z",
    )

    # --- research files ---------------------------------------------------
    _write(paths.write_up_dir / "intro.tex", "\\section{Intro}\n")
    _write(paths.write_up_dir / "sections" / "bound.tex", "\\section{Bound}\n")
    _write(paths.write_up_dir / "__pycache__" / "junk.pyc", "local\n")
    _write(root / "requirements.txt", "sympy\n")
    _write(paths.openphysics_dir / "preamble.tex", "\\usepackage{amsmath}\n")
    _write(paths.user_notes_dir / "reading-list.md", "- a paper\n")
    _write(paths.main_agent_dir / "roadmap.md", "# Roadmap\n")

    for dir_kind, revision in (("calculations", 0), ("code", 1)):
        working = root / dir_kind / f"horizon-thermodynamics.{revision}"
        _write(working / "run.py", "print('hi')\n")
        _write(working / ".venv" / "pyvenv.cfg", "local\n")
        (working / ".openphysics-target").write_text(
            json.dumps({"target_id": target_id, "revision": revision}, sort_keys=True),
            encoding="utf-8",
        )
    # A working directory with no stamp: nothing identifies its loop.
    _write(root / "code" / "stray" / "notes.txt", "unstamped\n")

    # --- a closed round's record directory --------------------------------
    record_name = f"{target_id.removeprefix('target-')}.0_R1"
    record_dir = f".openphysics/record/calculations/{record_name}"
    _write(root / record_dir / "derivation.md", "# Derivation\n")
    uncited = ".openphysics/record/code/unfinished.0_R1"
    _write(root / uncited / "scratch.md", "# Scratch\n")
    store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=target_id,
        revision=0,
        round=1,
        payload={
            "summary": "A round.",
            "artifacts": [
                {"kind": "record_dir", "ref": record_dir, "file_count": 1},
                {"kind": "file", "ref": "write-up/intro.tex"},
            ],
        },
    )

    # --- imports ----------------------------------------------------------
    _write(root / "openphysics-imports" / "handout.md", "# Handout\n")
    share_dir = "openphysics-imports/transcripts/a-conversation"
    _write(root / share_dir / "transcript.md", "# A conversation\n")
    _write(root / share_dir / "raw.json", "{}\n")
    _write(
        root / share_dir / "import.json",
        json.dumps(
            {
                "schema_version": 1,
                "share_url": "https://example.test/share/a",
                "source": "claude",
                "source_label": "Claude",
                "title": "A conversation",
                "fetched_at": "2026-01-04T05:06:07Z",
                "raw_sha256": "0" * 64,
                "turn_count": 12,
                "omitted_count": 1,
            },
            indent=2,
        )
        + "\n",
    )
    store.set_onboarded_files(
        [
            {
                "import_id": "imp-1111111111111111",
                "path": "openphysics-imports/handout.md",
                "build_policy": "buildable",
                "origin": "/home/researcher/handout.md",
            }
        ]
    )
    store.set_onboarded_transcripts(
        [
            {
                "import_id": "imp-2222222222222222",
                "share_url": "https://example.test/share/a",
                "input_url": "https://example.test/share/a?utm=1",
                "source": "claude",
                "title": "A conversation",
                "status": "imported",
                "build_policy": "do_not_build",
                "dir": share_dir,
                "transcript": f"{share_dir}/transcript.md",
                "raw": f"{share_dir}/raw.json",
            },
            {
                "import_id": "imp-3333333333333333",
                "share_url": "https://example.test/share/b",
                "input_url": "https://example.test/share/b",
                "source": "claude",
                "status": "failed",
                "build_policy": "do_not_build",
                "error": "the link expired",
            },
        ]
    )

    # --- a session and its transcript -------------------------------------
    transcript_path = root.parent / "harness" / "sessions" / "sess-1.jsonl"
    _write(transcript_path, '{"type":"user"}\n')
    store.upsert_session_record(
        {
            "session_id": "sess-1",
            "session_kind": "main",
            "provider": "claude_code",
            "model": "opus",
            "transcript_path": str(transcript_path),
            "started_at": "2026-01-05T00:00:00Z",
            "staffing_snapshot": [],
        }
    )

    # --- operational preferences ------------------------------------------
    # Moved off the install defaults so the family's round trip is checked
    # against authored values rather than against what a fresh project already
    # holds.
    store.patch_config("workflow.max_rounds", 7, actor="human")
    store.patch_config("summaries.flagged_display_cap", 3, actor="human")
    roster = [dict(member) for member in store.load_config().get("staff") or []]
    if roster:
        roster[0]["model"] = "a-chosen-model"
    BackendService(root).update_staff_setting(roster)

    def _stamp_preset(config: dict[str, Any]) -> dict[str, Any]:
        # Daemon-owned, so the generic patch refuses it: the seeding guard is
        # written by whoever seeded the roster.
        config["staff_seeded_preset"] = "theory-first"
        return config

    store.update_config(_stamp_preset)

    # --- presentation state -----------------------------------------------
    store.save_node_layouts([{"label": node_label, "x": 12.5, "y": -3.0}])
    store.ack_attention_item("prenode_queue:deep")
    store.ack_attention_item("lesson:pending")
    store.set_state_value(
        GRAPH_FOLD_STATE_KEY, {"lanes": ["a", "b"], "leans": {}}, source="extension"
    )

    return FixtureProject(
        root=root,
        paths=paths,
        store=store,
        context=CaptureContext(store=store, paths=paths, scope=ALL_SCOPE_KEYS),
        target_id=target_id,
        node_uid=node_uid,
        node_label=node_label,
        buildable_identity=BUILDABLE_IDENTITY,
        restricted_identity=RESTRICTED_IDENTITY,
        buildable_folder=buildable_folder,
        restricted_folder=restricted_folder,
        record_dir=record_dir,
        file_import_id="imp-1111111111111111",
        share_import_id="imp-2222222222222222",
        transcript_path=transcript_path,
    )


def canonical(value: Any) -> bytes:
    """The contract's canonical JSON: sorted keys, no insignificant whitespace.

    `sharing/canonical.py` owns the one encoder the library uses; these tests
    restate its rule so a family's round trip is checked against the contract
    rather than against that module.
    """
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def seed_target(store: OpenPhysicsStore, target_id: str, label: str) -> None:
    """Put one `targets` row into a destination project by its published id.

    Stands in for the install's step 1, which lands the Goals before anything
    that references them; `target_create` mints its own id and could not
    reproduce the published one.
    """
    from openphysics.common import utc_now
    from openphysics.store.targets import _target_label_key

    now = utc_now()
    with store._write_transaction() as conn:
        conn.execute(
            """
            INSERT INTO targets (
                id, label, label_key, type, deliverables, state, active,
                created_at, last_modified_at
            ) VALUES (?, ?, ?, 'essential', ?, 'draft', 0, ?, ?)
            """,
            (target_id, label, _target_label_key(label), '["a deliverable"]', now, now),
        )


def seed_node(
    store: OpenPhysicsStore, *, uid: str, label: str, target_id: str
) -> None:
    """Put one `nodes` row into a destination project by its published uid.

    Stands in for the install's step 4. `store_node` mints a fresh uid, so a
    family whose live references name nodes by uid can only be exercised against
    a destination seeded this way.
    """
    from openphysics.common import utc_now

    now = utc_now()
    with store._write_transaction() as conn:
        conn.execute(
            """
            INSERT INTO nodes (
                uid, label, description, content, status, review_state, flagged,
                created_at, created_by, updated_at, status_changed_at,
                status_changed_by, notes, paper_references, target_id, revision
            ) VALUES (?, ?, 'd', 'c', 'provisional', 'unreviewed', 0, ?, 'human',
                      ?, ?, 'human', '', '[]', ?, 0)
            """,
            (uid, label, now, now, now, target_id),
        )


@pytest.fixture()
def fixture_project(project_root: Path) -> FixtureProject:
    """The populated fixture project every family test reads."""
    return build_fixture_project(project_root)


@pytest.fixture(scope="module")
def published_objects(tmp_path_factory: pytest.TempPathFactory) -> dict[str, dict[str, Any]]:
    """One captured unit of every unit and directory family, by family and unit id.

    The graph families come from the round-trip fixture, the others from this
    module's fixture project, each read back from the database a capture built
    as a checkpoint side reads it, and a settings family's from the manifest's
    settings. `workspace_bookkeeping` is not among them: a capture of it needs
    the origin being published to.
    """
    from openphysics.sharing.capture import capture
    from openphysics.sharing.families import SHAPE_BY_FAMILY

    from checkpoint_lab import snapshot_payloads
    from test_graph_family_round_trip import build_fixture

    base = tmp_path_factory.mktemp("published")
    graph_root = base / "graph"
    graph_root.mkdir()
    (graph_root / ".git").mkdir()
    files_project = base / "files"
    files_project.mkdir()
    (files_project / ".git").mkdir()
    stores = (build_fixture(graph_root), build_fixture_project(files_project).store)
    scope = tuple(key for key in ALL_SCOPE_KEYS if key != "bookkeeping")
    objects: dict[str, dict[str, Any]] = {}
    for index, store in enumerate(stores):
        snapshot = capture(
            CaptureContext(store=store, paths=store.paths, scope=scope),
            base / f"staging-{index}",
        )
        for family, units in snapshot_payloads(snapshot, scope).items():
            if SHAPE_BY_FAMILY[family] == "file":
                continue
            for unit_id, payload in units.items():
                objects.setdefault(family, {}).setdefault(unit_id, payload)
    return objects


@pytest.fixture()
def install_roster_setter():
    """`BackendService.update_staff_setting` bound to a project root.

    The roster's own write path: `apply_settings` takes it as `set_roster` so
    the validated setter, not the store's bare write, persists an installed
    roster.
    """

    def bind(root: Path):
        return BackendService(root).update_staff_setting

    return bind


@pytest.fixture()
def canonical_bytes():
    """Fixture wrapper around :func:`canonical`."""
    return canonical


@pytest.fixture()
def seed_published_target():
    """Fixture wrapper around :func:`seed_target`."""
    return seed_target


@pytest.fixture()
def seed_published_node():
    """Fixture wrapper around :func:`seed_node`."""
    return seed_node


@pytest.fixture()
def empty_project(tmp_path: Path) -> CaptureContext:
    """A second, initialized-but-empty project: the install destination."""
    root = tmp_path / "destination"
    root.mkdir()
    (root / ".git").mkdir()
    store = ensure_project(root)
    return CaptureContext(store=store, paths=store.paths, scope=ALL_SCOPE_KEYS)
