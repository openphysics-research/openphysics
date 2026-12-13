"""The shared vocabulary of the sharing library.

Every literal alias and every record shape the sharing contract names, in one
place, so the origin store, the family serializers, the closure, the Diff, the
reconciliation planner, the bookkeeping surface and the operations all speak of
a checkpoint, a unit, an anchor and a disposition in the same terms.

Declarations, with the one counter rule every reporting module shares: the
modules that own each concern carry the behavior.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol

if TYPE_CHECKING:  # pragma: no cover - typing only
    import sqlite3

    from ..project import ProjectPaths
    from ..store import OpenPhysicsStore
    from .origin import OriginStore


# --- literal aliases ------------------------------------------------------

#: An origin's audience, fixed when the origin is created. It caps which
#: optional scope keys a checkpoint published there may carry.
Audience = Literal["personal", "collaborators"]

#: The closed set of optional-inclusion scope keys. The research graph is in
#: scope for every origin and needs no key.
ScopeKey = Literal[
    "preferences",
    "user_notes",
    "main_agent",
    "restricted_literature",
    "presentation",
    "bookkeeping",
]

#: How the data-model coverage table classifies a column, settings leaf or file
#: class. `local` and `projection` name material no family carries.
Category = Literal["research_state", "optional", "local", "projection"]

#: The categories a family may declare.
FamilyCategory = Literal["research_state", "optional"]

#: How a family is published: one canonical-JSON object per portable identity,
#: one entry per file under an anchor, or one entry per directory carried whole.
FamilyShape = Literal["unit", "file", "directory"]

#: What a file entry's path is relative to. The anchor is what survives a local
#: rename of the directory or folder the file sits in.
AnchorKind = Literal["project", "working_dir", "paper_dir"]

#: How a published reference-bearing field travels. A `live` reference names
#: another unit by portable identity and is remapped through an operation's
#: identity substitutions; a `snapshot` is a value captured at write time and
#: travels verbatim with its original subject; `prose` is authored text.
ReferenceKind = Literal["live", "snapshot", "prose"]

#: Whether a provenance entry integrated its source whole, within the scope it
#: records, or carried an identified set of units from it.
ProvenanceKind = Literal["full", "units"]

#: What was decided about an offered unit.
Disposition = Literal["retained", "rejected"]

#: What was decided about a recognized removal.
RemovalDecision = Literal["kept_flagged", "deleted"]

#: The two identity events a comparison of the resulting snapshot cannot
#: recover, so they are recorded below unit level.
IdentityEventKind = Literal["substitution", "removal"]

#: How discovery classifies a checkpoint file it found in an origin.
ArrivalState = Literal["complete", "arriving", "invalid", "unsupported"]

#: The review-trust selection policies. `higher` is the default, and the
#: `prefer_source` fallback.
TrustPolicy = Literal["higher", "lower", "prefer_source", "individual"]

#: How far a Push attempt got. A `previewed` attempt is the Push preview and is
#: never resumed; confirming it against the origin's draft — its selected scope
#: and the provenance it gives — moves it to `prepared`. Publication is the
#: irreversible boundary between `objects_written` and `published`.
PublishState = Literal[
    "previewed",
    "prepared",
    "objects_written",
    "published",
    "recorded",
    "abandoned",
]

#: How far an install got. The write transaction that moves the marker to
#: `finishing` is the durable decision.
InstallPhase = Literal["staging", "committing", "finishing"]

#: Which operation holds the install marker.
InstallOperation = Literal["pull", "move_base", "restore"]

#: Whether a family's Diff compared the two sides, or one side's effective
#: scope omitted the category and supplies no comparison value.
DiffCoverage = Literal["compared", "omitted_left", "omitted_right", "omitted_both"]

#: What a reconciliation choice decides: a whole unit (its `addition`, an
#: offered `update`, or conflicting `alternatives`), a recognized `removal`, one
#: metadata `field`, a `relationship` set, a `non_ordered` assessment, a node's
#: `lock` or `review`, a `label` disambiguation, or the `support` a written unit
#: requires.
ChoiceKind = Literal[
    "addition",
    "update",
    "alternatives",
    "removal",
    "field",
    "relationship",
    "non_ordered",
    "lock",
    "review",
    "label",
    "support",
    "overlap",
]

#: The stages an operation reports as it runs, each the sharing contract's own
#: name for the work (sharing.md § Progress): a Push preview's capture; a Push
#: confirmation's five steps; the checkpoints an operation reads, what it
#: compares, and its plan; an install's phases.
ProgressStage = Literal[
    "capturing",
    "building",
    "confirming",
    "writing_objects",
    "verifying",
    "writing_checkpoint",
    "recording",
    "materializing",
    "comparing",
    "planning",
    "staging",
    "committing",
    "finishing",
]


# --- progress -------------------------------------------------------------


class Progress(Protocol):
    """Where an operation reports the stage it is in as it runs.

    ``done`` of ``total`` counts the stage's objects, files, journal steps or
    checkpoints where it has a counter; ``detail`` names what the stage is on,
    where it names anything (sharing.md § Progress).
    """

    def stage(
        self,
        name: ProgressStage,
        *,
        done: int | None = None,
        total: int | None = None,
        detail: str | None = None,
    ) -> None: ...


class _NoProgress:
    """The progress that reports nowhere."""

    def stage(
        self,
        name: ProgressStage,
        *,
        done: int | None = None,
        total: int | None = None,
        detail: str | None = None,
    ) -> None:
        return None


#: The default of every entry point that takes a ``progress`` keyword.
NO_PROGRESS: Progress = _NoProgress()

#: A counter of work done per object is reported at most once per this many
#: objects, the batch `origin.write_objects` makes durable together.
OBJECTS_PER_REPORT = 1024

#: A counter of work done per file or journal step is reported at most once per
#: this many.
FILES_PER_REPORT = 64


def report_count(
    progress: Progress, stage: ProgressStage, done: int, total: int, *, every: int
) -> None:
    """Report ``done`` of ``total`` where ``done`` is a multiple of ``every`` or
    the work is complete: the one counter rule of sharing.md § Progress."""
    if done % every == 0 or done == total:
        progress.stage(stage, done=done, total=total)


# --- origins and checkpoints ----------------------------------------------


@dataclass(frozen=True)
class OriginIdentity:
    """An origin's own record, read from its identity file."""

    origin_id: str
    label: str
    audience: Audience
    format_version: int
    created_at: str


