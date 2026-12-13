"""Workspace to a checkpoint: the capture half of a Push.

Capture is the sender's build of a checkpoint's database. Every family the
effective scope admits is read through its own serializer, every file and every
member of a directory unit is copied into the attempt's staging directory as it
is hashed, and the families' units are written, through the same install helpers
a receiver's install uses, into a database created from the schema alone: the
checkpoint's data. The families' output never leaves memory as JSON: it goes
from rows read to rows written. The database is then compressed, and the result
is a :class:`CapturedSnapshot`: the staged database and its record, the settings
families' payloads the manifest carries, and the staged file each file object's
bytes are waiting in, so publication copies rather than reads again.

A capture must represent one coherent combination of database records and
research files. The database is read first, through the read transaction the
operation opened where it opened one, and the files after it. The install marker
and local sharing draft revision bracket that complete read: an install crossing
the rows and files refuses the attempt. Independent file writers are checked
per copy: each records the source's ``(size, mtime_ns)`` before and after itself.
A file whose signature moved, or that is gone, is copied again; one moving three times
refuses the capture naming the path. A symbolic link is never followed, and a
directory the coverage table makes local is never entered.

:func:`input_signature` is the signature of the local inputs a capture was built
from, which a Pull or Move Base preview is checked against before it is applied.

The sharing contract's Capture and `capture.py` sections own these rules.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import stat as stat_module
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from types import MappingProxyType
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, get_args
from uuid import uuid4

from .. import global_config
from ..errors import CaptureUnstableError, ConflictError, ValidationError
from ..version import backend_version, frontend_version
from . import SHARING_FORMAT_VERSION, database, families
from .bookkeeping import write_bookkeeping_units
from .canonical import (
    anchor_to_json,
    canonical_json,
    file_unit_id,
    is_contained_path,
    is_text,
)
from .families.research_file import (
    WORKING_DIR_KINDS,
    file_signature,
    path_kind,
    stamped_directories,
    unreadable,
    walk_files,
)
from .origin import DATABASE_FILE_NAME, manifest_from_json, manifest_to_json
from .types import (
    NO_PROGRESS,
    OBJECTS_PER_REPORT,
    CaptureContext,
    CapturedSnapshot,
    CreatedWith,
    DirectoryPlan,
    FileAnchor,
    FileEntry,
    FilePlan,
    Manifest,
    Progress,
    ProvenanceEntry,
    ScopeKey,
    report_count,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from ..project import ProjectPaths
    from ..store import OpenPhysicsStore


_SCOPE_KEYS: frozenset[str] = frozenset(get_args(ScopeKey))

#: How many times one file's bytes are copied before the capture is refused.
_CAPTURE_COPY_ATTEMPTS = 3

_COPY_CHUNK = 1024 * 1024

#: What reading a planned file raises when the path no longer names that file.
_GONE = (FileNotFoundError, NotADirectoryError, IsADirectoryError)

#: Where, inside a capture's staging, the database is built before it is
#: compressed beside it.
_BUILD_DIRNAME = "build"

# A Push's refusal of a planned path whose name is not UTF-8.
_NOT_UTF8 = (
    "A Push cannot carry {name}: a checkpoint stores a path as UTF-8 text, and "
    "this name is not UTF-8 (each byte that is not is shown as \\xNN). Rename it "
    "and preview the Push again."
)

# A Push's refusal of a planned path whose backslash leaves a part a checkpoint cannot store.
_NOT_STORABLE = (
    "A Push cannot carry {name}: a backslash in it leaves a part of its path "
    "empty or as `.` or `..`, which a checkpoint cannot store. Rename it and "
    "preview the Push again."
)

#: The revision keys a Pull or Move Base preview signs, each with the captured
#: families whose writers bump it: the keys whose changes a captured family can
#: observe (sharing.md §"Preview validity", ruling R15). A key no captured
#: family is read through — turn liveness, change-log attribution, inbox
#: dismissals, provider bundles, capability probes, origin discovery — is not
#: named, so it never moves the signature. `sharing_draft` stands for the other
#: origins' drafts `workspace_bookkeeping` carries; a key the snapshot does not
#: hold yet is simply absent from it.
OBSERVED_REVISIONS: Mapping[str, tuple[str, ...]] = MappingProxyType({
    "settings": ("research_context", "operational_preferences"),
    "staffing": ("operational_preferences",),
    "guidance": ("guidance_entry",),
    "targets": ("goal", "goal_edit_proposal"),
    "graph": (
        "node",
        "node_assessment",
        "node_annotation",
        "node_provenance",
        "flag_event",
        "node_review_judgment",
        "stage",
        "node_edit_proposal",
    ),
    "briefs": ("communication", "product_judgment"),
    "cluster_graph": ("cluster_graph", "cluster_node"),
    "literature": ("literature_entry", "restricted_literature_entry", "imported_material"),
    "sessions": ("attribution_session", "attribution_delegation", "change_event"),
    "presentation": ("presentation_state",),
    "sharing_draft": ("workspace_bookkeeping",),
})

#: The revision keys `input_signature` reads.
SIGNATURE_REVISION_KEYS: tuple[str, ...] = tuple(OBSERVED_REVISIONS)


def capture(
    context: CaptureContext, staging: Path, *, progress: Progress = NO_PROGRESS
) -> CapturedSnapshot:
    """Build the checkpoint's database from every family the context's scope
    admits, in ``staging``.

    File objects land at ``staging/objects/<aa>/<hash>``, and the compressed
    database at ``staging/database.db.xz``. Reports `capturing`, counting the
    units, files and directories captured, then `building`, counting the
    families of `APPLY_ORDER` written into the database.

    A planned file, a planned directory's root or a member of a planned
    directory whose path a checkpoint cannot store refuses the capture with
    `ValidationError`, naming it, before the database is built: the files and
    roots before any byte is copied, a member on the listing the copy of its
    directory takes.
    """
    staging = Path(staging)
    progress.stage("capturing")
    objects: dict[str, str] = {}
    if context.connection is None:
        context.store.ensure_import_ids()
    snapshot = context.connection if isinstance(context.connection, sqlite3.Connection) else None
    with stable_install_read(context.store, connection=snapshot):
        if context.connection is None:
            with context.store.read_transaction() as connection:
                read = _read_families(replace(context, connection=connection), progress)
        else:
            read = _read_families(context, progress)
        _refuse_unstorable_plans(context, read)
        _copy_planned(context, staging / "objects", objects, read, progress)
        return _build(context, staging, read, objects, progress)


@contextmanager
def stable_install_read(
    store: OpenPhysicsStore, *, connection: sqlite3.Connection | None = None,
) -> Iterator[None]:
    """Refuse a multi-resource read crossed by an install, without holding writers.

    The marker catches an active install and the local sharing_draft revision
    catches one that has already finished. Both are sampled in one short SQL
    snapshot. An unrelated liveness or attention write changes neither.
    """
    before = store.get_sharing_read_boundary(conn=connection)
    if before[1]:
        raise CaptureUnstableError(
            "A sharing install is changing this workspace; try again once it has finished."
        )
    yield
    after = store.get_sharing_read_boundary()
    if after[1] or after[0] != before[0]:
        raise CaptureUnstableError(
            "The origin draft changed while the workspace was being read; try again."
        )


def file_object_hash(path: Path) -> str:
    """The object hash of one file, read as a capture reads it; nothing is written."""
    return _absorb_file(None, Path(path), {})


@dataclass(frozen=True)
class FileRead:
    """One file read as a capture reads it: its object hash and size, and its
    bytes where they are at most the read's limit."""

    object: str
    size: int
    data: bytes | None


