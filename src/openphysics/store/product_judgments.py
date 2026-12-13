"""Table owner for `product_judgments`.

Per-product Critic verdicts are first-class append-only rows. Each
`judge_product` call appends one immutable row; corrections, retries, or later
critic rounds append additional rows rather than mutating earlier evidence.

A judgment carries the hash of the substantive part of the product it was cast
against (:mod:`openphysics.store.product_hash`) and **counts** only while that
hash equals the product's live hash. The derivation reads one row per product —
the latest row on it in a closed round of the product's current target
revision, whichever Critic cast it — and no other: an earlier row is never
consulted once a later one exists, its own Critic's or another's, so reverting
a product to content an older verdict passed does not revive that verdict past
a later failing one.

Four product kinds share the ledger. A prenode is addressed by its draft handle
and keeps its `node_id` and its Stage's `uid`; a file and a directory are
addressed by a project-relative posix path; a target completion — the whole work
judged against the target's deliverables, one per `(target, revision)` — is
addressed by the target id. Every kind but `prenode` carries `node_id IS NULL`,
so every node-keyed query excludes them without a filter of its own.
"""

from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Mapping, Sequence

from ..common import review_is_off, utc_now
from ..errors import NotFoundError, ValidationError
from ..vocab import PRODUCT_KIND, VERDICT
from ..oscompat.regular_files import UNREADABLE as UNREADABLE_KIND, path_kind
from . import product_hash
from .communications import abandoned_lineage_exclusion


_VERDICTS = VERDICT.members
_VERDICT_SET = frozenset(VERDICT.members)
_VERDICT_RANK = {verdict: VERDICT.rank(verdict) for verdict in VERDICT.members}
_PRODUCT_KINDS = frozenset(PRODUCT_KIND.members)

#: The node fields a judged hash covers, in the spelling ``change_log`` uses.
_SUBSTANTIVE_FIELDS = ("content", "description", "dependencies", "paper_references")

#: The display and lookup key for a target-completion product. The ledger keys
#: its rows on the target id; this is what every projection renders and what the
#: gate, the refusal and the worklist name.
TARGET_COMPLETION_REF = "target-completion"

#: The ``change_log`` operation each product kind's verdict writes.
_CHANGE_LOG_OPERATIONS = {
    "prenode": "judge_prenode",
    "target_completion": "judge_target_completion",
}


@dataclass(frozen=True, slots=True)
class Product:
    """What a verdict is cast against, in the form every derivation addresses.

    ``kind`` ∈ ``prenode | file | directory | target_completion``; ``ref`` is the
    draft handle, the project-relative posix path, or the target id for a target
    completion; ``node_id`` is present for a prenode alone.
    """

    kind: str
    ref: str
    node_id: int | None = None

    @staticmethod
    def prenode(*, node_id: int, handle: str = "") -> "Product":
        """A prenode product. Its ``node_id`` is what the derivation addresses —
        the handle rides along for the surfaces that render a ref."""
        return Product(kind="prenode", ref=handle, node_id=int(node_id))


# --- The product-location table ------------------------------------------
#
# Which locations yield a product, and what the judged unit is there. Matched on
# the artifact's **path**, never on the brief field that named the directory (a
# bare Coder's field is literally ``shared_directory``). Add new product
# locations to this table so their outputs can be reviewed.
#
#   write-up/…                  one product per file
#   code/<slug>.<rev>/          one product — the code directory as a unit
#   literature/<folder>/<note>.md   one product per file
#   calculations/<slug>.<rev>/  not a product (audit-derivation work; its claims
#                               are the prenodes)
#   .openphysics/record/…       not a product (evidence a report cites)
#   anything else               not a product


@dataclass(frozen=True, slots=True)
class ProductLocation:
    """One row of the product-location table, as a path matched it.

    ``area`` is the table's location — ``write-up``, ``literature`` or ``code``;
    ``kind`` and ``ref`` are the product the path yields; ``folder`` is a
    literature note's paper folder.
    """

    area: str
    kind: str
    ref: str
    folder: str | None = None


def product_location(ref: str) -> ProductLocation | None:
    """The product-location table's row a project-relative path falls in, or
    ``None``.

    Files under a Coder's ``code/<slug>/`` collapse to the one directory ref, in
    the brief field's own form (no trailing slash). A path that names no product
    location returns ``None``, so a mistyped path cannot mint a phantom product.
    """
    text = str(ref or "").strip().replace("\\", "/").strip("/")
    if not text:
        return None
    parts = PurePosixPath(text).parts
    if any(part in ("..", ".") for part in parts):
        return None
    if len(parts) < 2:
        return None
    if parts[0] == "code":
        return ProductLocation("code", "directory", f"code/{parts[1]}")
    if parts[0] == "write-up":
        return ProductLocation("write-up", "file", "/".join(parts))
    if parts[0] == "literature" and len(parts) == 3 and parts[2].endswith(".md"):
        return ProductLocation("literature", "file", "/".join(parts), folder=parts[1])
    return None


def product_for_path(ref: str) -> tuple[str, str] | None:
    """The ``(kind, ref)`` a project-relative path yields, or ``None``
    (:func:`product_location`)."""
    location = product_location(ref)
    return None if location is None else (location.kind, location.ref)


def _verdict_meets_threshold(verdict: str, threshold: str) -> bool:
    """NOISSUE passes at every threshold. Other verdicts must be milder."""
    if verdict not in _VERDICT_RANK:
        raise ValueError(f"unknown verdict: {verdict!r}")
    if threshold not in _VERDICT_RANK:
        raise ValueError(f"unknown verdict threshold: {threshold!r}")
    return verdict == "NOISSUE" or _VERDICT_RANK[verdict] > _VERDICT_RANK[threshold]


def _closed_round_sql(
    pending_round: int | None, pending_role_set: str | None
) -> tuple[str, tuple[Any, ...]]:
    """The "this judgment's round is closed" WHERE fragment and its parameters.

    A round closes when ``comm.write_report`` stamps ``report_id`` on its
    judgments, so ``report_id IS NOT NULL`` is the closure test everywhere. The
    exception is the report write itself: it has to weigh the round it is
    closing before the stamp exists, and ``pending_round`` names that round.
    A round is one Critic's (:meth:`close_round_judgments` stamps one key's
    rows), so the pending round is ``pending_role_set``'s alone: another
    Critic's row of the same round number that is still open is not read.
    """
    if pending_round is None:
        return "report_id IS NOT NULL", ()
    if not pending_role_set:
        raise ValueError("A pending round requires its Critic role-set key.")
    return (
        "(report_id IS NOT NULL OR (round = ? AND critic_role_set = ?))",
        (int(pending_round), str(pending_role_set)),
    )


_ACTIVE_JUDGMENT_BRIEF = f"""
NOT EXISTS (
    SELECT 1 FROM communications AS brief
    WHERE brief.id = product_judgments.brief_id
      AND NOT ({abandoned_lineage_exclusion('brief')})
)
"""


def node_unchained_hash(conn: sqlite3.Connection, node_id: int) -> str | None:
    """One node's :func:`product_hash.substantive_hash`, read off its row.

    ``None`` when the node row is gone. Plain functions rather than methods so
    the v3→v4 migrator computes exactly the hash the live derivation does.
    """
    row = conn.execute(
        "SELECT content, description, paper_references FROM nodes WHERE node_id = ?",
        (int(node_id),),
    ).fetchone()
    if row is None:
        return None
    return product_hash.substantive_hash(
        content=row["content"],
        description=row["description"],
        dependency_uids=_dependencies_by_uid(conn, node_id).keys(),
        paper_references=_paper_references(row["paper_references"]),
    )


def node_judged_hash(conn: sqlite3.Connection, node_id: int) -> str | None:
    """One node's :func:`product_hash.judged_hash` — its own substantive part
    chained one level into its direct dependencies. ``None`` when the row is gone.
    """
    row = conn.execute(
        "SELECT content, description, paper_references FROM nodes WHERE node_id = ?",
        (int(node_id),),
    ).fetchone()
    if row is None:
        return None
    dependencies = _dependencies_by_uid(conn, node_id)
    dependency_hashes: dict[str, str] = {}
    for dependency_uid, dependency_id in dependencies.items():
        digest = node_unchained_hash(conn, dependency_id)
        if digest is not None:
            dependency_hashes[dependency_uid] = digest
    return product_hash.judged_hash(
        content=row["content"],
        description=row["description"],
        dependency_uids=dependencies.keys(),
        paper_references=_paper_references(row["paper_references"]),
        dependency_hashes=dependency_hashes,
    )


def node_target_id(conn: sqlite3.Connection, node_id: int) -> str | None:
    """The target a node belongs to, or ``None`` for a node that does not exist.

    The prenode half of a judgment's scope: a verdict counts only when it was
    cast under a brief of the prenode's **own** target, so a verdict cast on it
    under another target's critic brief is not read back as this target's.
    Every node has a target: ``nodes.target_id`` is ``NOT NULL`` against an
    enforced foreign key.
    """
    row = conn.execute(
        "SELECT target_id FROM nodes WHERE node_id = ?", (int(node_id),)
    ).fetchone()
    if row is None:
        return None
    return None if row["target_id"] is None else str(row["target_id"])


def _dependency_ids(conn: sqlite3.Connection, node_id: int) -> list[int]:
    return [
        int(row[0])
        for row in conn.execute(
            "SELECT depends_on_node_id FROM dependencies WHERE node_id = ?",
            (int(node_id),),
        ).fetchall()
    ]


def _dependencies_by_uid(conn: sqlite3.Connection, node_id: int) -> dict[str, int]:
    """A node's direct dependencies as ``{uid: node_id}``: the uid each enters
    a hash by, and the id its own row is read by."""
    return {
        str(row[0]): int(row[1])
        for row in conn.execute(
            """
            SELECT n.uid, n.node_id
            FROM dependencies d
            JOIN nodes n ON n.node_id = d.depends_on_node_id
            WHERE d.node_id = ?
            """,
            (int(node_id),),
        ).fetchall()
    }


def _paper_references(raw: Any) -> list[str]:
    if not raw:
        return []
    try:
        values = json.loads(raw)
    except (TypeError, ValueError):
        return []
    return [str(value) for value in values] if isinstance(values, list) else []


class _AnyRevision:
    """Sentinel: no revision scope; each prenode is read at its target's current
    revision."""


_ANY_REVISION = _AnyRevision()

_ROW_COLUMNS = (
    "judgment_id, product_kind, product_ref, node_id, node_label_snapshot, "
    "judged_hash, round, target_id, revision, brief_id, report_id, "
    "critic_role_set, verdict, suggested_diff, feedback, created_at"
)