@dataclass(frozen=True)
class FileAnchor:
    """What a file entry's path is relative to.

    `working_dir` carries the Goal id, its revision, and which of the two
    per-target working directories it is; `paper_dir` carries a literature
    entry's identity.
    """

    kind: AnchorKind
    target: str | None = None
    revision: int | None = None
    dir: Literal["calculations", "code"] | None = None
    paper: str | None = None


@dataclass(frozen=True)
class UnitRef:
    """One unit, by its family and its portable identity."""

    family: str
    unit_id: str


@dataclass(frozen=True)
class FileEntry:
    """One file an install writes: its family, where it lands, and its object."""

    family: str
    anchor: FileAnchor
    path: str
    object_hash: str


@dataclass(frozen=True)
class IdentityEvent:
    """A substitution or a removal decided inside a retained unit.

    `source_ref` is the identity or path in the source checkpoint. `local_ref`
    is the identity or path the retained alternative received, and is absent on
    a removal, which carries `decision` instead.
    """

    kind: IdentityEventKind
    member_family: str
    source_ref: str
    local_ref: str | None = None
    decision: RemovalDecision | None = None


@dataclass(frozen=True)
class UnitDisposition:
    """What was decided about one offered unit, with its identity events."""

    unit: UnitRef
    disposition: Disposition
    events: tuple[IdentityEvent, ...] = ()


@dataclass(frozen=True)
class ProvenanceEntry:
    """One source considered by the integration this checkpoint records.

    A `full` entry is an integration parent and covers its source's whole state
    within `scope`; a `units` entry covers exactly the units it lists. Zero
    order is the event-free adopted source; positive orders preserve local
    consideration chronology. A merged source keeps its adopted coverage and
    the consideration's original kind and coverage beside its raw dispositions.
    """

    source: str
    kind: ProvenanceKind
    scope: tuple[ScopeKey, ...] = ()
    units: tuple[UnitDisposition, ...] = ()
    order: int = 0
    adopted_scope: tuple[ScopeKey, ...] | None = None
    considered_scope: tuple[ScopeKey, ...] | None = None
    considered_kind: ProvenanceKind | None = None