def file_object_read(path: Path, *, limit: int) -> FileRead:
    """The object hash, size and bytes of one file, taken in one pass as a
    capture reads it; the bytes only where the file holds at most ``limit``.
    Nothing is written."""
    kept = _Kept(limit)
    object_hash = _absorb_file(None, Path(path), {}, kept)
    return FileRead(object=object_hash, size=kept.size, data=kept.data())


def root_listing(root: Path, *, file_root: bool) -> list[list[str]]:
    """A directory root's member listing, taken as a capture takes it.

    ``file_root`` is the shape the root's family planned it in (`root_is_file`).
    Nothing is written.
    """
    return _absorb_directory(None, Path(root), {}, file_root=file_root)


def root_members(root: Path, *, file_root: bool) -> list[tuple[str, str, int]]:
    """A directory root's members as `root_listing` takes them, each with the
    size of the bytes its hash was taken over. Nothing is written."""
    sizes: dict[str, int] = {}
    listing = _absorb_directory(None, Path(root), {}, file_root=file_root, sizes=sizes)
    return [(relative, digest, sizes[relative]) for relative, digest in listing]


@dataclass
class _Read:
    """What step 1 read, and what step 2 adds to it.

    ``rows`` holds each family's deserialized units, the rows its install
    helper takes; ``settings`` each settings family's payload; ``bookkeeping``
    the `workspace_bookkeeping` units, deserialized; the file and directory
    plans; and, once the bytes are copied, the file rows and the directory rows
    the database's two tables take.
    """

    rows: dict[str, list[Mapping[str, Any]]] = field(default_factory=dict)
    settings: dict[str, Mapping[str, Any]] = field(default_factory=dict)
    bookkeeping: list[Mapping[str, Any]] = field(default_factory=list)
    file_plans: list[tuple[str, FilePlan]] = field(default_factory=list)
    directory_plans: list[tuple[str, DirectoryPlan, bool]] = field(default_factory=list)
    units: int = 0
    file_rows: list[dict[str, Any]] = field(default_factory=list)
    member_rows: list[dict[str, Any]] = field(default_factory=list)

    @property
    def total(self) -> int:
        return self.units + len(self.file_plans) + len(self.directory_plans)


