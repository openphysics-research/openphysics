"""Shared types and helpers used across the backend."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ._vocab_literals import (
    Actor,
    DraftResolutionState,
    FlagSource,
    ReadinessSeverity,
    ReadinessStatus,
    ReviewState,
    Status,
)

# Re-exported for downstream import (`from openphysics.common import ...`); not
# used within this module, so aliased to mark the re-export intent for linters.
from ._vocab_literals import AttributionStatus as AttributionStatus
from ._vocab_literals import SessionKind as SessionKind

DEFAULT_SEARCH_WEIGHTS = {
    "label": 4.0,
    "tags": 3.0,
    "description": 2.0,
    "content": 1.0,
    "variables_introduced": 2.5,
    "variables_used": 2.0,
    "assumptions": 2.0,
}

#: A Digester paper note, ``literature/<folder>/<note>.md``, as a project-relative
#: posix path; the group is the folder, which ``papers.folder`` resolves to a
#: paper. The write hook indexes a path of this shape, and the report-time scan
#: lists and indexes the notes of this shape no hook recorded.
LITERATURE_NOTE_PATTERN = re.compile(r"^literature/([^/]+)/[^/]+\.md$")

#: A ``lineNumber`` field: ASCII digits, or two runs of them joined by a hyphen.
_PAPER_REFERENCE_LINE = re.compile(r"[0-9]+(?:-[0-9]+)?")

#: How many of a reference's readings, from the first, a reader with the
#: catalogue at hand looks through for one whose key is a registered paper.
PAPER_REFERENCE_READINGS_LOOKED_UP = 8


@dataclass(frozen=True, slots=True)
class PaperReferenceReading:
    """One reading of a ``paperKEY:fileName:lineNumber[:eqLabel]`` reference.

    ``eq_label`` is None where nothing follows the line field, and empty for a
    bare trailing colon."""

    paper_key: str
    file: str
    line: str
    eq_label: str | None


def paper_reference_readings(reference: str) -> Iterator[PaperReferenceReading]:
    """The readings of a paper reference, read left to right, in order.

    A reading is a line-shaped colon-delimited field with a non-empty
    ``fileName`` field and a non-empty ``paperKEY`` before it; ``eqLabel`` is
    everything after it. Each later line-shaped field is a further reading, so
    ``Dvali:2000hr:ind.tex:168:1`` reads as line 168 with label ``1``, then as
    line 1 of file ``168`` under the key ``Dvali:2000hr:ind.tex``. Which reading
    names the cited paper is the caller's to decide. A string with no reading,
    or one that holds a line break, is malformed: nothing is yielded.

    A reading is built only when it is asked for, so the first costs one pass
    over the string however many line-shaped fields follow it.
    """
    if "\n" in reference or "\r" in reference:
        return
    fields = reference.split(":")
    for index in range(2, len(fields)):
        if not fields[index - 1] or not _PAPER_REFERENCE_LINE.fullmatch(fields[index]):
            continue
        paper_key = ":".join(fields[: index - 1])
        if not paper_key:
            continue
        rest = fields[index + 1 :]
        yield PaperReferenceReading(
            paper_key=paper_key,
            file=fields[index - 1],
            line=fields[index],
            eq_label=":".join(rest) if rest else None,
        )


def utc_now() -> str:
    return datetime.now(tz=UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def utc_seconds_ago(seconds: int) -> str:
    """An ``utc_now``-format timestamp ``seconds`` in the past. Lexicographically
    comparable to ``utc_now()`` (both are zero-padded UTC ISO-8601)."""
    moment = datetime.now(tz=UTC) - timedelta(seconds=seconds)
    return moment.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def cartography_config(config: Mapping[str, Any] | None) -> Mapping[str, Any]:
    """The cartography capability's config mapping — ``capabilities.cartography``
    (``{}`` when unset). The single read path for its knobs, so no caller
    hardcodes the section location."""
    config = config or {}
    capabilities = config.get("capabilities")
    if not isinstance(capabilities, Mapping):
        return {}
    section = capabilities.get("cartography")
    return section if isinstance(section, Mapping) else {}


def cartography_enabled(config: Mapping[str, Any] | None) -> bool:
    """Whether cartography is enabled: the cartography capability flag, period.

    The flag is the single source of truth — the Cartographer role and the
    capability are not allowed to deviate. Staffing a Cartographer does not
    turn the capability on; conversely, with the
    capability off the Cartographer is dropped from the composed roster (see
    :func:`effective_staff`). The cluster MCP surface, the ``cluster_read``
    fragment, the ``cluster_graph_summary`` subscription, and the cartography
    poke all read through here.
    """
    return bool(cartography_config(config).get("enabled", False))


def effective_workflow_flag(config: Mapping[str, Any] | None, leaf: str) -> bool:
    """Whether a delegable ``workflow.*`` autonomy leaf is in force.

    The umbrella ``workflow.full_auto`` is a derived overlay, not a config
    rewrite: a gate is open when its own leaf is on **or** the umbrella is. The
    leaves keep their stored values, so switching the umbrella off restores the
    regime the user had set leaf by leaf.

    The umbrella covers exactly four leaves — ``auto_target``,
    ``auto_guidance``, ``auto_node_edits`` and ``auto_flag_clearing`` — and
    every gate on one of them reads through here. The helper lives in this low
    layer because both the store and the service gate on them, and store
    modules may not import the service.

    ``workflow.flag_repair_mode`` is a ``workflow`` leaf but not an autonomy
    leaf: it is a scope rather than a delegation, so it is outside the umbrella
    and its one gate reads it straight off the resolved mapping. This helper
    applies the umbrella to whatever leaf it is handed, so passing that leaf
    here would put it back under ``full_auto``;
    ``tests/contract/autonomy-gates-read-effective`` holds the whole tree to
    that.
    """
    workflow = (config or {}).get("workflow")
    if not isinstance(workflow, Mapping):
        return False
    return bool(workflow.get(leaf, False)) or bool(workflow.get("full_auto", False))


def review_is_off(config: Mapping[str, Any] | None) -> bool:
    """Whether Critic review is off: the effective ``workflow.max_rounds`` is
    the integer 0.

    The one reading of the setting for the store, the service and the report
    tool. A hand-edited ``false``, ``"0"`` or ``0.0`` is not the integer 0, so
    review stays on for it.
    """
    workflow = (config or {}).get("workflow")
    if not isinstance(workflow, Mapping):
        return False
    value = workflow.get("max_rounds")
    return type(value) is int and value == 0


def staff_member_roles(member: Mapping[str, Any]) -> list[str]:
    """A stored staff member's roles, in their order: its ``roles`` where that
    is a list of text, and none otherwise.

    The one reader of a stored member's ``roles`` outside the checks that
    refuse such a member (the composer's staff plan and the main-staffing
    guard). A roster edited by hand, or left by an older writer, can hold a
    ``roles`` that is no list or a list holding something that is no text; a
    reader takes that member as one with no role, and the composer refuses it
    in its own words.
    """
    roles = member.get("roles")
    if isinstance(roles, (list, tuple)) and all(isinstance(role, str) for role in roles):
        return list(roles)
    return []


def effective_staff(config: Mapping[str, Any] | None) -> list[Any]:
    """The roster as composed: the Cartographer is dropped whenever cartography
    is disabled, so the role can never be staffed while the capability is off
    (the two cannot deviate).

    Only the ``cartographer`` role is stripped; a multi-role member keeps its
    other roles, and a member left with no roles is removed. All other members
    pass through unchanged. Apply at the composition boundary only — the raw
    ``staff`` list (model/effort resolution, attribution, the staffing readout)
    is untouched.
    """
    config = config or {}
    staff = config.get("staff") or []
    if cartography_enabled(config):
        return list(staff)
    result: list[Any] = []
    for member in staff:
        if not isinstance(member, Mapping):
            result.append(member)
            continue
        held = staff_member_roles(member)
        if not held and member.get("roles"):
            # A `roles` that is no list of text: no role to take out, and the
            # composer judges the member as it stands.
            result.append(member)
            continue
        roles = [role for role in held if role != "cartographer"]
        if not roles:
            continue
        result.append({**member, "roles": roles})
    return result


#: A tag whose lower case begins with this names a lesson's audience; the rest
#: of it is the audience's name.
AUDIENCE_TAG_PREFIX = "only-"
#: The audience name of the main agents: the staff members holding a
#: ``must_be_main`` role.
MAIN_AUDIENCE = "main"


@dataclass(frozen=True, slots=True)
class TagAudiences:
    """What a list of project-guidance tags says about the entry's audience.

    ``tags`` is every tag trimmed, an audience tag in lower case, in the order
    given (a repeat is kept). ``names`` holds the name of every audience tag,
    in lower case. ``named`` holds the audiences that hold someone: ``main``,
    or a role id of the catalogue handed in. ``unknown`` holds the audience
    tags, trimmed and as written, whose name is neither.
    """

    tags: tuple[str, ...]
    names: frozenset[str]
    named: frozenset[str]
    unknown: tuple[str, ...]

    @property
    def addressed(self) -> bool:
        """Whether any tag names an audience. An entry with no audience tag
        is served to every agent; one whose audience tags all fall in
        ``unknown`` is served to none."""
        return bool(self.names)


def read_tag_audiences(tags: Iterable[Any], role_ids: Collection[str]) -> TagAudiences:
    """Read a guidance entry's tags into its audiences.

    A tag whose lower case begins ``only-`` is an audience tag, and the rest of
    it, whole, is the audience's name: ``only-main`` names the main agents and
    ``only-<role_id>`` the members holding that role, so
    ``only-calculator-critic`` names the Calculator's Critic and
    ``only-calculator`` the Calculator alone. Every other tag is a label. A
    bare string is one tag.

    ``role_ids`` is the role catalogue's ids, which ``named`` and ``unknown``
    are read against; a caller that needs only the audience names may hand in
    none.
    """
    if isinstance(tags, str):
        tags = [tags]
    known = {str(role_id).lower() for role_id in role_ids}
    normalized: list[str] = []
    names: set[str] = set()
    named: set[str] = set()
    unknown: list[str] = []
    for tag in tags or ():
        text = str(tag).strip()
        lowered = text.lower()
        if not lowered.startswith(AUDIENCE_TAG_PREFIX):
            normalized.append(text)
            continue
        normalized.append(lowered)
        name = lowered[len(AUDIENCE_TAG_PREFIX) :]
        names.add(name)
        if name == MAIN_AUDIENCE or name in known:
            named.add(name)
        else:
            unknown.append(text)
    return TagAudiences(
        tags=tuple(normalized),
        names=frozenset(names),
        named=frozenset(named),
        unknown=tuple(unknown),
    )


INVALID_UNICODE_TEXT = "Text must be valid Unicode."


def contains_lone_surrogate(value: Any) -> bool:
    """Check decoded JSON values, including object keys, for non-UTF-8 text."""
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            try:
                item.encode("utf-8")
            except UnicodeEncodeError:
                return True
        elif isinstance(item, Mapping):
            pending.extend(item.keys())
            pending.extend(item.values())
        elif isinstance(item, (list, tuple)):
            pending.extend(item)
    return False


def stable_hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def standalone_skill_stem(standalone_id: str) -> str:
    """Skill-file stem for a standalone id: ``openphysics-<id>``.

    Guides, separate-file capabilities and the main persona skills share one
    stem namespace across every harness, so a skill keeps one name wherever it
    is rendered. The ``openphysics`` entry point is the one id that already
    carries the product name, and keeps it bare.
    """
    slug = standalone_id.lower().replace("_", "-")
    return slug if slug == "openphysics" else f"openphysics-{slug}"


def normalize_label(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", value.strip())
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    return cleaned.upper()


def normalize_draft_handle(label_stem: str) -> str:
    stem = normalize_label(label_stem)
    return f"draft:{stem}"


@dataclass(slots=True)
class NodeRecord:
    label: str
    description: str
    content: str
    status: Status
    review_state: ReviewState
    reviewed_at: str | None
    reviewed_by: Actor | None
    flagged: bool
    flag_reason: str | None
    created_at: str
    updated_at: str
    status_changed_at: str
    status_changed_by: Actor
    notes: str = ""
    dependencies: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    variables_introduced: list[str] = field(default_factory=list)
    variables_used: list[str] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    paper_references: list[str] = field(default_factory=list)
    # The subset of paper_references whose paper the user marked
    # do-not-build; renders as a per-reference marker on node reads.
    do_not_build_references: list[str] = field(default_factory=list)
    provenance_report_id: str | None = None
    origin_report_id: str | None = None
    flag_source: FlagSource | None = None
    flag_source_label: str | None = None
    flag_inherited_from: str | None = None
    uid: str | None = None
    target_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class DraftHandleRecord:
    draft_handle: str
    resolution_state: DraftResolutionState
    resolution_note: str | None
    created_at: str
    resolved_at: str | None
    resolved_by: Actor | None
    origin_label: str | None
    dependencies: list[str] = field(default_factory=list)
    target_labels: list[str] = field(default_factory=list)
    paper_references: list[str] = field(default_factory=list)
    do_not_build_references: list[str] = field(default_factory=list)
    # The prenode's body comes from its origin row while that row survives.
    # The handle retains a description fallback when ``origin_node_id`` is
    # cleared (``ON DELETE SET NULL``); content lives only on the node row and
    # is None in that case. A resolved draft keeps its origin row — the husk
    # the promotion left behind — so both fields are still populated there.
    # Re-emission and human text amendments keep both descriptions in sync
    # (``store_node`` rejects a prenode label).
    description: str | None = None
    content: str | None = None
    #: The origin prenode's target and that target's lifecycle state, or None
    #: where the prenode carries no target (or its origin row is gone). Curation
    #: waits for the target's loop to conclude, and the prenode queue is derived
    #: over these records, so the gate's two facts ride the record rather than a
    #: second read per draft.
    origin_target_id: str | None = None
    origin_target_state: str | None = None
    #: The prenode's judged hash, computed live when the record is built. The
    #: Critic is served this beside the content and passes it back with its
    #: verdict; the backend recomputes and refuses a stale one. None where the
    #: origin node row is gone.
    hash: str | None = None
    repair_deleted_dependencies: list[str] = field(default_factory=list)


_DEFAULT_SEVERITY: dict[str, ReadinessSeverity] = {
    "ready": "info",
    "warning": "warning",
    "blocking": "error",
    "unknown": "info",
}

@dataclass(slots=True)
class ReadyCheck:
    """Readiness row for `GET /readiness`.

    ``status`` ∈ {`ready`, `warning`, `blocking`, `unknown`}; ``severity``
    ∈ {`info`, `warning`, `error`} and defaults to a deterministic
    mapping from status when omitted (blocking→error, warning→warning,
    ready/unknown→info).
    """

    id: str
    label: str
    status: ReadinessStatus
    #: The condition and its consequence — what is true of the host and what
    #: fails because of it. Renders on every readiness surface.
    message: str
    severity: ReadinessSeverity | None = None
    setup_action_id: str | None = None
    #: How a human fixes it. Renders only on the drill-down
    #: (``workflow.get_readiness``) and human surfaces — install/settings
    #: steps are not the dispatched agent's to execute, so the envelope
    #: renders stay consequence-only.
    remedy: str | None = None

    def __post_init__(self) -> None:
        if self.severity is None:
            self.severity = _DEFAULT_SEVERITY.get(self.status, "info")


@dataclass(slots=True)
class SetupAction:
    """Setup action for `GET /readiness`.

    ``id`` is provider-qualified (e.g., ``codex.fix_mcp_routing``) so
    it's globally unique across multi-provider readiness payloads and
    matches the form used by ``ReadyCheck.setup_action_id``.
    ``requires_confirmation`` defaults to ``True`` because the contract
    says "setup actions are never run implicitly on workspace open".
    ``description`` says what running the action changes, which a client
    shows where it asks for confirmation.
    """

    id: str
    label: str
    provider: str
    requires_confirmation: bool = True
    description: str | None = None


def relative_path(path: Path, root: Path) -> str:
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)