class _ProductJudgmentsMixin:
    """Writes and reads for the `product_judgments` table."""

    # ---- Live hashes ----------------------------------------------------

    def _live_product_hash_in_conn(
        self, conn: sqlite3.Connection, product: Product
    ) -> str | None:
        """The product's hash **now**, computed from the product itself.

        Never read back from a stored copy: a file landed by ``cp`` has no hook
        record and is still seen. ``None`` for a prenode whose node row is gone
        and for a target completion whose target row is gone — nothing can
        equal it, so every judgment on it has lapsed.
        """
        if product.kind == "prenode":
            if product.node_id is None:
                return None
            return node_judged_hash(conn, product.node_id)
        if product.kind == "target_completion":
            # A ``Product`` carries no revision, so the target's current one is
            # the only one this read can be about. ``judge_product`` hashes at
            # the judgment's own revision instead, which is the brief's.
            row = conn.execute(
                "SELECT revision FROM targets WHERE id = ?", (product.ref,)
            ).fetchone()
            if row is None:
                return None
            return self._target_completion_hash_in_conn(
                conn, target_id=product.ref, revision=int(row["revision"])
            )
        return product_hash.product_hash(
            product.kind, self.paths.root / product.ref
        )

    def _target_completion_hash_in_conn(
        self,
        conn: sqlite3.Connection,
        *,
        target_id: str,
        revision: int | None,
        max_round: int | None = None,
        created_before: str | None = None,
        known: Mapping[tuple[str, str], str] | None = None,
    ) -> str | None:
        """The target completion's live hash, or ``None`` when the target is gone.

        The as-of parameters serve the historical arm, so the appended seam row
        reads as-of like its siblings.
        """
        row = conn.execute(
            "SELECT deliverables FROM targets WHERE id = ?",
            (str(target_id),),
        ).fetchone()
        if row is None:
            return None
        return product_hash.target_completion_hash(
            deliverables_json=row["deliverables"],
            products=self._live_products_in_conn(
                conn,
                target_id=str(target_id),
                revision=revision,
                max_round=max_round,
                created_before=created_before,
                known=known,
            ),
        )

    def _live_products_in_conn(
        self,
        conn: sqlite3.Connection,
        *,
        target_id: str,
        revision: int | None,
        max_round: int | None = None,
        created_before: str | None = None,
        known: Mapping[tuple[str, str], str] | None = None,
    ) -> list[tuple[str, str, str]]:
        """Every product of ``(target, revision)`` as ``(kind, ref, live hash)``.

        The one gatherer behind :func:`product_hash.target_completion_hash`, and
        critic-independent by construction: what the work *is*, not what any
        critic has said about it.

        Prenodes enter by their judged hash while their draft is not
        ``abandoned`` — open and resolved alike, since promotion moves work into
        the graph without changing it and the husk keeps its content, so curation
        changes nothing here. File and directory products enter by theirs, from
        the revision's product-carrying reports when they exist on disk, plus the
        briefs' directory refs.

        ``known`` carries hashes the caller has already computed for this same
        connection and moment — the union builder hashes every open prenode and
        every file product before it appends the target-completion row, and a
        second sha256 over a 300-file code directory is the derivation's whole
        cost. A resolved prenode is absent from it and is hashed here.
        """
        known = known or {}
        products: list[tuple[str, str, str]] = []
        minted = "" if created_before is None else "AND n.created_at <= ?"
        minted_params: tuple[Any, ...] = (
            () if created_before is None else (str(created_before),)
        )
        prenode_rows = conn.execute(
            f"""
            SELECT n.node_id, n.label
            FROM nodes n
            JOIN draft_handles dh ON dh.origin_node_id = n.node_id
            WHERE n.status = 'prenode'
              AND n.target_id = ?
              AND n.revision IS ?
              AND dh.resolution_state != 'abandoned'
              {minted}
            ORDER BY n.node_id ASC
            """,
            (target_id, revision, *minted_params),
        ).fetchall()
        for row in prenode_rows:
            digest = known.get(("prenode", row["label"])) or node_judged_hash(
                conn, int(row["node_id"])
            )
            if digest is not None:
                products.append(("prenode", row["label"], digest))

        reported = self._reported_file_products_in_conn(
            conn, target_id=target_id, revision=revision, max_round=max_round
        )
        from_briefs = self._brief_directory_products_in_conn(
            conn, target_id=target_id, revision=revision
        )
        for ref in sorted({**reported, **from_briefs}):
            kind = from_briefs.get(ref) or reported[ref]
            digest = known.get((kind, ref)) or product_hash.product_hash(
                kind, self.paths.root / ref
            )
            if digest == product_hash.DELETED and ref not in from_briefs:
                # Reported once and gone: it is no longer part of the work. Its
                # departure moves the hash, which is the point.
                continue
            products.append((kind, ref, digest))
        return products

    def live_product_hash(self, product: Product) -> str | None:
        """:meth:`_live_product_hash_in_conn` over its own read connection."""
        self._require_initialized()
        with self._connect() as conn:
            return self._live_product_hash_in_conn(conn, product)

    def prenode_live_hash(self, draft_handle: str) -> str | None:
        """The judged hash of the prenode behind ``draft_handle``, or ``None``.

        The read surfaces serve this beside the prenode's content; the Critic
        passes it back with its verdict and the write path recomputes it.
        """
        self._require_initialized()
        handle = self._normalize_draft_handle(draft_handle)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT node_id FROM nodes WHERE label = ? AND status = 'prenode'",
                (handle,),
            ).fetchone()
            if row is None:
                return None
            return node_judged_hash(conn, int(row["node_id"]))

    def prenode_live_hashes(self, draft_handles: Sequence[str]) -> dict[str, str]:
        """:meth:`prenode_live_hash` batched over a worklist."""
        self._require_initialized()
        out: dict[str, str] = {}
        with self._connect() as conn:
            for draft_handle in draft_handles:
                handle = self._normalize_draft_handle(draft_handle)
                row = conn.execute(
                    "SELECT node_id FROM nodes WHERE label = ? AND status = 'prenode'",
                    (handle,),
                ).fetchone()
                if row is None:
                    continue
                digest = node_judged_hash(conn, int(row["node_id"]))
                if digest is not None:
                    out[handle] = digest
        return out

    # ---- Write path -----------------------------------------------------

    def judge_product(
        self,
        *,
        product_kind: str,
        product_ref: str,
        hash: str,
        critic_role_set: str,
        verdict: str,
        feedback: str,
        round: int | None = None,
        target_id: str | None = None,
        revision: int | None = None,
        brief_id: str | None = None,
        suggested_diff: str | None = None,
        report_id: str | None = None,
        judgment_id: str | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """Append one Critic verdict row for one product.

        Resolves ``product_ref`` to the product, recomputes its live hash at
        the judgment's own ``revision``, and
        refuses when ``hash`` no longer matches — the ETag flow: the surface that
        served the product returned its hash, the Critic passes it back, and a
        verdict cast against a stale read never lands. The recompute and the
        insert run inside one write transaction, so no edit can slip between
        them. A file or directory that hashes to
        :data:`product_hash.UNREADABLE` takes no verdict: the refusal names it,
        for a directory the first member the walk could not read, with the
        system's reason.

        Writes a `change_log` row with `target_kind='node'` and
        `operation='judge_prenode'` for a prenode, `'judge_file'` for a file or a
        directory; a target completion's row is on the target itself,
        `target_kind='target'` and `operation='judge_target_completion'`.
        `round` is the Critic round this verdict belongs to, written
        directly from the active brief so the APPROVED derivation does not depend
        on the best-effort `report_id` back-link. When `report_id` is present the
        writer requires it to reference a `communications` row with
        `kind='report'`.

        A prenode verdict whose caller names neither `target_id` nor `revision`
        adopts the subject prenode's own `(target_id, revision)`: the verdict is
        about that prenode, and the revision-scoped derivation matches a judgment
        to the loop the prenode's content was produced under. A brief that names
        the pair — which `comm.judge_prenode` always does — says otherwise and
        wins, so a verdict cast under a stale binding still records the loop it
        was cast in and the guards can see the mismatch.

        A prenode verdict also records `stage_uid`, the `uid` of the Stage the
        handle names now: the Stage it was cast on, which a Stage taking the
        handle once this one is gone never becomes.
        """
        self._require_initialized()
        if product_kind not in _PRODUCT_KINDS:
            raise ValidationError(
                f"product_kind must be one of {sorted(_PRODUCT_KINDS)}."
            )
        if verdict not in _VERDICT_SET:
            raise ValidationError(
                f"verdict must be one of {sorted(_VERDICT_SET)}."
            )
        critic_role_text = self._require_text("critic_role_set", critic_role_set)
        feedback_text = self._require_text("feedback", feedback)
        supplied_hash = self._require_text("hash", hash)
        ident = self._normalize_optional_identifier(judgment_id, prefix="judgment")
        round_value = int(round) if round is not None else None
        revision_value = int(revision) if revision is not None else None
        if product_kind == "target_completion" and revision_value is None:
            raise ValidationError(
                "this brief carries no revision; a target completion is judged "
                "at the brief's revision"
            )
        now = utc_now()
        # A refusal — a product not found, a stale hash, a product that cannot
        # be read — is an ordinary outcome, not a storage failure.
        with self._write_transaction(expected=(NotFoundError, ValidationError)) as conn:
            if brief_id is not None:
                self.require_live_brief(brief_id, conn=conn)
            node_id: int | None = None
            stage_uid: str | None = None
            label_snapshot: str
            if product_kind == "prenode":
                handle = self._normalize_draft_handle(product_ref)
                node_row = conn.execute(
                    "SELECT node_id, label, status, target_id, revision "
                    "FROM nodes WHERE label = ?",
                    (handle,),
                ).fetchone()
                if node_row is None:
                    raise NotFoundError(
                        f"Prenode not found for draft handle: {handle}"
                    )
                if node_row["status"] != "prenode":
                    raise ValidationError(
                        f"comm.judge_prenode target must be a prenode; {handle} is "
                        f"{node_row['status']}."
                    )
                if target_id is None and revision_value is None:
                    # The subject's own loop. Taken as a pair so a caller that
                    # names one half is never given the other half's value from a
                    # different loop.
                    target_id = node_row["target_id"]
                    revision_value = int(node_row["revision"])
                node_id = int(node_row["node_id"])
                stored_ref = handle
                stage_row = conn.execute(
                    "SELECT uid FROM draft_handles WHERE draft_handle = ?", (handle,)
                ).fetchone()
                stage_uid = None if stage_row is None else str(stage_row["uid"])
                label_snapshot = node_row["label"]
                product = Product.prenode(node_id=node_id, handle=handle)
            elif product_kind == "target_completion":
                # The ledger addresses the target completion by the target id;
                # the label snapshot is the target's own label, and the refusal
                # names it by the key the worklist served.
                stored_ref = str(product_ref)
                target_row = conn.execute(
                    "SELECT label FROM targets WHERE id = ?", (stored_ref,)
                ).fetchone()
                if target_row is None:
                    raise NotFoundError(f"Target not found: {stored_ref}")
                label_snapshot = target_row["label"]
                product = Product(kind=product_kind, ref=stored_ref)
            else:
                stored_ref = normalize_product_ref(product_ref)
                label_snapshot = stored_ref
                product = Product(kind=product_kind, ref=stored_ref)
            if product_kind == "target_completion":
                # At the **judgment's own** revision, which is the brief's — the
                # revision every serving surface hashed at. A verdict cast at
                # any other revision never counts, so hashing at the target's
                # current one would bind the row to a set it was not cast on.
                products = self._live_products_in_conn(
                    conn, target_id=stored_ref, revision=revision_value
                )
                # The whole work cannot be judged while a product of it cannot
                # be read: the verdict would hide the one cast while it could.
                for kind, ref, digest in products:
                    if digest != product_hash.UNREADABLE:
                        continue
                    refusal = unreadable_refusal(
                        ref,
                        product_hash.unreadable_member(kind, self.paths.root / ref),
                        completion=True,
                    )
                    raise ValidationError(
                        refusal or stale_hash_refusal(TARGET_COMPLETION_REF)
                    )
                live_hash = self._target_completion_hash_in_conn(
                    conn,
                    target_id=stored_ref,
                    revision=revision_value,
                    known={(kind, ref): digest for kind, ref, digest in products},
                )
            else:
                live_hash = self._live_product_hash_in_conn(conn, product)
            if live_hash == product_hash.UNREADABLE:
                refusal = unreadable_refusal(
                    stored_ref,
                    product_hash.unreadable_member(
                        product_kind, self.paths.root / stored_ref
                    ),
                )
                if refusal is not None:
                    raise ValidationError(refusal)
            if (
                live_hash is None
                or live_hash == product_hash.UNREADABLE
                or live_hash != supplied_hash
            ):
                raise ValidationError(
                    stale_hash_refusal(
                        TARGET_COMPLETION_REF
                        if product_kind == "target_completion"
                        else stored_ref
                    )
                )
            if report_id is not None:
                report_row = conn.execute(
                    "SELECT id, kind FROM communications WHERE id = ?",
                    (str(report_id),),
                ).fetchone()
                if report_row is None:
                    raise NotFoundError(f"Report communication not found: {report_id}")
                if report_row["kind"] != "report":
                    raise ValidationError(
                        f"report_id must reference a communications(kind='report') row; got kind={report_row['kind']}."
                    )
            conn.execute(
                """
                INSERT INTO product_judgments (
                    judgment_id, product_kind, product_ref, node_id, stage_uid,
                    node_label_snapshot, judged_hash,
                    round, target_id, revision, brief_id, report_id, critic_role_set,
                    verdict, suggested_diff, feedback, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ident,
                    product_kind,
                    stored_ref,
                    node_id,
                    stage_uid,
                    label_snapshot,
                    live_hash,
                    round_value,
                    str(target_id) if target_id is not None else None,
                    revision_value,
                    str(brief_id) if brief_id is not None else None,
                    str(report_id) if report_id is not None else None,
                    critic_role_text,
                    verdict,
                    self._optional_text(suggested_diff),
                    feedback_text,
                    now,
                ),
            )
            operation = _CHANGE_LOG_OPERATIONS.get(product_kind, "judge_file")
            if product_kind == "target_completion":
                # Not ``_log_change``: it hard-codes ``target_kind='node'`` and
                # bumps the graph revisions. The subject here is the target, and
                # the targets channel is what the attention derivation keys on.
                self._log_target_change(
                    conn,
                    target_kind="target",
                    target_id=stored_ref,
                    target_label_snapshot=label_snapshot,
                    operation=operation,
                    actor="agent",
                    field="verdict",
                    old_value=None,
                    new_value=verdict,
                    created_at=now,
                    session_id=session_id,
                )
                self._bump_revision_in_conn(conn, "targets", actor="agent")
            else:
                self._log_change(
                    conn,
                    node_id,
                    label_snapshot,
                    operation,
                    "agent",
                    field="verdict",
                    old_value=None,
                    new_value=verdict,
                    created_at=now,
                    session_id=session_id,
                )
            self._bump_revision_in_conn(conn, "briefs", actor="agent")
        return {
            "judgment_id": ident,
            "product_kind": product_kind,
            "product_ref": stored_ref,
            "node_id": node_id,
            "node_label_snapshot": label_snapshot,
            "judged_hash": live_hash,
            "round": round_value,
            "target_id": str(target_id) if target_id is not None else None,
            "revision": revision_value,
            "brief_id": str(brief_id) if brief_id is not None else None,
            "report_id": str(report_id) if report_id is not None else None,
            "critic_role_set": critic_role_text,
            "verdict": verdict,
            "suggested_diff": self._optional_text(suggested_diff),
            "feedback": feedback_text,
            "created_at": now,
        }

    def close_round_judgments(
        self,
        *,
        critic_role_set: str,
        round: int,
        target_id: str | None,
        revision: int | None,
        report_id: str,
    ) -> int:
        """Reliably mark a Critic round's judgments closed by stamping ``report_id``.

        Called by ``comm.write_report`` when the Critic closes its round. Scoped on
        ``(critic_role_set, round, target_id, revision)`` — all facts from the
        active brief — so the link is exact, scoped to the current target-revision
        (a bumped target's fresh loop never closes a prior revision's judgments),
        and does not depend on per-judgment session attribution (the best-effort
        path). Kind-agnostic: a round closes every verdict it cast, on prenodes and
        file products alike. Judgments linked to an abandoned brief stay unclosed.
        Only stamps judgments not already linked, and bumps
        `briefs` when it stamps one: `report_id` is a published field of the
        `product_judgment` family. Returns the number of judgments closed.
        """
        self._require_initialized()
        with self._write_transaction() as conn:
            cursor = conn.execute(
                f"""
                UPDATE product_judgments
                SET report_id = ?
                WHERE critic_role_set = ?
                  AND round = ?
                  AND target_id IS ?
                  AND revision IS ?
                  AND report_id IS NULL
                  AND {_ACTIVE_JUDGMENT_BRIEF}
                """,
                (str(report_id), critic_role_set, int(round), target_id, revision),
            )
            if cursor.rowcount:
                self._bump_revision_in_conn(conn, "briefs", actor="agent")
            return cursor.rowcount

    def list_product_judgments(
        self,
        *,
        product_ref: str | None = None,
        node_id: int | None = None,
        report_id: str | None = None,
        critic_role_set: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Judgments in cast order, oldest first.

        ``created_at`` is whole-second, so the tiebreaker carries the ordering
        for judgments cast within one second: ``rowid`` is monotonic in insert
        order, the same guarantee every derivation read in this module relies on.
        """
        self._require_initialized()
        clauses: list[str] = []
        params: list[Any] = []
        if product_ref is not None:
            text = str(product_ref)
            clauses.append("product_ref = ?")
            params.append(
                self._normalize_draft_handle(text)
                if text.lower().startswith("draft:")
                else normalize_product_ref(text)
            )
        if node_id is not None:
            clauses.append("node_id = ?")
            params.append(int(node_id))
        if report_id is not None:
            clauses.append("report_id = ?")
            params.append(str(report_id))
        if critic_role_set is not None:
            clauses.append("critic_role_set = ?")
            params.append(critic_role_set)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT {_ROW_COLUMNS}
                FROM product_judgments
                {where}
                ORDER BY created_at ASC, rowid ASC
                LIMIT ?
                """,
                (*params, int(limit)),
            ).fetchall()
        return [self._product_judgment_row_to_dict(row) for row in rows]

    def _product_judgment_row_to_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "judgment_id": row["judgment_id"],
            "product_kind": row["product_kind"],
            "product_ref": row["product_ref"],
            "node_id": row["node_id"],
            "node_label_snapshot": row["node_label_snapshot"],
            "judged_hash": row["judged_hash"],
            "round": row["round"],
            "target_id": row["target_id"],
            "revision": row["revision"],
            "brief_id": row["brief_id"],
            "report_id": row["report_id"],
            "critic_role_set": row["critic_role_set"],
            "verdict": row["verdict"],
            "suggested_diff": row["suggested_diff"],
            "feedback": row["feedback"],
            "created_at": row["created_at"],
        }

    # ---- The one derivation ---------------------------------------------

    def _node_current_revision(
        self, conn: sqlite3.Connection, node_id: int
    ) -> int | None:
        """The target-revision the prenode's APPROVED state is scoped to.

        APPROVED is per target-revision: an edited target re-earns it, so
        only judgments cast in the node's **current** target revision count
        (matching the dispatch_state read, which scopes its MAX(round) the same
        way). The scope is the node's target's `revision`, which every node has:
        `nodes.target_id` is `NOT NULL` against an enforced foreign key. ``None``
        only for a node that does not exist.

        This is the judgment-layer sibling of the comms-layer
        ``BackendService._current_target_revision`` — both are the single
        target-revision-boundary helper for their layer (node-keyed here,
        target-keyed there).
        """
        row = conn.execute(
            """
            SELECT t.revision AS target_revision
            FROM nodes n
            JOIN targets t ON t.id = n.target_id
            WHERE n.node_id = ?
            """,
            (int(node_id),),
        ).fetchone()
        return None if row is None else int(row["target_revision"])

    def _standing_judgments_in_conn(
        self,
        conn: sqlite3.Connection,
        *,
        product: Product,
        revision: int | None,
        verdict_threshold: str,
        live_hash: str | None,
        vanished: bool = False,
        target_id: str | None = None,
        pending_round: int | None = None,
        pending_role_set: str | None = None,
        max_round: int | None = None,
    ) -> list[dict[str, Any]]:
        """The standing judgment on one product, with ``counts`` and
        ``approved`` derived — the **one** helper every derivation reads through.

        The row is the latest on the product in a closed round of its current
        target ``revision``, ordered ``round DESC, created_at DESC, rowid DESC``,
        whichever Critic's key cast it, and no other: an earlier row is never
        read once a later one exists, its own Critic's or another's. The answer
        is a list of at most that one row, the shape every reader slices. A
        prenode's rows are scoped to the prenode's **own current** target, so a
        verdict cast under another target's critic brief never reads as this
        target's; a file's or a directory's to ``target_id``, the target whose
        product it is read as, so two targets that each judged one path read
        their own verdicts and a deleted target's are no later target's. That
        row *counts* while its ``judged_hash`` equals ``live_hash``; NULL and
        the hash :data:`product_hash.UNREADABLE` never count. ``approved`` is
        ``counts`` and a passing verdict. ``passes`` records the severity
        check alone so readers can tell a lapsed approval from a lapsed objection.

        ``pending_round`` and ``pending_role_set`` name the round a Critic's
        report is closing as it is written: that Critic's rows of that round
        are read as closed, and no other open row is.

        ``vanished`` names the one product whose standing verdict is read past the
        hash: a judged ref that no longer resolves on disk. A verdict cast at its
        former content no longer counts — but when that verdict *passed*, the
        product has left the judged set and the gate skips it; when it failed,
        the product stays unjudged until a Critic judges the deletion itself, at
        the hash ``deleted``.

        Every ``_verdict_meets_threshold`` call in this module lives here.
        """
        closure, closure_params = _closed_round_sql(pending_round, pending_role_set)
        window = "" if max_round is None else "AND round <= ?"
        window_params: tuple[Any, ...] = (
            () if max_round is None else (int(max_round),)
        )
        if product.kind == "prenode":
            # The prenode's own current target, not the reading brief's: the
            # node-first readers (`latest_closed_judgments`, `is_critic_approved`)
            # have no brief to supply, and a prenode's target never moves between
            # real targets. A verdict cast under another target's critic brief is
            # therefore not this prenode's standing verdict.
            scope = "node_id = ? AND target_id IS ?"
            scope_params: tuple[Any, ...] = (
                int(product.node_id or 0),
                node_target_id(conn, int(product.node_id or 0)),
            )
        elif product.kind == "target_completion":
            # The ref is the target id: the product names its target.
            scope = "product_kind = ? AND product_ref = ?"
            scope_params = (product.kind, product.ref)
        else:
            # A path can be a product of two targets at one revision number.
            scope = "product_kind = ? AND product_ref = ? AND target_id IS ?"
            scope_params = (product.kind, product.ref, target_id)
        row = conn.execute(
            f"""
            SELECT {_ROW_COLUMNS}
            FROM product_judgments
            WHERE {scope}
              AND round IS NOT NULL
              {window}
              AND {closure}
              AND {_ACTIVE_JUDGMENT_BRIEF}
              AND revision IS ?
            ORDER BY round DESC, created_at DESC, rowid DESC
            LIMIT 1
            """,
            (
                *scope_params,
                *window_params,
                *closure_params,
                revision,
            ),
        ).fetchone()
        standing: list[dict[str, Any]] = []
        if row is not None:
            judgment = self._product_judgment_row_to_dict(row)
            stored = judgment["judged_hash"]
            # A row at the hash of a product that cannot be read never counts.
            counts = (
                stored is not None
                and live_hash is not None
                and stored == live_hash
                and stored != product_hash.UNREADABLE
            )
            passes = _verdict_meets_threshold(judgment["verdict"], verdict_threshold)
            approved = counts and passes
            if vanished and not counts and passes:
                # The product was withdrawn after a Critic passed it: it has
                # left the judged set rather than becoming unjudged.
                counts = True
                approved = True
            judgment["counts"] = counts
            # The verdict cleared the threshold, whether or not it still counts:
            # what separates a lapsed **approval** from a lapsed objection.
            judgment["passes"] = passes
            judgment["approved"] = approved
            standing.append(judgment)
        return standing

    def _standing_judgment_in_conn(
        self,
        conn: sqlite3.Connection,
        *,
        product: Product,
        critic_role_set: str | None,
        revision: int | None,
        verdict_threshold: str,
        live_hash: str | None,
        vanished: bool = False,
        target_id: str | None = None,
        pending_round: int | None = None,
        max_round: int | None = None,
    ) -> dict[str, Any] | None:
        """The standing judgment on one product, or ``None``.

        ``critic_role_set`` selects no row: it names the Critic whose
        ``pending_round`` is closing, where one is.
        """
        rows = self._standing_judgments_in_conn(
            conn,
            product=product,
            revision=revision,
            verdict_threshold=verdict_threshold,
            live_hash=live_hash,
            vanished=vanished,
            target_id=target_id,
            pending_round=pending_round,
            pending_role_set=critic_role_set,
            max_round=max_round,
        )
        return rows[0] if rows else None

    def latest_judgment_round(
        self, *, node_id: int, critic_role_set: str | None = None
    ) -> int | None:
        """The round of the prenode's standing judgment, whichever Critic cast
        it, or ``None`` when it has none in the node's current target revision.
        ``critic_role_set`` is not read.

        A round is closed once its Critic round report is written; at that point
        ``comm.write_report`` reliably stamps ``report_id`` on the round's
        judgments (scoped on ``(critic_role_set, round, target_id, revision)``, not
        best-effort attribution). Only closed-round judgments **in the node's
        current target revision** count: an edited target re-earns APPROVED, so a
        prior revision's closed rounds do not stand in for the current one.
        """
        del critic_role_set
        self._require_initialized()
        with self._connect() as conn:
            standing = self._standing_judgment_in_conn(
                conn,
                product=self._prenode_product_in_conn(conn, node_id=node_id),
                critic_role_set=None,
                revision=self._node_current_revision(conn, node_id),
                verdict_threshold="WARNING",
                live_hash=node_judged_hash(conn, node_id),
            )
        return None if standing is None else standing["round"]

    def _prenode_product_in_conn(
        self, conn: sqlite3.Connection, *, node_id: int
    ) -> Product:
        row = conn.execute(
            "SELECT label FROM nodes WHERE node_id = ?", (int(node_id),)
        ).fetchone()
        return Product.prenode(
            node_id=node_id, handle=row["label"] if row is not None else ""
        )

    def is_critic_approved(
        self,
        *,
        product: Product,
        verdict_threshold: str,
        critic_role_set: str | None = None,
        revision: int | None = None,
        target_id: str | None = None,
    ) -> bool:
        """APPROVED-per-product derivation.

        The latest judgment row on the product in a closed round of its current
        target revision, whichever Critic cast it, counts — its hash equals the
        product's live hash — and its verdict is strictly less severe than
        ``verdict_threshold``. APPROVED carries forward while the product is
        unchanged; a substantive edit changes the hash and lapses it.
        ``critic_role_set`` is not read.

        ``revision`` and ``target_id`` are required for a file or directory
        product (its target's own); for a prenode both are resolved from the
        node. Every fact is read on one connection against a single revision
        snapshot, so a concurrent target-revision bump cannot filter the reads
        against different revisions.
        """
        del critic_role_set
        if product.kind in ("file", "directory") and not target_id:
            raise ValueError("File and directory products require a target.")
        self._require_initialized()
        with self._connect() as conn:
            scope = (
                self._node_current_revision(conn, product.node_id)
                if product.kind == "prenode" and product.node_id is not None
                else revision
            )
            standing = self._standing_judgment_in_conn(
                conn,
                product=product,
                critic_role_set=None,
                revision=scope,
                verdict_threshold=verdict_threshold,
                live_hash=self._live_product_hash_in_conn(conn, product),
                target_id=target_id,
            )
            return bool(standing is not None and standing["approved"])

    def latest_closed_judgments(
        self,
        draft_handles: Sequence[str],
        *,
        verdict_threshold: str | None = None,
        lapse_detail: bool = False,
    ) -> dict[str, list[dict[str, Any]]]:
        """The standing judgment on each prenode, batched.

        Feeds the author's three reads (``graph.get_prenode``,
        ``graph.get_prenode_queue``, ``graph.get_my_prenodes``) and the
        round-start brief's prenode worklist: for each handle that resolves to
        a live prenode, a list of one row — the latest on it in a closed round
        of the node's current target revision, whichever Critic cast it, read
        through the same private helper :meth:`is_critic_approved` runs on, so
        these rows can never disagree with the APPROVED derivation. The row
        carries the ``critic_role_set`` that cast it. Each row is the stored
        judgment dict plus the derived ``counts`` (its hash still equals the prenode's) and
        ``approved`` flags: a lapsed row stays visible — it carries the feedback
        the author acts on — and reads unapproved. A handle that resolves to no
        live prenode, or one with no closed-round judgments yet, is omitted.

        ``lapse_detail`` adds ``changed_since`` to each row that no longer
        counts: what moved since the verdict, as the Critic's worklist names it
        (:meth:`product_lapse_detail`) — the prenode's own substantive fields
        and ``dependency <label>`` for each direct dependency whose row moved.
        """
        self._require_initialized()
        threshold = verdict_threshold or (
            (self.load_config().get("workflow") or {}).get("verdict_threshold")
            or "WARNING"
        )
        result: dict[str, list[dict[str, Any]]] = {}
        with self._connect() as conn:
            for draft_handle in draft_handles:
                handle = self._normalize_draft_handle(draft_handle)
                node_row = conn.execute(
                    "SELECT node_id, status FROM nodes WHERE label = ?",
                    (handle,),
                ).fetchone()
                if node_row is None or node_row["status"] != "prenode":
                    continue
                node_id = int(node_row["node_id"])
                judgments = self._standing_judgments_in_conn(
                    conn,
                    product=Product.prenode(node_id=node_id, handle=handle),
                    revision=self._node_current_revision(conn, node_id),
                    verdict_threshold=threshold,
                    live_hash=node_judged_hash(conn, node_id),
                )
                if lapse_detail:
                    for judgment in judgments:
                        if not judgment["counts"]:
                            judgment["changed_since"] = self._prenode_lapse_detail(
                                conn,
                                node_id=node_id,
                                created_at=judgment["created_at"],
                            )
                if judgments:
                    result[handle] = judgments
        return result

    def _critic_verdicts_in_conn(
        self, conn: sqlite3.Connection, *, node_id: int
    ) -> list[dict[str, Any]]:
        """The Critic verdict a person is shown for one prenode: at most one,
        its standing verdict (:meth:`_standing_judgments_in_conn`), whichever
        Critic cast it, whether or not it counts.

        Every read runs on ``conn``, so the detail a write transaction answers
        carries that write. A verdict that does not count carries
        ``changed_since`` (:meth:`_prenode_lapse_detail`).
        """
        threshold = (self.load_config().get("workflow") or {}).get("verdict_threshold")
        # A hand-edited configuration can name a level the vocabulary does not
        # hold; the detail a person opens then reads at the default.
        if threshold not in _VERDICT_SET:
            threshold = "WARNING"
        standing = self._standing_judgments_in_conn(
            conn,
            product=Product.prenode(node_id=node_id),
            revision=self._node_current_revision(conn, node_id),
            verdict_threshold=threshold,
            live_hash=node_judged_hash(conn, node_id),
        )
        shown: list[dict[str, Any]] = []
        for judgment in standing:
            verdict = {
                "critic_role_set": judgment["critic_role_set"],
                "round": judgment["round"],
                "verdict": judgment["verdict"],
                "feedback": judgment["feedback"],
                "suggested_diff": judgment["suggested_diff"],
                "created_at": judgment["created_at"],
                "counts": judgment["counts"],
                "approved": judgment["approved"],
            }
            if not judgment["counts"]:
                verdict["changed_since"] = self._prenode_lapse_detail(
                    conn, node_id=node_id, created_at=judgment["created_at"]
                )
            shown.append(verdict)
        return shown

    # ---- Curation bases and counters (prenodes only) ---------------------

    def curation_bases(
        self,
        *,
        draft_handles: Sequence[str] | None = None,
        target_id: str | None = None,
        completed: bool = False,
        verdict_threshold: str | None = None,
    ) -> dict[str, str]:
        """Which open prenodes may be curated, and on what basis.

        :meth:`_curation_bases_in_conn` over its own read connection, for a
        reader that holds none (the queue tool, for the handles it lists).
        """
        self._require_initialized()
        with self._connect() as conn:
            return self._curation_bases_in_conn(
                conn,
                draft_handles=draft_handles,
                target_id=target_id,
                completed=completed,
                verdict_threshold=verdict_threshold,
            )

    def _curation_bases_in_conn(
        self,
        conn: sqlite3.Connection,
        *,
        draft_handles: Sequence[str] | None = None,
        target_id: str | None = None,
        completed: bool = False,
        revision: int | None | _AnyRevision = _ANY_REVISION,
        verdict_threshold: str | None = None,
        review_off: bool | None = None,
    ) -> dict[str, str]:
        """``{draft handle: basis}`` for the open prenodes of a scope that may be
        curated: the one derivation the curation gate, the three counters and
        the queue's tag read.

        The basis is ``approved`` where the prenode's standing judgment (the
        latest in a closed round of the prenode's target's current revision,
        whichever Critic cast it) carries the prenode's current hash and a
        passing verdict, including for a prenode of a superseded revision.
        Failing that, while Critic review is off
        (:func:`~openphysics.common.review_is_off`), it is ``review_off``
        where the prenode is of its target's current revision and its standing
        judgment does not count (never judged, or the verdict lapsed with a
        change). A prenode with neither is left out: its counting judgment
        fails, or it is of a superseded revision. The basis does not read the
        target's state.

        The scope: ``draft_handles``, those handles' open prenodes; otherwise
        the open prenodes of every target, narrowed to ``target_id`` and, with
        ``completed``, to targets in that state; ``revision`` scopes to the
        judgments of that revision of ``target_id`` and is the revision every
        verdict is read at, where otherwise each prenode's target's current
        revision is. While review is on, a scope's candidates are the prenodes
        that carry a closed-round judgment (a prenode with none can have no
        basis); while it is off they are every open prenode of the scope as
        well. ``verdict_threshold`` and ``review_off`` default to the effective
        settings.
        """
        if verdict_threshold is None or review_off is None:
            config = self.load_config()
            if verdict_threshold is None:
                verdict_threshold = (
                    (config.get("workflow") or {}).get("verdict_threshold")
                    or "WARNING"
                )
            if review_off is None:
                review_off = review_is_off(config)
        scoped_revision = not isinstance(revision, _AnyRevision)
        columns = (
            "n.node_id, n.revision AS node_revision, t.revision AS target_revision, "
            "dh.draft_handle"
        )
        base = (
            "FROM nodes n "
            "JOIN draft_handles dh ON dh.origin_node_id = n.node_id "
            "JOIN targets t ON t.id = n.target_id "
            "WHERE n.status = 'prenode' AND dh.resolution_state = 'open'"
        )
        queries: list[tuple[str, tuple[Any, ...]]] = []
        if draft_handles is not None:
            handles = [self._normalize_draft_handle(str(h)) for h in draft_handles]
            if not handles:
                return {}
            marks = ", ".join("?" for _ in handles)
            queries.append(
                (
                    f"SELECT {columns} {base} AND dh.draft_handle IN ({marks})",
                    tuple(handles),
                )
            )
        else:
            state_clause = " AND t.state = 'completed'" if completed else ""
            # The candidates while review is on, as the counters have always
            # taken them: the prenodes with a closed-round judgment in scope.
            judged_clauses = ""
            judged_params: list[Any] = []
            if target_id is not None:
                judged_clauses += " AND j.target_id = ?"
                judged_params.append(target_id)
            if scoped_revision:
                judged_clauses += " AND j.revision IS ?"
                judged_params.append(revision)
            queries.append(
                (
                    f"SELECT {columns} {base}{state_clause}"
                    " AND EXISTS (SELECT 1 FROM product_judgments j"
                    " WHERE j.node_id = n.node_id"
                    " AND j.round IS NOT NULL AND j.report_id IS NOT NULL"
                    f"{judged_clauses})",
                    tuple(judged_params),
                )
            )
            if review_off:
                open_clauses = state_clause
                open_params: list[Any] = []
                if target_id is not None:
                    open_clauses += " AND n.target_id = ?"
                    open_params.append(target_id)
                queries.append(
                    (f"SELECT {columns} {base}{open_clauses}", tuple(open_params))
                )
        seen: set[int] = set()
        bases: dict[str, str] = {}
        for sql, params in queries:
            for row in conn.execute(sql, params).fetchall():
                node_id = int(row["node_id"])
                if node_id in seen:
                    continue
                seen.add(node_id)
                read_at = revision if scoped_revision else row["target_revision"]
                standing = self._standing_judgments_in_conn(
                    conn,
                    product=Product.prenode(node_id=node_id, handle=row["draft_handle"]),
                    revision=read_at,
                    verdict_threshold=verdict_threshold,
                    live_hash=node_judged_hash(conn, node_id),
                )
                if any(judgment["approved"] for judgment in standing):
                    bases[row["draft_handle"]] = "approved"
                elif (
                    review_off
                    and row["node_revision"] == row["target_revision"]
                    and not any(judgment["counts"] for judgment in standing)
                ):
                    bases[row["draft_handle"]] = "review_off"
        return bases

    def count_approved_pending_curation(
        self, *, verdict_threshold: str
    ) -> int:
        """Open prenodes of ``completed`` targets that the Curator may curate.

        Counts the open prenodes with a curation basis
        (:meth:`_curation_bases_in_conn`): a standing judgment that counts and
        clears the threshold, whichever Critic cast it, or, while Critic review
        is off, one of the target's current revision with no counting judgment.
        Promotion leaves the prenode row as a husk that keeps
        ``status='prenode'``; the ``resolution_state='open'`` scope drops those
        resolved/abandoned husks so the count reflects what still awaits Curator
        promotion. Drives the curator-poke threshold: when this count exceeds
        the configured threshold, the smart stat tool surfaces a hint.

        Scoped to prenodes the Curator may actually curate: those on a
        ``completed`` target. A curatable prenode mid-loop is the ordinary
        state, not a backlog — counting it would poke the Curator toward work
        the promotion gate refuses.
        """
        self._require_initialized()
        with self._connect() as conn:
            return len(
                self._curation_bases_in_conn(
                    conn, completed=True, verdict_threshold=verdict_threshold
                )
            )

    def count_approved_pending_curation_for_target(
        self, *, target_id: str, verdict_threshold: str
    ) -> int:
        """Open prenodes of one ``completed`` target that the Curator may curate.

        Scopes :meth:`count_approved_pending_curation` to a single target, with
        the same open-draft and completed-target scope, so the signal marks a
        target whose curation can actually start. Drives the per-target
        ``awaiting_curation`` dispatch-state signal and the confirm-done card.
        """
        self._require_initialized()
        with self._connect() as conn:
            return len(
                self._curation_bases_in_conn(
                    conn,
                    target_id=target_id,
                    completed=True,
                    verdict_threshold=verdict_threshold,
                )
            )

    def _count_approved_pending_curation_in_conn(
        self,
        conn: sqlite3.Connection,
        *,
        target_id: str,
        revision: int | None,
        verdict_threshold: str | None = None,
    ) -> int:
        """Still-open prenodes of one target-revision that the Curator may
        curate, on the caller's connection.

        The in-transaction form of
        :meth:`count_approved_pending_curation_for_target`, for a guard that must
        read inside an open write transaction (the target-edit guard's
        curation-in-flight condition). Scoped to the passed ``revision`` — the
        one a bump would supersede — and, unlike the poke counters, it does not
        require the target to be ``completed``: the caller is asking what the
        bump would strand, not what the Curator may promote. The bases are
        :meth:`_curation_bases_in_conn`'s.
        """
        return len(
            self._curation_bases_in_conn(
                conn,
                target_id=target_id,
                revision=revision,
                verdict_threshold=verdict_threshold,
            )
        )

    # ---- The product seam ------------------------------------------------

    def open_prenode_approval_rows_for_target(
        self,
        *,
        target_id: str,
        critic_role_set: str,
        verdict_threshold: str,
        revision: int | None = None,
        pending_round: int | None = None,
        max_round: int | None = None,
        created_before: str | None = None,
    ) -> list[dict[str, Any]]:
        """Per open current-revision prenode of ``target_id``, the facts its
        readers slice: ``ref``, ``kind``, ``label``, ``hash``, ``judged``,
        ``approved``, ``counts``, ``standing``, ``created_at``, ``updated_at``.

        ``judged`` is whether the prenode's standing judgment **counts** — the
        latest closed-round row of this revision, whichever Critic cast it,
        carrying the prenode's current hash; ``approved`` additionally requires
        the verdict to clear ``verdict_threshold``. ``critic_role_set`` selects
        no row: it names the Critic whose ``pending_round`` is closing. The pair
        splits "not approved" into the two states its consumers speak from
        separately — no standing verdict at this content, and judged-and-failing
        — which one union list cannot express.
        Resolved and abandoned drafts are husks (already curated / deliberately
        dropped); prior-revision prenodes are superseded and excluded by the
        ``revision`` scope.

        One connection and one revision snapshot for the whole set. ``revision``
        is the target's current revision, which for every row this query returns
        is also the node's (:meth:`_node_current_revision` resolves through the
        same target row), so the membership filter and the verdict reads cannot
        land on different revisions.

        ``pending_round`` weighs that round's not-yet-stamped judgments of
        ``critic_role_set`` as closed, so the round-cap exhaustion check — which
        runs mid-write, before ``close_round_judgments`` — reads the set the
        completion gate will read the moment this round closes.

        ``max_round`` and ``created_before`` read the set **as of** the close of
        a past round: only prenodes that existed by then are members, and only
        judgments up to that round decide their state. The pair is what the
        per-round progress datum compares the present against.
        """
        self._require_initialized()
        with self._connect() as conn:
            return self._open_prenode_rows_in_conn(
                conn,
                target_id=target_id,
                critic_role_set=critic_role_set,
                verdict_threshold=verdict_threshold,
                revision=revision,
                pending_round=pending_round,
                max_round=max_round,
                created_before=created_before,
            )

    def _open_prenode_rows_in_conn(
        self,
        conn: sqlite3.Connection,
        *,
        target_id: str,
        critic_role_set: str,
        verdict_threshold: str,
        revision: int | None,
        pending_round: int | None,
        max_round: int | None,
        created_before: str | None,
    ) -> list[dict[str, Any]]:
        minted = "" if created_before is None else "AND n.created_at <= ?"
        minted_params: tuple[Any, ...] = (
            () if created_before is None else (str(created_before),)
        )
        rows = conn.execute(
            f"""
            SELECT n.node_id, n.label, n.created_at, n.updated_at
            FROM nodes n
            JOIN draft_handles dh ON dh.origin_node_id = n.node_id
            WHERE n.status = 'prenode'
              AND dh.resolution_state = 'open'
              AND n.target_id = ?
              AND n.revision IS ?
              {minted}
            ORDER BY n.node_id ASC
            """,
            (target_id, revision, *minted_params),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            node_id = int(row["node_id"])
            product = Product.prenode(node_id=node_id, handle=row["label"])
            live_hash = node_judged_hash(conn, node_id)
            standing = self._standing_judgment_in_conn(
                conn,
                product=product,
                critic_role_set=critic_role_set,
                revision=revision,
                verdict_threshold=verdict_threshold,
                live_hash=live_hash,
                pending_round=pending_round,
                max_round=max_round,
            )
            out.append(
                _approval_row(
                    ref=row["label"],
                    kind="prenode",
                    live_hash=live_hash,
                    standing=standing,
                    created_at=row["created_at"],
                    updated_at=row["updated_at"],
                )
            )
        return out

    def open_file_product_approval_rows_for_target(
        self,
        *,
        target_id: str,
        critic_role_set: str,
        verdict_threshold: str,
        revision: int | None = None,
        pending_round: int | None = None,
        max_round: int | None = None,
    ) -> list[dict[str, Any]]:
        """The revision's file and directory products, with the same facts.

        **The denominator.** File products are the ``kind: file`` entries of this
        revision's **product-carrying** reports — ``communications`` rows with
        ``kind='report'``, the target's id and revision, and ``carries_products``,
        the flag ``comm.write_report`` stamps for an author and withholds from a
        critic — each filtered through the product-location table. That list is the durable
        record: the hook's per-dispatch bucket is drained into it at
        ``write_report``, and the report-time directory scan is already in it.
        Refs are normalised on read, so a pre-upgrade report whose refs are
        absolute still yields its products. Directory products are the shared
        directories the revision's briefs name, filtered through the same table,
        so a Calculator's ``calculations/`` directory yields nothing.

        A recorded path that no longer resolves on disk hashes to ``deleted``. It
        stays a product while its standing verdict fails — unjudged at that hash
        until a Critic judges the deletion itself — and leaves the set when that
        verdict passed. A path never judged and gone is no product at all. Refs
        judged for this target in this revision that no longer resolve are
        enumerated here too, flagged ``vanished``, so the worklist can render
        them: that is the only way a vanished path is found.

        Each product's verdict is read with this target's: a path another target
        also holds is judged for each apart. ``critic_role_set`` selects no row;
        it names the Critic whose ``pending_round`` is closing.

        ``max_round`` reads membership as of the close of a past round: the
        entries of author reports with ``round <= max_round``.
        """
        self._require_initialized()
        with self._connect() as conn:
            return self._open_file_product_rows_in_conn(
                conn,
                target_id=target_id,
                critic_role_set=critic_role_set,
                verdict_threshold=verdict_threshold,
                revision=revision,
                pending_round=pending_round,
                max_round=max_round,
            )

    def _open_file_product_rows_in_conn(
        self,
        conn: sqlite3.Connection,
        *,
        target_id: str,
        critic_role_set: str,
        verdict_threshold: str,
        revision: int | None,
        pending_round: int | None,
        max_round: int | None,
    ) -> list[dict[str, Any]]:
        products: dict[str, str] = {
            **self._reported_file_products_in_conn(
                conn, target_id=target_id, revision=revision, max_round=max_round
            ),
            **self._brief_directory_products_in_conn(
                conn, target_id=target_id, revision=revision
            ),
        }

        judged_rows = conn.execute(
            f"""
            SELECT DISTINCT product_kind, product_ref
            FROM product_judgments
            WHERE target_id = ?
              AND revision IS ?
              AND product_kind IN ('file', 'directory')
              AND {_ACTIVE_JUDGMENT_BRIEF}
            """,
            (target_id, revision),
        ).fetchall()
        judged_refs = {row["product_ref"]: row["product_kind"] for row in judged_rows}

        out: list[dict[str, Any]] = []
        for ref in sorted(set(products) | set(judged_refs)):
            kind = products.get(ref) or judged_refs[ref]
            product = Product(kind=kind, ref=ref)
            live_hash = self._live_product_hash_in_conn(conn, product)
            vanished = live_hash == product_hash.DELETED
            standing = self._standing_judgment_in_conn(
                conn,
                product=product,
                critic_role_set=critic_role_set,
                revision=revision,
                verdict_threshold=verdict_threshold,
                live_hash=live_hash,
                vanished=vanished,
                target_id=target_id,
                pending_round=pending_round,
                max_round=max_round,
            )
            if vanished and standing is None:
                # Never judged and gone: no product. It leaves the set as a
                # `kind: file` artifact entry whose path is gone leaves the
                # report's artifacts list.
                continue
            out.append(
                _approval_row(
                    ref=ref,
                    kind=kind,
                    live_hash=live_hash,
                    standing=standing,
                    vanished=vanished,
                )
            )
        return out

    def _reported_file_products_in_conn(
        self,
        conn: sqlite3.Connection,
        *,
        target_id: str,
        revision: int | None,
        max_round: int | None = None,
    ) -> dict[str, str]:
        """``{ref: kind}`` for the file and directory products the revision's
        **product-carrying** reports record.

        Critics do not write files: ``comm.write_report`` stamps
        ``carries_products`` on the report at write time, so one flag decided
        once — rather than a role-set comparison made again at every read —
        separates an author's record from a critic's. A critic's own
        hook-recorded write, a mandate violation, stays in its ``artifacts`` as
        audit and is never a product. A report written before the flag existed
        has no key and reads as carrying products: the safe direction.
        """
        products: dict[str, str] = {}
        round_clause = "" if max_round is None else "AND round <= ?"
        round_params: tuple[Any, ...] = (
            () if max_round is None else (int(max_round),)
        )
        rows = conn.execute(
            f"""
            SELECT payload_json
            FROM communications AS report
            WHERE kind = 'report'
              AND target_id = ?
              AND revision IS ?
              {round_clause}
              AND {abandoned_lineage_exclusion("report")}
            ORDER BY rowid ASC
            """,
            (target_id, revision, *round_params),
        ).fetchall()
        for row in rows:
            payload = _payload(row["payload_json"])
            if not report_carries_products(payload):
                continue
            for entry in payload.get("artifacts") or []:
                if not isinstance(entry, dict) or entry.get("kind") != "file":
                    continue
                classified = product_for_path(self._reported_ref(entry.get("ref")))
                if classified is not None:
                    products[classified[1]] = classified[0]
        return products

    def _brief_directory_products_in_conn(
        self,
        conn: sqlite3.Connection,
        *,
        target_id: str,
        revision: int | None,
    ) -> dict[str, str]:
        """``{ref: kind}`` for the directory products the revision's briefs name,
        filtered through the product-location table — so a Calculator's
        ``calculations/`` directory yields nothing."""
        products: dict[str, str] = {}
        rows = conn.execute(
            f"""
            SELECT payload_json
            FROM communications AS brief
            WHERE kind = 'brief'
              AND target_id = ?
              AND revision IS ?
              AND {abandoned_lineage_exclusion("brief")}
            ORDER BY rowid ASC
            """,
            (target_id, revision),
        ).fetchall()
        for row in rows:
            payload = _payload(row["payload_json"])
            for key in (
                "shared_directory",
                "calc_shared_directory",
                "code_shared_directory",
            ):
                ref = payload.get(key)
                if not ref:
                    continue
                classified = product_for_path(normalize_product_ref(str(ref)))
                if classified is not None and classified[0] == "directory":
                    products[classified[1]] = classified[0]
        return products

    def product_refs_for_target(
        self, *, target_id: str, revision: int | None = None
    ) -> list[tuple[str, str]]:
        """The revision's file and directory products as ``(kind, ref)``, unhashed.

        The membership half of the seam on its own. Every other reader of it
        hashes as it enumerates, which is right for a derivation and wrong for
        the attention cache key: the key runs on every SSE tick and needs the
        refs to *stat*, not the products to hash. The two readers behind it are
        private, so this is the public surface that answers "which paths is this
        target's work in".
        """
        self._require_initialized()
        with self._connect() as conn:
            products = {
                **self._reported_file_products_in_conn(
                    conn, target_id=target_id, revision=revision
                ),
                **self._brief_directory_products_in_conn(
                    conn, target_id=target_id, revision=revision
                ),
            }
        return sorted((kind, ref) for ref, kind in products.items())

    def has_unapproved_prenode(self, conn, target_id, revision, threshold) -> bool:
        rows = self._open_prenode_rows_in_conn(
            conn, target_id=target_id, revision=revision, critic_role_set="",
            verdict_threshold=threshold, pending_round=None, max_round=None,
            created_before=None,
        )
        return any(not row["approved"] for row in rows)

    def open_product_approval_rows_for_target(
        self,
        *,
        target_id: str,
        critic_role_set: str,
        verdict_threshold: str,
        revision: int | None = None,
        pending_round: int | None = None,
        max_round: int | None = None,
        created_before: str | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Every product of the revision — open prenodes, file/directory products
        and the target completion — with the approval facts of its standing
        judgment, whichever Critic cast it.

        The one enumeration every product-wide read slices, so the completion
        gate, the report refusal, the round-cap exhaustion check and the Critic's
        worklist cannot speak from different sets. ``critic_role_set`` selects
        no row: it names the Critic whose ``pending_round`` is closing, so that
        two readers under different keys answer the same rows. The
        target-completion row is appended last and is always present, so an
        empty round is adjudicated too; its live hash is taken over the two sets
        computed above it.
        """
        self._require_initialized()
        with self._reading(conn) as conn:
            rows = [
                *self._open_prenode_rows_in_conn(
                    conn,
                    target_id=target_id,
                    critic_role_set=critic_role_set,
                    verdict_threshold=verdict_threshold,
                    revision=revision,
                    pending_round=pending_round,
                    max_round=max_round,
                    created_before=created_before,
                ),
                *self._open_file_product_rows_in_conn(
                    conn,
                    target_id=target_id,
                    critic_role_set=critic_role_set,
                    verdict_threshold=verdict_threshold,
                    revision=revision,
                    pending_round=pending_round,
                    max_round=max_round,
                ),
            ]
            # The completion hash covers these same products, so the hashes just
            # computed are handed down rather than taken again: a second sha256
            # over a code directory is what the derivation's cost is made of.
            known = {
                (row["kind"], row["ref"]): row["hash"]
                for row in rows
                if row["hash"] is not None
            }
            rows.append(
                self._target_completion_row_in_conn(
                    conn,
                    target_id=target_id,
                    critic_role_set=critic_role_set,
                    verdict_threshold=verdict_threshold,
                    revision=revision,
                    pending_round=pending_round,
                    max_round=max_round,
                    created_before=created_before,
                    known=known,
                )
            )
            return rows

    def _target_completion_row_in_conn(
        self,
        conn: sqlite3.Connection,
        *,
        target_id: str,
        critic_role_set: str,
        verdict_threshold: str,
        revision: int | None,
        pending_round: int | None,
        max_round: int | None,
        created_before: str | None,
        known: Mapping[tuple[str, str], str] | None = None,
    ) -> dict[str, Any]:
        """The seam row for the target completion.

        The ledger addresses it by the target id — ``_standing_judgments_in_conn``
        scopes on ``(product_kind, product_ref)`` — while the row every
        projection reads carries the literal ``target-completion`` as its display
        and lookup key, so the id never surfaces.
        """
        product = Product(kind="target_completion", ref=str(target_id))
        live_hash = self._target_completion_hash_in_conn(
            conn,
            target_id=str(target_id),
            revision=revision,
            max_round=max_round,
            created_before=created_before,
            known=known,
        )
        standing = self._standing_judgment_in_conn(
            conn,
            product=product,
            critic_role_set=critic_role_set,
            revision=revision,
            verdict_threshold=verdict_threshold,
            live_hash=live_hash,
            pending_round=pending_round,
            max_round=max_round,
        )
        return _approval_row(
            ref=TARGET_COMPLETION_REF,
            kind="target_completion",
            live_hash=live_hash,
            standing=standing,
        )

    def product_lapse_detail(
        self,
        *,
        target_id: str,
        critic_role_set: str,
        revision: int | None,
        ref: str,
        kind: str,
        node_id: int | None = None,
        standing: dict[str, Any] | None = None,
        include_prenodes: bool = True,
    ) -> list[str]:
        """Why a standing judgment on one product no longer counts.

        The one-hop review model rests on the Critic re-judging a dependent
        actually looking at the dependency that moved, so the worklist is where
        it is told what moved.

        For a **prenode**: the substantive fields of its own ``change_log`` rows
        later than the standing judgment's own judge row, and the labels of the
        direct dependencies whose rows moved. The watermark is the judge row
        ``judge_product`` wrote with the judgment's own ``created_at``, so the
        join is exact.

        For a **directory**: the difference against the reference manifest — the
        union of the ``kind: file`` entries over the revision's author reports
        with ``round <=`` the judgment's round, latest hash per path. The files
        whose live hash differs, the files in the manifest and gone from disk,
        and the files on disk that no report records, the last rendered
        ``unrecorded``. The manifest is complete because a revision's shared
        directory is created fresh under its stamp and every write to it is a
        hook record or a scan entry, bar a preserved-mtime land — the scan's
        disclosed miss.

        For a **target completion**: what moved in the work as a whole — the
        prenodes whose own or whose dependency's substantive rows are later than
        the verdict's own ``judge_target_completion`` row, the file and directory
        products whose live hash differs from the manifest, and the refs that
        entered or left the set since the verdict's round.

        For a **file**: nothing to itemize; its bytes are the whole product.
        """
        if standing is None:
            return []
        self._require_initialized()
        with self._connect() as conn:
            if kind == "prenode":
                return self._prenode_lapse_detail(
                    conn, node_id=node_id, created_at=standing.get("created_at")
                )
            if kind == "directory":
                return self._directory_lapse_detail(
                    conn,
                    target_id=target_id,
                    revision=revision,
                    ref=ref,
                    max_round=standing.get("round"),
                )
            if kind == "target_completion":
                return self._target_completion_lapse_detail(
                    conn,
                    target_id=target_id,
                    revision=revision,
                    created_at=standing.get("created_at"),
                    max_round=standing.get("round"),
                    include_prenodes=include_prenodes,
                )
        return []

    def _prenode_lapse_detail(
        self,
        conn: sqlite3.Connection,
        *,
        node_id: int | None,
        created_at: Any,
    ) -> list[str]:
        if node_id is None or not created_at:
            return []
        watermark = conn.execute(
            """
            SELECT MIN(id) FROM change_log
            WHERE node_id = ? AND operation = 'judge_prenode' AND created_at = ?
            """,
            (int(node_id), str(created_at)),
        ).fetchone()[0]
        if watermark is None:
            return []
        dependency_ids = _dependency_ids(conn, int(node_id))
        subjects = [int(node_id), *dependency_ids]
        placeholders = ",".join("?" for _ in subjects)
        fields = ",".join("?" for _ in _SUBSTANTIVE_FIELDS)
        rows = conn.execute(
            f"""
            SELECT DISTINCT node_id, node_label_snapshot, field
            FROM change_log
            WHERE node_id IN ({placeholders})
              AND operation = 'update'
              AND field IN ({fields})
              AND id > ?
            """,
            (*subjects, *_SUBSTANTIVE_FIELDS, watermark),
        ).fetchall()
        own: list[str] = []
        dependencies: list[str] = []
        for row in rows:
            if int(row["node_id"]) == int(node_id):
                if row["field"] not in own:
                    own.append(row["field"])
            else:
                label = f"dependency {row['node_label_snapshot']}"
                if label not in dependencies:
                    dependencies.append(label)
        return sorted(own) + sorted(dependencies)

    def _target_completion_lapse_detail(
        self,
        conn: sqlite3.Connection,
        *,
        target_id: str,
        revision: int | None,
        created_at: Any,
        max_round: Any,
        include_prenodes: bool,
    ) -> list[str]:
        """What moved in the work since a target-completion verdict.

        The prenode branch's watermark technique, over the whole revision: the
        verdict's own ``judge_target_completion`` ``change_log`` row (written
        with the judgment's own ``created_at``, so the join is exact), then the
        substantive ``update`` rows with a later id on the revision's
        non-abandoned prenodes **and their direct dependencies**, so an upstream
        edit is named as ``dependency <label>``. Files and directories come off
        the manifest, and the refs that entered and left the set are named as
        ``added``/``removed``.
        """
        detail: list[str] = []
        prenodes = {
            int(row["node_id"]): row["label"]
            for row in conn.execute(
                """
                SELECT n.node_id, n.label
                FROM nodes n
                JOIN draft_handles dh ON dh.origin_node_id = n.node_id
                WHERE n.status = 'prenode'
                  AND n.target_id = ?
                  AND n.revision IS ?
                  AND dh.resolution_state != 'abandoned'
                """,
                (target_id, revision),
            ).fetchall()
        } if include_prenodes else {}
        watermark = None
        if created_at and prenodes:
            watermark = conn.execute(
                """
                SELECT MIN(id) FROM change_log
                WHERE target_kind = 'target'
                  AND target_id = ?
                  AND operation = 'judge_target_completion'
                  AND created_at = ?
                """,
                (str(target_id), str(created_at)),
            ).fetchone()[0]
        if watermark is not None and prenodes:
            subjects: dict[int, str] = dict(prenodes)
            dependents: dict[int, set[int]] = {}
            for node_id in prenodes:
                for dependency_id in _dependency_ids(conn, node_id):
                    dependents.setdefault(dependency_id, set()).add(node_id)
                    subjects.setdefault(dependency_id, "")
            placeholders = ",".join("?" for _ in subjects)
            fields = ",".join("?" for _ in _SUBSTANTIVE_FIELDS)
            moved = conn.execute(
                f"""
                SELECT DISTINCT node_id, node_label_snapshot
                FROM change_log
                WHERE node_id IN ({placeholders})
                  AND operation = 'update'
                  AND field IN ({fields})
                  AND id > ?
                """,
                (*subjects, *_SUBSTANTIVE_FIELDS, watermark),
            ).fetchall()
            names: list[str] = []
            for row in moved:
                node_id = int(row["node_id"])
                if node_id in prenodes:
                    name = prenodes[node_id]
                else:
                    name = f"dependency {row['node_label_snapshot']}"
                if name not in names:
                    names.append(name)
            detail.extend(sorted(names))

        manifest, _hashless = self._file_manifest_in_conn(
            conn, target_id=target_id, revision=revision, max_round=max_round
        )
        reported = self._reported_file_products_in_conn(
            conn, target_id=target_id, revision=revision
        )
        from_briefs = self._brief_directory_products_in_conn(
            conn, target_id=target_id, revision=revision
        )
        as_of = self._reported_file_products_in_conn(
            conn, target_id=target_id, revision=revision, max_round=max_round
        )
        changed: list[str] = []
        for ref in sorted({**reported, **from_briefs}):
            kind = from_briefs.get(ref) or reported[ref]
            if ref not in as_of and ref not in from_briefs:
                continue
            if kind == "directory":
                if self._directory_lapse_detail(
                    conn,
                    target_id=target_id,
                    revision=revision,
                    ref=ref,
                    max_round=max_round,
                ):
                    changed.append(display_path(ref))
                continue
            live = product_hash.file_hash(self.paths.root / ref)
            if live == product_hash.DELETED:
                # It left the set; it is named under `removed` below, once.
                continue
            recorded = manifest.get(ref)
            if recorded is not None and live != recorded:
                changed.append(display_path(ref))
        detail.extend(changed)

        live_refs = {
            ref for kind, ref, _digest in self._live_products_in_conn(
                conn, target_id=target_id, revision=revision
            )
            if include_prenodes or kind != "prenode"
        }
        as_of_refs = set(as_of) | set(from_briefs)
        if created_at and include_prenodes:
            as_of_refs |= {
                row["label"]
                for row in conn.execute(
                    """
                    SELECT n.label
                    FROM nodes n
                    JOIN draft_handles dh ON dh.origin_node_id = n.node_id
                    WHERE n.status = 'prenode'
                      AND n.target_id = ?
                      AND n.revision IS ?
                      AND n.created_at <= ?
                      AND NOT (
                        dh.resolution_state = 'abandoned'
                        AND COALESCE(dh.resolved_at, '') <= ?
                      )
                    """,
                    (target_id, revision, str(created_at), str(created_at)),
                ).fetchall()
            }
        else:
            as_of_refs |= set(prenodes.values())
        detail.extend(
            f"added {display_path(ref)}" for ref in sorted(live_refs - as_of_refs)
        )
        detail.extend(
            f"removed {display_path(ref)}" for ref in sorted(as_of_refs - live_refs)
        )
        return detail

    def _file_manifest_in_conn(
        self,
        conn: sqlite3.Connection,
        *,
        target_id: str,
        revision: int | None,
        max_round: Any,
    ) -> tuple[dict[str, str], set[str]]:
        """``({project-relative path: hash}, {path recorded with no hash})`` over
        the revision's product-carrying reports with ``round <= max_round``,
        latest hash per path.

        The reference manifest a lapse is explained against. It is complete
        because a revision's shared directory is created fresh under its stamp
        and every write to it is a hook record or a scan entry, bar a
        preserved-mtime land — the scan's disclosed miss.

        The second set is the hashless case: a report written before the entry
        shape carried a hash records the path and nothing to compare it to. It
        is reported rather than dropped, so a lapse explanation can say the
        manifest predates the hash record instead of calling every file on disk
        unrecorded.
        """
        manifest: dict[str, str] = {}
        hashless: set[str] = set()
        round_clause = "" if not isinstance(max_round, int) else "AND round <= ?"
        round_params: tuple[Any, ...] = (
            () if not isinstance(max_round, int) else (int(max_round),)
        )
        reports = conn.execute(
            f"""
            SELECT payload_json
            FROM communications AS report
            WHERE kind = 'report'
              AND target_id = ?
              AND revision IS ?
              {round_clause}
              AND {abandoned_lineage_exclusion("report")}
            ORDER BY rowid ASC
            """,
            (target_id, revision, *round_params),
        ).fetchall()
        for report in reports:
            payload = _payload(report["payload_json"])
            if not report_carries_products(payload):
                continue
            for entry in payload.get("artifacts") or []:
                if not isinstance(entry, dict) or entry.get("kind") != "file":
                    continue
                path = self._reported_ref(entry.get("ref"))
                if not path:
                    continue
                digest = entry.get("hash")
                if isinstance(digest, str) and digest:
                    manifest[path] = digest
                else:
                    hashless.add(path)
        return manifest, hashless

    def _directory_lapse_detail(
        self,
        conn: sqlite3.Connection,
        *,
        target_id: str,
        revision: int | None,
        ref: str,
        max_round: Any,
    ) -> list[str]:
        recorded, hashless = self._file_manifest_in_conn(
            conn, target_id=target_id, revision=revision, max_round=max_round
        )
        manifest = {
            path: digest
            for path, digest in recorded.items()
            if path.startswith(f"{ref}/")
        }
        if not manifest and any(path.startswith(f"{ref}/") for path in hashless):
            # Entries exist for this directory and none carries a hash: the
            # reports predate the hash record, so there is nothing to diff
            # against and calling every file on disk `unrecorded` would be a
            # lie about what the record holds.
            return ["manifest predates the hash record"]
        root = self.paths.root / ref
        live: dict[str, str] = {}
        # The members that cannot be read: a file, or a subdirectory that
        # cannot be listed (the root's own refs are ``ref``), under which a
        # recorded path can be neither gone nor changed.
        unread: list[str] = []
        root_kind = path_kind(root)
        if root_kind.kind == UNREADABLE_KIND:
            unread.append(ref)
        elif root_kind.is_dir:
            walk = product_hash.walk_directory(
                root, test_reads=False, stop_at_first=False
            )
            unread.extend(
                f"{ref}/{relative}" if relative else ref
                for relative, _error in walk.unreadable
            )
            for relative, path in walk.files:
                live[f"{ref}/{relative}"] = product_hash.file_hash(Path(path))

        def _under_unread(path: str) -> bool:
            return any(path == top or path.startswith(f"{top}/") for top in unread)

        # The paths compare as the file system names them; each is rendered
        # as text only on its way out.
        # The word of a lapsed directory's detail for a member that cannot be read.
        unreadable_word = "(unreadable)"
        detail: list[str] = []
        named: set[str] = set()
        for path, digest in sorted(manifest.items()):
            if path in live and live[path] == product_hash.UNREADABLE:
                detail.append(f"{display_path(path)} {unreadable_word}")
            elif path not in live and _under_unread(path):
                detail.append(f"{display_path(path)} {unreadable_word}")
                named.update(top for top in unread if path == top or path.startswith(f"{top}/"))
            elif path not in live:
                detail.append(f"{display_path(path)} (gone)")
            elif live[path] != digest:
                detail.append(display_path(path))
        for path in sorted(set(live) - set(manifest)):
            if live[path] == product_hash.UNREADABLE:
                detail.append(f"{display_path(path)} {unreadable_word}")
            else:
                detail.append(f"{display_path(path)} (unrecorded)")
        for top in unread:
            if top not in named:
                detail.append(f"{display_path(top)} {unreadable_word}")
        return detail

    def file_ref_claimed_elsewhere(
        self, *, ref: str, target_id: str | None
    ) -> bool:
        """Whether another target's author reports already list ``ref``.

        The project-wide ``write-up/`` directory is shared by every Writer loop,
        so the report-time scan would otherwise attribute a section another loop
        wrote to whichever loop reported next. A section a concurrent Writer is
        still writing that no file-tool record names is attributed to whichever
        loop reports first — the safe direction; one the file tool of a dispatch
        at work on another brief recorded is passed over by the scan as well
        (``_scan_dispatch_files``).

        Only a **product-carrying** report claims a ref, and only through a
        ``kind: file`` entry naming the same path: a critic's report holds its
        file entries as audit, and audit is not a claim. SQL narrows the reports
        to those whose payload holds the path's last component, as every payload
        is written (``json.dumps``, so escaped the same way), and the claim is
        decided on each candidate's parsed entries.
        """
        self._require_initialized()
        ref = normalize_product_ref(ref)
        if not ref:
            return False
        needle = json.dumps(ref.rsplit("/", 1)[-1])[1:-1]
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT payload_json
                FROM communications AS report
                WHERE kind = 'report'
                  AND target_id IS NOT NULL
                  AND target_id IS NOT ?
                  AND instr(payload_json, ?) > 0
                  AND {abandoned_lineage_exclusion("report")}
                """,
                (target_id, needle),
            ).fetchall()
        for row in rows:
            payload = _payload(row["payload_json"])
            if not report_carries_products(payload):
                continue
            for entry in payload.get("artifacts") or []:
                if (
                    isinstance(entry, dict)
                    and entry.get("kind") == "file"
                    and self._reported_ref(entry.get("ref")) == ref
                ):
                    return True
        return False

    def _reported_ref(self, ref: Any) -> str:
        """A report's ``kind: file`` ref as the project-relative path it names.

        ``comm.write_report`` stores the ref relative to the project root; an
        absolute ref a report holds reads as its path under the root, and one
        outside the root as ``""``, which names no product.
        """
        text = str(ref or "").strip()
        if text and Path(text).is_absolute():
            relative = project_relative(self.paths.root, text)
            if relative is None:
                return ""
            text = relative
        return normalize_product_ref(text)

    def critic_role_sets_for_target(
        self, *, target_id: str, revision: int | None = None
    ) -> list[str]:
        """Every critic role-set that has judged a product of ``(target, revision)``.

        The ledger includes the keys of Critics who cast earlier judgments.
        """
        self._require_initialized()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT critic_role_set
                FROM product_judgments
                WHERE target_id = ? AND revision IS ?
                ORDER BY critic_role_set ASC
                """,
                (target_id, revision),
            ).fetchall()
        return [row["critic_role_set"] for row in rows]

    def unapproved_products_for_target(
        self,
        *,
        target_id: str,
        critic_role_set: str,
        verdict_threshold: str,
        revision: int | None = None,
        pending_round: int | None = None,
    ) -> list[str]:
        """Refs of the target's current-revision products that are not
        APPROVED — no standing verdict at the product's current content, or a
        standing verdict that misses ``verdict_threshold``, whichever Critic
        cast it.

        The completion gate's condition: empty means the review loop has passed
        every product this revision produced. The union of the two states
        :meth:`open_product_approval_rows_for_target` separates, read off that one
        set. The round-cap exhaustion check reads the same predicate with
        ``pending_round`` set, so the cap and the gate can never disagree.
        """
        return [
            row["ref"]
            for row in self.open_product_approval_rows_for_target(
                target_id=target_id,
                critic_role_set=critic_role_set,
                verdict_threshold=verdict_threshold,
                revision=revision,
                pending_round=pending_round,
            )
            if not row["approved"]
        ]

    def count_unapproved_products_as_of_round(
        self,
        *,
        target_id: str,
        critic_role_set: str,
        verdict_threshold: str,
        round: int,
        closed_at: str,
        revision: int | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> int:
        """How many of the target's products stood unapproved at the close of
        ``round``.

        The historical arm of :meth:`unapproved_products_for_target`, so a count
        and its predecessor come off one predicate: membership is the prenodes
        minted by ``closed_at`` (the round report's timestamp) and the file
        products of author reports with ``round <= round``, and each one's state
        is its standing verdict *up to* that round — a product with no verdict by
        then counts as unapproved, exactly as it does now. Prenodes curated or
        abandoned since are out of both counts; the datum is about what still sits
        on the target.
        """
        return len(
            [
                row
                for row in self.open_product_approval_rows_for_target(
                    target_id=target_id,
                    critic_role_set=critic_role_set,
                    verdict_threshold=verdict_threshold,
                    revision=revision, conn=conn,
                    max_round=round,
                    created_before=closed_at,
                )
                if not row["approved"]
            ]
        )

    # --- shared-material install ------------------------------------------

    def apply_shared_product_judgments(
        self, rows: Sequence[Mapping[str, Any]]
    ) -> None:
        """Write one `product_judgments` row per `product_judgment` unit.

        `judgment_id` is a portable identity, so the write is an upsert. Every
        product kind installs as itself. The judged product arrives as its
        travel identity where it has one — a prenode's Stage as `stage_uid`, a
        Goal's id as `product_ref` — or its path as `product_ref`, beside
        `product_ref_snapshot`, what the sending row recorded. A prenode row
        records the Stage's `uid` as it arrived, the Stage it was cast on
        whether or not this workspace holds it, and
        :meth:`_shared_product_ref` gives the `product_ref` column its value. The
        hash is a snapshot and is written as it arrived: this workspace's own
        derivations recompute the product's hash and compare, so a verdict whose
        product arrived changed lapses here.

        The Goal, the brief and the report are nullable references: one this
        workspace does not hold leaves its column empty, and the round, the
        revision and the role set stay on the row.
        """
        if not rows:
            return
        with self._write_transaction() as conn:
            index = self._node_ids_by_uid(conn)
            for row in rows:
                judgment_id = str(row["judgment_id"])
                kind = row.get("product_kind")
                if kind not in _PRODUCT_KINDS:
                    raise ValidationError(
                        f"product_judgment {judgment_id} names product kind "
                        f"{kind!r}, which is none of {sorted(_PRODUCT_KINDS)}."
                    )
                product_ref = self._shared_product_ref(conn, row, judgment_id)
                stage_uid = row.get("stage_uid") if kind == "prenode" else None
                node_uid = row.get("node_id")
                target_id = row.get("target_id")
                if not self._shared_target_exists(conn, target_id):
                    target_id = None
                brief_id = row.get("brief_id")
                if not self._shared_communication_exists(conn, brief_id):
                    brief_id = None
                report_id = row.get("report_id")
                if not self._shared_communication_exists(conn, report_id):
                    report_id = None
                conn.execute(
                    """
                    INSERT INTO product_judgments (
                        judgment_id, product_kind, product_ref, node_id, stage_uid,
                        node_label_snapshot, judged_hash, round, target_id,
                        revision, brief_id, report_id, critic_role_set,
                        author_user, verdict, suggested_diff, feedback, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(judgment_id) DO UPDATE SET
                        product_kind = excluded.product_kind,
                        product_ref = excluded.product_ref,
                        node_id = excluded.node_id,
                        stage_uid = excluded.stage_uid,
                        node_label_snapshot = excluded.node_label_snapshot,
                        judged_hash = excluded.judged_hash,
                        round = excluded.round,
                        target_id = excluded.target_id,
                        revision = excluded.revision,
                        brief_id = excluded.brief_id,
                        report_id = excluded.report_id,
                        critic_role_set = excluded.critic_role_set,
                        author_user = excluded.author_user,
                        verdict = excluded.verdict,
                        suggested_diff = excluded.suggested_diff,
                        feedback = excluded.feedback,
                        created_at = excluded.created_at
                    """,
                    (
                        judgment_id,
                        kind,
                        product_ref,
                        None if node_uid is None else index.get(str(node_uid)),
                        None if stage_uid is None else str(stage_uid),
                        row.get("node_label_snapshot"),
                        row.get("judged_hash"),
                        row.get("round"),
                        target_id,
                        row.get("revision"),
                        brief_id,
                        report_id,
                        row.get("critic_role_set"),
                        row.get("author_user"),
                        row.get("verdict"),
                        row.get("suggested_diff"),
                        row.get("feedback"),
                        row.get("created_at"),
                    ),
                )

    def delete_shared_product_judgments(self, unit_ids: Sequence[str]) -> None:
        """Delete the `product_judgments` rows a sharing install's result drops.

        One row per `product_judgment` unit, by its portable identity (sharing.md
        §"Bulk helpers and their order").
        """
        ids = sorted({str(unit_id) for unit_id in unit_ids})
        if not ids:
            return
        with self._write_transaction() as conn:
            conn.executemany(
                "DELETE FROM product_judgments WHERE judgment_id = ?",
                [(unit_id,) for unit_id in ids],
            )

    def _name_stage_verdicts_in_conn(self, conn: sqlite3.Connection) -> int:
        """Give every prenode verdict whose Stage is here the handle that Stage
        carries; how many changed.

        A verdict holds its Stage by `stage_uid` and names it by the handle, so
        a sharing install that writes a Stage under another handle leaves its
        verdicts naming it by the old one until this runs. The handle is the
        verdict's published `product_ref_snapshot`, so the caller moves
        ``briefs`` when one changed. A verdict whose Stage is gone keeps its
        handle.
        """
        return conn.execute(
            """
            UPDATE product_judgments SET product_ref = (
                SELECT stage.draft_handle FROM draft_handles AS stage
                WHERE stage.uid = product_judgments.stage_uid
            )
            WHERE product_kind = 'prenode'
              AND EXISTS (
                SELECT 1 FROM draft_handles AS stage
                WHERE stage.uid = product_judgments.stage_uid
                  AND stage.draft_handle != product_judgments.product_ref
              )
            """
        ).rowcount

    def _shared_product_ref(
        self, conn: sqlite3.Connection, row: Mapping[str, Any], judgment_id: str
    ) -> str:
        """The `product_ref` a published judgment takes in this workspace.

        A prenode's is the handle its Stage carries here, found by `stage_uid`
        — the Stage may carry another handle here than where the verdict was
        cast; a target completion's is the Goal's id where that Goal is here; a
        file's or a directory's is its path. Where the identity resolves to
        nothing here, the column takes what the sending row recorded, since a
        verdict outlives the product it judged. A judgment with neither names no
        product at all, which the `TEXT NOT NULL` column cannot hold.
        """
        kind = row.get("product_kind")
        ref = row.get("product_ref")
        if kind == "prenode":
            stage_uid = row.get("stage_uid")
            if stage_uid is not None:
                stage = conn.execute(
                    "SELECT draft_handle FROM draft_handles WHERE uid = ?",
                    (str(stage_uid),),
                ).fetchone()
                if stage is not None:
                    return str(stage["draft_handle"])
        elif ref is not None:
            if kind == "target_completion":
                if self._shared_target_exists(conn, ref):
                    return str(ref)
            else:
                return str(ref)
        snapshot = row.get("product_ref_snapshot")
        if snapshot is None:
            raise ValidationError(
                f"product_judgment {judgment_id} names no product: it carries "
                "neither a product that is here nor the reference it was cast "
                "against."
            )
        return str(snapshot)


def project_relative(root: Path, ref: str) -> str | None:
    """``ref`` as a posix path relative to ``root``, or ``None`` when it has
    none: it is outside the root, or its name is not valid UTF-8.

    Both sides resolve, so a symlinked project root does not make every
    relativisation raise. The one spelling every product is addressed by: the
    report writer stores a hook's ref and the report-time scan's finds through
    it, and the product readers read an absolute stored ref through it. The
    spelling is text — it is stored, bound and published as UTF-8 — so a name
    a directory walk gives with surrogate escapes has none.
    """
    path = Path(ref)
    if not path.is_absolute():
        path = root / path
    try:
        relative = Path(os.path.realpath(path)).relative_to(os.path.realpath(root)).as_posix()
        relative.encode("utf-8")
    except (ValueError, OSError):
        return None
    return relative


def display_path(path: str) -> str:
    """``path`` as text: the bytes the file system names it by, decoded as
    UTF-8 with each byte that is not UTF-8 written ``\\xNN``.

    A directory walk gives a name that is not valid UTF-8 as a str carrying
    surrogate escapes, which compares with the file system correctly and cannot
    be written out as UTF-8. Every other path reads as it is, and a surrogate
    no file system name gives is written as its escape, ``\\udXXX``.
    """
    try:
        return os.fsencode(path).decode("utf-8", "backslashreplace")
    except UnicodeEncodeError:
        return path.encode("utf-8", "backslashreplace").decode("utf-8")


def normalize_product_ref(ref: str) -> str:
    """A file or directory ref in its stored form: project-relative posix, no
    trailing slash.

    The ref a hook recorded may be absolute (Claude Code's envelope passes
    ``tool_input.file_path``, absolute for Write and Edit); the relativisation
    is :func:`project_relative`'s, where the project root is known. This is the
    last normalization the ref passes through, so lookup and storage agree on
    one spelling.
    """
    return str(ref or "").strip().replace("\\", "/").strip("/")


def report_carries_products(payload: Any) -> bool:
    """Whether a report's ``kind: file`` entries are the revision's products.

    ``comm.write_report`` stamps ``carries_products`` at write time — true for an
    author, false for a critic. A report written before the flag existed has no
    key and reads as carrying products: the safe direction.
    """
    if not isinstance(payload, dict):
        return True
    return payload.get("carries_products") is not False


def stale_hash_refusal(ref: str) -> str:
    """The refusal the judgment tools return when the product moved under the
    Critic's read."""
    if ref == TARGET_COMPLETION_REF:
        return (
            "The work changed after you read it; the target-completion hash is "
            "not the one you judged. Re-read your worklist and judge the work "
            "as it stands now."
        )
    return (
        f"`{ref}` changed after you read it; its current hash is not the one you "
        f"judged. Read it again and judge what is there now."
    )


def unreadable_refusal(
    ref: str, found: tuple[str | None, OSError] | None, *, completion: bool = False
) -> str | None:
    """The refusal of a verdict on a product that cannot be read, from what
    :func:`product_hash.unreadable_member` found; ``None`` where it found
    nothing that cannot be read. The reason is the system's own word, without
    the path. ``completion`` gives the refusal of a verdict on the target's
    completion while ``ref``, one of its products, cannot be read."""
    if found is None:
        return None
    member, error = found
    reason = error.strerror or str(error)
    if completion:
        if member is None:
            # The refusal of a verdict on the target's completion while a product cannot be read.
            return (
                f"{ref} cannot be read ({reason}), so the target's completion "
                "cannot be judged. Report it as a blocker."
            )
        # The refusal of a verdict on the target's completion while a directory product holds a member that cannot be read.
        return (
            f"{ref} holds {display_path(member)}, which cannot be read ({reason}), "
            "so the target's completion cannot be judged. Report it as a blocker."
        )
    if member is None:
        # The refusal of a verdict on a file or a directory that cannot be read.
        return (
            f"{ref} cannot be read ({reason}), so no verdict can be recorded on it. "
            "Report it as a blocker."
        )
    # The refusal of a verdict on a directory that holds a member that cannot be read.
    return (
        f"{ref} holds {display_path(member)}, which cannot be read ({reason}), so no "
        "verdict can be recorded on it. Report it as a blocker."
    )


def _payload(raw: Any) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _approval_row(
    *,
    ref: str,
    kind: str,
    live_hash: str | None,
    standing: dict[str, Any] | None,
    vanished: bool = False,
    created_at: str | None = None,
    updated_at: str | None = None,
) -> dict[str, Any]:
    """One row of the product seam, in the shape every consumer slices."""
    judged = bool(standing is not None and standing["counts"])
    return {
        "ref": ref,
        "kind": kind,
        # The prenode consumers address a product by ``label``; it is the ref for
        # every kind, so a file product reads correctly on the same surfaces.
        "label": ref,
        "hash": live_hash,
        "judged": judged,
        "approved": bool(standing is not None and standing["approved"]),
        "counts": judged,
        "vanished": vanished,
        "standing": standing,
        "created_at": created_at,
        "updated_at": updated_at,
    }


__all__ = [
    "Product",
    "ProductLocation",
    "TARGET_COMPLETION_REF",
    "node_judged_hash",
    "node_unchained_hash",
    "display_path",
    "normalize_product_ref",
    "product_for_path",
    "product_location",
    "project_relative",
    "report_carries_products",
    "stale_hash_refusal",
    "unreadable_refusal",
]
