"""Display names: what a sharing surface calls a published unit.

`display_name` derives a unit's name from its payload, which ``read`` answers by
family and identity from whichever state the caller names units from — a
preview's result, the workspace, a checkpoint — or `None` where that state holds
no such unit. A name that speaks of another unit, the node a verdict is on or the
Goal a working directory belongs to, reads that unit's name through the same
``read``, and falls back to the snapshot the record carries of it. A unit
nothing names is named by its identity (`sharing.md` § Display names).

`unit_references` lists the units named by a record's live references, which a
view names beside it: a paper under the literature family its `build_policy`
gives it in the state read, and a paper's note under that family's note-file
family.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from typing import Any

from ...errors import ValidationError
from ..canonical import file_unit_id, parse_file_unit_id
from ..types import FileAnchor
from .literature_entry import FAMILY_BY_POLICY
from .record_directory import RECORD_DIR_ARTIFACT_KIND

#: A unit's payload by family and identity, or `None` where the state read holds
#: no such unit. ``read("literature_entry", id)`` answers a paper whichever of
#: the two literature families holds it in the state read.
NameRead = Callable[[str, str], Mapping[str, Any] | None]

# The phrase patterns of display names. `{node}`, `{goal}`,
# `{paper}`, `{stage}` and `{session}` are the names of the units a record
# speaks of; `{path}` a file's path within its anchor, `{dir}` a working
# directory's kind (`calculations` or `code`), `{kind}` a communication's kind,
# `{origin}` an origin's label, `{operation}` and `{field}` the operation and
# field a change record records.
_PATTERNS: Mapping[str, str] = {
    "node_assessment": "assessment of {node}",
    "node_annotation": "annotation on {node}",
    "node_provenance": "provenance of {node}",
    "flag_event": "flag event on {node}",
    "node_review_judgment": "verdict on {node}",
    "node_edit_proposal": "proposed edit of {node}",
    "goal_edit_proposal": "proposed edit of {goal}",
    "product_judgment": "verdict on {product}",
    "change_event": "change to {subject}",
    "change_event_operation": "{operation} of {subject}",
    "change_event_delete": "Deletion history for {subject}",
    "change_event_field": "{operation} of {field} on {subject}",
    "communication": "{kind} on {goal}",
    "attribution_session": "session {session}",
    "attribution_delegation": "delegation to {session}",
    "research_context": "research context",
    "operational_preferences": "operational preferences",
    "presentation_state": "presentation state",
    "workspace_bookkeeping": "draft of {origin}",
    "working_dir_file": "{path} in {dir} of {goal}",
    "paper_dir_file": "{path} beside {paper}",
}

#: The record families that speak of one node, with the field naming it and the
#: field holding the snapshot of its label.
_NODE_RECORDS: Mapping[str, tuple[str, str | None]] = {
    "node_assessment": ("node", None),
    "node_annotation": ("node", None),
    "node_provenance": ("node", None),
    "flag_event": ("node", None),
    "node_review_judgment": ("node", "node_label_snapshot"),
    "node_edit_proposal": ("subject", "subject_label_snapshot"),
}

#: The file families: a file's name is read from its identity.
_FILE_FAMILIES: frozenset[str] = frozenset(
    {"research_file", "user_note_file", "main_agent_file", "restricted_literature_file"}
)


def display_name(family: str, unit_id: str, read: NameRead) -> str:
    """The name ``family``'s unit ``unit_id`` is shown by, read through ``read``."""
    if family in _FILE_FAMILIES:
        return _file_name(unit_id, read) or unit_id
    payload = read(family, unit_id) or {}
    namer = _NAMERS.get(family)
    name = namer(unit_id, payload, read) if namer is not None else None
    return name or unit_id


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _fill(pattern: str, **values: str) -> str:
    return _PATTERNS[pattern].format(**values)


def _named(family: str, unit_id: Any, read: NameRead, snapshot: Any = None) -> str | None:
    """The name of the unit a record speaks of: its own where ``read`` holds it,
    else the snapshot the record carries of it, else its identity."""
    if not isinstance(unit_id, str) or not unit_id:
        return _text(snapshot)
    if read(family, unit_id) is not None:
        return display_name(family, unit_id, read)
    return _text(snapshot) or display_name(family, unit_id, read)


