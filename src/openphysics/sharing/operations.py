"""Pull and Move Base as the daemon routes call them: preview, refresh, apply.

A preview is a prepared candidate: the reconciliation plan over the selected
checkpoint, the materializations it was built from, the answers given to its
choices, and the signature of the local inputs it read. Applying re-reads that
signature, the origin's draft and every captured source generation; where any
moved, the preview is built again and handed back instead of installed, keeping
each answer whose choice still decides the same inputs. Otherwise the plan is resolved under the
answers, turned into an install plan, and installed.

An ordinary repeat Pull — a checkpoint the draft's history already covers,
without Revisit — is a preview marked `noop` that installs nothing.

A checkpoint whose database was read though it does not hash to its manifest's
value is the user's call (ruling R63): its preview carries `database_modified`,
and its apply, or its restore, refuses with `DatabaseModifiedError` unless the
call carries `load_modified`, which answers that one call.

A restore adopts a checkpoint as the base of a fresh workspace: planned as a
Move Base onto it, every choice left open answered with the checkpoint's side,
and installed under the marker's `restore` operation, whose commit also
recreates the other origins' drafts the checkpoint carries.

The sharing contract's § Library API `operations.py` and § Preview validity own
these rules.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, get_args

from ..errors import (
    CheckpointInvalidError,
    ConflictError,
    DatabaseModifiedError,
    InstallIncompleteError,
    PreviewStaleError,
    ValidationError,
)
from ..project import ProjectPaths
from ..store import OpenPhysicsStore
from ..store._internal import new_uid
from . import bookkeeping, database, history
from .canonical import canonical_json
from .capture import workspace_signature
from .closure import adopted_scope, contribution_closure, move_base_seed
from .diff import (
    StateReads,
    comparable_checkpoint,
    comparable_workspace,
    logical_family,
    state_payloads,
)
from .families import FAMILY_NAMES, family_for
from .install import build_install_plan, install
from .materialize import counted, materialization_store, materialize
from .origin import OriginStore
from .reconcile import apply_choices, expand_answers, inspect_choice, plan_move_base, plan_pull
from .types import (
    NO_PROGRESS,
    CaptureContext,
    ComparableState,
    ComparisonStates,
    HeldIdentities,
    InstallOperation,
    InstallPlan,
    Materialization,
    OriginDraft,
    Preview,
    Progress,
    ReconciliationPlan,
    RunningAgents,
    ScopeKey,
    TrustPolicy,
    UnitRef,
)


#: How many times a preview is built again when the workspace moved while it was
#: being read, before the preview is refused.
_BUILD_ATTEMPTS = 3

#: The notice a preview carries when its signed inputs moved and it was built again.
MOVED_NOTICE = (
    "The inputs to this preview changed after it was prepared; the preview has "
    "been prepared again over the current state. Review it, and apply again."
)


# --- previews -------------------------------------------------------------


def preview_pull(
    store: OpenPhysicsStore,
    paths: ProjectPaths,
    origin_id: str,
    checkpoint_id: str,
    *,
    revisit: bool = False,
    policy: TrustPolicy = "higher",
    prefer_source: str | None = None,
    progress: Progress = NO_PROGRESS,
) -> Preview:
    """Prepare a Pull of one checkpoint into the workspace.

    Reports `materializing`, counting the checkpoint and those its comparison
    names, then `comparing` and `planning`; an ordinary repeat reports nothing.
    """
    return _preview_pull(
        store,
        paths,
        origin_id,
        checkpoint_id,
        revisit=revisit,
        policy=policy,
        prefer_source=prefer_source,
        progress=progress,
        carried=None,
    )


def _preview_pull(
    store: OpenPhysicsStore,
    paths: ProjectPaths,
    origin_id: str,
    checkpoint_id: str,
    *,
    revisit: bool,
    policy: TrustPolicy,
    prefer_source: str | None,
    progress: Progress,
    carried: _Carried | None,
) -> Preview:
    """`preview_pull`, keeping the answers ``carried`` brings where their
    choices' inputs still match."""
    _refuse_unknown_trust(policy, prefer_source)
    draft = bookkeeping.read_draft(store, origin_id)
    origin = bookkeeping.open_origin(store, origin_id)
    if not revisit and history.is_covered(origin, draft, checkpoint_id, draft.scope):
        return Preview(
            preview_id=new_uid("prev"),
            operation="pull",
            origin_id=origin_id,
            checkpoint_id=checkpoint_id,
            scope=draft.scope,
            draft=draft,
            signature="",
            revisit=False,
            policy=policy,
            prefer_source=prefer_source,
            running_agents=_running_agents(store),
            noop=True,
        )
    materialization = materialize(
        origin, checkpoint_id, paths, progress=counted(progress, 0, 1)
    )
    set_aside = (checkpoint_id,) if revisit else ()
    comparison = history.comparison_states(origin, draft, checkpoint_id, revisit=set_aside)
    materializations = _materialized(
        origin, paths, {checkpoint_id: materialization}, _named(comparison), progress
    )
    progress.stage("comparing")

    decided_against = _decided_against("pull", draft, comparison, ())

    def build() -> tuple[ReconciliationPlan, dict[str, str], dict[str, str]]:
        reads = StateReads()
        progress.stage("comparing")
        states = {
            named: comparable_checkpoint(materializations[named], draft.scope)
            for named in _named(comparison)
        }
        held = _held(origin, draft, [checkpoint_id, *_named(comparison)])
        workspace = comparable_workspace(store, paths, draft.scope)
        plan = plan_pull(
            workspace,
            [comparable_checkpoint(materialization, draft.scope)],
            comparison=[comparison],
            states=states,
            held=held,
            revisit=set_aside,
            policy=policy,
            prefer_source=prefer_source,
            progress=progress,
            reads=reads,
        )
        return _answered(workspace, plan, decided_against, carried, reads=reads)

    signature, (plan, inputs, kept) = _signed(store, paths, draft.scope, build)
    return Preview(
        preview_id=new_uid("prev"),
        operation="pull",
        origin_id=origin_id,
        checkpoint_id=checkpoint_id,
        scope=_effective(draft.scope, materialization),
        draft=draft,
        signature=signature,
        plan=plan,
        materializations=materializations,
        choices=kept,
        comparison=comparison,
        revisit=revisit,
        policy=policy,
        prefer_source=prefer_source,
        inputs=inputs,
        running_agents=_running_agents(store),
        database_modified=materialization.database_modified,
    )