@dataclass(frozen=True)
class CreatedWith:
    """The versions of the system that made a Push: the backend distribution,
    and the frontend that spawned the daemon, `None` where none did."""

    backend: str
    frontend: str | None = None


@dataclass(frozen=True)
class CheckpointDatabase:
    """A checkpoint's database as its manifest names it: the object hash and
    size of the compressed file in the origin, the database's size before
    compression, which bounds its decompression, and the `SCHEMA_VERSION` the
    sender's build wrote it at."""

    hash: str
    size: int
    raw_size: int
    schema_version: int


@dataclass(frozen=True)
class Manifest:
    """The facts about a checkpoint, its `checkpoint.json`. Its canonical-JSON
    bytes hash to the checkpoint's identity, and it names its database's hash,
    so the identity covers the checkpoint's data too."""

    format_version: int
    origin: str
    collaborator_name: str
    created_at: str
    created_with: CreatedWith
    database: CheckpointDatabase
    scope: tuple[ScopeKey, ...] = ()
    settings: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    provenance: tuple[ProvenanceEntry, ...] = ()


@dataclass(frozen=True)
class Checkpoint:
    """A manifest under the identity its bytes hash to."""

    checkpoint_id: str
    manifest: Manifest


@dataclass(frozen=True)
class CheckpointNote:
    """A checkpoint's label and message, kept beside it in the origin.

    The user's convenience and no part of the checkpoint: it enters no hash,
    no provenance and no plan. Each field carries when it was last set and the
    collaborator name that set it; a field never set is the empty string with
    neither.
    """

    label: str = ""
    label_changed_at: str | None = None
    label_changed_by: str | None = None
    message: str = ""
    message_changed_at: str | None = None
    message_changed_by: str | None = None


@dataclass(frozen=True)
class ObjectSignature:
    """An object's cheap identity on disk, for the arrival settle comparison.

    `first_seen_at` is the pass that first observed the object at this
    signature, which is where the settle window is measured from. It is carried
    forward while the signature holds and restarts when it moves.
    """

    object_hash: str
    size: int
    mtime_ns: int
    first_seen_at: str = ""

    @property
    def identity(self) -> tuple[str, int, int]:
        """What "unchanged" compares: the object and its bytes on disk."""
        return (self.object_hash, self.size, self.mtime_ns)


@dataclass(frozen=True)
class Arrival:
    """How discovery classified one checkpoint file, and why.

    `missing_objects` names the object hashes that could not be read, and
    `unverified` the files that read whole and hashed wrong, the database among
    them, or a database shorter than its size, each with the signature the next
    pass compares against and the time its window opened. `observed_at` is the
    pass's own timestamp, which supplies the settle interval. `local_failure`
    is set where the state and the detail are those of a local failure met in
    this pass.
    """

    checkpoint_id: str
    state: ArrivalState
    detail: str = ""
    missing_objects: tuple[str, ...] = ()
    unverified: tuple[ObjectSignature, ...] = ()
    observed_at: str = ""
    database_modified: bool = False
    local_failure: bool = False


# --- capture --------------------------------------------------------------


@dataclass(frozen=True)
class CaptureContext:
    """What a family serializer reads from.

    `scope` is the effective scope of the checkpoint being captured, so an
    optional family knows whether its key is included. `origin_id` is the
    origin the capture is for, which `workspace_bookkeeping` excludes from its
    units; a comparison state built from a materialization has none.
    `connection` is the read transaction the operation opened, where it opened
    one: a capture must represent one coherent combination of records and
    files, so a serializer reads the store through this connection whenever it
    is there.
    """

    store: OpenPhysicsStore
    paths: ProjectPaths
    scope: tuple[ScopeKey, ...] = ()
    origin_id: str | None = None
    connection: sqlite3.Connection | None = None


@dataclass(frozen=True)
class FilePlan:
    """One file a file family offers for capture, before it is hashed."""

    family: str
    anchor: FileAnchor
    path: str
    source: str