def _label(field: str, *fallbacks: str) -> Callable[[str, Mapping[str, Any], NameRead], str | None]:
    def name(unit_id: str, payload: Mapping[str, Any], read: NameRead) -> str | None:
        for key in (field, *fallbacks):
            value = _text(payload.get(key))
            if value is not None:
                return value
        return None

    return name


def _paper(unit_id: str, payload: Mapping[str, Any], read: NameRead) -> str | None:
    """A paper by its citation key, its title where it has none."""
    identifiers = payload.get("identifiers") or {}
    key = _text(identifiers.get("inspire_texkey")) if isinstance(identifiers, Mapping) else None
    if key is None and not payload and unit_id.startswith("texkey:"):
        key = unit_id.partition(":")[2] or None
    return key or _text(payload.get("title"))


def _node_record(family: str) -> Callable[[str, Mapping[str, Any], NameRead], str | None]:
    field, snapshot = _NODE_RECORDS[family]

    def name(unit_id: str, payload: Mapping[str, Any], read: NameRead) -> str | None:
        subject = payload.get(field) or (unit_id if family == "node_assessment" else None)
        node = _named("node", subject, read, payload.get(snapshot) if snapshot else None)
        return _fill(family, node=node) if node else None

    return name


def _goal_edit_proposal(unit_id: str, payload: Mapping[str, Any], read: NameRead) -> str | None:
    goal = _named("goal", payload.get("goal") or unit_id, read)
    return _fill("goal_edit_proposal", goal=goal) if goal else None


def _product_judgment(unit_id: str, payload: Mapping[str, Any], read: NameRead) -> str | None:
    kind = payload.get("product_kind")
    ref, snapshot = payload.get("product_ref"), payload.get("product_ref_snapshot")
    if kind == "prenode":
        product = _named("stage", ref, read, snapshot)
    elif kind == "target_completion":
        product = _named("goal", ref, read, snapshot)
    else:
        product = _text(ref) or _text(snapshot)
    return _fill("product_judgment", product=product) if product else None


def _change_event(unit_id: str, payload: Mapping[str, Any], read: NameRead) -> str | None:
    kind, target = payload.get("target_kind"), payload.get("target")
    snapshot = payload.get("target_label_snapshot") or payload.get("node_label_snapshot")
    if kind == "node":
        subject = _named("node", target, read, snapshot)
    elif kind == "target":
        subject = _named("goal", target, read, snapshot)
    elif kind == "paper":
        subject = _named("literature_entry", target, read, snapshot)
    else:
        subject = _text(target) or _text(snapshot)
    if not subject:
        return None
    operation, field = _text(payload.get("operation")), _text(payload.get("field"))
    if operation is None:
        return _fill("change_event", subject=subject)
    if field is None:
        if operation == "delete":
            return _fill("change_event_delete", subject=subject)
        return _fill("change_event_operation", operation=operation, subject=subject)
    return _fill("change_event_field", operation=operation, field=field, subject=subject)


def _communication(unit_id: str, payload: Mapping[str, Any], read: NameRead) -> str | None:
    kind = _text(payload.get("kind"))
    goal = _named("goal", payload.get("target"), read)
    if kind is None or goal is None:
        return kind
    return _fill("communication", kind=kind, goal=goal)


def _session(unit_id: str, payload: Mapping[str, Any], read: NameRead) -> str | None:
    session = _text(payload.get("display_name")) or unit_id
    return _fill("attribution_session", session=session)


def _delegation(unit_id: str, payload: Mapping[str, Any], read: NameRead) -> str | None:
    child = payload.get("child_session")
    if not isinstance(child, str) or not child:
        return None
    session = _text((read("attribution_session", child) or {}).get("display_name")) or child
    return _fill("attribution_delegation", session=session)


def _fixed(pattern: str) -> Callable[[str, Mapping[str, Any], NameRead], str | None]:
    return lambda unit_id, payload, read: _PATTERNS[pattern]


def _bookkeeping(unit_id: str, payload: Mapping[str, Any], read: NameRead) -> str | None:
    return _fill("workspace_bookkeeping", origin=_text(payload.get("label")) or unit_id)