def preview_move_base(
    store: OpenPhysicsStore,
    paths: ProjectPaths,
    origin_id: str,
    checkpoint_id: str,
    *,
    policy: TrustPolicy = "higher",
    prefer_source: str | None = None,
    progress: Progress = NO_PROGRESS,
) -> Preview:
    """Prepare a Move Base of the workspace's draft onto one checkpoint.

    The material the draft's pending sources hold boundaries for is compared
    with the target's comparison states, as a Pull of the target would compare
    it, so the decisions those Pulls recorded stand (ruling R28). Reports
    `materializing`, counting the target, the base and the checkpoints the
    comparison names, then `comparing` and `planning`.
    """
    return _preview_move_base(
        store,
        paths,
        origin_id,
        checkpoint_id,
        policy=policy,
        prefer_source=prefer_source,
        progress=progress,
        carried=None,
    )


def _preview_move_base(
    store: OpenPhysicsStore,
    paths: ProjectPaths,
    origin_id: str,
    checkpoint_id: str,
    *,
    policy: TrustPolicy,
    prefer_source: str | None,
    progress: Progress,
    carried: _Carried | None,
) -> Preview:
    """`preview_move_base`, keeping the answers ``carried`` brings where their
    choices' inputs still match."""
    _refuse_unknown_trust(policy, prefer_source)
    draft = bookkeeping.read_draft(store, origin_id)
    origin = bookkeeping.open_origin(store, origin_id)
    reads = 1 if draft.base_checkpoint is None else 2
    target = materialize(origin, checkpoint_id, paths, progress=counted(progress, 0, reads))
    base = (
        None
        if draft.base_checkpoint is None
        else materialize(
            origin, draft.base_checkpoint, paths, progress=counted(progress, 1, reads)
        )
    )
    pending = _pending_units(draft)
    comparison = history.comparison_states(origin, draft, checkpoint_id) if pending else None
    read = {checkpoint_id: target}
    if base is not None:
        read[base.checkpoint.checkpoint_id] = base
    materializations = _materialized(
        origin, paths, read, () if comparison is None else _named(comparison), progress
    )
    progress.stage("comparing")

    def build() -> tuple[
        ReconciliationPlan, tuple[UnitRef, ...], dict[str, str], dict[str, str]
    ]:
        reads = StateReads()
        progress.stage("comparing")
        context = CaptureContext(
            store=store, paths=paths, scope=draft.scope, origin_id=origin_id
        )
        seed = move_base_seed(context, draft, base, reads=reads)
        closure = contribution_closure(context, seed)
        held = _held(origin, draft, list(materializations))
        workspace = comparable_workspace(store, paths, draft.scope)
        plan = plan_move_base(
            workspace,
            comparable_checkpoint(target, draft.scope),
            None if base is None else comparable_checkpoint(base, adopted_scope(draft.scope, draft)),
            closure,
            pending=pending,
            comparison=comparison,
            states={
                named: comparable_checkpoint(materializations[named], draft.scope)
                for named in (() if comparison is None else _named(comparison))
            },
            held=held,
            policy=policy,
            prefer_source=prefer_source,
            progress=progress,
            reads=reads,
        )
        decided_against = _decided_against("move_base", draft, comparison, closure)
        resolved, inputs, kept = _answered(
            workspace, plan, decided_against, carried, reads=reads
        )
        return resolved, closure, inputs, kept

    signature, (plan, closure, inputs, kept) = _signed(store, paths, draft.scope, build)
    return Preview(
        preview_id=new_uid("prev"),
        operation="move_base",
        origin_id=origin_id,
        checkpoint_id=checkpoint_id,
        scope=_effective(draft.scope, target),
        draft=draft,
        signature=signature,
        plan=plan,
        materializations=materializations,
        choices=kept,
        comparison=comparison,
        carried=closure,
        policy=policy,
        prefer_source=prefer_source,
        inputs=inputs,
        running_agents=_running_agents(store),
        database_modified=target.database_modified,
    )