def _read_families(context: CaptureContext, progress: Progress) -> _Read:
    """Step 1: every unit family's units, and every file and directory plan.

    Every family's units and plans are listed before any unit is serialized, so
    the counter knows what the capture holds from its first report. Each unit
    is checked against its family's field list as it is read, and kept as the
    row its install helper takes.
    """
    listed: list[tuple[str, Any, tuple[str, ...]]] = []
    read = _Read()
    for name, family in families.FAMILY_REGISTRY.items():
        if not _admitted(family, context.scope):
            continue
        shape = family.shape
        if shape == "file" and "working_dir" in family.anchors:
            _refuse_shared_stamps(context.paths)
        if shape == "unit":
            listed.append((name, family, tuple(family.unit_ids(context))))
        elif shape == "file":
            read.file_plans.extend((name, plan) for plan in family.plans(context))
        elif shape == "directory":
            read.directory_plans.extend(
                (name, plan, family.root_is_file(plan.fields))
                for plan in family.plans(context)
            )
        else:
            raise ValidationError(
                f"the {name} family declares no known shape: {shape!r}"
            )
    read.units = sum(len(unit_ids) for _, _, unit_ids in listed)
    progress.stage("capturing", done=0, total=read.total)
    done = 0
    for name, family, unit_ids in listed:
        for unit_id in unit_ids:
            payload = family.serialize(context, unit_id)
            row = _carried(context, name, family, unit_id, payload)
            if name in families.SETTINGS_FAMILIES:
                read.settings[name] = dict(payload)
            elif name == "workspace_bookkeeping":
                read.bookkeeping.append(row)
            else:
                read.rows.setdefault(name, []).append(row)
            done += 1
            report_count(progress, "capturing", done, read.total, every=OBJECTS_PER_REPORT)
    return read


