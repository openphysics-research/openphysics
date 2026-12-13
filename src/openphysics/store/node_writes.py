"""Stable node create/update/batch operation family."""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Mapping, Sequence

from ..common import (
    Actor,
    NodeRecord,
    Status,
    normalize_label,
    paper_reference_readings,
    utc_now,
)
from ..errors import NotFoundError, OpenPhysicsError, ValidationError
from ..tex_check import format_tex_errors_for_user, validate_node_content
from .flag_state import FlagGraph, has_stable_own_flags, own_flag_state, read_flag_graph
from .flags import substantive_edit_reason
from .node_models import BatchItemOutcome, BatchWriteResult, NodeWriteResult


_MISSING_STABLE_DEPENDENCY = "Stable dependency not found:"


def _batch_labels(nodes: Sequence[Mapping[str, Any]]) -> list[str]:
    """The batch's canonical labels, one per item, in input order.

    A shape a per-item report could not even address — a non-object item, or one
    with no usable label — refuses the whole batch: such an item has no identity
    to report an outcome against and no name another item could depend on.
    Duplicates refuse it too, since two items claiming one label leave the
    in-batch dependency references unresolvable."""
    labels: list[str] = []
    for index, payload in enumerate(nodes):
        if not isinstance(payload, Mapping):
            raise ValidationError(f"nodes[{index}] must be an object.")
        raw = payload.get("label")
        if not isinstance(raw, str) or not normalize_label(raw):
            raise ValidationError(f"nodes[{index}] is missing required fields: ['label'].")
        labels.append(normalize_label(raw))
    first_seen: dict[str, int] = {}
    for index, label in enumerate(labels):
        if label in first_seen:
            raise ValidationError(
                f"store_nodes_batch rejected: label {label} appears at "
                f"nodes[{first_seen[label]}] and nodes[{index}]. Nothing was stored; "
                f"each label may appear once per batch."
            )
        first_seen[label] = index
    return labels


# The payload fields the writer reads as collections. Their declared type is the
# tool signature's `list[str] | None`, and a value outside it reaches code that
# iterates or strips it — a raw `TypeError`/`AttributeError` from inside the
# write transaction, which no error envelope catches and which in a batch would
# take every already-stored item down with it.
_NODE_LIST_FIELDS = (
    "dependencies",
    "tags",
    "variables_introduced",
    "variables_used",
    "assumptions",
    "paper_references",
)

# The payload fields the writer reads as text (`str | None` in the same
# signature). Off-type values reach the same class of raw failure by four
# different routes: `.strip()` on the update path (`description`, `content`,
# `draft_handle`), the `status not in {None, 'provisional'}` membership test,
# which an unhashable value trips before it can be refused as a status
# (`TypeError: unhashable type`), and sqlite parameter binding for `notes`,
# which no MCP caller can reach but the human HTTP route legitimately passes.
_NODE_TEXT_FIELDS = (
    "description",
    "content",
    "status",
    "notes",
    "draft_handle",
    "target",
)

# The payload fields the writer reads as flags. Each gates a refusal by bare
# truthiness, so a truthy value of any other type — the string `"false"` above
# all — would wave the gate away rather than be refused by it: `may_update`
# gates the existing-label collision, and `override_review` gates both curation
# conditions, the check of a curation basis and the target-`completed` check.
_NODE_BOOL_FIELDS = ("may_update", "override_review")


def _string_list_failure(field: str, value: Any) -> str | None:
    """The refusal of a value given for a list of strings that is not one, or
    ``None`` where the value is absent or is such a list. The node write's
    collection fields and the tags edit's two lists are held to it alike."""
    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or not all(
        isinstance(entry, str) for entry in value
    ):
        return f"{field} must be a list of strings."
    return None


def _node_payload_shape_failure(payload: Mapping[str, Any], label: str) -> str | None:
    """The reason this payload cannot even be attempted, or ``None``.

    One validator for both write surfaces: `store_node` runs it over its own
    arguments before touching the database, and the batch runs it over every
    item before anything is stored, so a malformed value costs its own item and
    nothing else — the item is failed, its dependents skip behind it, and every
    independent item still lands.

    Shape only, and no database: each field is held to its declared type and no
    further. A `status` string outside the accepted set, a `paper_references`
    entry that does not parse, a `draft_handle` naming no draft, a label that
    already exists — those are the writer's own answers to give, inside the
    transaction that can see the graph.

    ``label`` is the payload's canonical label, which both surfaces settle
    before they reach here — the batch in `_batch_labels`, the single write in
    `store_node` — and which only the self-dependency check needs."""
    for field in _NODE_LIST_FIELDS:
        failure = _string_list_failure(field, payload.get(field))
        if failure is not None:
            return failure
    for field in _NODE_TEXT_FIELDS:
        value = payload.get(field)
        if value is not None and not isinstance(value, str):
            return f"{field} must be a string."
    for field in _NODE_BOOL_FIELDS:
        value = payload.get(field)
        if value is not None and not isinstance(value, bool):
            return f"{field} must be a boolean."
    dependencies = payload.get("dependencies") or ()
    if any(normalize_label(raw) == label for raw in dependencies):
        # On an existing node the dependency seam raises this; on a new one the
        # label resolves to nothing yet, so without this the item would fail as
        # a missing dependency and be told the label is not in the batch — of
        # its own label, the one thing that certainly is.
        return "Nodes cannot depend on themselves."
    return None