def refresh_preview(
    store: OpenPhysicsStore,
    paths: ProjectPaths,
    preview: Preview,
    choices: Mapping[str, str] | None = None,
    *,
    progress: Progress = NO_PROGRESS,
) -> Preview:
    """Build a preview again from its selection, keeping the answers still decided alike.

    The refreshed preview is a new candidate under a fresh `preview_id`: the
    answers carry over by choice id, and a request naming the preview it
    replaces does not reach it. An answer is kept where the rebuilt plan holds
    its choice with the inputs the preview recorded for it, a choice that only
    a kept answer raises among them. Reports as the preview it rebuilds does.
    """
    carried = _Carried(answers={**preview.choices, **(choices or {})}, inputs=preview.inputs)
    return replace(
        _rebuild(store, paths, preview, progress, carried), notice=MOVED_NOTICE
    )


def resolve_preview(
    store: OpenPhysicsStore,
    paths: ProjectPaths,
    preview: Preview,
    choices: Mapping[str, str],
    *,
    progress: Progress = NO_PROGRESS,
) -> Preview:
    """Resolve the current answers without staging or installing anything.

    ``choices`` replaces the explicit answers, so clearing an answer reopens
    its decision. The plan retains its minted identities across resolutions.
    Changed workspace inputs rebuild the preview with only matching answers.
    """
    if preview.noop or preview.plan is None:
        return preview
    bookkeeping.refuse_while_publishing(store, preview.origin_id)
    draft = bookkeeping.read_draft(store, preview.origin_id)
    compared = _compared(store, paths, draft.scope)
    signature = workspace_signature(store, paths, compared)
    candidate = replace(preview, choices=expand_answers(preview.plan, choices))
    if signature != preview.signature or draft != preview.draft:
        return refresh_preview(store, paths, candidate, progress=progress)
    progress.stage("planning")
    plan = apply_choices(preview.plan, choices, replace_answers=True)
    inputs = _inputs(
        comparable_workspace(store, paths, draft.scope),
        plan,
        _decided_against(
            preview.operation, preview.draft, preview.comparison, preview.carried
        ),
    )
    if workspace_signature(store, paths, compared) != signature:
        return refresh_preview(store, paths, candidate, progress=progress)
    return replace(
        candidate,
        preview_id=new_uid("prev"),
        plan=plan,
        inputs=inputs,
        running_agents=_running_agents(store),
        notice=None,
    )


