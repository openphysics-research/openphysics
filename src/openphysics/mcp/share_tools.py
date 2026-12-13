"""``share.*`` MCP tools — read-only checkpoint history inspection and Diff.

Agents browse the attached origins, their checkpoints, one checkpoint's manifest,
what a checkpoint lists (its families with their counts, or one family's units a
page at a time), one unit of a checkpoint or one member of a directory unit read
from its local materialization, and the structured Diff of two snapshots, the
workspace or checkpoints. Each tool calls
the sharing library in this process through the ``BackendService`` sharing
surface, which answers the daemon's sharing read routes too. The tools project
private node Notes out before formatting and name each checkpoint by full id.
``share.list_contents`` reads the route's rows without ``related``, which its
formatter does not print, and the surface keeps that listing for the two
materializations it listed last, so a page after the first is a slice of it.
Nothing here installs a checkpoint, Pushes, or writes an origin's draft: those
operations are the daemon's. The output
formatters live in ``formatting/share.py``.
"""

from __future__ import annotations

from typing import Any

from ..errors import ValidationError
from ..sharing.families import FAMILY_NAMES, family_for
from ._node_notes import without_node_note_values
from ._page_size import list_page_size
from ._signatures import optional_param, required_param, tool_signature
from .registry import mcp_tool


@mcp_tool(
    tool_id="share.list_origins",
    namespace="share",
    classification="sharing",
    signature=tool_signature(),
    description=(
        "List the attached origins by id, with each one's label, audience, and "
        "whether its folder holds it on this machine."
    ),
)
def share_list_origins(backend: Any) -> str:
    return backend.formatting.format_share_list_origins(backend.sharing_origins())


@mcp_tool(
    tool_id="share.list_checkpoints",
    namespace="share",
    classification="sharing",
    signature=tool_signature(required_param("origin_id", str)),
    description=(
        "List an origin's checkpoints, oldest first: who pushed each and when, "
        "its arrival state (complete, arriving, invalid or unsupported; only a "
        "complete checkpoint can be inspected or compared), its parents, its "
        "note's label and message, and the full id the other share tools take."
    ),
)
def share_list_checkpoints(backend: Any, *, origin_id: str) -> str:
    return backend.formatting.format_share_list_checkpoints(
        backend.sharing_checkpoints(origin_id)
    )


@mcp_tool(
    tool_id="share.get_checkpoint",
    namespace="share",
    classification="sharing",
    signature=tool_signature(
        required_param("origin_id", str),
        required_param("checkpoint_id", str),
    ),
    description=(
        "Read one checkpoint: who pushed it and with which versions, its arrival "
        "state, its scope, the settings families it carries, its provenance (its "
        "parents and the sources it considered, their units counted as retained "
        "or rejected), and its note."
    ),
)
def share_get_checkpoint(backend: Any, *, origin_id: str, checkpoint_id: str) -> str:
    return backend.formatting.format_share_get_checkpoint(
        backend.sharing_checkpoint(origin_id, checkpoint_id)
    )