def _batch_dependency_indexes(
    nodes: Sequence[Mapping[str, Any]],
    labels: Sequence[str],
    failures: Mapping[int, str],
) -> list[list[int]]:
    """Per item, the input indexes of the batch's own items it depends on.

    An item already failed on its own shape contributes no edges — it will not
    run, and its dependents skip behind it by naming its label from their own
    lists. Draft handles never name a batch item — the batch writes stable nodes
    — so they are left to the store's ordinary resolution."""
    by_label = {label: index for index, label in enumerate(labels)}
    edges: list[list[int]] = []
    for index, payload in enumerate(nodes):
        raw_dependencies = payload.get("dependencies") or ()
        in_batch: list[int] = []
        if index in failures or not isinstance(raw_dependencies, (list, tuple)):
            edges.append(in_batch)
            continue
        for raw in raw_dependencies:
            if not isinstance(raw, str) or raw.strip().lower().startswith("draft:"):
                continue
            other = by_label.get(normalize_label(raw))
            if other is not None and other != index and other not in in_batch:
                in_batch.append(other)
        edges.append(in_batch)
    return edges


def _batch_store_order(
    labels: Sequence[str], dependency_indexes: Sequence[Sequence[int]]
) -> list[int]:
    """Input indexes in dependencies-first order, stable among independents.

    Callers no longer topologically order a batch by hand: an item may name a
    later item's label and still resolve, because the server stores that item
    first. Ties keep the caller's own order, so the report and the storage order
    diverge only where a dependency forces it."""
    total = len(labels)
    remaining = [len(set(deps)) for deps in dependency_indexes]
    dependents: list[list[int]] = [[] for _ in range(total)]
    for index, deps in enumerate(dependency_indexes):
        for dep in set(deps):
            dependents[dep].append(index)
    ready = [index for index in range(total) if remaining[index] == 0]
    order: list[int] = []
    while ready:
        # Lowest input index first: among items nothing orders, the caller's
        # order is the order.
        ready.sort()
        index = ready.pop(0)
        order.append(index)
        for dependent in dependents[index]:
            remaining[dependent] -= 1
            if remaining[dependent] == 0:
                ready.append(dependent)
    if len(order) < total:
        cycle = _batch_cycle_path(
            [index for index in range(total) if remaining[index] > 0],
            dependency_indexes,
        )
        path = " → ".join(labels[index] for index in cycle)
        raise ValidationError(
            f"store_nodes_batch rejected: the batch's dependencies form a cycle: "
            f"{path}. Nothing was stored; break the cycle and resubmit the whole batch."
        )
    return order


def _batch_cycle_path(
    unordered: Sequence[int], dependency_indexes: Sequence[Sequence[int]]
) -> list[int]:
    """One cycle among the items the sort could not place, as a closed path.

    Named dependency-first (``A → B → A`` reads "A depends on B depends on A")
    so the path matches the direction the caller wrote the references in."""
    live = set(unordered)
    start = min(live)
    path: list[int] = []
    seen: dict[int, int] = {}
    current = start
    while current not in seen:
        seen[current] = len(path)
        path.append(current)
        current = next(
            dep for dep in dependency_indexes[current] if dep in live
        )
    return path[seen[current] :] + [current]


def _failure_reason(exc: OpenPhysicsError) -> str:
    """The reported reason for a failed item.

    A missing stable dependency is the one failure whose cause is easy to
    mis-read as an ordering problem, so it says outright that ordering is not
    what went wrong: the server already stores dependencies-first, so a label it
    could not resolve is in neither the graph nor the batch."""
    detail = str(exc)
    if isinstance(exc, NotFoundError) and detail.startswith(_MISSING_STABLE_DEPENDENCY):
        return f"{detail} — not in the graph and not among this batch's labels."
    return detail


def _skip_reason(
    immediate: int,
    immediate_failed: bool,
    roots: Sequence[int],
    labels: Sequence[str],
) -> str:
    """Why an item never ran: the batch dependency that did not land."""
    kind = "failed" if immediate_failed else "skipped"
    reason = f"depends on {kind} item {labels[immediate]}"
    if immediate_failed and list(roots) == [immediate]:
        return f"{reason}."
    if len(roots) == 1:
        return f"{reason} (root failure: {labels[roots[0]]})."
    named = ", ".join(labels[root] for root in roots)
    return f"{reason} (root failures: {named})."