def apply_preview(
    store: OpenPhysicsStore,
    paths: ProjectPaths,
    preview: Preview,
    choices: Mapping[str, str] | None = None,
    *,
    load_modified: bool = False,
    set_roster: Callable[[Sequence[Any]], Any] | None = None,
    validate_roster: Callable[[Sequence[Any]], Any] | None = None,
    progress: Progress = NO_PROGRESS,
) -> Preview | None:
    """Install a preview, or answer its refresh where its inputs moved.

    A preview whose `database_modified` is set installs only with
    ``load_modified``, the user's answer for this call alone; without it the
    apply refuses with `DatabaseModifiedError`, installing nothing and leaving
    the preview applicable.

    Every target, base and comparison generation is validated here; a changed
    source returns a refreshed proposal before the modified-database answer
    is considered. The exact validated copies are used by installation.
    The signature and the draft are read here, before anything is staged, and
    again inside the install's commit; an install that refuses with
    `PreviewStaleError` — its inputs moved while it staged or waited, a path it
    writes is not placeable, or the roster it brings is refused here — is
    answered with the refreshed preview, its `notice` saying why.

    Reports `planning` where new answers resolve the plan again, then the
    install's stages from the preview's `materializing` on; a refresh reports
    the preview's stages instead.
    """
    if preview.noop or preview.plan is None:
        return None
    if choices:
        choices = expand_answers(preview.plan, choices)
    bookkeeping.refuse_while_publishing(store, preview.origin_id)
    draft = bookkeeping.read_draft(store, preview.origin_id)
    signature = workspace_signature(store, paths, _compared(store, paths, draft.scope))
    if signature != preview.signature or draft != preview.draft:
        return refresh_preview(store, paths, preview, choices, progress=progress)
    # The preview's plan is resolved under its own answers already, so only the
    # new ones are checked against it: an earlier answer can leave the plan once
    # the need it answered has gone, as an `include` does once the unit that
    # needed the support is declined.
    answers = {**preview.choices, **(choices or {})}
    if choices:
        progress.stage("planning")
    plan = apply_choices(preview.plan, choices) if choices else preview.plan
    materializations = _validated_materializations(store, paths, preview, progress)
    if materializations is None:
        refreshed = refresh_preview(store, paths, preview, choices, progress=progress)
        return replace(
            refreshed,
            notice=(
                "A checkpoint read by this preview changed after it was prepared; "
                "the preview has been prepared again over the current state. Review "
                "it, and apply again."
            ),
        )
    preview = replace(preview, materializations=materializations)
    if plan.unresolved:
        # The answers leave choices open, some perhaps raised by the answers
        # themselves: the preview resolved under them shows those choices with
        # their options, and a later apply answers the rest. Its inputs are
        # read between the reading above and another, both the preview's
        # signature, so they describe the workspace its plan was built over.
        inputs = _inputs(
            comparable_workspace(store, paths, draft.scope),
            plan,
            _decided_against(
                preview.operation, preview.draft, preview.comparison, preview.carried
            ),
        )
        compared = _compared(store, paths, draft.scope)
        if workspace_signature(store, paths, compared) != preview.signature:
            return refresh_preview(store, paths, preview, choices, progress=progress)
        return replace(
            preview,
            preview_id=new_uid("prev"),
            plan=plan,
            choices=answers,
            inputs=inputs,
            running_agents=_running_agents(store),
            notice=(
                f"{len(plan.unresolved)} choice(s) are still unresolved: "
                f"{', '.join(plan.unresolved)}. Answer them, and apply again."
            ),
        )
    if preview.database_modified and not load_modified:
        raise DatabaseModifiedError(database_warning(preview.checkpoint_id))
    origin, install_plan = _install_plan(
        store, paths, preview, plan, draft, operation=preview.operation, progress=progress,
        materialization=materializations[preview.checkpoint_id],
    )
    try:
        install(
            store,
            paths,
            origin,
            install_plan,
            set_roster=set_roster,
            validate_roster=validate_roster,
            progress=progress,
        )
    except PreviewStaleError as refusal:
        refreshed = refresh_preview(store, paths, preview, choices, progress=progress)
        return replace(refreshed, notice=str(refusal))
    return None


def restore_workspace(
    store: OpenPhysicsStore,
    paths: ProjectPaths,
    folder: Path,
    checkpoint_id: str,
    *,
    load_modified: bool = False,
    set_roster: Callable[[Sequence[Any]], Any] | None = None,
    validate_roster: Callable[[Sequence[Any]], Any] | None = None,
    progress: Progress = NO_PROGRESS,
) -> tuple[OriginDraft, ...]:
    """Restore a fresh workspace from a checkpoint of the personal origin ``folder`` holds.

    Refused where the workspace holds research state or another attached origin:
    a restore answers every open choice with the checkpoint's side, so a
    workspace holding material of its own would have its decisions taken for it.
    Answers the selected origin's draft, then each draft recreated from the
    checkpoint's `workspace_bookkeeping` units. A checkpoint whose database does
    not hash to its manifest's value is restored only with ``load_modified``, and
    refused with `DatabaseModifiedError` otherwise, before anything is staged.
    Reports its Move Base preview's stages, `planning` while it answers the open
    choices, then its install's.
    """
    identity = OriginStore(Path(folder)).identity()
    if identity.audience != "personal":
        raise ConflictError("Restore requires a checkpoint from a personal origin.")
    origin_id = identity.origin_id
    attached = store.get_sharing_origin(origin_id) is not None
    others = sorted(
        str(row["origin_id"])
        for row in store.list_sharing_origins()
        if str(row["origin_id"]) != origin_id
    )
    if others:
        raise ConflictError(
            "A restore needs a workspace with no other origin attached; this "
            f"workspace has {', '.join(others)} attached. Detach them, or restore "
            "into a fresh workspace."
        )
    held = _held_research_state(store, paths)
    if held:
        raise ConflictError(
            "A restore needs a fresh workspace with no research state; this "
            "workspace holds "
            + ", ".join(f"{count} {family}" for family, count in sorted(held.items()))
            + ". Restore into a fresh workspace."
        )
    bookkeeping.attach_origin(store, identity, Path(folder))
    try:
        preview = preview_move_base(
            store, paths, origin_id, checkpoint_id, progress=progress
        )
        if preview.database_modified and not load_modified:
            raise DatabaseModifiedError(database_warning(checkpoint_id))
        materialization = preview.materializations[checkpoint_id]
        checkpoint = materialization.checkpoint
        target = comparable_checkpoint(materialization, preview.draft.scope).label
        answers = {
            choice_id: target
            for choice_id in preview.plan.unresolved
            if target in preview.plan.choices[choice_id].options
        }
        plan = apply_choices(preview.plan, answers) if answers else preview.plan
        restored = (
            _bookkeeping_units(materialization)
            if "bookkeeping" in preview.scope
            else ()
        )
        origin, install_plan = _install_plan(
            store,
            paths,
            preview,
            plan,
            preview.draft,
            operation="restore",
            restored=restored,
            progress=progress,
            materialization=materialization,
        )
        install(
            store,
            paths,
            origin,
            install_plan,
            set_roster=set_roster,
            validate_roster=validate_roster,
            progress=progress,
        )
    except InstallIncompleteError:
        raise
    except BaseException:
        # Refused before its commit, a restore leaves the workspace as it found
        # it; a marker still held means the commit happened and recovery
        # finishes it.
        if not attached and store.get_sharing_install_state() is None:
            bookkeeping.detach_origin(store, origin_id)
        raise
    return (
        bookkeeping.read_draft(store, origin_id),
        *(bookkeeping.read_draft(store, str(unit["origin_id"])) for unit in restored),
    )