@dataclass(frozen=True)
class DirectoryPlan:
    """One directory a directory family offers for capture, before it is hashed.

    `fields` carries the family's own fields, which the directory's object holds
    beside its member listing.
    """

    family: str
    unit_id: str
    path: str
    source: str
    fields: Mapping[str, Any] = field(default_factory=dict)


#: One deserialized unit, in the shape an owner's ``apply_shared_<plural>`` bulk
#: helper takes: the family's own live columns by name, plus one key per child
#: collection named for the child table. Live references are still portable
#: identities, which the owner resolves to local row ids.
SharedRow = Mapping[str, Any]


@dataclass(frozen=True)
class CapturedSnapshot:
    """What the sender's build of a checkpoint's database reports.

    `database_path` is the staged compressed database and `database` its
    manifest record; `settings` the settings families' payloads the manifest
    carries; `objects` maps each file object's hash to the staged file holding
    its bytes, so publication copies rather than reads the workspace again.
    """

    database_path: str
    database: CheckpointDatabase
    settings: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    objects: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Materialization:
    """A checkpoint's database, copied locally, verified and converted.

    `origin` is the handle its file bytes are read from, by the hashes its
    database names. `source_key` binds the copied origin identity, folder and
    manifest/database generations. `database_modified` is set where the copy
    did not hash to the manifest's `database.hash` and was read because it is
    well-formed.
    """

    root: str
    db_path: str
    checkpoint: Checkpoint
    origin: OriginStore
    source_key: tuple[Any, ...]
    database_modified: bool = False


@dataclass(frozen=True)
class ComparableState:
    """One side of a Diff: the workspace, or a materialized checkpoint.

    `label` is what the result names the side by — `workspace`, or
    `<origin id>:<checkpoint id>`. `checkpoint` is the materialized checkpoint,
    and `None` for the workspace; `origin` is the handle a materialized side's
    file bytes are read from, and `None` for the workspace.
    """

    label: str
    context: CaptureContext
    checkpoint: Checkpoint | None = None
    origin: OriginStore | None = None


# --- history --------------------------------------------------------------


@dataclass(frozen=True)
class ComparisonStates:
    """The already-considered checkpoints an incoming checkpoint is compared against.

    Each answer names the most recent checkpoints the draft's history covers
    that part of the incoming material through: `research` for the research
    state as a whole, `scopes` for each optional scope key with an answer, and
    `units` for each contribution unit whose answer differs from its
    category's. An empty answer means no covered common history; more than one
    means the comparison is ambiguous.
    """

    incoming: str
    research: tuple[str, ...] = ()
    scopes: Mapping[ScopeKey, tuple[str, ...]] = field(default_factory=dict)
    units: Mapping[UnitRef, tuple[str, ...]] = field(default_factory=dict)

    @property
    def ambiguous(self) -> bool:
        """Whether any part of the material has more than one comparison state."""
        answers = (self.research, *self.scopes.values(), *self.units.values())
        return any(len(answer) > 1 for answer in answers)


@dataclass(frozen=True)
class RecordedDisposition:
    """A disposition the draft's history records about a checkpoint's unit.

    `source` is the checkpoint the record is about. `recorded_in` is the
    checkpoint whose provenance entry records it, or `None` for the draft's own
    pending row.
    """

    source: str
    recorded_in: str | None
    disposition: UnitDisposition


@dataclass(frozen=True)
class Holding:
    """How a side and the workspace each hold one member of a checkpoint the
    draft's history covers: `side` the identities the side's checkpoint holds
    it under, composed along its lineage, `workspace` those the workspace holds
    it under, composed through the draft's history (`history.held_identities`).
    `routes`, when present, is the authoritative relation pairing incoming
    identities with workspace identities; the sets are its projections. When
    absent, every side identity corresponds to every workspace identity.
    """

    side: frozenset[str]
    workspace: frozenset[str]
    routes: frozenset[tuple[str, str]] | None = None


class HeldIdentities(Protocol):
    """`history.held_identities`' answer for one checkpoint, which the
    planners align that checkpoint's side by.

    `named` holds the `Holding` of every member a substitution names, by the
    checkpoint whose member it is, its family and its identity; `held` answers
    any member, under the contribution unit it lies under there, `None` where
    the draft does not cover it or the checkpoint's lineage does not carry it.
    """

    named: Mapping[tuple[str, str, str], Holding]

    def held(
        self, source: str, family: str, member: str, unit: UnitRef
    ) -> Holding | None: ...

    def before_consideration(self, source: str) -> HeldIdentities:
        """An auxiliary view for finding the decision a Revisit reopens.

        The named consideration's identity events are set aside here, and
        pending considerations at or after it are excluded. Current holdings
        remain the authority for the copies the workspace actually keeps.
        """
        ...