def _copy_planned(
    context: CaptureContext,
    objects_root: Path,
    objects: dict[str, str],
    read: _Read,
    progress: Progress,
) -> None:
    """Step 2: the bytes of every planned file and directory, staged as
    objects, and the database rows naming them."""
    done = read.units
    for name, file_plan in read.file_plans:
        object_hash = _absorb_file(
            objects_root, context.paths.root / file_plan.source, objects
        )
        read.file_rows.append(
            {
                "family": name,
                "anchor": canonical_json(anchor_to_json(file_plan.anchor)).decode(
                    "utf-8"
                ),
                "path": file_plan.path,
                "object_hash": object_hash,
            }
        )
        done += 1
        report_count(progress, "capturing", done, read.total, every=OBJECTS_PER_REPORT)

    for name, directory_plan, file_root in read.directory_plans:
        family = families.FAMILY_REGISTRY[name]
        payload = dict(directory_plan.fields)
        root = context.paths.root / directory_plan.source
        payload["entries"] = _absorb_directory(
            objects_root,
            root,
            objects,
            file_root=file_root,
        )
        if not file_root:
            for member, _ in payload["entries"]:
                _refuse_unstorable(context.paths, member, root / member)
        row = _carried(context, name, family, directory_plan.unit_id, payload)
        if family.APPLY is not None:
            read.rows.setdefault(name, []).append(row)
        root_object = family.file_root_object(payload)
        read.member_rows.append(
            {
                "family": name,
                "unit_id": directory_plan.unit_id,
                "path": "",
                "object_hash": root_object,
            }
        )
        if root_object is None:
            read.member_rows.extend(
                {
                    "family": name,
                    "unit_id": directory_plan.unit_id,
                    "path": member,
                    "object_hash": object_hash,
                }
                for member, object_hash in payload["entries"]
            )
        done += 1
        report_count(progress, "capturing", done, read.total, every=OBJECTS_PER_REPORT)


def _refuse_unstorable_plans(context: CaptureContext, read: _Read) -> None:
    """Refuse a planned file, or a planned directory's root, whose stored path
    a checkpoint cannot carry, before any byte is copied (sharing.md
    §"Capture")."""
    for _, file_plan in read.file_plans:
        _refuse_unstorable(context.paths, file_plan.path, context.paths.root / file_plan.source)
    for _, directory_plan, _ in read.directory_plans:
        _refuse_unstorable(
            context.paths, directory_plan.path, context.paths.root / directory_plan.source
        )


def _refuse_unstorable(paths: ProjectPaths, stored: str, source: Path) -> None:
    """Refuse with `ValidationError` a path that is not a stored path (sharing.md
    §"The database"): one that is not UTF-8 in one sentence, one whose
    backslash leaves a part of it empty, `.` or `..` in the other. Any other
    path the rule refuses is left to what refuses it after, an import's root to
    its family. The file is named by its path from the project's root, written
    as the file system holds it, each byte that is not UTF-8 shown as
    `\\xNN`."""
    if is_contained_path(stored):
        return
    if is_text(stored) and not _stored_but_for_backslashes(stored):
        return
    try:
        relative = source.relative_to(paths.root).as_posix()
    except ValueError:
        relative = source.as_posix()
    name = os.fsencode(relative).decode("utf-8", "backslashreplace")
    sentence = _NOT_STORABLE if is_text(stored) else _NOT_UTF8
    raise ValidationError(sentence.format(name=name))


def _stored_but_for_backslashes(path: str) -> bool:
    """Whether ``path`` would be a stored path were a backslash no separator:
    the backslashes alone make the rule refuse it."""
    return (
        "\\" in path
        and "\x00" not in path
        and not path.startswith("/")
        and not any(part in ("", ".", "..") for part in path.split("/"))
    )