# --- internals ------------------------------------------------------------


def _install_plan(
    store: OpenPhysicsStore,
    paths: ProjectPaths,
    preview: Preview,
    plan: ReconciliationPlan,
    draft: OriginDraft,
    *,
    operation: InstallOperation,
    materialization: Materialization,
    restored: Sequence[Mapping[str, Any]] = (),
    progress: Progress = NO_PROGRESS,
) -> tuple[OriginStore, InstallPlan]:
    """The origin and the install plan of a preview resolved under ``plan``.

    Reports `staging`: the install plan consumes the exact materialization
    validated for Apply or captured within the same restore call.
    """
    origin = bookkeeping.open_origin(store, preview.origin_id)
    progress.stage("staging")
    workspace: ComparableState | None = None
    base: ComparableState | None = None
    if preview.operation == "move_base":
        # The two sides only name themselves to `dispositions_for`: neither is
        # read, so the old base needs no materialization of its own here.
        workspace = comparable_workspace(store, paths, draft.scope)
        if draft.base_checkpoint is not None:
            base = comparable_checkpoint(
                preview.materializations[draft.base_checkpoint],
                adopted_scope(draft.scope, draft),
            )
    return origin, build_install_plan(
        operation,
        preview.origin_id,
        materialization,
        plan,
        scope=preview.scope,
        revisit=preview.revisit,
        workspace=workspace,
        base=base,
        signature=preview.signature,
        draft=preview.draft,
        restored=restored,
    )


#: What a restore counts as research state (ruling R34): the graph and its
#: documents. Session rows, change events, guidance entries, cluster records and
#: the research context are taken from the checkpoint as a clean Move Base
#: takes them.
_RESTORE_BLOCKING_FAMILIES: tuple[str, ...] = (
    "goal",
    "stage",
    "goal_edit_proposal",
    "node",
    "node_assessment",
    "node_annotation",
    "node_provenance",
    "flag_event",
    "node_review_judgment",
    "product_judgment",
    "node_edit_proposal",
    "communication",
    "literature_entry",
    "restricted_literature_entry",
    "restricted_literature_file",
    "record_directory",
    "imported_material",
    "research_file",
)


def _held_research_state(
    store: OpenPhysicsStore, paths: ProjectPaths
) -> dict[str, int]:
    """How many units of each family a restore counts the workspace holds.

    Read under `restricted_literature`, so a paper marked do-not-build counts
    as any other.
    """
    payloads = state_payloads(comparable_workspace(store, paths, ("restricted_literature",)))
    return {
        name: len(payloads[name])
        for name in _RESTORE_BLOCKING_FAMILIES
        if payloads.get(name)
    }