# --- bookkeeping ----------------------------------------------------------


@dataclass(frozen=True)
class PendingSource:
    """A considered source awaiting the next Push to this origin.

    `consideration_seq` orders the origin's considerations: a row with a larger
    one was considered later. `research_published` says a Push under a narrower
    scope has published the source's research state, so the row stands only for
    its remaining keys.
    """

    pending_source_id: str
    source_checkpoint: str
    kind: ProvenanceKind
    scope: tuple[ScopeKey, ...] = ()
    revisit: bool = False
    considered_at: str = ""
    units: tuple[UnitDisposition, ...] = ()
    research_published: bool = False
    consideration_seq: int = 0


@dataclass(frozen=True)
class OriginDraft:
    """An origin's draft of its next checkpoint.

    `scope` is what the next Push selects; `base_scope` is what the base was
    adopted under, which its provenance entry is built from.
    """

    origin_id: str
    base_checkpoint: str | None
    scope: tuple[ScopeKey, ...] = ()
    base_scope: tuple[ScopeKey, ...] = ()
    pending_sources: tuple[PendingSource, ...] = ()


@dataclass(frozen=True)
class PublishAttempt:
    """One Push attempt, with the manifest a retry republishes.

    The attempt's scope is its manifest's; confirming it compares that scope
    and the manifest's provenance with the origin's draft.
    """

    attempt_id: str
    origin_id: str
    checkpoint_id: str
    manifest: Manifest
    state: PublishState
    detail: str = ""


# --- comparison and reconciliation ----------------------------------------


@dataclass(frozen=True)
class UnitDiff:
    """One unit that differs between the two compared states."""

    unit: UnitRef
    fields: tuple[str, ...] = ()


@dataclass(frozen=True)
class FileDiff:
    """One file entry of a file family that differs between the two states.

    A directory family's entry is a `UnitRef` carrying its family's unit id.
    """

    family: str
    anchor: FileAnchor
    path: str


@dataclass(frozen=True)
class FamilyDiff:
    """One family's comparison, with the coverage the two scopes allow."""

    family: str
    coverage: DiffCoverage
    added: tuple[UnitRef | FileDiff, ...] = ()
    removed: tuple[UnitRef | FileDiff, ...] = ()
    changed: tuple[UnitDiff | FileDiff, ...] = ()


@dataclass(frozen=True)
class DiffResult:
    """A structured comparison of two compatible logical states.

    `names` holds each entry's display name by its family and identity, a
    file's identity being its file unit id: an entry `right` holds is named as
    `right` holds it, a removed one as `left` does.
    """

    left: str
    right: str
    families: Mapping[str, FamilyDiff] = field(default_factory=dict)
    names: Mapping[tuple[str, str], str] = field(default_factory=dict)
    # Native side references where alignment changed an entry's displayed ref.
    side_units: Mapping[tuple[str, str], tuple[UnitRef | None, UnitRef | None]] = field(default_factory=dict)


@dataclass(frozen=True)
class Choice:
    """One decision a reconciliation preview offers, under a stable id.

    `options` are the answers it takes: `workspace` and the labels of the sides
    proposing material, `keep_both`, `kept_flagged` and `deleted`, `suffix`, or
    `include` and `exclude`, as its kind admits. `default` is the selection in
    the absence of an answer, or `None` when one is required. `selected` is the
    default or the answer given, and `None` while unresolved. `sources` are the
    sides whose material the choice concerns, `contribution` the contribution
    unit covering it, `fields` the fields it decides, and `related` the other
    unit a `support` or `overlap` choice names. `keep_both_withheld` is true on
    the `unit:` choice of a file the workspace holds whose family does not carry
    the renamed path a kept copy would take, so that it offers no `keep_both`
    (sharing.md, § Keep-both, removals and support).
    """

    choice_id: str
    kind: ChoiceKind
    unit: UnitRef
    options: tuple[str, ...]
    selected: str | None = None
    sources: tuple[str, ...] = ()
    contribution: UnitRef | None = None
    fields: tuple[str, ...] = ()
    related: UnitRef | None = None
    keep_both_withheld: bool = False
    default: str | None = None