def _file_name(unit_id: str, read: NameRead) -> str | None:
    """A file by its path, its anchor's Goal or paper by name."""
    try:
        anchor, path = parse_file_unit_id(unit_id)
    except ValidationError:
        return None
    if anchor.kind == "working_dir":
        goal = _named("goal", anchor.target, read) or str(anchor.target)
        return _fill("working_dir_file", path=path, dir=str(anchor.dir), goal=goal)
    if anchor.kind == "paper_dir":
        paper = _named("literature_entry", anchor.paper, read) or str(anchor.paper)
        return _fill("paper_dir_file", path=path, paper=paper)
    return path


_NAMERS: Mapping[str, Callable[[str, Mapping[str, Any], NameRead], str | None]] = {
    "node": _label("label"),
    "goal": _label("label"),
    "stage": _label("handle"),
    "cluster_graph": _label("label", "cluster_graph_id"),
    "cluster_node": _label("label", "cluster_id"),
    "literature_entry": _paper,
    "restricted_literature_entry": _paper,
    "guidance_entry": _label("title"),
    **{family: _node_record(family) for family in _NODE_RECORDS},
    "goal_edit_proposal": _goal_edit_proposal,
    "product_judgment": _product_judgment,
    "change_event": _change_event,
    "communication": _communication,
    "attribution_session": _session,
    "attribution_delegation": _delegation,
    "research_context": _fixed("research_context"),
    "operational_preferences": _fixed("operational_preferences"),
    "presentation_state": _fixed("presentation_state"),
    "workspace_bookkeeping": _bookkeeping,
    "record_directory": _label("path"),
    "imported_material": _label("root"),
}

#: The families named by a label of their own.
LABELLED_FAMILIES: frozenset[str] = frozenset(
    {"node", "goal", "stage", "cluster_graph", "cluster_node"}
)


def label_name(family: str, payload: Mapping[str, Any]) -> str | None:
    """The label a unit of a family named by a label of its own is named by in
    ``payload`` — a cluster's label, its authored id where it has none — or
    `None` for any other family."""
    if family not in LABELLED_FAMILIES:
        return None
    return _NAMERS[family]("", payload, lambda name, unit_id: None)


#: Each family's live-reference paths: a field name as stored in the row, with
#: `[]` marking a step into a list's elements, and
#: the family whose identities it holds; `None` where the record says which
#: (`_referred_family`).
_REFERENCES: Mapping[str, tuple[tuple[str, str | None], ...]] = {
    "node": (
        ("dependencies", "node"),
        ("target", "goal"),
        ("provenance_report", "communication"),
        ("origin_report", "communication"),
    ),
    "node_assessment": (("node", "node"),),
    "node_annotation": (("node", "node"),),
    "node_provenance": (("node", "node"), ("session", "attribution_session")),
    "flag_event": (
        ("node", "node"), ("source_node", "node"), ("judgment", "node_review_judgment"),
    ),
    "node_review_judgment": (("node", "node"),),
    "product_judgment": (
        ("node", "node"),
        ("target", "goal"),
        ("brief", "communication"),
        ("report", "communication"),
        ("product_ref", None),
    ),
    "stage": (("prenode", "node"), ("target", "goal"), ("products[].node", "node")),
    "goal": (("dependencies", "goal"),),
    "goal_edit_proposal": (("goal", "goal"),),
    "node_edit_proposal": (("subject", "node"),),
    "communication": (
        ("target", "goal"),
        ("brief", "communication"),
        ("provenance_ids", "node_provenance"),
        ("payload.artifacts[].ref", None),
    ),
    "change_event": (("node", "node"), ("session", "attribution_session"), ("target", None)),
    "attribution_session": (("brief", "communication"),),
    "attribution_delegation": (
        ("parent_session", "attribution_session"), ("child_session", "attribution_session"),
    ),
    "literature_entry": (("notes[].target", "goal"), ("notes[].name", "research_file")),
    "restricted_literature_entry": (
        ("notes[].target", "goal"), ("notes[].name", "restricted_literature_file"),
    ),
    "cluster_node": (("graph", "cluster_graph"), ("members", None), ("parent", "cluster_node")),
    "presentation_state": (("layout[].node", "node"),),
}

#: `_REFERENCES` with each field path split into its steps: each step's key, and
#: whether it steps into a list's elements.
_STEPS: Mapping[str, tuple[tuple[str, tuple[tuple[str, bool], ...], str | None], ...]] = {
    family: tuple(
        (
            field,
            tuple((step.removesuffix("[]"), step.endswith("[]")) for step in field.split(".")),
            named,
        )
        for field, named in rows
    )
    for family, rows in _REFERENCES.items()
}