def _bookkeeping_units(materialization: Materialization) -> tuple[dict[str, Any], ...]:
    """The checkpoint's `workspace_bookkeeping` units, as `restore_drafts` reads them.

    Read through the family's own reader over the checkpoint's materialization,
    whose database the sender's build wrote them into, and each through the
    family's `deserialize`: a unit it refuses makes the checkpoint invalid, as a
    materialization's row checks have it for every row. The read is done in
    `database.local_read`, in the materialization's directory.
    """
    family = family_for("workspace_bookkeeping")
    checkpoint = materialization.checkpoint
    root = Path(materialization.root)
    store = materialization_store(root)
    context = CaptureContext(
        store=store,
        paths=store.paths,
        scope=tuple(checkpoint.manifest.scope),
        origin_id=checkpoint.manifest.origin,
    )
    units: list[dict[str, Any]] = []
    with database.local_read(root):
        for unit_id in family.unit_ids(context):
            try:
                units.append(dict(family.deserialize(family.serialize(context, unit_id))))
            except ValidationError as exc:
                raise CheckpointInvalidError(
                    f"the workspace_bookkeeping unit {unit_id} is malformed: {exc}"
                ) from exc
    return tuple(units)


def _rebuild(
    store: OpenPhysicsStore,
    paths: ProjectPaths,
    preview: Preview,
    progress: Progress,
    carried: _Carried,
) -> Preview:
    if preview.operation == "pull":
        return _preview_pull(
            store,
            paths,
            preview.origin_id,
            preview.checkpoint_id,
            revisit=preview.revisit,
            policy=preview.policy,
            prefer_source=preview.prefer_source,
            progress=progress,
            carried=carried,
        )
    return _preview_move_base(
        store,
        paths,
        preview.origin_id,
        preview.checkpoint_id,
        policy=preview.policy,
        prefer_source=preview.prefer_source,
        progress=progress,
        carried=carried,
    )


def _materialized(
    origin: OriginStore,
    paths: ProjectPaths,
    read: Mapping[str, Materialization],
    named: Sequence[str],
    progress: Progress,
) -> dict[str, Materialization]:
    """``read`` with every checkpoint of ``named`` it lacks materialized after it.

    Each is counted after the checkpoints already read, so an operation's
    `materializing` counts every checkpoint it reads, and reports once more as
    the last one completes (sharing.md § Progress).
    """
    materializations = dict(read)
    missing = [checkpoint_id for checkpoint_id in named if checkpoint_id not in materializations]
    total = len(materializations) + len(missing)
    for index, checkpoint_id in enumerate(missing, len(materializations)):
        materializations[checkpoint_id] = materialize(
            origin, checkpoint_id, paths, progress=counted(progress, index, total)
        )
    if total:
        last = missing[-1] if missing else next(reversed(materializations))
        progress.stage("materializing", done=total, total=total, detail=last)
    return materializations


def _validated_materializations(
    store: OpenPhysicsStore, paths: ProjectPaths, preview: Preview, progress: Progress
) -> dict[str, Materialization] | None:
    """The exact current generations of every checkpoint the held plan read.

    Changed generations rebuild the proposal; named unreadable/invalid source
    refusals propagate from materialization. Installation reuses these exact
    copies, including its base, rather than reopening a newer source afterward.
    """
    origin = bookkeeping.open_origin(store, preview.origin_id)
    current = {
        name: materialize(
            origin, name, paths,
            progress=counted(progress, index, len(preview.materializations)),
        )
        for index, name in enumerate(preview.materializations)
    }
    if current:
        total = len(current)
        progress.stage("materializing", done=total, total=total, detail=next(reversed(current)))
    if any(
        materialization.source_key != preview.materializations[name].source_key
        or materialization.source_key != origin.checkpoint_source_key(name)
        for name, materialization in current.items()
    ):
        return None
    return current


def _signed(
    store: OpenPhysicsStore,
    paths: ProjectPaths,
    scope: Sequence[ScopeKey],
    build: Callable[[], Any],
) -> tuple[str, Any]:
    """Build a preview between two readings of the input signature that agree.

    The signature taken before the comparison is read is the one the preview
    carries; a write landing while the comparison is read moves the second
    reading, and the build is repeated.
    """
    compared = _compared(store, paths, scope)
    for _ in range(_BUILD_ATTEMPTS):
        before = workspace_signature(store, paths, compared)
        result = build()
        after = workspace_signature(store, paths, compared)
        if before == after:
            return before, result
    raise ConflictError(
        "The workspace kept changing while the preview was read; prepare it again "
        "once the current work settles."
    )


def _compared(
    store: OpenPhysicsStore, paths: ProjectPaths, scope: Sequence[ScopeKey]
) -> tuple[ScopeKey, ...]:
    """The scope the workspace side of a comparison covers under ``scope``.

    A preview signs what its comparison reads, so it signs under this scope and
    not the draft's whole selection (`bookkeeping` is never compared).
    """
    return tuple(comparable_workspace(store, paths, scope).context.scope)


def _effective(scope: Sequence[ScopeKey], materialization: Materialization) -> tuple[ScopeKey, ...]:
    """The draft's selected scope within the checkpoint's own."""
    held = set(materialization.checkpoint.manifest.scope)
    return tuple(sorted(key for key in scope if key in held))  # type: ignore[misc]