@dataclass(frozen=True)
class InstallPlan:
    """An accepted candidate, ready to stage.

    `rows` holds the written units deserialized by family, `files` the file
    entries to write — each member of a directory written whole among them,
    under a `project` anchor — and `directories` the roots written whole.
    `deletions` are the plan's, `settings` each settings family's leaves, and
    `scope` the effective scope the operation considered. `bookkeeping` is what
    the operation decided about each unit of its source — a Pull's checkpoint, a
    Move Base's target — and a Move Base's `carried` and `from_old_base` are the
    workspace's and the old base's. `reviews` holds, for each node whose review
    pass the plan selected from the incoming side, that side's dependencies of
    the node with the statement digest it held for each. `stage_content_dirty`
    holds the final per-product freshness decisions, applied after all rows.
    `signature` and `draft` are the preview's, which the commit checks again.
    `restored` is a
    restore's: the checkpoint's `workspace_bookkeeping` units its commit
    recreates the other origins' drafts from.
    """

    operation: InstallOperation
    origin_id: str
    checkpoint_id: str
    plan: ReconciliationPlan
    scope: tuple[ScopeKey, ...] = ()
    revisit: bool = False
    rows: Mapping[str, tuple[SharedRow, ...]] = field(default_factory=dict)
    files: tuple[FileEntry, ...] = ()
    directories: tuple[str, ...] = ()
    deletions: tuple[UnitRef, ...] = ()
    settings: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    bookkeeping: tuple[UnitDisposition, ...] = ()
    carried: tuple[UnitDisposition, ...] = ()
    from_old_base: tuple[UnitDisposition, ...] = ()
    old_base: str | None = None
    reviews: Mapping[str, Mapping[str, Mapping[str, str]]] = field(default_factory=dict)
    stage_content_dirty: Mapping[str, Mapping[str, bool]] = field(default_factory=dict)
    signature: str = ""
    draft: OriginDraft | None = None
    restored: tuple[Mapping[str, Any], ...] = ()


@dataclass(frozen=True)
class ReconciliationPlan:
    """The proposed result of an operation, as the preview shows it.

    `sources` are the labels of the incoming sides. `selections` names the chosen
    side, or keeping both, per divergent unit; `substitutions` and `removals` are
    the identity events the dispositions record; `assessments` holds each node's
    selected review state, lock and concerns, and `non_ordered` each disagreeing
    non-ordered value's `fields`, the `selected` side and each side's value in
    `candidates`. `choices` holds every decision the preview
    offers by its stable id, `unresolved` the ids no default settles, and
    `conflicts` the conflicting `support:` and `overlap:` choices, none of which applies, in
    sets: an `include` that cannot be carried out alone, and the others two to a
    set when their answers name a common unit, directly or through others of
    them.
    `writes` is the resolved payload of every unit whose result differs from the
    workspace, keyed `<family>:<unit id>` under its resulting identity, and
    `deletions` the units the result drops. `stage_content_dirty` holds each
    resolved Stage's product flags over the final assembled contents, including
    Stages without a row write. `basis` is the planner's own
    comparison, which `apply_choices` resolves again.
    """

    operation: Literal["pull", "move_base"] = "pull"
    sources: tuple[str, ...] = ()
    selections: Mapping[str, str] = field(default_factory=dict)
    substitutions: tuple[IdentityEvent, ...] = ()
    removals: tuple[IdentityEvent, ...] = ()
    label_renames: Mapping[str, str] = field(default_factory=dict)
    assessments: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    non_ordered: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    trust_policy: TrustPolicy = "higher"
    prefer_source: str | None = None
    choices: Mapping[str, Choice] = field(default_factory=dict)
    unresolved: tuple[str, ...] = ()
    conflicts: tuple[tuple[str, ...], ...] = ()
    writes: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    deletions: tuple[UnitRef, ...] = ()
    stage_content_dirty: Mapping[str, Mapping[str, bool]] = field(default_factory=dict)
    basis: Any = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class RunningAgents:
    """The agents running in the workspace when a preview was built.

    `goals` holds each Goal `inflight`, as `(target_id, label)`, and
    `main_sessions` each main session in a turn, by `session_id`. A Pull or
    Move Base preview carries it so the user is told to make sure no agents
    run while the operation is performed (ruling R51).
    """

    goals: tuple[tuple[str, str], ...] = ()
    main_sessions: tuple[str, ...] = ()