def _build(
    context: CaptureContext,
    staging: Path,
    read: _Read,
    objects: dict[str, str],
    progress: Progress,
) -> CapturedSnapshot:
    """Step 3: the checkpoint's database, created from the schema alone, filled
    through the families' install helpers in `APPLY_ORDER`, sealed and
    compressed beside the staged objects (sharing.md § `capture.py`). Reports
    `building`, counting the families of `APPLY_ORDER` written."""
    paths = database.BuildPaths(staging / _BUILD_DIRNAME)
    shutil.rmtree(paths.root, ignore_errors=True)
    database.create(paths)
    from ..store import OpenPhysicsStore

    store = OpenPhysicsStore(paths)
    total = len(families.APPLY_ORDER)
    progress.stage("building", done=0, total=total)
    try:
        with store.atomic_write_batch():
            for done, name in enumerate(families.APPLY_ORDER, 1):
                rows = read.rows.get(name)
                if name == "workspace_bookkeeping" and read.bookkeeping:
                    write_bookkeeping_units(store, read.bookkeeping)
                elif name == "node_assessment" and rows:
                    store.apply_shared_node_assessments(rows, checkpoint=True)
                elif rows:
                    helper = families.FAMILY_REGISTRY[name].APPLY
                    if helper is not None:
                        getattr(store, helper)(rows)
                report_count(progress, "building", done, total, every=1)
            store.write_checkpoint_files(read.file_rows)
            store.write_checkpoint_directory_members(read.member_rows)
    except (sqlite3.IntegrityError, ValidationError, ConflictError) as exc:
        shutil.rmtree(paths.root, ignore_errors=True)
        raise ValidationError(
            f"The Push cannot build its checkpoint from this workspace: {exc}"
        ) from exc
    database.seal(paths.db_path)
    compressed = staging / DATABASE_FILE_NAME
    record = database.compress(paths.db_path, compressed)
    shutil.rmtree(paths.root, ignore_errors=True)
    return CapturedSnapshot(
        database_path=str(compressed),
        database=record,
        settings=dict(read.settings),
        objects=objects,
    )


def build_manifest(
    snapshot: CapturedSnapshot,
    *,
    origin_id: str,
    collaborator_name: str,
    created_at: str,
    scope: Sequence[ScopeKey],
    provenance: Sequence[ProvenanceEntry],
) -> Manifest:
    """Assemble the manifest a capture publishes, at this build's format version,
    its `created_with` the running build's versions.

    The assembled manifest goes out through the codec and back, so what a builder
    holds is exactly what the published bytes decode to — one sort order, defined
    in one place.
    """
    draft = Manifest(
        format_version=SHARING_FORMAT_VERSION,
        origin=origin_id,
        collaborator_name=collaborator_name,
        created_at=created_at,
        created_with=CreatedWith(backend=backend_version(), frontend=frontend_version()),
        database=snapshot.database,
        scope=_manifest_scope(scope),
        settings=dict(snapshot.settings),
        provenance=tuple(sorted(provenance, key=lambda entry: entry.source)),
    )
    return manifest_from_json(manifest_to_json(draft))


def planned_files(
    context: CaptureContext, *, directories: Mapping[str, Sequence[DirectoryPlan]] | None = None
) -> tuple[FilePlan, ...]:
    """Every file the context's scope admits, without reading a byte.

    Each file family's plans, and a plan for each member file of every
    directory a directory family plans — under that family, a `project` anchor
    and the member's project-relative path — so an edit inside an import root or
    a record directory moves the signature as an edit to a research file does.
    This is the file list a preview signs, walked before and after the
    comparison is read so a file written in between is caught.
    """
    plans: list[FilePlan] = []
    for name in sorted(families.FAMILY_REGISTRY):
        family = families.FAMILY_REGISTRY[name]
        if not _admitted(family, context.scope):
            continue
        if family.shape == "file":
            plans.extend(family.plans(context))
        elif family.shape == "directory":
            roots = family.plans(context) if directories is None else directories.get(name, ())
            for directory in roots:
                plans.extend(_member_plans(context.paths, name, directory))
    return tuple(
        sorted(plans, key=lambda plan: (plan.family, file_unit_id(plan.anchor, plan.path)))
    )


def _member_plans(
    paths: ProjectPaths, family: str, directory: DirectoryPlan
) -> list[FilePlan]:
    """One plan per member file of a planned directory, as capture walks it."""
    root = paths.root / directory.source
    anchor = FileAnchor(kind="project")
    if path_kind(root) == "file":
        return [FilePlan(family=family, anchor=anchor, path=directory.path, source=str(root))]
    return [
        FilePlan(
            family=family,
            anchor=anchor,
            path=f"{directory.path}/{relative}",
            source=str(root / relative),
        )
        for relative in walk_files(root)
    ]