def _refuse_unknown_trust(policy: str, prefer_source: str | None) -> None:
    """Refuse a trust selection the planners would refuse, before a checkpoint is read.

    Whether ``prefer_source`` names a side is the planner's to answer, once the
    sides are read.
    """
    known = sorted(get_args(TrustPolicy))
    if policy not in known:
        raise ValidationError(f"unknown trust policy {policy!r}; one of {known}.")
    if prefer_source is not None and policy != "prefer_source":
        raise ValidationError("prefer_source names a side only under the prefer_source policy.")


def _pending_units(draft: OriginDraft) -> tuple[UnitRef, ...]:
    """Every contribution unit the draft's pending sources hold a boundary for,
    in the workspace's identities: each boundary row's unit, and the unit each
    of its substitutions' targets lies under, where the pending Pull put that
    material; identity substitutions update the local boundaries."""
    units: set[UnitRef] = set()
    for pending in draft.pending_sources:
        for disposition in pending.units:
            units.add(disposition.unit)
            units.update(
                history.target_unit(event, disposition)
                for event in disposition.events
                if event.kind == "substitution" and event.local_ref
            )
    return tuple(sorted(units, key=lambda ref: (ref.family, ref.unit_id)))


def _held(
    origin: OriginStore, draft: OriginDraft, checkpoints: Sequence[str]
) -> dict[str, HeldIdentities]:
    """How each side's checkpoint and the workspace hold the members of the
    checkpoints the draft covers in its lineage (`history.held_identities_for`).

    Each side of a plan is aligned through its own (ruling R36); identity
    events stay through a Revisit (R38), so a Revisit reads the same answer.
    """
    return history.held_identities_for(origin, draft, checkpoints)


def _named(comparison: ComparisonStates) -> list[str]:
    """Every checkpoint a comparison answer names, once each, in order."""
    named: dict[str, None] = {}
    for checkpoint_id in comparison.research:
        named.setdefault(checkpoint_id)
    for ids in comparison.scopes.values():
        for checkpoint_id in ids:
            named.setdefault(checkpoint_id)
    for ids in comparison.units.values():
        for checkpoint_id in ids:
            named.setdefault(checkpoint_id)
    return list(named)


def _running_agents(store: OpenPhysicsStore) -> RunningAgents:
    """The Goals `inflight` in the workspace and the main sessions in a turn (ruling R51)."""
    return RunningAgents(
        goals=tuple(
            (str(target["id"]), str(target.get("label") or target["id"]))
            for target in store.list_targets(state="inflight")
        ),
        main_sessions=tuple(store.main_sessions_in_turn()),
    )


def _decided_against(
    operation: str,
    draft: OriginDraft,
    comparison: ComparisonStates | None,
    carried: Sequence[UnitRef],
) -> Callable[[Any], Any]:
    """What a preview's choices were decided against, as their inputs record it.

    A Pull's are its comparison states. A Move Base's are the draft's base, the
    comparison states of its pending material, and whether the choice's
    contribution unit is ``carried``.
    """
    compared = None if comparison is None else _comparison_context(comparison)
    if operation == "pull":
        return lambda choice: compared
    held = set(carried)
    return lambda choice: {
        "base": draft.base_checkpoint,
        "compared": compared,
        "carried": choice.contribution in held,
    }


def _comparison_context(comparison: ComparisonStates) -> dict[str, Any]:
    """A Pull's comparison states, as a choice's inputs record them."""
    return {
        "research": list(comparison.research),
        "scopes": {str(key): list(ids) for key, ids in sorted(comparison.scopes.items())},
        "units": sorted(
            [unit.family, unit.unit_id, list(ids)] for unit, ids in comparison.units.items()
        ),
    }


@dataclass(frozen=True)
class _Carried:
    """The answers a refresh carries over, and the inputs the preview it
    refreshes recorded for each choice."""

    answers: Mapping[str, str] = field(default_factory=dict)
    inputs: Mapping[str, str] = field(default_factory=dict)