class _NodeWritesMixin:
    """Stable node create/update/batch writes; coordinates owner helpers."""

    def store_node(
        self,
        *,
        label: str,
        description: str | None = None,
        content: str | None = None,
        status: Status | None = None,
        dependencies: Sequence[str] | None = None,
        tags: Sequence[str] | None = None,
        variables_introduced: Sequence[str] | None = None,
        variables_used: Sequence[str] | None = None,
        assumptions: Sequence[str] | None = None,
        notes: str | None = None,
        paper_references: Sequence[str] | None = None,
        draft_handle: str | None = None,
        target: str | None = None,
        may_update: bool | None = None,
        actor: Actor = "agent",
        override_review: bool = False,
    ) -> NodeWriteResult:
        # Initialization first, as in the batch: an uninitialized project is a
        # harness-level signal and answering a shape complaint ahead of it would
        # describe a payload nothing could have stored anyway.
        self._require_initialized()
        # `label` is checked ahead of the rest and here rather than in the
        # shared validator: the batch settles it first too, in `_batch_labels`,
        # whose refusals name the offending item's position and stay the
        # authoritative answer on that surface. A non-string reaches
        # `_is_draft_label`'s `.strip()` and raises an `AttributeError` no
        # envelope catches — the same crash class the rest of this sweep
        # closes, one field short of it.
        if not isinstance(label, str):
            raise ValidationError("label must be a string.")
        if not normalize_label(label):
            # Nothing survives normalization — an empty string, whitespace, or
            # punctuation alone — so there is no label to store the node under.
            raise ValidationError("label must be non-empty.")
        # The batch holds every item to its declared shape before it opens a
        # transaction; a single write is entitled to the same answer, and for
        # the same reason — an off-type value reaches the writer as something it
        # strips, iterates, hashes or binds, and raises outside the domain-error
        # hierarchy no envelope catches.
        shape_failure = _node_payload_shape_failure(
            {
                "description": description,
                "content": content,
                "status": status,
                "notes": notes,
                "draft_handle": draft_handle,
                "target": target,
                "dependencies": dependencies,
                "tags": tags,
                "variables_introduced": variables_introduced,
                "variables_used": variables_used,
                "assumptions": assumptions,
                "paper_references": paper_references,
                "may_update": may_update,
                "override_review": override_review,
            },
            normalize_label(label),
        )
        if shape_failure is not None:
            raise ValidationError(shape_failure)
        return self._store_node_internal(
            label=label,
            description=description,
            content=content,
            status=status,
            dependencies=dependencies,
            tags=tags,
            variables_introduced=variables_introduced,
            variables_used=variables_used,
            assumptions=assumptions,
            notes=notes,
            paper_references=paper_references,
            draft_handle=draft_handle,
            target=target,
            may_update=may_update,
            actor=actor,
            override_review=override_review,
            conn=None,
        )

    def store_nodes_batch(
        self,
        nodes: Sequence[Mapping[str, Any]],
        *,
        actor: Actor = "agent",
    ) -> BatchWriteResult:
        # Each item lands on its own. An item that validates and whose in-batch
        # dependencies stored is stored; a failing item rolls back to its own
        # savepoint and is reported with its reason; an item whose in-batch
        # ancestor did not land is skipped, named against the ancestor that
        # stopped it. The transaction commits the stored set, so one attempt
        # names everything that needs fixing and a resubmission of the failed
        # and skipped items lands the rest; an item that already stored is
        # refused on the resubmission unless it carries `may_update`, which is
        # what keeps a re-send from quietly overwriting work. Only a batch that
        # cannot be read as a batch at all — a duplicate label, an in-batch
        # dependency cycle, an item that is not an object — is refused whole.
        self._require_initialized()
        items = list(nodes)
        labels = _batch_labels(items)
        # Value shapes are settled before the first write, because a value the
        # writer cannot even iterate raises outside the domain-error hierarchy:
        # nothing would catch it, the transaction would roll back items that had
        # already stored, and the agent would meet a raw traceback instead of a
        # per-item report.
        failed: dict[int, str] = {
            index: reason
            for index, payload in enumerate(items)
            if (reason := _node_payload_shape_failure(payload, labels[index])) is not None
        }
        dependency_indexes = _batch_dependency_indexes(items, labels, failed)
        order = _batch_store_order(labels, dependency_indexes)

        stored: dict[int, NodeRecord] = {}
        warnings: dict[str, list[str]] = {}
        operations: dict[str, str] = {}
        skipped: dict[int, str] = {}
        # The failures an item's skip traces back to, so a transitive skip names
        # the root and a diamond names every root it sits behind.
        roots: dict[int, list[int]] = {}
        with self._write_transaction() as conn:
            # Node writes can move inheritance but never create an own flag.
            # A batch with no own source needs no overlay graph or per-item probes.
            known_unflagged = not has_stable_own_flags(conn)
            flag_graph = None if known_unflagged else read_flag_graph(conn)
            for index in order:
                if index in failed:
                    # Failed on its own shape before the transaction opened.
                    continue
                blockers = sorted(
                    dep
                    for dep in set(dependency_indexes[index])
                    if dep in failed or dep in skipped
                )
                if blockers:
                    immediate = blockers[0]
                    item_roots: list[int] = []
                    for dep in blockers:
                        for root in [dep] if dep in failed else roots[dep]:
                            if root not in item_roots:
                                item_roots.append(root)
                    item_roots.sort()
                    roots[index] = item_roots
                    skipped[index] = _skip_reason(
                        immediate, immediate in failed, item_roots, labels
                    )
                    continue
                savepoint = f"batch_node_{index}"
                conn.execute(f"SAVEPOINT {savepoint}")
                try:
                    result = self._store_node_internal(
                        actor=actor, conn=conn, flag_graph=flag_graph,
                        known_unflagged=known_unflagged, **items[index],
                    )
                except OpenPhysicsError as exc:
                    conn.execute(f"ROLLBACK TO {savepoint}")
                    conn.execute(f"RELEASE {savepoint}")
                    if flag_graph is not None:
                        flag_graph = read_flag_graph(conn)
                    failed[index] = _failure_reason(exc)
                    continue
                conn.execute(f"RELEASE {savepoint}")
                if result.node is None:
                    continue
                stored[index] = result.node
                operations[result.node.label] = result.operation
                if result.warnings:
                    warnings[result.node.label] = result.warnings
        merged_warnings = [warning for values in warnings.values() for warning in values]
        return BatchWriteResult(
            nodes=[record for _, record in sorted(stored.items())],
            per_node_warnings=warnings,
            warnings=merged_warnings,
            per_node_operation=operations,
            # Reported by input-list index, the order the caller sent, whatever
            # order the server stored in.
            failed=[
                BatchItemOutcome(index=index, label=labels[index], reason=reason)
                for index, reason in sorted(failed.items())
            ],
            skipped=[
                BatchItemOutcome(index=index, label=labels[index], reason=reason)
                for index, reason in sorted(skipped.items())
            ],
        )

    def edit_node_tags(
        self,
        *,
        label: str,
        add: Sequence[str] | None = None,
        remove: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """The user's edit of a stable node's tags: its tags plus ``add``, less
        ``remove``, so a tag named in both ends absent.

        The user's alone: it takes no actor and writes as ``human``, and no
        agent surface calls it. It asks no editability, so a locked node takes
        it as it takes an annotation; it is lifecycle-neutral, changing no
        status, review state or flag and starting no cascade. Both lists are
        normalized as a node write normalizes ``tags``. Where the tags change
        it writes one ``update`` row (``field='tags'``) and moves the node's
        ``updated_at``; where they do not it writes nothing. The answer is the
        node as a node write answers it and ``operation``, ``update`` or
        ``noop``."""
        self._require_initialized()
        for field, value in (("add", add), ("remove", remove)):
            failure = _string_list_failure(field, value)
            if failure is not None:
                raise ValidationError(failure)
        with self._write_transaction() as conn:
            node_id = self._resolve_node_id(conn, label, allow_drafts=False)
            row = self._get_node_row(conn, node_id)
            current = self._load_tags(conn, node_id)
            removed = set(self._normalize_text_list(remove))
            new_tags = sorted(
                (set(current) | set(self._normalize_text_list(add))) - removed
            )
            if new_tags == current:
                return {"node": self._load_node(conn, node_id), "operation": "noop"}
            now = utc_now()
            self._replace_tags(conn, node_id, new_tags)
            self._update_node_columns(conn, node_id, updated_at=now)
            self._log_change(
                conn,
                node_id,
                row["label"],
                "update",
                "human",
                field="tags",
                old_value=self._dump_list(current),
                new_value=self._dump_list(new_tags),
                created_at=now,
            )
            node = self._load_node(conn, node_id)
        return {"node": node, "operation": "update"}

    def _resolve_node_target(
        self,
        conn: sqlite3.Connection,
        *,
        draft_handle: str | None,
        target: str | None,
    ) -> tuple[str, int]:
        """The ``(target_id, revision)`` a node being created records.

        Every node belongs to a target, and a create has two ways to name one. A
        curation write carries the ``draft_handle`` it resolves and inherits that
        Stage's stored loop — the Stage is where the hierarchy is recorded, so the
        product lands on the same loop as the narrative it came from. A write with
        no Stage names a ``target`` (an id or a label) and records the target's
        current revision. A write with neither has no loop to record and is
        refused.

        A write that carries both is held to agreeing: the Stage's target is the
        one that lands, so a ``target`` naming a different one is a caller
        mistake, not a choice to silently make for them.
        """
        if draft_handle is not None:
            stage_target_id, stage_revision = self._resolve_draft_target(
                conn, draft_handle
            )
            if target is not None:
                named_target_id, _ = self._resolve_target_ref_in_conn(conn, target)
                if named_target_id != stage_target_id:
                    raise ValidationError(
                        f"{self._normalize_draft_handle(draft_handle)} belongs to "
                        f"target {stage_target_id!r}, which its products inherit; "
                        f"this write names {named_target_id!r}."
                    )
            return stage_target_id, stage_revision
        if target is None:
            # Both levers are named, attributed to the surfaces that have them:
            # every caller can pass a `draft_handle`, while `target` is declared
            # by the human routes only, so an agent reading this is not sent after
            # a parameter its tool does not accept. The agent surfaces refuse a
            # create with no `draft_handle` before reaching here.
            raise ValidationError(
                "Every node belongs to a target, so creating one needs the "
                "draft_handle of the Stage it curates. The human node routes may "
                "name a target instead (an id or a label)."
            )
        return self._resolve_target_ref_in_conn(conn, target)

    def _dropped_flagged_dependency_warning(
        self, conn: sqlite3.Connection, draft_handle: str, carried: set[str]
    ) -> str | None:
        """Warn when a curation write drops a flagged dependency its prenode declared.

        Declared prenode dependencies are curation hints, so the Curator may
        rewrite one away — and a flagged hint dropped here is the one case
        nothing else reports: the node carries no edge to the flagged material,
        so that dependency raises no flag on it and
        :meth:`_resolve_dependencies` has nothing to warn about. The node may
        still be flagged by a dependency the Curator added, which is why the
        text speaks for the dropped one rather than for the node. Carried forward, both of those already fire, so this stays
        quiet. ``None`` when nothing was dropped.

        Both curation branches call it — a draft resolves into a new node or
        into an existing one, and either way the node is recorded as a
        resolution product."""
        dropped = [
            dependency
            for dependency in self._flagged_dependency_labels(
                conn, self._draft_origin_node_id(conn, draft_handle)
            )
            if dependency not in carried
        ]
        if not dropped:
            return None
        return (
            f"{self._normalize_draft_handle(draft_handle)} declared flagged "
            f"dependency: {', '.join(dropped)}. This node does not carry it, so "
            "it raises no flag here. Confirm its reasoning does not rest on "
            "the flagged material."
        )

    def _store_node_internal(
        self,
        *,
        label: str,
        description: str | None = None,
        content: str | None = None,
        status: Status | None = None,
        dependencies: Sequence[str] | None = None,
        tags: Sequence[str] | None = None,
        variables_introduced: Sequence[str] | None = None,
        variables_used: Sequence[str] | None = None,
        assumptions: Sequence[str] | None = None,
        notes: str | None = None,
        paper_references: Sequence[str] | None = None,
        draft_handle: str | None = None,
        target: str | None = None,
        may_update: bool | None = None,
        actor: Actor,
        override_review: bool = False,
        conn: sqlite3.Connection | None,
        flag_graph: FlagGraph | None = None,
        known_unflagged: bool = False,
    ) -> NodeWriteResult:
        self._require_initialized()
        own_transaction = conn is None
        if own_transaction:
            with self._write_transaction() as transaction:
                return self._store_node_internal(
                    label=label,
                    description=description,
                    content=content,
                    status=status,
                    dependencies=dependencies,
                    tags=tags,
                    variables_introduced=variables_introduced,
                    variables_used=variables_used,
                    assumptions=assumptions,
                    notes=notes,
                    paper_references=paper_references,
                    draft_handle=draft_handle,
                    target=target,
                    may_update=may_update,
                    actor=actor,
                    override_review=override_review,
                    conn=transaction,
                )
        assert conn is not None

        if self._is_draft_label(label):
            raise ValidationError("Use store_prenode for draft handles.")
        canonical_label = normalize_label(label)
        if status not in {None, "provisional"}:
            raise ValidationError("store_node only creates or updates stable provisional nodes.")
        basis: str | None = None
        if draft_handle is not None:
            basis = self._require_curatable(
                conn, draft_handle, actor=actor, override_review=override_review
            )
        warnings: list[str] = []
        row = conn.execute("SELECT * FROM nodes WHERE label = ?", (canonical_label,)).fetchone()
        now = utc_now()

        if row is None:
            errors: list[str] = []
            if description is None or not str(description).strip():
                errors.append("description is required and must be non-empty.")
            if content is None or not str(content).strip():
                errors.append("content is required and must be non-empty.")
            else:
                tex_errors = validate_node_content(str(content))
                if tex_errors:
                    errors.append(
                        f"content has invalid TeX. {format_tex_errors_for_user(tex_errors)}"
                    )
            if variables_introduced is None:
                errors.append("variables_introduced is required (pass [] if none).")
            if variables_used is None:
                errors.append("variables_used is required (pass [] if none).")
            if assumptions is None:
                errors.append("assumptions is required (pass [] if none).")
            if errors:
                bullet_list = "\n  - ".join(errors)
                raise ValidationError(
                    f"Cannot create stable node '{canonical_label}'. "
                    f"{len(errors)} validation error(s):\n  - {bullet_list}"
                )
            description = str(description).strip()
            content = str(content).strip()
            dep_ids, dep_warnings = self._resolve_dependencies(
                conn,
                dependencies or [],
                allow_drafts=False,
                surface="stable",
                flag_graph=flag_graph,
                known_unflagged=known_unflagged,
            )
            warnings.extend(dep_warnings)
            paper_refs, paper_ref_warnings = self._normalize_paper_references(
                paper_references, label=canonical_label
            )
            warnings.extend(paper_ref_warnings)
            node_target_id, node_revision = self._resolve_node_target(
                conn, draft_handle=draft_handle, target=target
            )
            node_id = self._insert_node_row(
                conn,
                label=canonical_label,
                description=description,
                content=content,
                status="provisional",
                review_state="unreviewed",
                reviewed_at=None,
                reviewed_by=None,
                flagged=0,
                flag_reason=None,
                created_at=now,
                created_by=actor,
                updated_at=now,
                status_changed_at=now,
                status_changed_by=actor,
                notes=notes or "",
                paper_references=json.dumps(paper_refs),
                target_id=node_target_id,
                revision=node_revision,
            )
            self._replace_dependencies(conn, node_id, dep_ids, label=canonical_label)
            self._replace_tags(conn, node_id, self._normalize_text_list(tags))
            self._replace_variables(
                conn,
                node_id,
                self._normalize_text_list(variables_introduced),
                self._normalize_text_list(variables_used),
            )
            self._replace_assumptions(conn, node_id, self._normalize_text_list(assumptions))
            self._log_change(conn, node_id, canonical_label, "create", actor, created_at=now)
            flag = own_flag_state(self._get_node_row(conn, node_id))
            if flag_graph is not None:
                flag_graph.nodes[node_id] = flag
                flag_graph.set_parents(node_id, dep_ids)
                flag = flag_graph.derive({node_id})[node_id]
            elif dep_ids and not known_unflagged and has_stable_own_flags(conn):
                flag = read_flag_graph(conn, {node_id}).derive({node_id})[node_id]
            if flag.inherited_from_id is not None:
                self._record_inheritance_change(
                    conn, {}, {node_id: flag},
                    anchor=flag, cause="dependency", now=now,
                    cascade=self._new_cascade_mark(canonical_label),
                )
            if draft_handle is not None:
                dropped = self._dropped_flagged_dependency_warning(
                    conn, draft_handle, set(self._labels_for_ids(conn, dep_ids))
                )
                if dropped is not None:
                    warnings.append(dropped)
                if override_review:
                    # The user promoted over the review gate. Record it against the
                    # node so "who decided this was ready" is answerable later.
                    self._log_change(
                        conn,
                        node_id,
                        canonical_label,
                        "curate_review_override",
                        actor,
                        field="draft_handle",
                        new_value=draft_handle,
                        created_at=now,
                    )
                elif basis == "review_off":
                    # The gate passed it with no Critic's approval, Critic
                    # review being off; the node records that.
                    self._log_change(
                        conn,
                        node_id,
                        canonical_label,
                        "curate_review_off",
                        actor,
                        field="draft_handle",
                        new_value=draft_handle,
                        created_at=now,
                    )
                self._record_draft_resolution_target(
                    conn, draft_handle, node_id, canonical_label, actor=actor
                )
            return NodeWriteResult(
                node=self._load_node(conn, node_id, flag=flag),
                warnings=warnings,
                operation="create",
            )

        if row["status"] == "prenode":
            raise ValidationError("Prenodes must be updated through store_prenode.")
        if target is not None:
            # An existing node keeps the target it was created for — that is the
            # record of which loop produced it. A `target` naming the one it
            # already has is the caller restating it and costs nothing; one naming
            # a different target is refused rather than dropped.
            named_target_id, _ = self._resolve_target_ref_in_conn(conn, target)
            if named_target_id != row["target_id"]:
                raise ValidationError(
                    f"{canonical_label} was created for target "
                    f"{row['target_id']!r} and keeps it; this write names "
                    f"{named_target_id!r}."
                )
        substantive_fields = set()
        current_dependencies = self._load_dependency_labels(conn, row["node_id"])
        current_tags = self._load_tags(conn, row["node_id"])
        current_intro, current_used = self._load_variables(conn, row["node_id"])
        current_assumptions = self._load_assumptions(conn, row["node_id"])
        changed_fields: dict[str, tuple[str | None, str | None]] = {}

        new_description = row["description"] if description is None else self._require_text("description", description)
        if new_description != row["description"]:
            changed_fields["description"] = (row["description"], new_description)
            substantive_fields.add("description")

        new_content = row["content"] if content is None else self._require_text("content", content)
        if content is not None:
            tex_errors = validate_node_content(new_content)
            if tex_errors:
                raise ValidationError(
                    f"Stable node content has invalid TeX. {format_tex_errors_for_user(tex_errors)}"
                )
        if new_content != row["content"]:
            changed_fields["content"] = (row["content"], new_content)
            substantive_fields.add("content")

        new_dependencies = current_dependencies
        dep_ids: list[int] | None = None
        if dependencies is not None:
            dep_ids, dep_warnings = self._resolve_dependencies(
                conn,
                dependencies,
                allow_drafts=False,
                surface="stable",
                flag_graph=flag_graph,
                known_unflagged=known_unflagged,
            )
            warnings.extend(dep_warnings)
            # Sorted: the current set reads back alphabetically (ORDER BY
            # label), and dependencies are an order-free edge set — without
            # the sort, resupplying an unchanged set in a different order
            # reads as a substantive edit and fires the cascade on a no-op.
            new_dependencies = sorted(self._labels_for_ids(conn, dep_ids))
            if new_dependencies != current_dependencies:
                changed_fields["dependencies"] = (self._dump_list(current_dependencies), self._dump_list(new_dependencies))
                substantive_fields.add("dependencies")

        new_tags = current_tags if tags is None else self._normalize_text_list(tags)
        if new_tags != current_tags:
            changed_fields["tags"] = (self._dump_list(current_tags), self._dump_list(new_tags))

        new_intro = current_intro if variables_introduced is None else self._normalize_text_list(variables_introduced)
        if new_intro != current_intro:
            changed_fields["variables_introduced"] = (self._dump_list(current_intro), self._dump_list(new_intro))
            substantive_fields.add("variables_introduced")

        new_used = current_used if variables_used is None else self._normalize_text_list(variables_used)
        if new_used != current_used:
            changed_fields["variables_used"] = (self._dump_list(current_used), self._dump_list(new_used))
            substantive_fields.add("variables_used")

        new_assumptions = current_assumptions if assumptions is None else self._normalize_text_list(assumptions)
        if new_assumptions != current_assumptions:
            changed_fields["assumptions"] = (self._dump_list(current_assumptions), self._dump_list(new_assumptions))
            substantive_fields.add("assumptions")

        new_notes = row["notes"] if notes is None else notes
        if new_notes != row["notes"]:
            changed_fields["notes"] = (row["notes"], new_notes)

        current_paper_refs = self._load_json_string_list(row["paper_references"])
        new_paper_refs = current_paper_refs
        if paper_references is not None:
            new_paper_refs, paper_ref_warnings = self._normalize_paper_references(
                paper_references, label=row["label"]
            )
            warnings.extend(paper_ref_warnings)
            if new_paper_refs != current_paper_refs:
                changed_fields["paper_references"] = (
                    json.dumps(current_paper_refs),
                    json.dumps(new_paper_refs),
                )

        # Editability is checked before any write — including the draft-handle
        # target backfill and resolution link below — so a locked or read-only
        # node cannot be mutated even when the rest of the payload is a no-op.
        #
        # It is also checked before the existing-label refusal below, and that
        # order is deliberate: a caller whose write cannot land at all should
        # hear why in one trip. Answering "pass may_update: true" to a write
        # against a locked node would be advice that does not work — following
        # it only earns "Locked nodes are immutable." on the next call.
        if draft_handle is not None or changed_fields:
            self._validate_editable(conn, row, actor=actor)

        # Addressing a node that already exists is a deliberate act, and the
        # only place that can be established is here: the read that found the
        # row is already inside the held write transaction, so no concurrent
        # write can slip a node in between the check and the write. Everything
        # above it reads and diffs; it still sits before every write this
        # branch makes — the draft-handle target backfill and the
        # resolution-target link included — so a refused collision leaves the
        # node exactly as it was. Refusal is by label match alone: a
        # resubmission whose values happen to match the stored ones is refused
        # like any other, because the flag marks intent to address an existing
        # node, not a content diff. Such a resubmission also changes nothing,
        # so the editability check above does not fire and this refusal is the
        # one the caller hears.
        if not may_update:
            raise ValidationError(
                f"Label {canonical_label} already exists — "
                "pass may_update: true to modify it."
            )

        if draft_handle is not None:
            dropped = self._dropped_flagged_dependency_warning(
                conn, draft_handle, set(new_dependencies)
            )
            if dropped is not None:
                warnings.append(dropped)
            if override_review:
                # Same audit row as the create branch: promoting into an
                # existing node is still the user's decision over the gate,
                # and "who decided this was ready" must stay answerable.
                self._log_change(
                    conn,
                    row["node_id"],
                    row["label"],
                    "curate_review_override",
                    actor,
                    field="draft_handle",
                    new_value=draft_handle,
                    created_at=now,
                )
            elif basis == "review_off":
                # Same audit row as the create branch's promotion while Critic
                # review is off.
                self._log_change(
                    conn,
                    row["node_id"],
                    row["label"],
                    "curate_review_off",
                    actor,
                    field="draft_handle",
                    new_value=draft_handle,
                    created_at=now,
                )
            self._record_draft_resolution_target(
                conn, draft_handle, row["node_id"], row["label"], actor=actor
            )

        if not changed_fields:
            return NodeWriteResult(
                node=self._load_node(conn, row["node_id"], flag=own_flag_state(row) if known_unflagged else None),
                warnings=warnings,
                operation="noop",
            )

        graph = None
        affected = set()
        if "dependencies" in changed_fields:
            graph = flag_graph
            if graph is None and not known_unflagged and has_stable_own_flags(conn):
                graph = read_flag_graph(conn)
            if graph is not None:
                affected = graph.descendants((row["node_id"],), stable_only=True)
        before = graph.derive(affected) if graph is not None else {}
        self._update_node_columns(
            conn,
            row["node_id"],
            description=new_description,
            content=new_content,
            notes=new_notes,
            paper_references=json.dumps(new_paper_refs),
            updated_at=now,
        )
        if dep_ids is not None:
            self._replace_dependencies(conn, row["node_id"], dep_ids, label=canonical_label)
        if tags is not None:
            self._replace_tags(conn, row["node_id"], new_tags)
        if variables_introduced is not None or variables_used is not None:
            self._replace_variables(conn, row["node_id"], new_intro, new_used)
        if assumptions is not None:
            self._replace_assumptions(conn, row["node_id"], new_assumptions)
        if draft_handle is not None:
            # The recorded hash: a curation into an existing node recorded the
            # resolution above, before the new content and the new dependency set
            # landed, so the stamp is taken again now that both are settled. An
            # ordinary edit leaves this hash where the curation put it. Stage
            # dirtiness is recorded independently by actual content edits.
            self._stamp_resolution_hash(conn, draft_handle, int(row["node_id"]))

        direct_downstream: list[str] = []
        if substantive_fields:
            # The fields the edit changed are the reason its own demotion records.
            # They used to ride the flag this edit stamped; the ``unverify`` row is
            # what carries them now, on every substantive edit rather than only the
            # ones that flag.
            self._invalidate_self_review(
                conn,
                row["node_id"],
                actor="system",
                now=now,
                reason=substantive_edit_reason(substantive_fields),
            )
            cascade = self._new_cascade_mark(row["label"])
            direct_downstream = self._invalidate_downstream(
                conn,
                row["node_id"],
                actor="system",
                reason=f"upstream modified: {row['label']}",
                cascade=cascade,
            )
            if graph is not None:
                assert dep_ids is not None
                node_id = row["node_id"]
                graph.set_parents(node_id, dep_ids)
                after = graph.derive(affected)
                lost = self._record_inheritance_change(
                    conn, before, after, anchor=graph.nodes[node_id],
                    cause="dependency", now=now, cascade=cascade,
                )
                if lost:
                    self._promote_released_flags(
                        conn, graph, graph.derive(), lost, now=now, cascade=cascade,
                    )
        for field_name, (old_value, new_value) in changed_fields.items():
            self._log_change(
                conn,
                row["node_id"],
                row["label"],
                "update",
                actor,
                field=field_name,
                old_value=old_value,
                new_value=new_value,
                created_at=now,
            )
        # ``direct_downstream`` travels as its own structured field only; a
        # stringified copy in ``warnings`` would render the same list twice
        # and file navigation under a failure heading.
        flag = None
        if flag_graph is not None:
            flag = flag_graph.derive({row["node_id"]})[row["node_id"]]
        elif known_unflagged:
            flag = own_flag_state(row)
        return NodeWriteResult(
            node=self._load_node(conn, row["node_id"], flag=flag),
            warnings=warnings,
            operation="update",
            direct_downstream=direct_downstream,
        )

    def _normalize_paper_references(
        self,
        values: Sequence[str] | None,
        *,
        label: str,
    ) -> tuple[list[str], list[str]]:
        if not values:
            return ([], [])
        if isinstance(values, str):
            values = [values]
        normalized: list[str] = []
        warnings: list[str] = []
        seen: set[str] = set()
        for raw in values:
            text = str(raw).strip()
            if not text or text in seen:
                continue
            seen.add(text)
            normalized.append(text)
            if next(paper_reference_readings(text), None) is None:
                warnings.append(
                    f"paper_references entry does not match "
                    f"'paperKEY:fileName:lineNumber[:eqLabel]': {text}"
                )
        for warning in warnings:
            self.logger.warning(
                "store",
                "paper_reference_malformed",
                warning,
                context={"node_label": label},
            )
        return (normalized, warnings)