def input_signature(
    store: OpenPhysicsStore,
    paths: ProjectPaths,
    files: Sequence[FileEntry | FilePlan],
    *,
    scope: Sequence[ScopeKey] | None = None,
    directories: Sequence[DirectoryPlan] = (),
) -> str:
    """The canonical JSON of the local inputs a capture was built from.

    The revisions `SIGNATURE_REVISION_KEYS` names — with a ``scope``, those a
    family the scope admits observes — and one ``[file unit id, size,
    mtime_ns]`` triple per file entry or plan, sorted by unit id. A plan names
    its own source; an entry is found where its own family plans it, so every
    anchor resolves as the capture resolved it, and one no longer planned reads
    ``[file unit id, null, null]``, so its absence moves the signature as an
    edit would. Each directory plan additionally signs its family, unit id,
    path, root kind and root fields, including roots with no member files.
    """
    signed = SIGNATURE_REVISION_KEYS if scope is None else _signed_keys(scope)
    revisions = {
        key: value
        for key, value in store.get_project_state_revision_snapshot().items()
        if key in signed
    }
    entries = [entry for entry in files if not isinstance(entry, FilePlan)]
    sources = _file_sources(store, paths, {entry.family for entry in entries})
    triples: list[list[Any]] = []
    for entry in files:
        unit_id = file_unit_id(entry.anchor, entry.path)
        if isinstance(entry, FilePlan):
            source: Path | None = paths.root / entry.source
        else:
            source = sources.get((entry.family, unit_id))
        signature = None if source is None else file_signature(source)
        size, mtime_ns = signature if signature is not None else (None, None)
        triples.append([unit_id, size, mtime_ns])
    triples.sort(key=lambda triple: triple[0])
    roots = sorted(
        (
            [
                plan.family, plan.unit_id, plan.path,
                path_kind(paths.root / plan.source), dict(plan.fields),
            ]
            for plan in directories
        ),
        key=lambda root: (root[0], root[1], root[2]),
    )
    return canonical_json(
        {"revisions": revisions, "files": triples, "directories": roots}
    ).decode("utf-8")


def workspace_signature(
    store: OpenPhysicsStore, paths: ProjectPaths, scope: Sequence[ScopeKey]
) -> str:
    """The input signature of the workspace as it stands, under ``scope``.

    What a Pull or Move Base preview is built between two readings of, and what
    applying it — before staging and again inside the commit — checks against
    (sharing.md §"Preview validity").
    """
    context = CaptureContext(store=store, paths=paths, scope=tuple(scope))
    directories = {
        name: tuple(family.plans(context))
        for name, family in families.FAMILY_REGISTRY.items()
        if family.shape == "directory" and _admitted(family, context.scope)
    }
    return input_signature(
        store, paths, planned_files(context, directories=directories), scope=scope,
        directories=[plan for plans in directories.values() for plan in plans],
    )


def _signed_keys(scope: Sequence[ScopeKey]) -> frozenset[str]:
    """The signed revision keys some family ``scope`` admits observes."""
    return frozenset(
        key
        for key, names in OBSERVED_REVISIONS.items()
        if any(
            name in families.FAMILY_REGISTRY
            and _admitted(families.FAMILY_REGISTRY[name], scope)
            for name in names
        )
    )


def _file_sources(
    store: OpenPhysicsStore, paths: ProjectPaths, names: set[str]
) -> dict[tuple[str, str], Path]:
    """Where each named file family plans each of its files in the workspace."""
    context = CaptureContext(store=store, paths=paths)
    sources: dict[tuple[str, str], Path] = {}
    for name in sorted(names):
        for plan in families.family_for(name).plans(context):
            sources[(name, file_unit_id(plan.anchor, plan.path))] = (
                paths.root / plan.source
            )
    return sources


def _carried(
    context: CaptureContext, name: str, family: Any, unit_id: str, payload: Any
) -> dict[str, Any]:
    """Check an object against its family's field list, and return the row its
    install helper takes.

    The check is the reading side's own — `file_root_object` for a directory
    object and `deserialize` where the family has one — so a checkpoint never
    carries what every reader of it would call invalid. A settings leaf is named
    with the settings file that holds it (sharing.md §"Capture").
    """
    try:
        if family.shape == "directory":
            family.file_root_object(payload)
        deserialize = getattr(family, "deserialize", None)
        return dict(deserialize(payload)) if deserialize is not None else dict(payload)
    except ValidationError as exc:
        raise ValidationError(
            f"The {name} unit {unit_id!r} cannot be pushed as it stands: {exc}"
            f"{_settings_source(context.paths, name, exc)}"
        ) from exc