@mcp_tool(
    tool_id="share.list_contents",
    namespace="share",
    classification="sharing",
    signature=tool_signature(
        required_param("origin_id", str),
        required_param("checkpoint_id", str),
        optional_param("family", str | None),
        optional_param("offset", int, 0),
    ),
    description=(
        # The description of share.list_contents.
        "List what a complete checkpoint holds. Arguments: `origin_id` and "
        "`checkpoint_id` (required) name the checkpoint by the full ids "
        "`share.list_origins` and `share.list_checkpoints` show; `family` "
        "(optional) is a family id as the listing without it names them; "
        "`offset` (optional, default 0, with `family` only) starts the page at "
        "that row. Without `family`: each family the checkpoint holds units of, "
        "with how many. With `family`: that family's units in name order, one "
        "page at a time, each by its name and the id `share.inspect` takes, an "
        "id that starts with a double quote or contains a control or "
        "line-breaking character shown as a quoted JSON string. The render "
        "names the call for the next page."
    ),
)
def share_list_contents(
    backend: Any,
    *,
    origin_id: str,
    checkpoint_id: str,
    family: str | None = None,
    offset: int = 0,
) -> str:
    """The contents route's payload in one of two views, read without each
    row's ``related``: the surface keeps that listing for the materializations
    it listed last, so a later page reads a slice of it.

    Without ``family``, every row, the families in ``FAMILY_NAMES`` order. With
    it, that family's rows in name order, the letter case ignored and the id
    deciding between equal names, so a page boundary falls in the same place on
    every call; one page of them from ``offset``, with the family's count. A
    ``family`` is checked as the unit read checks it, before the origin and the
    checkpoint are read."""
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise ValidationError("offset must be a non-negative integer.")
    if family is None and offset != 0:
        raise ValidationError(
            # The refusal of an offset without a family.
            "offset starts a page of one family's units: name the family too."
        )
    if family is not None:
        family_for(family)
    contents = backend.sharing_contents(origin_id, checkpoint_id, related=False)
    rows = list(contents.get("units") or [])
    if family is None:
        place = {name: index for index, name in enumerate(FAMILY_NAMES)}
        shown = sorted(rows, key=lambda row: place.get(str(row.get("family")), len(place)))
        total = len(shown)
    else:
        listed = sorted(
            (row for row in rows if row.get("family") == family),
            key=lambda row: (str(row.get("name") or "").casefold(), str(row.get("id"))),
        )
        total = len(listed)
        shown = listed[offset : offset + list_page_size(backend)]
    return backend.formatting.format_share_list_contents(
        {**contents, "units": shown}, family=family, total=total, offset=offset
    )


@mcp_tool(
    tool_id="share.inspect",
    namespace="share",
    classification="sharing",
    signature=tool_signature(
        required_param("origin_id", str),
        required_param("checkpoint_id", str),
        required_param("family", str),
        required_param("unit_id", str),
        optional_param("member", str | None),
    ),
    description=(
        # The description of share.inspect.
        "Read one unit of a complete checkpoint: the record fields available "
        "to agents and the units the record refers to, a file's text, or a "
        "directory's fields and members. Arguments: `origin_id` and "
        "`checkpoint_id` (required) name the checkpoint by full id. The "
        "required `family` is the family id from `share.list_contents` or "
        "`share.diff`, and `unit_id` is the id shown beside the unit. "
        "`share.diff` puts a family id in brackets when the row uses a display "
        "name for the family. For a paper or its note file, either family of "
        "the pair works, and the inspection identifies the family that "
        "holds the unit. A file's id is the JSON pair of its anchor and path. "
        "`member` is an optional path shown by the directory's inspection. "
        "An id or path that starts with a double quote or contains a control "
        "or line-breaking character is shown as a quoted JSON string. Pass "
        "the decoded string to this tool."
    ),
)
def share_inspect(
    backend: Any,
    *,
    origin_id: str,
    checkpoint_id: str,
    family: str,
    unit_id: str,
    member: str | None = None,
) -> str:
    result = backend.sharing_unit(
        origin_id, checkpoint_id, family=family, unit_id=unit_id, member=member
    )
    if result["family"] == "node":
        result = {
            **result,
            "content": {key: value for key, value in result["content"].items() if key != "notes"},
        }
    elif result["family"] == "change_event":
        result = {**result, "content": without_node_note_values(result["content"])}
    return backend.formatting.format_share_inspect(result)


@mcp_tool(
    tool_id="share.diff",
    namespace="share",
    classification="sharing",
    signature=tool_signature(
        required_param("left", str),
        required_param("right", str),
    ),
    description=(
        "Compare two snapshots, left and right, each 'workspace' or "
        "'<origin_id>:<checkpoint_id>' naming a complete checkpoint: what only "
        "the right holds, what only the left holds, and the units both hold that "
        "differ, with the differing fields, by family. A family outside a "
        "checkpoint side's scope is not compared."
        " When an id is shown as a quoted JSON string, pass the decoded "
        "string to `share.inspect`."
    ),
)
def share_diff(backend: Any, *, left: str, right: str) -> str:
    result = backend.sharing_diff(left, right)
    families = result["families"]
    nodes = families.get("node")
    if nodes:
        changed = []
        for entry in nodes["changed"]:
            fields = [field for field in entry["fields"] if field != "notes"]
            if fields:
                changed.append({**entry, "fields": fields})
        result = {**result, "families": {**families, "node": {**nodes, "changed": changed}}}
    return backend.formatting.format_share_diff(result)
