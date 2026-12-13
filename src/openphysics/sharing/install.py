"""Installing a Pull or a Move Base: stage, commit, finish, and recover.

An install is one logical transition over the database, the files, the settings
file and the origin draft. It runs in three phases under the install-in-progress
marker (`store/sharing.py`):

- **staging** projects every planned path the destination cannot hold as it
  is, writes every file the plan brings under
  `.openphysics/sharing/staging/<install_id>/files/`, each under its number
  among the plan's files, which its journal step names beside the anchor and
  path it lands at, makes them durable together, `files/` once and each
  directory it created in its parent, and writes the database half of the
  install in `commit.json`, the settings leaves in `settings.json`, and the
  journal of file steps, and fsyncs them. Other writers proceed; a failure or a
  cancellation discards the staging and leaves the workspace and its draft
  intact.
- **committing** is one `atomic_write_batch` transaction: the plan's deletions
  and every owner's bulk helper in the contract's order, the derived-state pass,
  the draft bookkeeping, the revision bumps, and the marker moving to
  `finishing`. The commit is the durable decision; a refusal inside it rolls
  back and discards the install.
- **finishing** replays the journal — projection moves, deletions, the
  directory roots written whole, file moves, settings leaves — marking each
  step done, so a replay after a crash resumes rather than repeats: directory
  roots and file moves in batches, once the directories they changed or
  created are durable; a deletion, a projection move and a settings
  leaf one by one, a deletion once its parent directory is durable, so no move
  into a deleted directory is ever unmarked while the deletion is. A step the
  destination refuses for a lasting reason is marked done with its refusal; any
  other failure leaves it for the next recovery. Where the commit wrote or
  deleted a guidance entry, the guidance file is then rendered from the rows;
  the marker is released, the literature projection rebuilt where the commit
  wrote or deleted a paper, and the staging removed.

Every file step names its destination by anchor and path, and the replay
resolves the anchor against the committed state: a Goal's working directory by
its stamp, a paper's folder by the row the commit left. Raw SQL stays with the
table owners; this module is the service that orders their helpers.

The sharing contract's § Installing Pull and Move Base and § Library API
`install.py` own these rules.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import shutil
import stat
import unicodedata
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import uuid4

from ..errors import (
    ConflictError,
    InstallIncompleteError,
    NotFoundError,
    PreviewStaleError,
    ValidationError,
)
from ..oscompat.locks import FileLock
from ..project import MIGRATION_LOCK_WAIT_S, ProjectPaths, target_working_dir_name
from ..store import OpenPhysicsStore
from ..store._internal import new_uid
from ..store.changelog import CascadeMark
from . import bookkeeping, database
from .canonical import (
    anchor_from_json,
    anchor_to_json,
    canonical_json,
    file_unit_id,
    parse_file_unit_id,
)
from .capture import OBSERVED_REVISIONS, workspace_signature
from .diff import WORKSPACE_LABEL, comparable_checkpoint, comparable_workspace
from .families import APPLY_ORDER, SETTINGS_FAMILIES, SHAPE_BY_FAMILY, family_for
from .families.literature_entry import citation_identity, parse_citation_identity
from .families.imported_material import IMPORTS_DIR, SHARE_DIR
from .families.operational_preferences import ROSTER_KEY, apply_settings, settings_leaves
from .families.record_directory import RECORD_BASES, rebind_citations
from .families.research_file import TARGET_STAMP_NAME, WORKING_DIR_KINDS, read_target_stamp
from .origin import (
    OriginStore,
    fsync_directories,
    is_contained_path,
    make_directories,
    make_durable,
    write_durably,
)
from .reconcile import dispositions_for
from .renames import NAME_LIMIT, fit_name, name_length, name_limit, rename_form
from .types import (
    FILES_PER_REPORT,
    NO_PROGRESS,
    CaptureContext,
    ComparableState,
    FileAnchor,
    FileEntry,
    IdentityEvent,
    InstallOperation,
    InstallPlan,
    Materialization,
    OriginDraft,
    Progress,
    ReconciliationPlan,
    ScopeKey,
    UnitDisposition,
    UnitRef,
    report_count,
)

#: Families whose table is append-only: a unit the
#: result drops keeps its row, so the install runs no deletion for it.
APPEND_ONLY_FAMILIES: frozenset[str] = frozenset({"change_event"})


# --- layout ---------------------------------------------------------------

#: The staging area under `.openphysics/sharing/`, shared with Push attempts.
STAGING_DIRNAME = "staging"

#: What one install's staging directory holds.
FILES_DIRNAME = "files"
JOURNAL_NAME = "journal.jsonl"
COMMIT_NAME = "commit.json"
SETTINGS_NAME = "settings.json"

#: The prefix of an install id, and so of its staging directory.
INSTALL_ID_PREFIX = "install"

#: The placement failures a replay step meets when a local file or directory has
#: come to occupy its destination: structural, so retrying cannot succeed.
_UNPLACEABLE: tuple[type[OSError], ...] = (
    FileExistsError,
    NotADirectoryError,
    IsADirectoryError,
)

#: The reasons a destination refuses a replay step that retrying cannot fix:
#: permission denied, a read-only file system, a name too long for it, a file
#: system other than the staging's, a directory to be removed empty that a local
#: file has come to occupy (ruling R44). Any other failure — a full disk, an I/O
#: error — is left to recovery.
_LASTING_ERRNOS: frozenset[int] = frozenset(
    {errno.EACCES, errno.EPERM, errno.EROFS, errno.ENAMETOOLONG, errno.EXDEV, errno.ENOTEMPTY}
)

#: Windows' sharing and lock violations, which Python reports as `EACCES`: a
#: file another program holds open, which clears once the program lets go.
_SHARING_VIOLATIONS: frozenset[int] = frozenset({32, 33})

#: A node's scientific statement: the fields whose change clears the review
#: passes taken over it (design section 9, the substantive-edit fields).
_STATEMENT_FIELDS: tuple[str, ...] = (
    "content",
    "description",
    "variables_introduced",
    "variables_used",
    "assumptions",
)

#: The reason a review pass the install made inapplicable is cleared under.
_STALE_REVIEW_REASON = "sharing install: dependencies changed"

#: The activity keys the commit moves beside a family's published ones: the
#: change log's pulse, the dismissals' own key, and the cluster graph, whose
#: computed edges follow the graph.
_ACTIVITY_REVISIONS: Mapping[str, tuple[str, ...]] = {
    "change_event": ("changes",),
    "presentation_state": ("attention_ack",),
    "node": ("cluster_graph",),
}


def _revisions_by_family() -> dict[str, tuple[str, ...]]:
    """The revisions a family's rows move: every key capture signs that family
    under (sharing.md §"Preview validity"), and its activity keys."""
    keys: dict[str, set[str]] = {}
    for key, families in OBSERVED_REVISIONS.items():
        for name in families:
            keys.setdefault(name, set()).add(key)
    for name, activity in _ACTIVITY_REVISIONS.items():
        keys.setdefault(name, set()).update(activity)
    return {name: tuple(sorted(values)) for name, values in keys.items()}


#: The revisions a family's rows move, bumped once by the commit for every
#: family it wrote or deleted.
_REVISIONS_BY_FAMILY: Mapping[str, tuple[str, ...]] = _revisions_by_family()

#: The families whose deletion a helper of its own does not carry: a node's
#: assessment goes with its node, and a settings or selection family is never a
#: row to delete.
_NO_DELETION_HELPER: frozenset[str] = frozenset(
    {
        "node_assessment",
        "research_context",
        "operational_preferences",
        "presentation_state",
        "workspace_bookkeeping",
    }
)

#: Windows device names a path component may not take, with or without an
#: extension (sharing.md §"Destination filesystem constraints").
_RESERVED_NAMES: frozenset[str] = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{n}" for n in range(1, 10)}
    | {f"LPT{n}" for n in range(1, 10)}
)
_FORBIDDEN_CHARACTERS = frozenset('<>:"|?*\\')

#: The families whose rows the literature projection derives from: an install
#: that writes or deletes one rebuilds the bibliography once its marker clears.
_LITERATURE_FAMILIES: frozenset[str] = frozenset(
    {"literature_entry", "restricted_literature_entry"}
)

#: The family whose rows the guidance file is rendered from: an install that
#: writes or deletes one renders the file before its marker clears.
_GUIDANCE_FAMILY = "guidance_entry"


# --- the install plan -----------------------------------------------------


def build_install_plan(
    operation: InstallOperation,
    origin_id: str,
    materialization: Materialization,
    plan: ReconciliationPlan,
    *,
    scope: Sequence[ScopeKey],
    revisit: bool = False,
    workspace: ComparableState | None = None,
    base: ComparableState | None = None,
    signature: str = "",
    draft: OriginDraft | None = None,
    restored: Sequence[Mapping[str, Any]] = (),
) -> InstallPlan:
    """What the install applies, from a resolved plan and its incoming checkpoint.

    ``signature`` and ``draft`` are the preview's, which the commit reads again
    inside its transaction before it writes a row. A restore is planned as a
    Move Base, and ``restored`` holds the checkpoint's `workspace_bookkeeping`
    units, deserialized, which its commit hands to `restore_drafts`.
    """
    if operation not in ("pull", "move_base", "restore"):
        raise ValidationError(
            f"an install plan is built for a Pull, a Move Base or a restore, not {operation!r}."
        )
    planned = "move_base" if operation == "restore" else operation
    if plan.operation != planned:
        raise ValidationError(f"this plan is a {plan.operation}, not a {planned}.")
    if plan.unresolved:
        raise ValidationError(
            f"{len(plan.unresolved)} choice(s) are unresolved; a plan installs once "
            "every choice is answered."
        )
    checkpoint_id = materialization.checkpoint.checkpoint_id
    incoming = comparable_checkpoint(materialization, scope)
    if incoming.label not in plan.sources:
        raise ValidationError(f"{incoming.label!r} is not a side of this plan.")

    rows: dict[str, list[Mapping[str, Any]]] = {}
    settings: dict[str, dict[str, Any]] = {}
    files: list[FileEntry] = []
    directories: list[str] = []
    for key, payload in plan.writes.items():
        name, _, unit_id = key.partition(":")
        family = family_for(name)
        if name in SETTINGS_FAMILIES:
            settings[name] = _settings_leaves(name, family.deserialize(payload))
        elif family.shape == "unit":
            if family.APPLY is not None:
                rows.setdefault(name, []).append(family.deserialize(payload))
        elif family.shape == "file":
            files.append(
                FileEntry(
                    family=name,
                    anchor=anchor_from_json(payload["anchor"]),
                    path=str(payload["path"]),
                    object_hash=str(payload["object"]),
                )
            )
        else:
            root = str(payload[family.root_field])
            file_object = family.file_root_object(payload)
            if file_object is not None:
                # A root that is one file is that file, at the root's installed
                # path (sharing.md §"The family registry").
                files.append(
                    FileEntry(
                        family=name,
                        anchor=FileAnchor(kind="project"),
                        path=root,
                        object_hash=file_object,
                    )
                )
            else:
                directories.append(root)
                for member, object_hash in payload.get("entries") or ():
                    files.append(
                        FileEntry(
                            family=name,
                            anchor=FileAnchor(kind="project"),
                            path=f"{root}/{member}",
                            object_hash=str(object_hash),
                        )
                    )
            if family.APPLY is not None:
                rows.setdefault(name, []).append(family.deserialize(payload))

    incoming_dispositions = dispositions_for(plan, incoming)
    carried: tuple[UnitDisposition, ...] = ()
    from_old_base: tuple[UnitDisposition, ...] = ()
    old_base: str | None = None
    if operation == "pull":
        recorded = incoming_dispositions
    else:
        if workspace is None:
            raise ValidationError("a Move Base install plan takes the workspace side.")
        carried = dispositions_for(plan, workspace)
        if base is not None:
            if base.checkpoint is None:
                raise ValidationError("a Move Base's base is a materialized checkpoint.")
            from_old_base = dispositions_for(plan, base)
            old_base = base.checkpoint.checkpoint_id
        recorded = tuple(
            unit
            for unit in incoming_dispositions
            if unit.disposition == "rejected" or unit.events
        )

    return InstallPlan(
        operation=operation,
        origin_id=origin_id,
        checkpoint_id=checkpoint_id,
        plan=plan,
        scope=tuple(sorted(set(scope))),  # type: ignore[arg-type]
        revisit=revisit,
        rows={name: tuple(values) for name, values in rows.items()},
        files=tuple(files),
        directories=tuple(sorted(set(directories))),
        deletions=tuple(plan.deletions),
        settings=settings,
        bookkeeping=tuple(recorded),
        carried=carried,
        from_old_base=from_old_base,
        old_base=old_base,
        reviews=_incoming_reviews(plan, incoming),
        stage_content_dirty=plan.stage_content_dirty,
        signature=signature,
        draft=draft,
        restored=tuple(dict(unit) for unit in restored),
    )


def _settings_leaves(name: str, row: Mapping[str, Any]) -> dict[str, Any]:
    if name == "operational_preferences":
        return settings_leaves(row)
    return dict(row)


def _incoming_reviews(
    plan: ReconciliationPlan, incoming: ComparableState
) -> dict[str, dict[str, dict[str, str]]]:
    """The incoming side's dependencies of each node it may supply a review pass for.

    A review pass the incoming side supplies stands only where the result keeps
    the dependencies that side reviewed the node over (sharing.md §"Bulk helpers
    and their order"), so the install carries, per node, that side's dependency
    set with each dependency's statement digest — under the identities the plan
    gave the side's kept-both copies. Each read of the side's nodes is done in
    `database.local_read`, in the materialization's directory.
    """
    label = incoming.label
    fresh = {
        event.source_ref: event.local_ref
        for event in plan.substitutions
        if event.member_family == "node" and event.local_ref
    }
    source_of = {local: source for source, local in fresh.items()}
    node_family = family_for("node")
    cache: dict[str, Mapping[str, Any] | None] = {}

    def read(uid: str) -> Mapping[str, Any] | None:
        if uid not in cache:
            try:
                with database.local_read(incoming.context.paths.root):
                    cache[uid] = node_family.serialize(incoming.context, uid)
            except NotFoundError:
                cache[uid] = None
        return cache[uid]

    reviews: dict[str, dict[str, dict[str, str]]] = {}
    for uid, assessment in plan.assessments.items():
        if assessment.get("review_state") != "local_verified":
            continue
        candidate = (assessment.get("candidates") or {}).get(label)
        if not candidate or not candidate.get("applies"):
            continue
        if candidate.get("review_state") != "local_verified":
            continue
        payload = read(source_of.get(uid, uid))
        if payload is None:
            continue
        dependencies: dict[str, str] = {}
        for dependency in payload.get("dependencies") or ():
            held = read(str(dependency))
            if held is not None:
                dependencies[fresh.get(str(dependency), str(dependency))] = _statement(held)
        reviews[uid] = {label: dependencies}
    return reviews


def _statement(payload: Mapping[str, Any]) -> str:
    """The digest of a node's scientific statement, as its unit publishes it."""
    return hashlib.sha256(
        canonical_json({field: payload.get(field) for field in _STATEMENT_FIELDS})
    ).hexdigest()


# --- staging --------------------------------------------------------------


def stage_install(
    store: OpenPhysicsStore,
    paths: ProjectPaths,
    origin: OriginStore,
    plan: InstallPlan,
    *,
    progress: Progress = NO_PROGRESS,
    _holder_token: str | None = None,
) -> str:
    """Stage an install and take the marker in `staging`; its install id.

    Reports `staging`, counting the files staged of those the plan writes.
    """
    progress.stage("staging")
    if origin.identity().origin_id != plan.origin_id:
        raise ValidationError(
            f"this install is for origin {plan.origin_id}, not {origin.identity().origin_id}."
        )
    bookkeeping.refuse_while_publishing(store, plan.origin_id)
    install_id = new_uid(INSTALL_ID_PREFIX)
    staging = staging_directory(paths, install_id)
    holder_token = _holder_token or uuid4().hex
    store.begin_sharing_install(
        operation=plan.operation,
        origin_id=plan.origin_id,
        checkpoint_id=plan.checkpoint_id,
        holder_token=holder_token,
        staging_dir=_relative(paths, staging),
        journal_path=_relative(paths, staging / JOURNAL_NAME),
    )
    try:
        _stage(store, paths, origin, plan, staging, progress)
    except BaseException:
        _discard(store, staging, holder_token)
        raise
    return install_id


def _stage(
    store: OpenPhysicsStore,
    paths: ProjectPaths,
    origin: OriginStore,
    plan: InstallPlan,
    staging: Path,
    progress: Progress,
) -> None:
    created = list(make_directories(staging / FILES_DIRNAME))
    limit = name_limit(staging)
    insensitive = _case_insensitive(staging)
    context = CaptureContext(store=store, paths=paths, scope=plan.scope)
    plan = _open_round_conflicts(context, plan, limit)
    working_dirs = _planned_working_directories(store, paths, plan, insensitive=insensitive)

    steps: list[dict[str, Any]] = []
    row_deletions: dict[str, list[str]] = {}
    removed_whole = {
        unit.family for unit in plan.deletions if family_for(unit.family).shape == "directory"
    }
    held = _held_roots(store, paths, removed_whole) if removed_whole else {}
    deleted_papers = {
        unit.unit_id for unit in plan.deletions
        if unit.family in ("literature_entry", "restricted_literature_entry")
    }
    for unit in plan.deletions:
        family = family_for(unit.family)
        if family.shape == "file":
            anchor, path = parse_file_unit_id(unit.unit_id)
            if anchor.kind == "paper_dir" and anchor.paper in deleted_papers:
                # A note of a paper the plan deletes lies in that paper's own
                # folder, which the commit removes whole; after the commit its
                # anchor could name another paper carrying the deleted one's
                # identifier, so the step names the path staging resolves.
                relative = _resolve(
                    store, paths, anchor, path, create=False, relative=True,
                    staging=True, working_dirs=working_dirs,
                )
                if relative is not None:
                    steps.append(
                        {"op": "delete", "anchor": {"kind": "project"}, "path": relative.as_posix()}
                    )
                continue
            steps.append({"op": "delete", "anchor": anchor_to_json(anchor), "path": path})
            continue
        if family.shape == "directory":
            root = held.get((unit.family, unit.unit_id))
            if root is not None:
                steps.append(
                    {"op": "delete", "anchor": {"kind": "project"}, "path": root, "tree": True}
                )
        if unit.family in _NO_DELETION_HELPER or getattr(family, "APPLY", None) is None:
            continue
        row_deletions.setdefault(unit.family, []).append(unit.unit_id)

    emptied: list[str] = []
    cleared: list[str] = []
    plan = _destination_constraints(
        store, paths, plan, steps,
        insensitive=insensitive, limit=limit, emptied=emptied, cleared=cleared,
        working_dirs=working_dirs,
    )

    # A root the workspace holds as its unit is cleared before its members land.
    steps.extend(
        {"op": "delete", "anchor": {"kind": "project"}, "path": root, "tree": True}
        for root in cleared
    )
    # A directory the removals above empty, whose place a planned child spelled
    # otherwise takes, goes once nothing is left in it: after the root clears,
    # before any file lands.
    steps.extend(
        {"op": "delete", "anchor": {"kind": "project"}, "path": directory, "empty": True}
        for directory in emptied
    )

    _refuse_unplaceable(
        store, paths, plan, steps, staging, insensitive=insensitive, working_dirs=working_dirs
    )

    # Every root written whole exists as published, one holding no member file
    # among them: it is created before its members land.
    steps.extend(
        {"op": "directory", "anchor": {"kind": "project"}, "path": root}
        for root in plan.directories
    )

    staged_files: list[Path] = []
    total = len(plan.files)
    progress.stage("staging", done=0, total=total)
    for index, entry in enumerate(plan.files):
        payload = origin.read_object(entry.object_hash)
        staged = _staged_location(staging, index)
        staged.write_bytes(payload)
        staged_files.append(staged)
        steps.append(
            {
                "op": "move",
                "from": staged.relative_to(staging).as_posix(),
                "anchor": anchor_to_json(entry.anchor),
                "path": entry.path,
            }
        )
        report_count(progress, "staging", index + 1, total, every=FILES_PER_REPORT)

    make_durable(staged_files)
    fsync_directories(path.parent for path in staged_files)

    for name in APPLY_ORDER:
        if name in plan.settings:
            steps.append({"op": "setting", "family": name})

    written_nodes = sorted(str(row["uid"]) for row in plan.rows.get("node", ()))
    commit = {
        "operation": plan.operation,
        "origin_id": plan.origin_id,
        "checkpoint_id": plan.checkpoint_id,
        "scope": list(plan.scope),
        "revisit": plan.revisit,
        "rows": {name: [dict(row) for row in rows] for name, rows in plan.rows.items()},
        "deletions": {name: sorted(ids) for name, ids in row_deletions.items()},
        "bookkeeping": [_disposition_to_json(unit) for unit in plan.bookkeeping],
        "carried": [_disposition_to_json(unit) for unit in plan.carried],
        "from_old_base": [_disposition_to_json(unit) for unit in plan.from_old_base],
        "old_base": plan.old_base,
        "written_nodes": written_nodes,
        "draft_repair_inputs": sorted({
            event.source_ref for event in plan.plan.removals
            if event.member_family == "node" and event.decision == "kept_flagged"
        }),
        "stale_reviews": _stale_reviews(context, plan),
        "stage_content_dirty": {
            uid: dict(products) for uid, products in plan.stage_content_dirty.items()
        },
        "signature": plan.signature,
        "signature_scope": (
            []
            if plan.draft is None
            else list(comparable_workspace(store, paths, plan.draft.scope).context.scope)
        ),
        "draft": None if plan.draft is None else _draft_json(plan.draft),
        "restored": [dict(unit) for unit in plan.restored],
    }
    write_durably(staging / COMMIT_NAME, json.dumps(commit, sort_keys=True).encode("utf-8"))
    write_durably(
        staging / SETTINGS_NAME,
        json.dumps({name: dict(leaves) for name, leaves in plan.settings.items()}, sort_keys=True).encode(
            "utf-8"
        ),
    )
    _write_journal(staging / JOURNAL_NAME, steps)
    # Each directory staging created is durable in the directory holding it:
    # the install's own directory among them, so a crash never loses it.
    fsync_directories(created)


def _refuse_unplaceable(
    store: OpenPhysicsStore,
    paths: ProjectPaths,
    plan: InstallPlan,
    deletions: Sequence[Mapping[str, Any]],
    staging: Path,
    *,
    insensitive: bool,
    working_dirs: Mapping[tuple[str, int, str], str] | None = None,
) -> None:
    """Refuse, before the commit, a planned path a local file or directory occupies,
    one on another file system than ``staging``, one whose whole path reaches
    the destination's path limit, and one below a file the plan writes.

    A file lands where no component above it is a local file and where no local
    directory stands, the install's own removals aside as the destination
    compares names, and it moves into place by a rename, so the nearest
    directory present on its way lies on the staging's file system. A directory
    root written whole is created where no component above it, and not the root
    itself, is a local file (sharing.md §"Destination filesystem constraints").
    Every path the plan writes, a file's or a root's, is measured before it is
    statted: the bytes of the path the replay hands the system, against
    `os.pathconf`'s `PC_PATH_MAX` where the system reports one. And no path the
    plan writes lies below a file it writes. Diff never calls such a pair a
    conflict — the paths differ — so staging is where it is met; after the
    commit the replay could only refuse it. The refusal says each cause in a
    sentence of its own, with that cause's remedy. ``working_dirs`` is
    `_planned_working_directories`' answer for the plan, read here where the
    caller gives none.
    """
    if working_dirs is None:
        working_dirs = _planned_working_directories(store, paths, plan, insensitive=insensitive)

    def compared(relative: str) -> str:
        return _caseless(relative) if insensitive else relative

    most = _path_limit(paths.root)
    too_long: list[str] = []

    def over_the_limit(relative: str) -> bool:
        """Whether the whole path of ``relative`` reaches the limit, noted if so."""
        if most is None:
            return False
        length = len(os.fsencode(paths.root / relative))
        # OS-TEST(macos): macOS reports a PC_PATH_MAX of 1,024, taken to count
        # the byte that ends the path as Linux's does, so that a path of the
        # limit less one is made and one of the limit is not
        # (os-compat/macos-checklist.md, "A path at the system's limit").
        if length < most:
            return False
        too_long.append(_PATH_TOO_LONG.format(path=relative, length=length, most=most - 1))
        return True

    destinations: list[PurePosixPath] = []
    for entry in plan.files:
        destination = _resolve(
            store, paths, entry.anchor, entry.path, create=False, relative=True,
            staging=True, working_dirs=working_dirs,
        )
        if destination is not None:
            destinations.append(PurePosixPath(destination.as_posix()))
    written: dict[str, str] = {}
    for destination in destinations:
        written.setdefault(compared(destination.as_posix()), destination.as_posix())
    under: list[str] = []

    def below_a_file(relative: str) -> None:
        """Note each file the plan writes above ``relative``."""
        parts = relative.split("/")
        for depth in range(1, len(parts)):
            above = written.get(compared("/".join(parts[:depth])))
            if above is not None:
                under.append(_FILE_UNDER_A_FILE.format(below=relative, above=above))

    removed: set[str] = set()
    for step in deletions:
        target = _resolve(
            store, paths, anchor_from_json(step["anchor"]), str(step["path"]),
            create=False, relative=True, staging=True, working_dirs=working_dirs,
        )
        if target is not None:
            removed.add(compared(target.as_posix()))

    def is_removed(relative: str) -> bool:
        parts = compared(relative).split("/")
        return any("/".join(parts[:depth]) in removed for depth in range(1, len(parts) + 1))

    clashes: list[str] = []
    staging_device = _device(staging)
    devices: dict[Path, int] = {}
    followed = _followed_bases(paths)
    for destination in destinations:
        below_a_file(destination.as_posix())
        if over_the_limit(destination.as_posix()):
            continue
        parts = destination.parts
        for depth in range(1, len(parts)):
            above = "/".join(parts[:depth])
            if _stands_as_file(paths.root / above, above, followed) and not is_removed(above):
                clashes.append(f"{destination.as_posix()}: a local file stands at {above}")
                break
        else:
            occupant = paths.root / destination
            if occupant.is_dir() and not occupant.is_symlink() and not is_removed(
                destination.as_posix()
            ):
                clashes.append(
                    f"{destination.as_posix()}: a local directory stands there"
                )
            elif _nearest_device(paths.root / destination, devices) != staging_device:
                clashes.append(
                    f"{destination.as_posix()}: it lies on another file system than "
                    "the install's staging"
                )
    for root in plan.directories:
        below_a_file(root)
        if over_the_limit(root):
            continue
        parts = PurePosixPath(root).parts
        for depth in range(1, len(parts) + 1):
            above = "/".join(parts[:depth])
            if _stands_as_file(paths.root / above, above, followed) and not is_removed(above):
                clashes.append(f"{root}: a local file stands at {above}")
                break
    sentences: list[str] = []
    if clashes:
        sentences.append(
            "This install cannot place "
            + "; ".join(sorted(set(clashes)))
            + ". Move aside what occupies each path, or decline the unit that "
            "brings it, and apply again."
        )
    if too_long:
        sentences.append(
            "This install cannot place " + "; ".join(sorted(set(too_long))) + ". " + _PATH_TOO_LONG_END
        )
    if under:
        sentences.append(
            "This install cannot place " + "; ".join(sorted(set(under))) + ". " + _FILE_UNDER_A_FILE_END
        )
    if sentences:
        raise PreviewStaleError(" ".join(sentences))


# The refusal of a path too long: its clause for each path.
_PATH_TOO_LONG = "{path}: its whole path is {length} bytes, and this file system takes at most {most}"

# The refusal of a path too long: the sentence's end.
_PATH_TOO_LONG_END = (
    "Move the project to a folder with a shorter path, or decline the unit that brings it, "
    "and apply again."
)

# The refusal of a file under a file: its clause for each pair.
_FILE_UNDER_A_FILE = (
    "{below}: this install also writes a file at {above}, where this path needs a directory"
)

# The refusal of a file under a file: the sentence's end.
_FILE_UNDER_A_FILE_END = "Decline the unit that brings one of the two, and apply again."


def _path_limit(root: Path) -> int | None:
    """The destination's path limit: `os.pathconf`'s `PC_PATH_MAX`, which counts
    the byte that ends the path, where the system reports one."""
    pathconf = getattr(os, "pathconf", None)
    if pathconf is None:
        return None
    try:
        limit = pathconf(root, "PC_PATH_MAX")
    except (OSError, ValueError):
        return None
    return limit if isinstance(limit, int) and limit > 0 else None


def _followed_bases(paths: ProjectPaths) -> frozenset[str]:
    """The project-relative directories the install follows where each is a
    symbolic link to a directory: every family's base and every directory on its
    way, as capture and the backend follow them (sharing.md §"Capture")."""
    bases = (
        paths.write_up_dir,
        paths.user_notes_dir,
        paths.main_agent_dir,
        paths.literature_dir,
        paths.root / IMPORTS_DIR / SHARE_DIR,
        *(paths.root / kind for kind in WORKING_DIR_KINDS),
        *(paths.root / base for base in RECORD_BASES),
    )
    followed: set[str] = set()
    for base in bases:
        parts = base.relative_to(paths.root).parts
        followed.update("/".join(parts[:depth]) for depth in range(1, len(parts) + 1))
    return frozenset(followed)


def _stands_as_file(occupant: Path, relative: str, followed: frozenset[str]) -> bool:
    """Whether what stands at a directory on a planned path's way is a local file
    there: a file, or a symbolic link the install does not follow — one below a
    family's base, or one that does not lead to a directory."""
    if occupant.is_symlink():
        return relative not in followed or not occupant.is_dir()
    return occupant.is_file()


def _device(path: Path) -> int:
    """The file system ``path`` lies on."""
    return os.stat(path).st_dev


def _nearest_device(path: Path, devices: dict[Path, int]) -> int:
    """The file system of the nearest directory present on ``path``'s way."""
    directory = path.parent
    while directory not in devices and not directory.exists() and directory != directory.parent:
        directory = directory.parent
    if directory not in devices:
        devices[directory] = _device(directory)
    return devices[directory]


def _draft_json(draft: OriginDraft) -> Any:
    """An origin draft as JSON values, for the commit to compare."""
    return json.loads(canonical_json(asdict(draft)))


def _open_round_conflicts(
    context: CaptureContext, plan: InstallPlan, limit: int = NAME_LIMIT
) -> InstallPlan:
    """Rename each incoming record directory that would land in a local open round.

    A round still open here has its directory on disk and no report citing it,
    so the workspace captures none there and the plan saw the incoming directory
    as an addition. Written into the open round it would mix two collaborators'
    records, so it is a conflict: the incoming directory takes the deterministic
    rename, the rename is recorded as a substitution, and the incoming reports
    cite the rename, so none of them closes the open round (sharing.md
    §"Installing Pull and Move Base", ruling R26).
    """
    # Every root the plan writes whole is a record directory but the imports',
    # one holding no member file among them.
    imports = {str(row["root"]) for row in plan.rows.get("imported_material", ())}
    incoming_roots = [root for root in plan.directories if root not in imports]
    if not incoming_roots:
        return plan
    captured = {
        directory.path
        for directory in family_for("record_directory").plans(context)
    }
    renames: dict[str, str] = {}
    taken = set(plan.directories)
    for root in incoming_roots:
        # A path the system cannot name is one at which nothing stands; staging
        # refuses it by its length (`_refuse_unplaceable`).
        if root in captured or not os.path.exists(context.paths.root / root):
            continue
        renamed = _renamed_directory(
            context.paths.root, root, plan.checkpoint_id, taken, limit=limit
        )
        renames[root] = renamed
        taken.add(renamed)
    if not renames:
        return plan

    def moved(path: str) -> str:
        for old, new in renames.items():
            if path == old or path.startswith(f"{old}/"):
                return new + path[len(old):]
        return path

    files = tuple(
        replace(entry, path=moved(entry.path)) if entry.family == "record_directory" else entry
        for entry in plan.files
    )
    directories = tuple(sorted(moved(root) for root in plan.directories))
    rows = dict(plan.rows)
    if "communication" in rows:
        rows["communication"] = tuple(
            dict(row, payload_json=rebind_citations(row.get("payload_json") or {}, renames))
            for row in rows["communication"]
        )
    events = {
        UnitRef("record_directory", old): IdentityEvent(
            kind="substitution", member_family="record_directory", source_ref=old, local_ref=new
        )
        for old, new in renames.items()
    }
    return replace(
        plan,
        rows=rows,
        files=files,
        directories=directories,
        bookkeeping=_with_events(plan.bookkeeping, events),
    )


def _renamed_directory(
    root: Path, path: str, checkpoint_id: str, taken: set[str], *, limit: int = NAME_LIMIT
) -> str:
    """`<name>_<c8>`, with `_<n>` from 2 while the name is taken, fitted to the
    destination's ``limit``."""
    counter = 1
    while True:
        candidate = rename_form(
            path, checkpoint_id[:8], counter, whole=True, limit=limit, length=name_length
        )
        if candidate not in taken and not os.path.exists(root / candidate):
            return candidate
        counter += 1


def _with_events(
    units: tuple[UnitDisposition, ...],
    events: Mapping[UnitRef, IdentityEvent | Sequence[IdentityEvent]],
) -> tuple[UnitDisposition, ...]:
    """``units`` with each event added to its unit, retained; a new unit where
    absent. A unit may be given one event or several."""
    by_unit = {unit.unit: unit for unit in units}
    for ref, added in events.items():
        new = (added,) if isinstance(added, IdentityEvent) else tuple(added)
        current = by_unit.get(ref)
        held = () if current is None else current.events
        by_unit[ref] = UnitDisposition(
            unit=ref,
            disposition="retained",
            events=tuple(
                sorted(
                    {*held, *new},
                    key=lambda item: (item.kind, item.member_family, item.source_ref),
                )
            ),
        )
    return tuple(sorted(by_unit.values(), key=lambda unit: (unit.unit.family, unit.unit.unit_id)))


def _destination_constraints(
    store: OpenPhysicsStore,
    paths: ProjectPaths,
    plan: InstallPlan,
    deletions: Sequence[Mapping[str, Any]] = (),
    *,
    insensitive: bool,
    limit: int = NAME_LIMIT,
    emptied: list[str] | None = None,
    cleared: list[str] | None = None,
    working_dirs: Mapping[tuple[str, int, str], str] | None = None,
) -> InstallPlan:
    """Place every path the plan writes as the destination can hold it, recording
    each move (sharing.md §"Destination filesystem constraints").

    One rule decides every directory's incoming children together, in the
    destination's comparison of names — folded where ``insensitive`` — against
    each other, the names placed there, and the entries present there that the
    install keeps, its own ``deletions`` and the roots it clears aside. A child
    that can hold its own name keeps it: among equals, one an entry present
    there spells alike, or else the first in path order. A projected name or a
    rename candidate takes the first name of its form that no incoming child
    owns, nothing placed there holds, and no kept entry is. Import roots and
    record directories are children like any other. A name no projection fits
    refuses the install, naming the path. The directories the install empties
    that a child spelled otherwise takes the place of are added to ``emptied``,
    for the replay to remove once empty. A `working_dir` anchor with no stamped
    directory here is placed in the one ``working_dirs`` plans for it, which
    `_planned_working_directories` answers where it is not given.
    """
    if working_dirs is None:
        working_dirs = _planned_working_directories(store, paths, plan, insensitive=insensitive)
    placement = _Placement(
        store, paths, plan, deletions,
        c8=plan.checkpoint_id[:8], limit=limit, windows=os.name == "nt",
        insensitive=insensitive, working_dirs=working_dirs,
    )
    placement.place()
    if placement.unrepresentable:
        raise PreviewStaleError(
            "This install cannot place "
            + ", ".join(sorted(set(placement.unrepresentable)))
            + ": the name is too long for this file system, even shortened. "
            "Decline the units that bring these files, and apply again."
        )
    if emptied is not None:
        emptied.extend(sorted(placement.emptied))
    if cleared is not None:
        cleared.extend(sorted(placement.removed.roots_cleared()))
    return placement.applied()


@dataclass(frozen=True)
class _Root:
    """A unit written whole: an import root, or a record directory."""

    path: str
    family: str
    #: The identity its record's events name: an import's id, or the path a
    #: record directory's recorded rename took it from.
    identity: str
    whole: bool
    #: The unit the plan writes there, as the workspace identifies it.
    unit: str


class _Placement:
    """Places the paths an install writes, one directory's children at a time.

    A node is an anchor with the components of a path as the plan names them;
    each is placed once, so every path below a node follows the name it takes.
    """

    def __init__(
        self,
        store: OpenPhysicsStore,
        paths: ProjectPaths,
        plan: InstallPlan,
        deletions: Sequence[Mapping[str, Any]],
        *,
        c8: str,
        limit: int,
        windows: bool,
        insensitive: bool,
        working_dirs: Mapping[tuple[str, int, str], str],
    ) -> None:
        self.store = store
        self.paths = paths
        self.plan = plan
        self.working_dirs = working_dirs
        self.c8 = c8
        self.limit = limit
        self.windows = windows
        self.insensitive = insensitive
        self.project = _anchor_key(FileAnchor(kind="project"))
        self.roots = _roots(plan)
        self.own_roots = (
            _own_roots(
                _held_roots(store, paths, {root.family for root in self.roots.values()}),
                self.roots,
            )
            if self.roots
            else frozenset()
        )
        self.removed = _Removed(
            store, paths, plan, deletions, self.own_roots,
            insensitive=insensitive, working_dirs=working_dirs,
        )
        #: (anchor, components) -> the names of the node's incoming children.
        self.children: dict[tuple[str, tuple[str, ...]], set[str]] = {}
        #: The nodes the directory a family reads from, or a directory above it,
        #: keeps under its fixed spelling.
        self.fixed: dict[tuple[str, tuple[str, ...]], bool] = {}
        #: Each file entry's anchor and components, in the plan's order.
        self.entries: list[tuple[str, tuple[str, ...]]] = []
        self.anchors: dict[str, FileEntry] = {}
        #: (anchor, components) -> the components it is placed at.
        self.placed: dict[tuple[str, tuple[str, ...]], tuple[str, ...]] = {}
        self.unrepresentable: list[str] = []
        self.emptied: set[str] = set()
        self.emptied_compared: set[str] = set()
        self.listings: dict[Path, dict[str, list[str]]] = {}
        self.bases: dict[str, Path | None] = {}
        #: The file units the workspace holds that the plan's alignment moved, by
        #: anchor and local components; and where each published directory above
        #: them sits here.
        self.held_members: set[tuple[str, tuple[str, ...]]] = set()
        self.held_directories = self._held_directories()
        walked = _walked_bases(paths)
        for entry in plan.files:
            key = _anchor_key(entry.anchor)
            parts = self._where_held(key, entry, tuple(entry.path.split("/")))
            self.entries.append((key, parts))
            self.anchors.setdefault(key, entry)
            self._add(key, parts, _fixed_components(entry, self.roots, walked))
        for root in self.roots:
            parts = tuple(root.split("/"))
            self._add(self.project, parts, len(parts) - 1)

    def _held_directories(self) -> dict[tuple[str, tuple[str, ...]], tuple[str, ...]]:
        """Where each published directory sits here, by anchor and published
        components: where the members the workspace holds of it sit, as the
        plan's substitutions record them, the first in path order where they
        sit in several."""
        sitting: dict[tuple[str, tuple[str, ...]], set[tuple[str, ...]]] = {}
        for event in self.plan.plan.substitutions:
            if not event.local_ref or SHAPE_BY_FAMILY.get(event.member_family) != "file":
                continue
            anchor, published = parse_file_unit_id(event.source_ref)
            local_anchor, local = parse_file_unit_id(event.local_ref)
            source, held = tuple(published.split("/")), tuple(local.split("/"))
            if local_anchor != anchor or len(source) != len(held):
                continue
            key = _anchor_key(anchor)
            if not self._present_as_spelled(key, anchor, held):
                continue
            self.held_members.add((key, held))
            for depth in range(1, len(source)):
                sitting.setdefault((key, source[:depth]), set()).add(held[:depth])
        return {directory: min(places) for directory, places in sitting.items()}

    def _where_held(
        self, key: str, entry: FileEntry, parts: tuple[str, ...]
    ) -> tuple[str, ...]:
        """``parts`` below the directory the workspace holds its published
        directory's members in: the longest such directory above it. A path the
        plan names as the workspace holds it stays as it is."""
        if SHAPE_BY_FAMILY.get(entry.family) == "directory" or (key, parts) in self.held_members:
            return parts
        for depth in range(len(parts) - 1, 0, -1):
            place = self.held_directories.get((key, parts[:depth]))
            if place is None:
                continue
            if place == parts[:depth] or self._present_as_spelled(key, entry.anchor, parts):
                return parts
            return (*place, *parts[depth:])
        return parts

    def _present_as_spelled(self, key: str, anchor: FileAnchor, parts: tuple[str, ...]) -> bool:
        """Whether an entry is present at ``parts`` below its anchor, every
        component spelled as the directory holding it spells it."""
        directory = self._base(key, anchor)
        for name in parts:
            if directory is None or name not in self._listing(directory).get(
                self._compared(name), ()
            ):
                return False
            directory = directory / name
        return True

    def _add(self, key: str, parts: tuple[str, ...], fixed: int) -> None:
        for depth, name in enumerate(parts):
            self.children.setdefault((key, parts[:depth]), set()).add(name)
            node = (key, parts[: depth + 1])
            self.fixed[node] = self.fixed.get(node, True) and depth < fixed

    # --- deciding ------------------------------------------------------------

    def place(self) -> None:
        """Decide every node, a directory's children together, from the top."""
        pending = [(key, (), ()) for key in sorted({key for key, parts in self.children if not parts})]
        while pending:
            key, prefix, parent = pending.pop()
            for name, placed in self._decide(key, prefix, parent).items():
                node = (key, (*prefix, name))
                self.placed[node] = placed
                if node in self.children:
                    pending.append((key, node[1], placed))

    def _decide(
        self, key: str, prefix: tuple[str, ...], parent: tuple[str, ...]
    ) -> dict[str, tuple[str, ...]]:
        """Where each incoming child of one directory lands."""
        names = sorted(self.children[(key, prefix)])
        directory = self._directory(key, parent)
        reserved = {self._compared(name) for name in names}
        taken: set[str] = set()
        decided: dict[str, str] = {}
        later: list[tuple[str, str, bool]] = []
        # Of children that are the same name, one an entry present there spells
        # alike is decided first; the rest follow in path order.
        for name in sorted(names, key=lambda name: not self._present_alike(directory, name)):
            node = (key, (*prefix, name))
            own = _projected_component(
                name, self.c8, windows=self.windows, whole=self._is_directory(node),
                limit=self.limit,
            )
            if self.fixed[node]:
                decided[name] = own
            elif own != name:
                later.append((name, own, True))
                continue
            elif (
                self._compared(name) in taken
                or self._held_otherwise(directory, name)
                or (self._root_elsewhere(node) and self._held(directory, name))
            ):
                later.append((name, name, False))
                continue
            else:
                decided[name] = name
            taken.add(self._compared(decided[name]))
        for name, start, projected in sorted(later):
            whole = self._is_directory((key, (*prefix, name)))
            counter = 0 if projected else 1
            while True:
                candidate = start if counter == 0 else rename_form(
                    start, self.c8, counter, whole=whole, limit=self.limit, length=name_length
                )
                compared = self._compared(candidate)
                if compared not in taken and compared not in reserved and not self._held(
                    directory, candidate
                ):
                    break
                counter += 1
            decided[name] = candidate
            taken.add(compared)
        result: dict[str, tuple[str, ...]] = {}
        for name in names:
            if name_length(decided[name]) > self.limit:
                self.unrepresentable.append("/".join((*prefix, name)))
                continue
            self._note_emptied(directory, decided[name])
            result[name] = (*parent, decided[name])
        return result

    def _root_elsewhere(self, node: tuple[str, tuple[str, ...]]) -> bool:
        """Whether ``node`` is a root the workspace does not hold there as the
        unit the plan writes: an entry present at its name is another's."""
        if node[0] != self.project:
            return False
        path = "/".join(node[1])
        return path in self.roots and path not in self.own_roots

    def _is_directory(self, node: tuple[str, tuple[str, ...]]) -> bool:
        if node in self.children:
            return True
        root = self.roots.get("/".join(node[1])) if node[0] == self.project else None
        return root is not None and root.whole

    def _compared(self, name: str) -> str:
        """A name as the destination compares it."""
        return _caseless(name) if self.insensitive else name

    # --- what is present ------------------------------------------------------

    def _kept(self, directory: Path | None, name: str) -> list[str]:
        """The entries present in ``directory`` the install keeps that are the
        same name as ``name``, each as the directory spells it."""
        if directory is None:
            return []
        return [
            present
            for present in self._listing(directory).get(self._compared(name), ())
            if not self.removed.gone(directory / present)
        ]

    def _held_otherwise(self, directory: Path | None, name: str) -> bool:
        """Whether an entry the install keeps is ``name`` spelled otherwise."""
        return self.insensitive and any(present != name for present in self._kept(directory, name))

    def _held(self, directory: Path | None, name: str) -> bool:
        """Whether an entry the install keeps is ``name``, spelled alike or not."""
        return bool(self._kept(directory, name))

    def _present_alike(self, directory: Path | None, name: str) -> bool:
        """Whether an entry present in ``directory``, kept or not, spells ``name``
        alike. Only a folding destination has children that are the same name
        spelled otherwise, so only there is it asked."""
        return (
            self.insensitive
            and directory is not None
            and name in self._listing(directory).get(self._compared(name), ())
        )

    def _note_emptied(self, directory: Path | None, name: str) -> None:
        """Record each directory the install empties whose place ``name``,
        spelled otherwise, takes. One a root clear removes goes with the root,
        and one inside a directory already recorded goes with that directory."""
        if directory is None or not self.insensitive:
            return
        for present in self._listing(directory).get(self._compared(name), ()):
            path = directory / present
            if present == name or self.removed.covers(path) or not self.removed.empties(path):
                continue
            relative = _relative(self.paths, path)
            parts = self._compared(relative).split("/")
            if any("/".join(parts[:depth]) in self.emptied_compared for depth in range(1, len(parts))):
                continue
            self.emptied.add(relative)
            self.emptied_compared.add(self._compared(relative))

    def _listing(self, directory: Path) -> dict[str, list[str]]:
        """The entries present in ``directory``, by compared name, as it spells them."""
        if directory not in self.listings:
            names = _readable_names(self.paths, directory)
            index: dict[str, list[str]] = {}
            for present in sorted(names):
                index.setdefault(self._compared(present), []).append(present)
            self.listings[directory] = index
        return self.listings[directory]

    def _directory(self, key: str, parent: tuple[str, ...]) -> Path | None:
        """Where a placed directory lies here, where its anchor resolves."""
        entry = self.anchors.get(key)
        anchor = entry.anchor if entry is not None else FileAnchor(kind="project")
        base = self._base(key, anchor)
        return None if base is None else base.joinpath(*parent)

    def _base(self, key: str, anchor: FileAnchor) -> Path | None:
        """The directory ``anchor`` resolves to here, `None` where it does not."""
        if key not in self.bases:
            base: Path | None = self.paths.root
            if key != self.project:
                probe = _resolve(
                    self.store, self.paths, anchor, "probe", create=False,
                    staging=True, working_dirs=self.working_dirs,
                )
                base = None if probe is None else probe.parent
            self.bases[key] = base
        return self.bases[key]

    # --- the placed plan ------------------------------------------------------

    def applied(self) -> InstallPlan:
        """The plan at its placed paths, each move recorded once against its unit."""
        plan = self.plan
        moves: dict[str, str] = {}
        for root in self.roots:
            placed = "/".join(self.placed[(self.project, tuple(root.split("/")))])
            if placed != root:
                moves[root] = placed
        events: dict[UnitRef, list[IdentityEvent]] = {}
        files: list[FileEntry] = []
        for entry, node in zip(plan.files, self.entries):
            placed = "/".join(self.placed[node])
            files.append(entry if placed == entry.path else replace(entry, path=placed))
            root = self._root_of(entry, node)
            if root is None:
                if placed == entry.path:
                    continue
                unit = _covering_unit(entry, {})
            else:
                if entry.path == root.path:
                    continue
                inside = entry.path[len(root.path) + 1:]
                if placed[len(moves.get(root.path, root.path)) + 1:] == inside:
                    continue
                unit = UnitRef(root.family, root.identity)
            events.setdefault(unit, []).append(
                IdentityEvent(
                    kind="substitution",
                    member_family=entry.family,
                    source_ref=file_unit_id(entry.anchor, entry.path),
                    local_ref=file_unit_id(entry.anchor, placed),
                )
            )
        bookkeeping_units = _with_events(plan.bookkeeping, events)
        for old, new in moves.items():
            bookkeeping_units = _root_moved(bookkeeping_units, self.roots[old], new)
        rows = dict(plan.rows)
        if "imported_material" in rows:
            rows["imported_material"] = tuple(
                dict(row, root=moves[str(row["root"])]) if str(row["root"]) in moves else row
                for row in rows["imported_material"]
            )
        records = {
            old: new
            for old, new in moves.items()
            if self.roots[old].family == "record_directory"
        }
        if records and "communication" in rows:
            rows["communication"] = tuple(
                dict(row, payload_json=rebind_citations(row.get("payload_json") or {}, records))
                for row in rows["communication"]
            )
        return replace(
            plan,
            rows=rows,
            files=tuple(files),
            directories=tuple(sorted(moves.get(root, root) for root in plan.directories)),
            bookkeeping=bookkeeping_units,
        )

    def _root_of(self, entry: FileEntry, node: tuple[str, tuple[str, ...]]) -> _Root | None:
        """The innermost root holding a directory family's entry."""
        if node[0] != self.project or SHAPE_BY_FAMILY.get(entry.family) != "directory":
            return None
        parts = node[1]
        for depth in range(len(parts), 0, -1):
            root = self.roots.get("/".join(parts[:depth]))
            if root is not None:
                return root
        return None


def _roots(plan: InstallPlan) -> dict[str, _Root]:
    """The units the plan writes whole, by the root it names: each import, and
    each record directory."""
    family = family_for("imported_material")
    roots: dict[str, _Root] = {}
    for row in plan.rows.get("imported_material", ()):
        root = str(row["root"])
        roots[root] = _Root(
            path=root, family="imported_material", identity=str(row["import_id"]),
            whole=not family.root_is_file(row), unit=str(row["import_id"]),
        )
    for directory in plan.directories:
        if directory not in roots:
            roots[directory] = _Root(
                path=directory, family="record_directory",
                identity=_recorded_identity(plan.bookkeeping, directory), whole=True,
                unit=directory,
            )
    return roots


def _held_roots(
    store: OpenPhysicsStore, paths: ProjectPaths, families: Iterable[str]
) -> dict[tuple[str, str], str]:
    """Where the workspace holds each unit of the directory ``families``, by
    family and unit id: the units capture reads, from every manifest or record
    the family reads its roots from."""
    context = CaptureContext(store=store, paths=paths)
    return {
        (plan.family, plan.unit_id): plan.path
        for name in sorted(set(families))
        for plan in family_for(name).plans(context)
    }


def _own_roots(
    held: Mapping[tuple[str, str], str], roots: Mapping[str, _Root]
) -> frozenset[str]:
    """The roots the workspace holds, in ``held``, as the unit the plan writes
    there."""
    return frozenset(
        root.path for root in roots.values() if held.get((root.family, root.unit)) == root.path
    )


def _recorded_identity(units: Sequence[UnitDisposition], directory: str) -> str:
    """The record directory's identity: the path a rename already recorded took
    it from, its own path otherwise."""
    for disposition in units:
        for event in disposition.events:
            if (
                event.kind == "substitution"
                and event.member_family == "record_directory"
                and event.local_ref == directory
            ):
                return event.source_ref
    return directory


class _Removed:
    """What this install removes before any file lands, as the destination
    compares names: its deletions, the roots it clears to write whole, and a
    directory whose every file those remove. Read the first time it is asked."""

    def __init__(
        self,
        store: OpenPhysicsStore,
        paths: ProjectPaths,
        plan: InstallPlan,
        deletions: Sequence[Mapping[str, Any]],
        own_roots: frozenset[str],
        *,
        insensitive: bool,
        working_dirs: Mapping[tuple[str, int, str], str],
    ) -> None:
        self.store = store
        self.paths = paths
        self.plan = plan
        self.deletions = deletions
        self.own_roots = own_roots
        self.insensitive = insensitive
        self.working_dirs = working_dirs
        self.read = False
        self.files: set[str] = set()
        self.trees: set[str] = set()
        #: The roots the install clears to write whole, as the plan names them.
        self.cleared: list[str] = []
        self.emptied: dict[Path, bool] = {}

    def _compared(self, relative: str) -> str:
        return _caseless(relative) if self.insensitive else relative

    def _read(self) -> None:
        if self.read:
            return
        self.read = True
        for step in self.deletions:
            target = _resolve(
                self.store, self.paths, anchor_from_json(step["anchor"]), str(step["path"]),
                create=False, relative=True, staging=True, working_dirs=self.working_dirs,
            )
            if target is not None:
                (self.trees if step.get("tree") else self.files).add(
                    self._compared(target.as_posix())
                )
        for root in self.plan.directories:
            # A root is cleared only where the workspace holds its unit there, in
            # a local directory spelled as the root: one the root folds onto, or
            # one no unit holds, is another's and stays.
            if root not in self.own_roots:
                continue
            pure = PurePosixPath(root)
            if pure.name in _readable_names(self.paths, self.paths.root.joinpath(*pure.parent.parts)):
                if (self.paths.root / root).is_dir():
                    self.trees.add(self._compared(root))
                    self.cleared.append(root)

    def roots_cleared(self) -> list[str]:
        """The roots the install clears to write whole, as the plan names them."""
        self._read()
        return list(self.cleared)

    def covers(self, path: Path) -> bool:
        """Whether a deletion or a root clear removes ``path``."""
        self._read()
        relative = self._compared(path.relative_to(self.paths.root).as_posix())
        if relative in self.files:
            return True
        parts = relative.split("/")
        return any("/".join(parts[:depth]) in self.trees for depth in range(1, len(parts) + 1))

    def gone(self, path: Path) -> bool:
        """Whether the install removes ``path`` before any file lands."""
        return self.covers(path) or self.empties(path)

    def empties(self, directory: Path) -> bool:
        """Whether ``directory`` holds files and the install removes every one."""
        if directory not in self.emptied:
            try:
                emptied = (
                    directory.is_dir()
                    and not directory.is_symlink()
                    and self._all_removed(directory) is True
                )
            except PermissionError:
                # What cannot be read cannot be shown to be emptied: it stays.
                emptied = False
            self.emptied[directory] = emptied
        return self.emptied[directory]

    def _all_removed(self, directory: Path) -> bool | None:
        """`True` where every file below ``directory`` is removed, `False` where
        one is not, `None` where it holds no file at all."""
        found: bool | None = None
        for entry in directory.iterdir():
            if entry.is_dir() and not entry.is_symlink():
                below = self._all_removed(entry)
                if below is False:
                    return False
                found = found or below
            elif not self.covers(entry):
                return False
            else:
                found = True
        return found


def _root_moved(
    units: tuple[UnitDisposition, ...], root: _Root, new: str
) -> tuple[UnitDisposition, ...]:
    """``units`` recording ``root`` placed at ``new``, once, in its own record.

    The root's own record is its unit's disposition, and for an import the one
    whose substitution gave the import its identity. Where that record already
    names the root's current path as where a rename took it, the rename names
    ``new`` instead, so one substitution runs from the path published to the
    path placed; otherwise the root's unit gains the move.
    """
    own = UnitRef(root.family, root.identity)

    def owns(disposition: UnitDisposition) -> bool:
        if disposition.unit == own:
            return True
        return root.family == "imported_material" and any(
            event.kind == "substitution"
            and event.member_family == "imported_material"
            and event.local_ref == root.identity
            for event in disposition.events
        )

    rewritten = False
    updated: list[UnitDisposition] = []
    for disposition in units:
        if owns(disposition):
            events = tuple(
                replace(event, local_ref=new)
                if event.kind == "substitution"
                and event.member_family == root.family
                and event.local_ref == root.path
                else event
                for event in disposition.events
            )
            if events != disposition.events:
                rewritten = True
                disposition = replace(disposition, events=events)
        updated.append(disposition)
    if rewritten:
        return tuple(updated)
    return _with_events(
        tuple(updated),
        {
            own: IdentityEvent(
                kind="substitution", member_family=root.family, source_ref=root.path, local_ref=new
            )
        },
    )


def _anchor_key(anchor: FileAnchor) -> str:
    """An anchor as one comparable string."""
    return canonical_json(anchor_to_json(anchor)).decode("utf-8")


def _walked_bases(paths: ProjectPaths) -> tuple[tuple[str, ...], ...]:
    """The project directories a `project`-anchored file family walks, as components."""
    return tuple(
        tuple(directory.relative_to(paths.root).parts)
        for directory in (paths.write_up_dir, paths.user_notes_dir, paths.main_agent_dir)
    )


def _fixed_components(
    entry: FileEntry, roots: Mapping[str, _Root], bases: Sequence[tuple[str, ...]]
) -> int:
    """How many leading components of an entry's path its family reads under
    their fixed spelling, so a fold there is the same directory.

    Every component under an anchor's own directory is compared; under a
    `project` anchor a root is compared, with its members, and the directories
    above it are fixed; so are the directory a file family walks and those above
    it, and a file outside those is the file its fixed name reads.
    """
    if entry.anchor.kind != "project":
        return 0
    parts = entry.path.split("/")
    if SHAPE_BY_FAMILY.get(entry.family) == "directory":
        for depth in range(len(parts), 0, -1):
            if "/".join(parts[:depth]) in roots:
                return depth - 1
        return 0
    for base in bases:
        if len(parts) > len(base) and tuple(parts[: len(base)]) == base:
            return len(base)
    return len(parts)


def _caseless(name: str) -> str:
    """``name`` as a case-insensitive destination compares it: its canonical
    caseless form, which folds case and Unicode normalization alike (sharing.md
    §"Destination filesystem constraints")."""
    return unicodedata.normalize("NFD", unicodedata.normalize("NFD", name).casefold())


def _case_insensitive(staging: Path) -> bool:
    """Whether the destination folds case: write one name, look for its flip."""
    probe = staging / "case-probe"
    probe.write_text("", encoding="utf-8")
    try:
        return (staging / "CASE-PROBE").exists()
    finally:
        probe.unlink(missing_ok=True)


def _projected_path(
    path: str, c8: str, *, windows: bool, whole: bool = False, limit: int = NAME_LIMIT
) -> str:
    """``path`` with each component projected; the last one is a directory
    renamed whole where ``whole`` says so."""
    parts = path.split("/")
    return "/".join(
        _projected_component(
            component, c8, windows=windows, whole=whole or depth < len(parts) - 1, limit=limit
        )
        for depth, component in enumerate(parts)
    )


def _projected_component(
    name: str, c8: str, *, windows: bool, whole: bool, limit: int = NAME_LIMIT
) -> str:
    """One path component as the destination can hold it.

    Where the destination is Windows, each forbidden character becomes `_`, a
    trailing `.` or space is dropped, and then a reserved name takes `_<c8>`
    after its first dot-separated segment while another name that lost a
    trailing character takes the rename form. A component over the name limit
    takes `_<c8>` with its stem shortened to fit; one that cannot fit comes back
    over the limit (sharing.md §"Destination filesystem constraints").
    """
    if windows:
        cleaned = "".join(
            "_" if character in _FORBIDDEN_CHARACTERS or ord(character) < 32 else character
            for character in name
        )
        stripped = cleaned.rstrip(". ") or "_"
        first, dot, rest = stripped.partition(".")
        if first.upper() in _RESERVED_NAMES:
            name = fit_name(first, f"_{c8}{dot}{rest}", limit, length=name_length)
        elif stripped != cleaned:
            name = rename_form(stripped, c8, whole=whole, limit=limit, length=name_length)
        else:
            name = cleaned
    if name_length(name) > limit:
        name = rename_form(name, c8, whole=whole, limit=limit, length=name_length)
    return name


def _readable_names(paths: ProjectPaths, directory: Path) -> frozenset[str]:
    """The entries present in ``directory``; one the placement cannot list
    refuses the install, naming it."""
    try:
        return _present_names(directory)
    except PermissionError as exc:
        raise PreviewStaleError(
            f"This install cannot read {_relative(paths, directory)} to place files "
            f"in it: {exc.strerror or exc}. Make it readable, or decline the units "
            "that bring files there, and apply again."
        ) from exc


def _present_names(directory: Path) -> frozenset[str]:
    """The entries present in ``directory``, as it spells them.

    Nothing is present in a directory that is absent, in a path that is no
    directory, and in a directory whose own path the system cannot name
    (`ENAMETOOLONG`): staging then refuses a path below it by its length
    (`_refuse_unplaceable`). Any other failure to list it is raised.
    """
    try:
        return frozenset(entry.name for entry in directory.iterdir())
    except (FileNotFoundError, NotADirectoryError):
        return frozenset()
    except OSError as exc:
        if exc.errno == errno.ENAMETOOLONG:
            return frozenset()
        raise


def _covering_unit(entry: FileEntry, roots: Mapping[str, UnitRef]) -> UnitRef:
    """The contribution unit a file's substitution is recorded inside."""
    if SHAPE_BY_FAMILY.get(entry.family) == "directory":
        for root, unit in roots.items():
            if entry.path.startswith(f"{root}/"):
                return unit
    if entry.anchor.kind == "working_dir":
        return UnitRef("goal", str(entry.anchor.target))
    if entry.anchor.kind == "paper_dir":
        family = "restricted_literature_entry" if entry.family.startswith("restricted") else "literature_entry"
        return UnitRef(family, str(entry.anchor.paper))
    return UnitRef(entry.family, file_unit_id(entry.anchor, entry.path))


def _stale_reviews(context: CaptureContext, plan: InstallPlan) -> list[str]:
    """The review passes the install's result would carry over dependencies not reviewed.

    A pass stands where a side the plan could take it from — the workspace for a
    pass it keeps, an incoming side the plan names as a candidate — held the node
    over the dependencies the result gives it, each with the result's statement.
    """
    node_family = family_for("node")
    assessment_family = family_for("node_assessment")
    store = context.store
    with store.read_transaction() as connection:
        reading = replace(context, connection=connection)
        workspace = {uid: node_family.serialize(reading, uid) for uid in node_family.unit_ids(reading)}
        reviews = {
            uid: assessment_family.serialize(reading, uid).get("review_state")
            for uid in workspace
        }
    deleted = {unit.unit_id for unit in plan.deletions if unit.family == "node"}
    result = {uid: payload for uid, payload in workspace.items() if uid not in deleted}
    for key, payload in plan.plan.writes.items():
        name, _, unit_id = key.partition(":")
        if name == "node":
            result[unit_id] = payload
        elif name == "node_assessment":
            reviews[unit_id] = payload.get("review_state")

    def dependency_map(nodes: Mapping[str, Mapping[str, Any]], uid: str) -> dict[str, str] | None:
        payload = nodes.get(uid)
        if payload is None:
            return None
        return {
            str(dependency): _statement(nodes[str(dependency)])
            for dependency in payload.get("dependencies") or ()
            if str(dependency) in nodes
        }

    stale: list[str] = []
    for uid in sorted(result):
        if reviews.get(uid) != "local_verified":
            continue
        standing = dependency_map(result, uid)
        assessment = plan.plan.assessments.get(uid)
        if assessment is None:
            candidates = [WORKSPACE_LABEL]
        else:
            candidates = [
                label
                for label, candidate in (assessment.get("candidates") or {}).items()
                if candidate.get("review_state") == "local_verified" and candidate.get("applies")
            ]
        bases: list[dict[str, str] | None] = []
        for label in candidates:
            if label == WORKSPACE_LABEL:
                bases.append(dependency_map(workspace, uid))
            else:
                bases.append((plan.reviews.get(uid) or {}).get(label))
        if not any(base is not None and base == standing for base in bases):
            stale.append(uid)
    return stale


def _staged_location(staging: Path, index: int) -> Path:
    """Where a file waits in staging: `files/<n>`, ``index`` its number among the
    plan's files. The name says nothing of where the file lands, which its
    journal step names by anchor and path, so no destination is too long to
    stage, and `files/` holds no directory."""
    return staging / FILES_DIRNAME / str(index)


# --- committing -----------------------------------------------------------


def commit_install(
    store: OpenPhysicsStore,
    paths: ProjectPaths,
    install_id: str,
    *,
    progress: Progress = NO_PROGRESS,
) -> None:
    """The durable decision: every row, the derived state and the draft, in one transaction.

    Reports `committing`.
    """
    marker, staging = _held_marker(store, paths, install_id)
    if marker["phase"] != "staging":
        raise ConflictError(f"install {install_id} is in its {marker['phase']} phase, not staging.")
    holder_token = str(marker["holder_token"])
    try:
        commit = json.loads((staging / COMMIT_NAME).read_text(encoding="utf-8"))
        steps = _read_journal(staging / JOURNAL_NAME)[0]
        progress.stage("committing")
        store.set_sharing_install_phase("committing", holder_token=holder_token)
        with store.atomic_write_batch() as conn:
            _refuse_moved_inputs(store, paths, commit)
            input_uids = set(commit["deletions"].get("node", ())) | set(
                commit.get("draft_repair_inputs", ())
            )
            before_drafts = store.shared_draft_dependencies_before_removal(conn, input_uids)
            touched, folders, renames, deletion_cascades = _apply_rows(store, commit)
            if store.finish_shared_draft_dependency_repairs(
                conn, before_drafts, input_uids=input_uids, deletion_cascades=deletion_cascades,
                written_nodes=set(commit["written_nodes"]),
                written_stages={row["uid"] for row in commit["rows"].get("stage", ())},
            ):
                touched.add("stage")
            _refuse_occupied_projections(paths, renames)
            store.apply_shared_derived_state(
                stale_reviews=commit["stale_reviews"],
                written=commit["written_nodes"],
                reason=_STALE_REVIEW_REASON,
            )
            store.apply_shared_stage_freshness(commit.get("stage_content_dirty", {}))
            _record_bookkeeping(store, commit)
            revisions = sorted({key for name in touched for key in _REVISIONS_BY_FAMILY.get(name, ())})
            if revisions:
                store.bump_revisions(revisions, actor="human")
            if renames or folders:
                _write_journal(
                    staging / JOURNAL_NAME,
                    [
                        *(
                            {
                                "op": "move",
                                "projection": True,
                                "from": f"literature/{rename['old_folder']}",
                                "to": f"literature/{rename['new_folder']}",
                            }
                            for rename in renames
                        ),
                        *(
                            {"op": "delete", "anchor": {"kind": "project"}, "path": f"literature/{folder}", "tree": True}
                            for folder in folders
                        ),
                        *(_step_body(step) for step in steps),
                    ],
                )
            store.set_sharing_install_phase("finishing", holder_token=holder_token)
    except BaseException:
        _discard(store, staging, holder_token)
        raise


def _refuse_moved_inputs(
    store: OpenPhysicsStore, paths: ProjectPaths, commit: Mapping[str, Any]
) -> None:
    """Read the preview's inputs again inside the commit, before any row.

    Every other store writer is held off by the marker from here on, so what
    this reads is what the install replaces: a local edit made while the install
    staged or waited moves the signature or the draft, and the install refuses
    rather than overwrite it (sharing.md §"Preview validity").
    """
    if not commit.get("signature"):
        return
    if workspace_signature(store, paths, commit["signature_scope"]) != commit["signature"]:
        raise PreviewStaleError(
            "The workspace changed while this install was being prepared; the "
            "preview has been prepared again over the current workspace. Review "
            "it, and apply again."
        )
    current = _draft_json(bookkeeping.read_draft(store, str(commit["origin_id"])))
    if current != commit["draft"]:
        raise PreviewStaleError(
            "The origin draft changed while this install was being prepared; the "
            "preview has been prepared again over the current draft. Review it, "
            "and apply again."
        )


def _refuse_occupied_projections(
    paths: ProjectPaths, renames: Sequence[Mapping[str, str]]
) -> None:
    """Refuse, inside the commit, a projection rename onto an occupied folder.

    The literature helper allocates a folder unique among the catalog's rows,
    and learns only in this transaction which folders an identifier merge
    renames. A leftover local directory or file under the new name would stop
    the catalog's own move in `finishing`, after the durable decision, so the
    install refuses here instead (sharing.md §"Bulk helpers and their order").
    """
    occupied = sorted(
        f"literature/{rename['new_folder']}"
        for rename in renames
        if (paths.literature_dir / rename["new_folder"]).exists()
        or (paths.literature_dir / rename["new_folder"]).is_symlink()
    )
    if occupied:
        raise PreviewStaleError(
            "This install renames a paper's folder to "
            + ", ".join(occupied)
            + ", where a local folder or file already stands. Move it aside, and "
            "apply again."
        )


def _apply_rows(
    store: OpenPhysicsStore, commit: Mapping[str, Any]
) -> tuple[set[str], list[str], list[dict[str, str]], dict[str, CascadeMark]]:
    """The deletions, then every family's rows, each through its owner's helper."""
    touched: set[str] = set()
    folders: list[str] = []
    deletion_cascades: dict[str, CascadeMark] = {}
    deletions: Mapping[str, list[str]] = commit["deletions"]
    for name in reversed(APPLY_ORDER):
        ids = deletions.get(name)
        if not ids or name in APPEND_ONLY_FAMILIES:
            continue
        touched.add(name)
        if name == "node":
            deletion_cascades = store.delete_shared_nodes(ids, rewired=commit["written_nodes"])
        elif name in ("literature_entry", "restricted_literature_entry"):
            helper = getattr(store, f"delete_shared_{_plural(name)}")
            folders.extend(helper([parse_citation_identity(identity) for identity in ids]))
        else:
            getattr(store, f"delete_shared_{_plural(name)}")(ids)
    renames: list[dict[str, str]] = []
    rows: Mapping[str, list[Mapping[str, Any]]] = commit["rows"]
    for name in APPLY_ORDER:
        family_rows = rows.get(name)
        if not family_rows:
            continue
        touched.add(name)
        result = getattr(store, family_for(name).APPLY)(family_rows)
        if name in ("literature_entry", "restricted_literature_entry") and result:
            renames.extend(dict(rename) for rename in result)
    return touched, sorted(set(folders)), renames, deletion_cascades


def _plural(name: str) -> str:
    """The owner-helper suffix a family's rows take: `apply_shared_<plural>`."""
    helper = family_for(name).APPLY
    if not helper or not helper.startswith("apply_shared_"):
        raise ValidationError(f"the {name} family carries no bulk helper.")
    return helper[len("apply_shared_"):]


def _record_bookkeeping(store: OpenPhysicsStore, commit: Mapping[str, Any]) -> None:
    """The draft records the operation produced (step 16), under the fence."""
    origin_id = str(commit["origin_id"])
    checkpoint_id = str(commit["checkpoint_id"])
    scope = tuple(commit["scope"])
    units = tuple(_disposition_from_json(unit) for unit in commit["bookkeeping"])
    if commit["operation"] == "pull":
        bookkeeping.record_consideration(
            store,
            origin_id,
            source_checkpoint=checkpoint_id,
            kind="full",
            scope=scope,
            revisit=bool(commit["revisit"]),
            units=units,
        )
        return
    bookkeeping.adopt_base(
        store,
        origin_id,
        checkpoint_id,
        base_scope=scope,
        carried=tuple(_disposition_from_json(unit) for unit in commit["carried"]),
        from_old_base=tuple(_disposition_from_json(unit) for unit in commit["from_old_base"]),
        old_base=commit.get("old_base"),
    )
    if units:
        bookkeeping.record_consideration(
            store,
            origin_id,
            source_checkpoint=checkpoint_id,
            kind="full",
            scope=scope,
            revisit=False,
            units=units,
        )
    if commit["operation"] == "restore" and commit.get("restored"):
        bookkeeping.restore_drafts(store, commit["restored"])


# --- finishing ------------------------------------------------------------


def finish_install(
    store: OpenPhysicsStore,
    paths: ProjectPaths,
    install_id: str,
    *,
    set_roster: Callable[[Sequence[Any]], Any] | None = None,
    progress: Progress = NO_PROGRESS,
) -> None:
    """Replay the journal from its first unfinished step, then release the marker.

    A step the replay cannot complete for a lasting reason — a destination a
    local file or directory has come to occupy, one that refuses the write for
    a reason retrying cannot fix, or a roster refused after all — is marked done
    with its refusal, naming the path and the reason, rather than retried, since
    retrying it would hold the marker for good. After any required guidance render and
    the marker's clear, an `InstallIncompleteError` names each such step: the
    research state committed, and only those placements are missing. Any other
    failure leaves its step unmarked for the next recovery and is raised with
    the calling thread's hold on the marker released (sharing.md §"Installing
    Pull and Move Base", ruling R44).

    Once the journal is replayed, and before the marker clears, an install that
    wrote or deleted a guidance entry renders the guidance file from the rows,
    through the hold on the marker this thread keeps. A failed read of
    `commit.json` triggers both projections before the marker clears. A rendering that fails is
    logged as its own and the install answers as its replay did; a stop inside
    it leaves the marker `finishing`, and the recovery that finishes the install
    renders. Once the marker clears, an install that wrote or deleted a paper
    rebuilds the literature projection its rows derive; a rebuild that fails is
    logged and reported apart from the install, which stands as it finished
    (sharing.md §"Installing Pull and Move Base", §"Recovery"). Both read the
    families the install wrote or deleted from one read of its `commit.json`.

    Reports `finishing`, counting the journal steps done of the journal's.
    """
    marker, staging = _held_marker(store, paths, install_id)
    try:
        if marker["phase"] != "finishing":
            raise ConflictError(
                f"install {install_id} is in its {marker['phase']} phase, not finishing."
            )
        refusals = _replay_journal(store, paths, install_id, staging, set_roster, progress)
        written = _written(staging, committed=True)
        _render_guidance(store, install_id, written)
        if isinstance(written, Exception):
            _rebuild_literature(store, paths, install_id, written, committed=True)
        store.clear_sharing_install(holder_token=str(marker["holder_token"]))
    except BaseException:
        _release_hold(store)
        raise
    if not isinstance(written, Exception):
        _rebuild_literature(store, paths, install_id, written)
    shutil.rmtree(staging, ignore_errors=True)
    if refusals:
        raise InstallIncompleteError(
            "This install has committed, but could not complete "
            + "; ".join(refusals)
            + ". The research state is installed; only these are missing."
        )


def _written(staging: Path, *, committed: bool = False) -> frozenset[str] | Exception:
    """Read the families written or deleted, or return the commit record's error.

    Leftover staging without a marker can have no commit record and then names no families.
    """
    try:
        try:
            commit = json.loads((staging / COMMIT_NAME).read_text(encoding="utf-8"))
        except FileNotFoundError:
            if committed:
                raise
            return frozenset()
        if committed and (
            not isinstance(commit, Mapping)
            or not isinstance(commit.get("rows"), Mapping)
            or not isinstance(commit.get("deletions"), Mapping)
        ):
            raise ValueError("The sharing commit record must hold mappings for rows and deletions.")
        return frozenset((*(commit.get("rows") or {}), *(commit.get("deletions") or {})))
    except Exception as exc:
        return exc


def _render_guidance(
    store: OpenPhysicsStore, install_id: str, written: frozenset[str] | Exception
) -> None:
    """Render the guidance file from the rows where the install wrote or
    deleted a guidance entry or its `commit.json` could not be read
    (sharing.md §"Installing Pull and Move Base").

    The file is a projection of the rows: a rendering that fails is logged as
    its own, and leaves the install to answer as its replay did.
    """
    try:
        if isinstance(written, Exception) or _GUIDANCE_FAMILY in written:
            store.render_project_guidance()
    except Exception as exc:
        store.logger.warning(
            "sharing",
            "guidance_render_failed",
            # The log's sentence for a rendering that failed.
            "The guidance file could not be rendered after a sharing install.",
            context={"install_id": install_id, "error": str(exc)},
        )


def _rebuild_literature(
    store: OpenPhysicsStore,
    paths: ProjectPaths,
    install_id: str,
    written: frozenset[str] | Exception,
    *,
    committed: bool = False,
) -> None:
    """Rebuild each paper's `cite.bib` and `literature/references.bib` from the
    rows where the install wrote or deleted a literature row or the committed
    install's record could not be read.

    The projection is disposable and rebuilt after the install: a failure is the
    rebuild's, logged as such, and leaves the finished install as it is.
    """
    from ..capabilities.literature.catalog import LiteratureCatalog

    try:
        if isinstance(written, Exception):
            if not committed:
                raise written
        elif not written & _LITERATURE_FAMILIES:
            return
        LiteratureCatalog(store, paths).rebuild_bibliography()
    except Exception as exc:
        store.logger.warning(
            "sharing",
            "literature_rebuild_failed",
            "The literature projection could not be rebuilt after a sharing install.",
            context={"install_id": install_id, "error": str(exc)},
        )


def _replay_journal(
    store: OpenPhysicsStore,
    paths: ProjectPaths,
    install_id: str,
    staging: Path,
    set_roster: Callable[[Sequence[Any]], Any] | None,
    progress: Progress,
) -> list[str]:
    """Apply and mark every step not yet done; the refusals the journal carries."""
    journal = staging / JOURNAL_NAME
    _cut_torn_tail(journal)
    steps, done = _read_journal(journal)
    settings = _read_settings(staging)
    total = len(steps)
    replayed = sum(1 for step in steps if int(step["step"]) in done)
    progress.stage("finishing", done=replayed, total=total)
    with journal.open("a", encoding="utf-8") as handle:
        batch: list[dict[str, Any]] = []
        changed: dict[Path, None] = {}

        def mark(records: Sequence[Mapping[str, Any]]) -> None:
            for record in records:
                handle.write(json.dumps(record, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

        def flush() -> None:
            """Make the batch's changed directories durable, then its marks."""
            fsync_directories(changed)
            if batch:
                mark(batch)
            batch.clear()
            changed.clear()

        for step in steps:
            number = int(step["step"])
            if number in done:
                continue
            batched = step.get("op") in ("move", "directory") and not step.get("projection")
            if not batched:
                flush()
            directories: tuple[Path, ...] = ()
            try:
                outcome, directories = _replay(store, paths, staging, step, settings, set_roster)
            except OSError as exc:
                if not _lasting(exc, paths.root):
                    raise
                reason = (
                    _WINDOWS_CANNOT_NAME
                    if _windows_cannot_name(exc, paths.root)
                    else exc.strerror or exc
                )
                outcome = f"{_step_path(store, paths, step, exc)}: {reason}"
            if outcome:
                store.logger.warning(
                    "sharing",
                    "install_step_refused",
                    "A committed sharing install could not complete one journal step.",
                    context={"install_id": install_id, "step": number, "refusal": outcome},
                )
            record: dict[str, Any] = {"step": number, "done": True}
            if outcome:
                record["refused"] = outcome
            if batched:
                batch.append(record)
                changed.update(dict.fromkeys(directories))
            else:
                fsync_directories(directories)
                mark([record])
            replayed += 1
            report_count(progress, "finishing", replayed, total, every=FILES_PER_REPORT)
        flush()
    return _refusals(journal)


def _lasting(exc: OSError, root: Path | None = None) -> bool:
    """Whether a replay step's failure is one retrying cannot fix (ruling R44).

    ``root`` is the project's root; without it a path Windows cannot name is
    one it reports as too long alone (`_windows_cannot_name`).
    """
    if getattr(exc, "winerror", None) in _SHARING_VIOLATIONS:
        return False
    # OS-TEST(windows): the errors Windows raises for a path it cannot name are
    # reasoned from its documentation and pinned over a stand-in
    # (os-compat/windows-checklist.md, "A destination Windows cannot name").
    if _windows_cannot_name(exc, root):
        return True
    return isinstance(exc, _UNPLACEABLE) or exc.errno in _LASTING_ERRNOS


#: Windows creates no directory whose path is this many characters or more
#: where long paths are off: its file limit of 260, less twelve.
_WINDOWS_DIRECTORY_LIMIT = 248

# The reason of a placement Windows cannot name, in place of the system's.
_WINDOWS_CANNOT_NAME = "its path is longer than this machine takes"


def _windows_cannot_name(exc: OSError, root: Path | None = None) -> bool:
    """Whether a replay step failed on a path Windows cannot name: a
    `FileNotFoundError` whose `winerror` is 206, or is 3 where the project's
    ``root`` still stands and the path the system refused is
    `_WINDOWS_DIRECTORY_LIMIT` characters or more. That path is the error's
    own: its second name where it carries two, as `os.replace` names the
    staged source first, its one name otherwise; a `winerror` 3 that names no
    path is not this rule's. A drive that went away takes the root with it, so
    its `winerror` 3 is left to a retry."""
    if not isinstance(exc, FileNotFoundError):
        return False
    winerror = getattr(exc, "winerror", None)
    if winerror == 206:
        return True
    if winerror != 3 or root is None or not os.path.isdir(root):
        return False
    refused = exc.filename2 if exc.filename2 is not None else exc.filename
    if not isinstance(refused, (str, bytes, os.PathLike)):
        return False
    return len(os.fsdecode(refused)) >= _WINDOWS_DIRECTORY_LIMIT


def _step_path(
    store: OpenPhysicsStore, paths: ProjectPaths, step: Mapping[str, Any], exc: OSError
) -> str:
    """The project-relative path a refused step names: the one the destination
    refused where it lies at or below the step's own, the step's otherwise; where
    the step's anchor resolves to nothing yet, as where the making of a Goal's
    working directory failed, the path the error carries, where it lies under
    the project's root; a settings leaf's is the project settings file."""
    if step.get("projection"):
        return str(step["to"])
    if isinstance(step.get("anchor"), Mapping):
        try:
            target = _resolve(
                store, paths, anchor_from_json(step["anchor"]), str(step["path"]),
                create=False, relative=True,
            )
        except (OSError, ValidationError):
            target = None
        if target is None:
            for filename in (exc.filename, exc.filename2):
                if isinstance(filename, (str, bytes, os.PathLike)):
                    refused = Path(os.fsdecode(filename))
                    if refused.is_relative_to(paths.root):
                        return _relative(paths, refused)
            return str(step["path"])
        for filename in (exc.filename, exc.filename2):
            if filename:
                refused = Path(os.fsdecode(filename))
                if refused.is_relative_to(paths.root / target):
                    return _relative(paths, refused)
        return target.as_posix()
    if exc.filename:
        failed = Path(os.fsdecode(exc.filename))
        if failed.is_relative_to(paths.root):
            return _relative(paths, failed)
    return _relative(paths, paths.openphysics_dir / "config.json")


def _release_hold(store: OpenPhysicsStore) -> None:
    """Release the calling thread's hold on the install marker, leaving the marker.

    A finish that ends by an exception leaves the marker `finishing` for the
    next recovery, and every connection, this thread's included, waits on it.
    """
    store._bind_install_holder(None)


def _replay(
    store: OpenPhysicsStore,
    paths: ProjectPaths,
    staging: Path,
    step: Mapping[str, Any],
    settings: Mapping[str, Mapping[str, Any]],
    set_roster: Callable[[Sequence[Any]], Any] | None,
) -> tuple[str | None, tuple[Path, ...]]:
    """Apply one journal step: the refusal it met, if any, and the directories a
    file move, a projection move or a deletion changed, made durable before the
    step is marked."""
    op = step.get("op")
    if op == "move" and step.get("projection"):
        from ..capabilities.literature.catalog import LiteratureCatalog

        old = PurePosixPath(str(step["from"])).name
        new = PurePosixPath(str(step["to"])).name
        try:
            LiteratureCatalog(store, paths).move_projection_folder(old, new)
        except ConflictError as exc:
            # A folder that came to occupy the destination after the commit: the
            # move cannot succeed on a retry, so it is a refusal, not a wedge.
            return f"literature/{new}: {exc}", ()
        return None, (paths.literature_dir,)
    if op == "move":
        source = staging / str(step["from"])
        destination = _resolve(
            store, paths, anchor_from_json(step["anchor"]), str(step["path"]), create=True
        )
        if destination is None:
            return None, ()
        if source.exists():
            make_directories(destination.parent)
            os.replace(source, destination)
        # A rename, or an ancestor mkdir, may have succeeded before its fsync
        # failed or the process stopped. Source absence proves placement, not
        # durability. Reconstruct every destination-directory obligation from
        # the anchored journal path, including on replay after that rename.
        return None, _durable_ancestors(paths, destination.parent)
    if op == "directory":
        destination = _resolve(
            store, paths, anchor_from_json(step["anchor"]), str(step["path"]), create=True
        )
        if destination is None:
            return None, ()
        make_directories(destination)
        # The directory, or one above it, may have been made before its fsync:
        # the directory holding each is made durable on every replay.
        return None, _durable_ancestors(paths, destination.parent)
    if op == "delete":
        target = _resolve(
            store, paths, anchor_from_json(step["anchor"]), str(step["path"]), create=False
        )
        if target is None:
            return None, ()
        # A directory the deletions emptied goes only once nothing is left in
        # it. A directory goes whole; a file goes alone, whether the step names
        # a file or a directory root a local file stands in for. A path already
        # gone is removed; any other failure is the step's.
        if step.get("empty"):
            _remove_empty_tree(target)
        elif target.is_dir() and not target.is_symlink():
            shutil.rmtree(target, onexc=_gone_already)
        else:
            target.unlink(missing_ok=True)
        # A directory that is gone holds nothing left to make durable.
        return None, ((target.parent,) if target.parent.is_dir() else ())
    if op == "setting":
        name = str(step["family"])
        leaves = settings.get(name) or {}
        if name == "operational_preferences":
            # The other leaves land first, so a roster refused here — its
            # validation ran before the commit, so only a roster the workspace
            # changed under since — takes nothing else with it.
            apply_settings(
                store,
                {key: value for key, value in leaves.items() if key != ROSTER_KEY},
                set_roster=_no_roster,
            )
            if ROSTER_KEY not in leaves:
                return None, ()
            if set_roster is None:
                return "the staffing roster: no roster write path was supplied", ()
            try:
                set_roster(list(leaves[ROSTER_KEY] or []))
            except ValidationError as exc:
                return f"the staffing roster: {exc}", ()
            return None, ()
        if leaves:
            store.update_config(lambda config: {**config, **leaves})
            store.bump_settings_revision(actor="human")
        return None, ()
    raise ValidationError(f"unknown journal step: {op!r}")


def _durable_ancestors(paths: ProjectPaths, directory: Path) -> tuple[Path, ...]:
    """``directory`` and each directory above it through the project root, those
    present: the directories a placement below them is durable in."""
    directories: list[Path] = []
    current = directory
    while current.is_relative_to(paths.root):
        if current.is_dir():
            directories.append(current)
        if current == paths.root:
            break
        current = current.parent
    return tuple(directories)


def _remove_empty_tree(directory: Path) -> None:
    """Remove ``directory`` and the directories below it, each once empty.

    A file or a link left in it fails the removal with `ENOTEMPTY`: a local
    file has come to occupy it.
    """
    if not directory.is_dir() or directory.is_symlink():
        return
    for current, _, _ in os.walk(directory, topdown=False):
        try:
            os.rmdir(current)
        except FileNotFoundError:
            pass


def _gone_already(function: Callable[..., Any], path: str, exc: BaseException) -> None:
    """`shutil.rmtree`'s error handler: a path already gone is removed."""
    if not isinstance(exc, FileNotFoundError):
        raise exc


# --- the whole install, discarding, recovery ------------------------------


def install(
    store: OpenPhysicsStore,
    paths: ProjectPaths,
    origin: OriginStore,
    plan: InstallPlan,
    *,
    set_roster: Callable[[Sequence[Any]], Any] | None = None,
    validate_roster: Callable[[Sequence[Any]], Any] | None = None,
    progress: Progress = NO_PROGRESS,
) -> None:
    """Stage, commit and finish one install, each phase reporting itself.

    A roster the plan brings is validated here, before anything is staged, by
    ``validate_roster`` — the roster's validation without its write — and a
    refusal refuses the install with `PreviewStaleError`.
    """
    leaves = plan.settings.get("operational_preferences") or {}
    if ROSTER_KEY in leaves:
        if set_roster is None or validate_roster is None:
            raise ValidationError(
                "this install applies a staffing roster, which takes the roster's own "
                "validation and write path; both are needed."
            )
        try:
            validate_roster(list(leaves[ROSTER_KEY] or []))
        except ValidationError as exc:
            raise PreviewStaleError(
                "The staffing roster this install brings is refused here: "
                f"{str(exc).rstrip('.')}. Decline the preferences it carries, or "
                "change the roster, and apply again."
            ) from exc
    with install_activity_lock(paths).acquire():
        install_id = stage_install(
            store, paths, origin, plan, progress=progress,
            _holder_token=new_locked_install_holder(),
        )
        commit_install(store, paths, install_id, progress=progress)
        finish_install(store, paths, install_id, set_roster=set_roster, progress=progress)


def discard_install(store: OpenPhysicsStore, paths: ProjectPaths, install_id: str) -> None:
    """Remove an install that has not committed, with its staging and its marker."""
    marker, staging = _held_marker(store, paths, install_id)
    if marker["phase"] == "finishing":
        raise ConflictError(
            f"install {install_id} has committed; recovery finishes it rather than "
            "discarding it."
        )
    _discard(store, staging, str(marker["holder_token"]))


_LOCKED_INSTALL_HOLDER_PREFIX = "sharing-lock:"


def new_locked_install_holder() -> str:
    return _LOCKED_INSTALL_HOLDER_PREFIX + uuid4().hex


def uses_install_activity_lock(holder_token: str) -> bool:
    return holder_token.startswith(_LOCKED_INSTALL_HOLDER_PREFIX)


def install_activity_lock(paths: ProjectPaths) -> FileLock:
    return FileLock(
        paths.openphysics_dir / "sharing-install.lock",
        timeout_seconds=MIGRATION_LOCK_WAIT_S,
    )


def recover_install(
    store: OpenPhysicsStore,
    paths: ProjectPaths,
    *,
    set_roster: Callable[[Sequence[Any]], Any] | None = None,
    progress: Progress = NO_PROGRESS,
) -> None:
    with install_activity_lock(paths).acquire():
        recover_install_locked(store, paths, set_roster=set_roster, progress=progress)


def recover_install_locked(
    store: OpenPhysicsStore,
    paths: ProjectPaths,
    *,
    set_roster: Callable[[Sequence[Any]], Any] | None = None,
    progress: Progress = NO_PROGRESS,
) -> None:
    """At daemon start: discard or finish the install the marker names, and sweep.

    Every install staging directory no marker names is removed, once the
    literature projection is rebuilt where its commit wrote or deleted a paper:
    a stop between an install's marker clearing and its rebuild leaves its
    staging so (sharing.md §"Recovery"). A finish that leaves the marker holds
    every store connection, so the retry that finishes it sweeps.

    Finishing an install reports `finishing` as `finish_install` does.
    """
    marker = store.get_sharing_install_state()
    keep: str | None = None
    if marker is not None:
        holder_token = new_locked_install_holder()
        store.resume_sharing_install(holder_token)
        staging = paths.root / str(marker["staging_dir"])
        if marker["phase"] == "finishing":
            keep = staging.name
            try:
                finish_install(
                    store, paths, staging.name, set_roster=set_roster, progress=progress
                )
            finally:
                # A committed install's named refusal still sweeps: the marker
                # has cleared, and the orphans are no less orphaned.
                if store.get_sharing_install_state() is None:
                    _rebuild_interrupted(store, paths, keep)
                    _sweep_staging(paths, keep)
            return
        _discard(store, staging, holder_token)
    _rebuild_interrupted(store, paths, keep)
    _sweep_staging(paths, keep)


def _rebuild_interrupted(store: OpenPhysicsStore, paths: ProjectPaths, keep: str | None) -> None:
    """Rebuild the literature projection for each install staging directory no
    marker names whose commit wrote or deleted a paper, before the sweep removes
    it: its install's marker cleared before its finish rebuilt the projection."""
    root = staging_root(paths)
    if not root.is_dir():
        return
    for entry in sorted(root.iterdir()):
        if entry.name != keep and entry.name.startswith(f"{INSTALL_ID_PREFIX}-"):
            _rebuild_literature(store, paths, entry.name, _written(entry))


def _sweep_staging(paths: ProjectPaths, keep: str | None) -> None:
    """Remove every install staging directory no marker names."""
    root = staging_root(paths)
    if not root.is_dir():
        return
    for entry in sorted(root.iterdir()):
        if entry.name != keep and entry.name.startswith(f"{INSTALL_ID_PREFIX}-"):
            shutil.rmtree(entry, ignore_errors=True)


def _discard(store: OpenPhysicsStore, staging: Path, holder_token: str) -> None:
    shutil.rmtree(staging, ignore_errors=True)
    store.clear_sharing_install(holder_token=holder_token)


def _held_marker(
    store: OpenPhysicsStore, paths: ProjectPaths, install_id: str
) -> tuple[dict[str, Any], Path]:
    """The marker naming this install, bound to the calling thread."""
    staging = staging_directory(paths, install_id)
    marker = store.get_sharing_install_state()
    if marker is None or (paths.root / str(marker["staging_dir"])) != staging:
        raise NotFoundError(f"no install in progress is named {install_id}.")
    store.resume_sharing_install(str(marker["holder_token"]))
    return marker, staging


# --- anchors --------------------------------------------------------------


def _resolve(
    store: OpenPhysicsStore,
    paths: ProjectPaths,
    anchor: FileAnchor,
    path: str,
    *,
    create: bool,
    relative: bool = False,
    staging: bool = False,
    working_dirs: Mapping[tuple[str, int, str], str] | None = None,
) -> Path | None:
    """Where an anchored path lands in this workspace, or `None` where it cannot.

    A `working_dir` anchor resolves through the directory stamped with its Goal
    and revision, created and stamped under the Goal's label when ``create`` and
    none exists; a `paper_dir` anchor through the folder the paper's row names.
    ``staging`` resolves an anchor before the commit: a `working_dir` anchor with
    no stamped directory to the one ``working_dirs`` maps it to, the directory
    the replay creates for it (`_planned_working_directories`), and a
    `paper_dir` anchor to the row whose citation identity it names alone, since
    a row sharing an identifier with it may be another paper the commit
    deletes. ``relative`` answers the project-relative path. Containment is
    checked on the normalized path, so no `..` from any source leaves the
    project.
    """
    if not is_contained_path(path):
        raise ValidationError(f"not a path inside its anchor: {path!r}")
    if anchor.kind == "project":
        base: Path | None = paths.root
    elif anchor.kind == "working_dir":
        base = _working_directory(
            store, paths, anchor, create=create, planned=working_dirs if staging else None
        )
    elif anchor.kind == "paper_dir":
        folder = _paper_folder(store, str(anchor.paper), exact=staging)
        base = None if folder is None else paths.literature_dir / folder
    else:
        raise ValidationError(f"unknown file anchor kind: {anchor.kind!r}")
    if base is None:
        return None
    target = base.joinpath(*path.split("/"))
    if not Path(os.path.normpath(target)).is_relative_to(os.path.normpath(paths.root)):
        raise ValidationError(f"not a path inside the project: {path!r}")
    return target.relative_to(paths.root) if relative else target


def _working_directory(
    store: OpenPhysicsStore,
    paths: ProjectPaths,
    anchor: FileAnchor,
    *,
    create: bool,
    planned: Mapping[tuple[str, int, str], str] | None = None,
) -> Path | None:
    """The directory stamped with the anchor's Goal and revision; where none is,
    the one created for it when ``create``, the one ``planned`` maps it to, and
    `None` otherwise: nothing of the anchor is here.

    The directory created takes the first name that is free for it
    (`_free_working_name`): nothing stands there, or a directory the install
    can take, which it takes, removes the stamp's temporary copies it holds,
    and stamps. One a stopped replay made and did not stamp is such a
    directory, so the next replay resumes in it.
    """
    target_id = str(anchor.target)
    revision = int(anchor.revision or 0)
    shared_root = paths.root / str(anchor.dir)
    stamped = _stamped_directory(shared_root, target_id, revision)
    if stamped is not None:
        return stamped
    if not create:
        name = (planned or {}).get(_working_dir_key(anchor))
        return None if name is None else shared_root / name
    base = target_working_dir_name(target_id, revision, _held_label(store, target_id))
    created = make_directories(shared_root)
    attempt = 1
    while True:
        candidate = shared_root / (base if attempt == 1 else f"{base}-{attempt}")
        try:
            candidate.mkdir()
        except FileExistsError:
            temporaries = _free_working_name(candidate)
            if temporaries is None:
                attempt += 1
                continue
            for temporary in temporaries:
                temporary.unlink(missing_ok=True)
        # The stamp is the directory's identity: it, the directory and every
        # directory created above it are durable before a move into it is
        # marked.
        write_durably(
            candidate / TARGET_STAMP_NAME,
            json.dumps({"target_id": target_id, "revision": revision}, sort_keys=True).encode(
                "utf-8"
            ),
        )
        fsync_directories((shared_root, *created))
        return candidate


#: The name `write_durably` gives a stamp's temporary copy: a dot, the stamp's
#: own name, and eight lowercase hex digits.
_STAMP_TEMPORARY = re.compile(
    re.escape(f".{TARGET_STAMP_NAME}.") + r"[0-9a-f]{8}" + re.escape(".tmp")
)


def _free_working_name(path: Path) -> tuple[Path, ...] | None:
    """Whether a working directory may be created at ``path``: the stamp's
    temporary copies it holds where it is free, `None` where it is taken.

    The name is free where nothing stands at it, or where the install can take
    what stands there: a directory that is no link, lies on the file system of
    the directory that holds it, can be listed, written to and searched, and
    holds nothing or nothing but a stamp's temporary copies: regular files, no
    links, each named as `write_durably` names one (sharing.md §"File
    anchors"). Any failure to look reads as taken, and the listing stops at the
    first entry that is no such copy. Staging plans with this rule and the
    replay creates with it, so both name one directory.
    """
    if not os.path.lexists(path):
        return ()
    temporaries: list[Path] = []
    try:
        if not stat.S_ISDIR(os.lstat(path).st_mode):
            return None
        if _device(path) != _device(path.parent):
            return None
        if not os.access(path, os.W_OK | os.X_OK):
            return None
        with os.scandir(path) as entries:
            for entry in entries:
                if not _STAMP_TEMPORARY.fullmatch(entry.name) or not entry.is_file(
                    follow_symlinks=False
                ):
                    return None
                temporaries.append(path / entry.name)
    except OSError:
        return None
    return tuple(sorted(temporaries))


def _stamped_directory(shared_root: Path, target_id: str, revision: int) -> Path | None:
    """The first directory under ``shared_root``, in sorted order, stamped with the
    Goal and revision."""
    if not shared_root.is_dir():
        return None
    for entry in sorted(shared_root.iterdir()):
        # A link is never a stamped working directory (sharing.md §"File
        # anchors"), as capture's walk has it.
        if entry.is_symlink() or not entry.is_dir():
            continue
        if read_target_stamp(entry) == (target_id, revision):
            return entry
    return None


def _working_dir_key(anchor: FileAnchor) -> tuple[str, int, str]:
    return (str(anchor.target), int(anchor.revision or 0), str(anchor.dir))


def _held_label(store: OpenPhysicsStore, target_id: str) -> str:
    """The Goal's label here, its id where the workspace holds no such Goal."""
    try:
        return str(store.target_get(target_id).get("label") or target_id)
    except NotFoundError:
        return target_id


def _planned_working_directories(
    store: OpenPhysicsStore, paths: ProjectPaths, plan: InstallPlan, *, insensitive: bool
) -> dict[tuple[str, int, str], str]:
    """The directory the replay creates for each `working_dir` anchor of the plan
    that no directory here is stamped with, by anchor.

    The replay meets the anchors in the order of the plan's files and creates
    each under the Goal's label as the commit leaves it, `<label-slug>.<rev>`,
    then with `-<n>` from 2 while an anchor met earlier took that name or it is
    not free there (`_free_working_name`, sharing.md §"File anchors"); staging
    places and checks each anchor's files against that directory, so two
    anchors never share one and a directory another Goal left is no obstacle.
    """
    labels = {
        str(row.get("id")): str(row.get("label") or "")
        for row in plan.rows.get("goal", ())
    }
    planned: dict[tuple[str, int, str], str] = {}
    taken: dict[str, set[str]] = {}
    seen: set[tuple[str, int, str]] = set()
    for entry in plan.files:
        if entry.anchor.kind != "working_dir":
            continue
        key = _working_dir_key(entry.anchor)
        if key in seen:
            continue
        seen.add(key)
        target_id, revision, kind = key
        shared_root = paths.root / kind
        if _stamped_directory(shared_root, target_id, revision) is not None:
            continue
        label = labels.get(target_id) or _held_label(store, target_id)
        base = target_working_dir_name(target_id, revision, label)
        names = taken.setdefault(kind, set())
        attempt = 1
        while True:
            name = base if attempt == 1 else f"{base}-{attempt}"
            compared = _caseless(name) if insensitive else name
            if compared not in names and _free_working_name(shared_root / name) is not None:
                break
            attempt += 1
        names.add(compared)
        planned[key] = name
    return planned


def _paper_folder(store: OpenPhysicsStore, identity: str, *, exact: bool = False) -> str | None:
    """The folder of the paper a `paper_dir` anchor names: the row carrying the
    anchor's identifier, which after a commit's identifier merge may carry a
    higher one, or with ``exact`` only the row whose citation identity it is."""
    try:
        identifiers = parse_citation_identity(identity)
    except (NotFoundError, ValidationError):
        return None
    row = store.find_paper(identifiers)
    if not row or not row.get("folder"):
        return None
    if exact and citation_identity(row) != identity:
        return None
    return str(row["folder"])


# --- the journal and the staged files -------------------------------------


def staging_root(paths: ProjectPaths) -> Path:
    """The staging area installs and publish attempts share."""
    return paths.openphysics_dir / "sharing" / STAGING_DIRNAME


def staging_directory(paths: ProjectPaths, install_id: str) -> Path:
    """One install's staging directory."""
    if not install_id.startswith(f"{INSTALL_ID_PREFIX}-") or "/" in install_id:
        raise ValidationError(f"not an install id: {install_id!r}")
    return staging_root(paths) / install_id


def _write_journal(path: Path, steps: Iterable[Mapping[str, Any]]) -> None:
    lines = [
        json.dumps({**_step_body(step), "step": number}, sort_keys=True)
        for number, step in enumerate(steps, start=1)
    ]
    write_durably(path, ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8"))


def _step_body(step: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in step.items() if key != "step"}


def _read_journal(path: Path) -> tuple[list[dict[str, Any]], set[int]]:
    """The journal's steps in order, and the numbers of those marked done."""
    steps: list[dict[str, Any]] = []
    done: set[int] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:
            # A torn last line is a `done` mark the crash interrupted: the step
            # it would have marked is replayed, and every step is idempotent.
            continue
        if record.get("done"):
            done.add(int(record["step"]))
        else:
            steps.append(record)
    return steps, done


def _refusals(path: Path) -> list[str]:
    """Every refusal the journal's `done` marks carry, in step order."""
    marks: dict[int, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if record.get("done") and record.get("refused"):
            marks[int(record["step"])] = str(record["refused"])
    return [marks[number] for number in sorted(marks)]


def _no_roster(roster: Sequence[Any]) -> None:
    raise ValidationError(
        "The staffing roster is applied on its own, after the other preferences."
    )


def _read_settings(staging: Path) -> dict[str, dict[str, Any]]:
    try:
        payload = json.loads((staging / SETTINGS_NAME).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _cut_torn_tail(journal: Path) -> None:
    """Cut a journal whose last line a crash tore back to its last whole line.

    A torn line is a `done` mark the crash interrupted; its step is replayed.
    Cutting it keeps the next mark on a line of its own, so the mark reads.
    """
    with journal.open("rb+") as handle:
        content = handle.read()
        if not content or content.endswith(b"\n"):
            return
        handle.truncate(content.rfind(b"\n") + 1)
        handle.flush()
        os.fsync(handle.fileno())


def _relative(paths: ProjectPaths, path: Path) -> str:
    return path.relative_to(paths.root).as_posix()


def _disposition_to_json(unit: UnitDisposition) -> dict[str, Any]:
    return {
        "family": unit.unit.family,
        "unit_id": unit.unit.unit_id,
        "disposition": unit.disposition,
        "events": [
            {
                "kind": event.kind,
                "member_family": event.member_family,
                "source_ref": event.source_ref,
                "local_ref": event.local_ref,
                "decision": event.decision,
            }
            for event in unit.events
        ],
    }


def _disposition_from_json(payload: Mapping[str, Any]) -> UnitDisposition:
    return UnitDisposition(
        unit=UnitRef(str(payload["family"]), str(payload["unit_id"])),
        disposition=payload["disposition"],
        events=tuple(
            IdentityEvent(
                kind=event["kind"],
                member_family=str(event["member_family"]),
                source_ref=str(event["source_ref"]),
                local_ref=event.get("local_ref"),
                decision=event.get("decision"),
            )
            for event in payload.get("events") or ()
        ),
    )


__all__ = [
    "build_install_plan",
    "commit_install",
    "discard_install",
    "finish_install",
    "install",
    "recover_install",
    "stage_install",
    "staging_directory",
    "staging_root",
]