def _settings_source(paths: ProjectPaths, name: str, refusal: ValidationError) -> str:
    """Where the settings leaf a settings family's refusal names is set, or ``""``."""
    if name not in families.SETTINGS_FAMILIES or not isinstance(
        refusal, families.ShapeError
    ):
        return ""
    layers = paths.settings_layers()
    if refusal.field in layers["project"]:
        where = paths.config_path
    elif refusal.field in layers["user"]:
        where = global_config.global_config_path()
    else:
        return ""
    return f" The {refusal.field!r} setting is set in {where}; correct it there."


def _refuse_shared_stamps(paths: ProjectPaths) -> None:
    """Refuse a workspace in which two working directories carry one stamp.

    A stamp names one directory (sharing.md §"File anchors"), so a second one
    carrying it — a copy kept beside the original — leaves the loop's working
    directory ambiguous, and the capture names every directory that claims it.
    """
    for dir_kind in WORKING_DIR_KINDS:
        stamped = stamped_directories(paths.root / dir_kind)
        for (target, revision), directories in sorted(stamped.items()):
            if len(directories) > 1:
                names = ", ".join(
                    directory.relative_to(paths.root).as_posix()
                    for directory in directories
                )
                raise ConflictError(
                    f"{names} carry one working-directory stamp, Goal {target} "
                    f"revision {revision}. A stamp names one directory: remove all "
                    "but one of them, or the `.openphysics-target` file from all but "
                    "one, and share again."
                )


def _manifest_scope(scope: Sequence[ScopeKey]) -> tuple[ScopeKey, ...]:
    keys = sorted(set(scope))
    unknown = [key for key in keys if key not in _SCOPE_KEYS]
    if unknown:
        raise ValidationError(
            f"unknown scope key: {', '.join(repr(key) for key in unknown)}"
        )
    return tuple(keys)  # type: ignore[return-value]


def _admitted(family: Any, scope: Sequence[ScopeKey]) -> bool:
    """Whether the effective scope being captured carries this family."""
    if family.category != "optional":
        return True
    key = families.SCOPE_KEY_BY_FAMILY.get(family.name)
    if key is None:
        raise ValidationError(
            f"the optional {family.name} family carries no scope key"
        )
    return key in scope