@dataclass(frozen=True)
class Preview:
    """A Pull or Move Base candidate, held for the user's review.

    `scope` is the effective scope the operation considers, `draft` the origin
    draft it was built against, and `signature` the input signature of the
    local inputs. `plan` is resolved under `choices`, and is `None` for an
    ordinary repeat, whose `noop` is set. `materializations` are the
    checkpoints the plan was built from, by checkpoint id; `comparison` is the
    comparison states it was decided against — a Pull's, and a Move Base's for
    its pending material — and `carried` a Move Base's contribution closure.
    `inputs` holds each choice's input digest, which a refresh compares,
    `running_agents` the agents running in the workspace as it was built,
    `database_modified` whether the selected checkpoint's materialization was
    read though its database does not hash to the manifest's value, which its
    apply asks the user about, and `notice` the reason a preview was refreshed:
    changed inputs during Resolve or Apply, an install refusal, or answers
    leaving a choice unresolved. `modified_reads` names the other checkpoints
    it read so, which no apply asks about.
    """

    preview_id: str
    operation: Literal["pull", "move_base"]
    origin_id: str
    checkpoint_id: str
    scope: tuple[ScopeKey, ...]
    draft: OriginDraft
    signature: str
    plan: ReconciliationPlan | None = None
    materializations: Mapping[str, Materialization] = field(default_factory=dict)
    choices: Mapping[str, str] = field(default_factory=dict)
    comparison: ComparisonStates | None = None
    carried: tuple[UnitRef, ...] = ()
    revisit: bool = False
    policy: TrustPolicy = "higher"
    prefer_source: str | None = None
    inputs: Mapping[str, str] = field(default_factory=dict)
    running_agents: RunningAgents = field(default_factory=RunningAgents)
    database_modified: bool = False
    noop: bool = False
    notice: str = ""

    @property
    def modified_reads(self) -> tuple[str, ...]:
        """The checkpoints this preview read besides its selected one — its base
        and those its comparison names — whose materialization was read though
        its database does not hash to the manifest's value, in the order the
        preview read them."""
        return tuple(
            checkpoint_id
            for checkpoint_id, materialization in self.materializations.items()
            if checkpoint_id != self.checkpoint_id and materialization.database_modified
        )

__all__ = [
    "AnchorKind",
    "Arrival",
    "ArrivalState",
    "Audience",
    "CaptureContext",
    "CapturedSnapshot",
    "Category",
    "Choice",
    "ChoiceKind",
    "ComparableState",
    "ComparisonStates",
    "Checkpoint",
    "CheckpointDatabase",
    "CheckpointNote",
    "CreatedWith",
    "DiffCoverage",
    "DiffResult",
    "DirectoryPlan",
    "Disposition",
    "FamilyCategory",
    "FamilyDiff",
    "FamilyShape",
    "FileAnchor",
    "FileDiff",
    "FileEntry",
    "FilePlan",
    "FILES_PER_REPORT",
    "HeldIdentities",
    "Holding",
    "IdentityEvent",
    "IdentityEventKind",
    "InstallOperation",
    "InstallPhase",
    "InstallPlan",
    "Manifest",
    "Materialization",
    "NO_PROGRESS",
    "OBJECTS_PER_REPORT",
    "ObjectSignature",
    "OriginDraft",
    "OriginIdentity",
    "PendingSource",
    "Preview",
    "Progress",
    "ProgressStage",
    "ProvenanceEntry",
    "ProvenanceKind",
    "PublishAttempt",
    "PublishState",
    "ReconciliationPlan",
    "RecordedDisposition",
    "ReferenceKind",
    "RemovalDecision",
    "report_count",
    "RunningAgents",
    "ScopeKey",
    "SharedRow",
    "TrustPolicy",
    "UnitDiff",
    "UnitDisposition",
    "UnitRef",
]