#: The family a `change_event`'s `target` names, by its `target_kind`: for a
#: `paper` row, the family a paper the state does not hold is named under
#: (`_paper_family` names a held one).
_CHANGE_TARGETS: Mapping[str, str] = {
    "node": "node", "target": "goal", "paper": "literature_entry",
}

#: The family a `product_judgment`'s `product_ref` names, by its `product_kind`.
_PRODUCT_REFS: Mapping[str, str] = {"prenode": "stage", "target_completion": "goal"}


def unit_references(
    family: str, payload: Mapping[str, Any], read: NameRead
) -> tuple[tuple[str, str, str], ...]:
    """The units ``payload``'s live references name: each one's field, family
    and identity, in field order, once each. ``read`` tells a cluster's member
    clusters from its member nodes, and its answer to
    ``read("literature_entry", id)``, a paper whichever of the two literature
    families holds it, names the paper a change record is about under the
    family its `build_policy` gives it there, `literature_entry` where ``read``
    does not hold it. A paper's note is its note file, under the
    paper's `paper_dir` anchor, in the note-file family of the paper's own
    `build_policy`, or of ``family`` where the payload carries no policy."""
    found: dict[tuple[str, str, str], None] = {}
    for field, steps, named in _STEPS.get(family, ()):
        if field == "notes[].name":
            named = _note_family(payload) or named
        for element, value in _walk(payload, steps):
            for unit_id in value if isinstance(value, list) else (value,):
                if not isinstance(unit_id, str) or not unit_id.strip():
                    continue
                if field == "payload.artifacts[].ref":
                    unit_id = unit_id.strip().replace("\\", "/")
                if field == "notes[].name":
                    note = _note_file(payload, unit_id)
                    if note is None:
                        continue
                    unit_id = note
                referred = named or _referred_family(field, payload, element, unit_id, read)
                if referred is not None:
                    found[(field, referred, unit_id)] = None
    return tuple(found)


def _note_file(paper: Mapping[str, Any], name: str) -> str | None:
    """The identity of a paper's note file named ``name``: its path under the
    paper's `paper_dir` anchor, as its file family plans it."""
    identity = paper.get("identity")
    if not isinstance(identity, str) or not identity:
        return None
    try:
        return file_unit_id(FileAnchor(kind="paper_dir", paper=identity), name)
    except ValidationError:
        return None


def _walk(
    value: Any, steps: tuple[tuple[str, bool], ...], element: Any = None
) -> Iterator[tuple[Any, Any]]:
    """Each value at the field path ``steps`` names, with the list element it
    stands in."""
    if not steps:
        yield element, value
        return
    (key, into_list), rest = steps[0], steps[1:]
    inner = value.get(key) if isinstance(value, Mapping) else None
    if into_list:
        for item in inner if isinstance(inner, list) else ():
            yield from _walk(item, rest, item)
    elif inner is not None:
        yield from _walk(inner, rest, element)


def _paper_family(paper: Mapping[str, Any] | None) -> str | None:
    """The literature family a paper's payload places it in by its
    `build_policy`, or `None` where it carries no policy of the two."""
    policy = None if paper is None else paper.get("build_policy")
    return FAMILY_BY_POLICY.get(policy) if isinstance(policy, str) else None


def _note_family(paper: Mapping[str, Any]) -> str | None:
    """The family of a paper's note files, by the paper's own `build_policy`,
    or `None` where it carries no policy of the two."""
    family = _paper_family(paper)
    return None if family is None else dict(_REFERENCES[family])["notes[].name"]


def _referred_family(
    field: str, payload: Mapping[str, Any], element: Any, unit_id: str, read: NameRead
) -> str | None:
    if field == "target":
        kind = str(payload.get("target_kind"))
        if kind == "paper":
            return _paper_family(read("literature_entry", unit_id)) or _CHANGE_TARGETS[kind]
        return _CHANGE_TARGETS.get(kind)
    if field == "product_ref":
        return _PRODUCT_REFS.get(str(payload.get("product_kind")))
    if field == "payload.artifacts[].ref":
        kind = element.get("kind") if isinstance(element, Mapping) else None
        return "record_directory" if kind == RECORD_DIR_ARTIFACT_KIND else None
    if field == "members":
        return "cluster_node" if read("cluster_node", unit_id) is not None else "node"
    return None