def _answered(
    workspace: ComparableState,
    plan: ReconciliationPlan,
    decided_against: Callable[[Any], Any],
    carried: _Carried | None,
    *,
    reads: StateReads | None = None,
) -> tuple[ReconciliationPlan, dict[str, str], dict[str, str]]:
    """``plan`` resolved under each carried answer whose choice it holds with
    the inputs the answer was given against; the inputs of every choice the
    resolved plan holds; and the answers kept.

    A kept answer can raise a choice another carried answer was given to, as an
    `include` raises the support choice of the unit it brings, so each round
    keeps the answers whose choices the plan now holds with matching inputs and
    resolves the plan under them, until a round keeps none. An answer the
    rebuilt plan refuses — a label another write has taken since — is dropped,
    its choice offered again. Its workspace read is shared with the planner
    within the same signed build attempt.
    """
    payloads = state_payloads(workspace) if reads is None else reads.borrow_payloads(workspace)
    inputs = _digests(payloads, plan, decided_against)
    kept: dict[str, str] = {}
    if carried is None:
        return plan, inputs, kept
    dropped: set[str] = set()
    while True:
        more = {
            choice_id: answer
            for choice_id, answer in carried.answers.items()
            if choice_id not in kept
            and choice_id not in dropped
            and choice_id in plan.choices
            and choice_id in carried.inputs
            and inputs.get(choice_id) == carried.inputs[choice_id]
        }
        if not more:
            return plan, inputs, kept
        plan, applied = _applying(plan, more)
        kept.update(applied)
        dropped.update(set(more) - set(applied))
        inputs = _digests(payloads, plan, decided_against)


def _applying(
    plan: ReconciliationPlan, answers: Mapping[str, str]
) -> tuple[ReconciliationPlan, dict[str, str]]:
    """``plan`` resolved under each of ``answers`` it accepts, and those answers.

    Where the plan refuses them together, each is tried in turn on the answers
    accepted before it, so one refused answer leaves the others applied.
    """
    try:
        return apply_choices(plan, answers), dict(answers)
    except ValidationError:
        applied: dict[str, str] = {}
        for choice_id, answer in sorted(answers.items()):
            if choice_id not in plan.choices:
                continue
            try:
                plan = apply_choices(plan, {choice_id: answer})
            except ValidationError:
                continue
            applied[choice_id] = answer
        return plan, applied


def _inputs(
    workspace: ComparableState,
    plan: ReconciliationPlan,
    decided_against: Callable[[Any], Any],
    *,
    reads: StateReads | None = None,
) -> dict[str, str]:
    """Each choice's input digest from a fresh or borrowed workspace read.

    A supplied ``reads`` belongs to this signed attempt; otherwise the
    workspace is read here, between the caller's two signature readings.
    """
    payloads = state_payloads(workspace) if reads is None else reads.borrow_payloads(workspace)
    return _digests(payloads, plan, decided_against)


def _digests(
    payloads: Mapping[str, Mapping[str, Any]],
    plan: ReconciliationPlan,
    decided_against: Callable[[Any], Any],
) -> dict[str, str]:
    """Each choice's input digest: what it decides, and over what (§ Preview validity).

    ``payloads`` is the workspace's, by family and unit id. The plan's aligned
    incoming, base and comparison payloads are also bound, without new reads,
    as `inspect_choice`'s signing read gives them: before any answer, so an
    answer moves no input of its own. A fresh identity — a kept-both copy's or
    a displaced unit's — is minted anew by every preview, so a choice is named
    by its id, which carries the source identity, never by the copy's `unit`,
    and a displaced unit's payload is read under the identity it displaced.
    """
    by_logical: dict[str, list[str]] = {}
    for name in FAMILY_NAMES:
        by_logical.setdefault(logical_family(name), []).append(name)

    def held(ref: UnitRef | None) -> dict[str, Any]:
        if ref is None:
            return {}
        found: dict[str, Any] = {}
        for name in by_logical.get(ref.family, [ref.family]):
            payload = (payloads.get(name) or {}).get(ref.unit_id)
            if payload is not None:
                found[f"{name}:{ref.unit_id}"] = payload
        return found

    inputs: dict[str, str] = {}
    for choice_id, choice in plan.choices.items():
        described = {
            "id": choice_id,
            "kind": choice.kind,
            "options": list(choice.options),
            "sources": list(choice.sources),
            "contribution": None
            if choice.contribution is None
            else [choice.contribution.family, choice.contribution.unit_id],
            "fields": list(choice.fields),
            "workspace": {**held(choice.unit), **held(choice.related)},
            "payloads": [
                {key: row[key] for key in ("side", "family", "content")}
                for row in inspect_choice(plan, choice_id, include_comparisons=True)
            ],
            "against": decided_against(choice),
        }
        inputs[choice_id] = hashlib.sha256(canonical_json(described)).hexdigest()
    return inputs


def database_warning(checkpoint_id: str) -> str:
    """The warning a checkpoint whose database does not hash to its
    manifest's `database.hash` is shown with, on every surface that shows it
    (ruling R63): the listing, the preview, and the refusal that asks."""
    return (
        f"The database of checkpoint {checkpoint_id[:12]} does not match its "
        "manifest: it appears to have been changed outside OpenPhysics."
    )


__all__ = [
    "MOVED_NOTICE",
    "apply_preview",
    "database_warning",
    "preview_move_base",
    "preview_pull",
    "refresh_preview",
    "resolve_preview",
    "restore_workspace",
]