class _Kept:
    """What a pass over one file keeps beside its hash: the bytes it read, up to
    ``limit``, and how many it read."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.size = 0
        self._chunks: list[bytes] | None = []

    def restart(self) -> None:
        self.size = 0
        self._chunks = []

    def take(self, chunk: bytes) -> None:
        self.size += len(chunk)
        if self._chunks is not None:
            if self.size > self.limit:
                self._chunks = None
            else:
                self._chunks.append(chunk)

    def data(self) -> bytes | None:
        return None if self._chunks is None else b"".join(self._chunks)


def _absorb_file(
    objects_root: Path | None, source: Path, objects: dict[str, str], kept: _Kept | None = None
) -> str:
    """Read ``source``, hashing it, and copy it into the staging object store.

    The source's ``(size, mtime_ns)`` is read before and after the read; a pass
    the source moved across is discarded and taken again, so neither the hash nor
    the copy is taken across a writer's change. A pass that finds the source gone
    counts the same way, and a source still gone at the last attempt refuses the
    capture. With no staging root the bytes are only hashed; ``kept`` keeps
    what the pass the hash is taken over read.
    """
    temporary: Path | None = None
    if objects_root is not None:
        objects_root.mkdir(parents=True, exist_ok=True)
        temporary = objects_root / f".capture-{uuid4().hex[:12]}.tmp"
    gone = False
    try:
        for _ in range(_CAPTURE_COPY_ATTEMPTS):
            try:
                before = _file_signature(source)
                reader = open(source, "rb", opener=_open_unfollowed)
            except _GONE:
                gone = True
                continue
            except OSError as exc:
                raise unreadable(source, exc) from exc
            digest = hashlib.sha256()
            if kept is not None:
                kept.restart()
            with reader:
                writer = open(temporary, "wb") if temporary is not None else None
                try:
                    while True:
                        try:
                            chunk = reader.read(_COPY_CHUNK)
                        except OSError as exc:
                            raise unreadable(source, exc) from exc
                        if not chunk:
                            break
                        digest.update(chunk)
                        if kept is not None:
                            kept.take(chunk)
                        if writer is not None:
                            writer.write(chunk)
                finally:
                    if writer is not None:
                        writer.close()
            try:
                after = _file_signature(source)
            except _GONE:
                gone = True
                continue
            except OSError as exc:
                raise unreadable(source, exc) from exc
            gone = False
            if after != before:
                continue
            object_hash = digest.hexdigest()
            if temporary is None:
                return object_hash
            path = _object_path(objects_root, object_hash)
            if path.is_file():
                temporary.unlink(missing_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                os.replace(temporary, path)
            objects[object_hash] = str(path)
            return object_hash
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    if gone:
        raise CaptureUnstableError(
            f"{source} was planned and was gone when it was read, across "
            f"{_CAPTURE_COPY_ATTEMPTS} attempts"
        )
    raise CaptureUnstableError(
        f"{source} kept changing while it was read, across "
        f"{_CAPTURE_COPY_ATTEMPTS} attempts"
    )


def _absorb_directory(
    objects_root: Path | None,
    root: Path,
    objects: dict[str, str],
    *,
    file_root: bool,
    sizes: dict[str, int] | None = None,
) -> list[list[str]]:
    """Read a planned root in the shape it was planned and return its listing.

    A root planned as one file — an import root copied from a single file — lists
    as one entry under its own name; a root planned as a directory lists every
    regular file under it, following no symbolic link and entering no directory
    the coverage table makes local. A planned root that is
    gone, or that is there in the other shape, changed after it was planned, and
    is refused as a file that keeps moving is: the capture stops rather than
    publish a directory with no members, or an object that says one shape and
    lists the other. ``sizes`` takes each member's size, by its listed path.
    """

    def absorbed(relative: str, source: Path) -> list[str]:
        kept = None if sizes is None else _Kept(0)
        digest = _absorb_file(objects_root, source, objects, kept)
        if sizes is not None and kept is not None:
            sizes[relative] = kept.size
        return [relative, digest]

    kind = path_kind(root)
    if file_root and kind == "file":
        return [absorbed(root.name, root)]
    if not file_root and kind == "directory":
        return [absorbed(relative, root / relative) for relative in walk_files(root)]
    if kind is None:
        raise CaptureUnstableError(f"{root} was planned and was gone when it was read")
    planned = "one file" if file_root else "a directory"
    raise CaptureUnstableError(
        f"{root} was planned as {planned} and is not one when it is read"
    )


def _object_path(objects_root: Path, object_hash: str) -> Path:
    return objects_root / object_hash[:2] / object_hash


def _file_signature(path: Path) -> tuple[int, int]:
    """A planned file's ``(size, mtime_ns)``, the file itself and never a link.

    A file swapped for a link after it was planned is refused, so no byte is
    read through the link (`sharing.md` §"Capture").
    """
    status = os.lstat(path)
    if stat_module.S_ISLNK(status.st_mode):
        raise CaptureUnstableError(
            f"{path} was planned as a file and is a symbolic link when it is read"
        )
    return (status.st_size, status.st_mtime_ns)


#: Open without following a link at the last component, where the platform can.
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


def _open_unfollowed(path: str, flags: int) -> int:
    return os.open(path, flags | _NOFOLLOW)


__all__ = [
    "OBSERVED_REVISIONS",
    "SIGNATURE_REVISION_KEYS",
    "build_manifest",
    "capture",
    "FileRead",
    "file_object_hash",
    "file_object_read",
    "input_signature",
    "planned_files",
    "root_listing",
    "root_members",
    "stable_install_read",
    "workspace_signature",
]
