"""Formatters for the ``share.*`` tools and the ``openphysics share`` commands.

The ``Audience: both`` formatters render the payloads of the read routes the
``share.*`` tools mirror, for an agent and the CLI alike: a listing names each
origin or checkpoint by the full id a later call takes, a read names the
checkpoint and origin it read the same way, and a checkpoint whose database was
changed outside OpenPhysics carries its warning on every one of them. The
``Audience: agent`` formatter renders ``share.list_contents``, which no command
mirrors: the families a checkpoint lists with their counts, or one page of one
family's units, each on one line by its name and the id an inspection takes,
with the call for the next page. The
``Audience: human`` formatters render the answers of the ``openphysics share``
commands: the durable outcome in labelled lines, nothing the caller supplied
echoed back, a refusal as an error block, and a Pull or Move Base preview
followed, below it, by each set of conflicting answers its plan names and then
the running-agents warning.
"""

from __future__ import annotations

from typing import Any, Mapping

from ..mcp._serialize import json_text
from ..sharing.canonical import canonical_json
from ._style import error_block, head_with_remainder, one_line, warnings_block
from ._style import one_line_identifier as _sharing_identifier

#: The operation names, as the contract spells them on every surface, by the
#: value a preview or a progress snapshot carries.
_OPERATION_NAMES: Mapping[str, str] = {
    "pull": "Pull",
    "pull_preview": "Pull preview",
    "move_base": "Move Base",
    "move_base_preview": "Move Base preview",
    "push": "Push",
    "push_preview": "Push preview",
    "diff": "Diff",
    "restore": "Restore",
    "recovery": "Recovery",
}

#: The ``openphysics share`` verb that applies a preview of each operation.
_APPLY_VERBS: Mapping[str, str] = {"pull": "pull", "move_base": "move-base"}

#: The line an operation command prints to stderr as its operation enters each
#: stage, and the line ``share progress`` shows for the stage it finds running.
STAGE_TEXT: Mapping[str, str] = {
    "capturing": "Capturing the workspace",
    "building": "Building the checkpoint's database",
    "confirming": "Confirming the Push",
    "writing_objects": "Writing the checkpoint's files into the origin",
    "verifying": "Verifying the files in the origin",
    "writing_checkpoint": "Writing the checkpoint",
    "recording": "Recording the Push in the draft",
    "materializing": "Reading checkpoint",
    "comparing": "Comparing",
    "planning": "Planning the changes",
    "staging": "Staging files",
    "committing": "Committing the research state",
    "finishing": "Placing files",
}


def stage_line(snapshot: Mapping[str, Any]) -> str:
    """One line for a progress stage, with what it names and its counter as read."""
    stage = str(snapshot.get("stage"))
    line = STAGE_TEXT.get(stage, stage)
    detail = snapshot.get("detail")
    if isinstance(detail, str) and detail:
        # A checkpoint is named by its first 12 characters, as elsewhere.
        line += f" {_short(detail) if stage == 'materializing' else detail}"
    done, total = snapshot.get("done"), snapshot.get("total")
    if isinstance(done, int) and isinstance(total, int):
        line += f" ({done}/{total})"
    return line


def format_share_list_origins(result: Any) -> str:
    """Audience: both. ``share.list_origins`` / ``GET /sharing/origins``: one
    line per attached origin, led by the id a later call names it by."""
    if not isinstance(result, list):
        return json_text(result)
    origins = [row for row in result if isinstance(row, Mapping)]
    if not origins:
        return "No origins are attached."
    lines = [f"Attached origins ({len(origins)}):"]
    for origin in origins:
        lines.append(
            # An origin listing holds one physical line.
            f"- {origin.get('origin_id')} `{one_line(origin.get('label'))}`, {origin.get('audience')}: "
            f"{_folder_text(origin)}."
        )
    return "\n".join(lines)


def format_share_list_checkpoints(result: Any) -> str:
    """Audience: both. ``share.list_checkpoints`` /
    ``GET /sharing/origins/{origin_id}/checkpoints``: each checkpoint the origin
    holds, oldest first, with its arrival state; beneath it the id a later call
    names it by, and its note's message where one is set."""
    if not isinstance(result, Mapping):
        return json_text(result)
    rows = [row for row in result.get("checkpoints") or [] if isinstance(row, Mapping)]
    if not rows:
        return f"Origin {result.get('origin_id')} holds no checkpoints."
    lines = [f"Checkpoints of origin {result.get('origin_id')} ({len(rows)}, oldest first):"]
    warnings: list[str] = []
    for row in rows:
        lines.append(f"- {_checkpoint_head(row)}")
        lines.append(f"    id {row.get('checkpoint_id')}")
        message = _note_value(row.get("note"), "message")
        if message:
            lines.append(f"    note: {head_with_remainder(message, 160)}")
        if row.get("database_modified") and row.get("database_warning"):
            warnings.append(str(row["database_warning"]))
    return "\n".join(lines) + warnings_block(warnings)


def format_share_get_checkpoint(result: Any) -> str:
    """Audience: both. ``share.get_checkpoint`` /
    ``GET /sharing/origins/{origin_id}/checkpoints/{checkpoint_id}``: who pushed
    the checkpoint and with what, its arrival state, what its manifest records
    and its note."""
    if not isinstance(result, Mapping):
        return json_text(result)
    lines = [f"Checkpoint {result.get('checkpoint_id')} of origin {result.get('origin_id')}:"]
    who, when = result.get("collaborator_name"), result.get("created_at")
    if who or when:
        made = _created_with_text(result.get("created_with"))
        lines.append(f"  Pushed by {one_line(who) or '?'} at {one_line(when) or '?'}" + (f", with {made}." if made else "."))
    lines.append(f"  Arrival: {_arrival_text(result)}.")
    if result.get("database_modified") and result.get("database_warning"):
        lines.append(f"  Warning: {result['database_warning']}")
    manifest = result.get("manifest")
    if isinstance(manifest, Mapping):
        if manifest.get("scope"):
            lines.append(f"  Scope: {_scope(manifest['scope'])}.")
        settings = manifest.get("settings")
        if isinstance(settings, Mapping) and settings:
            lines.append("  Settings carried: " + ", ".join(str(key) for key in settings) + ".")
        provenance = [entry for entry in manifest.get("provenance") or [] if isinstance(entry, Mapping)]
        if provenance:
            lines.append("  Provenance:")
            lines.extend(f"    - {_provenance_text(entry)}" for entry in provenance)
        else:
            lines.append("  Provenance: none.")
    note = result.get("note")
    if isinstance(note, Mapping):
        lines.extend(_note_lines(note))
    return "\n".join(lines)


#: The characters of a unit's name a contents row shows before it is cut.
_CONTENTS_NAME_CHARS = 120

def format_share_list_contents(
    result: Any, *, family: str | None, total: int, offset: int
) -> str:
    """Audience: agent. ``share.list_contents``, over the payload of
    ``GET /sharing/origins/{origin_id}/checkpoints/{checkpoint_id}/contents``
    whose ``units`` are the rows to show: every row where ``family`` is
    ``None``, the page's rows of that family otherwise. ``total`` is the
    family's count and ``offset`` the page's start.

    Without ``family`` it lists each family in the order its first row comes,
    with its count, then the call that lists one family. With it, a family that
    fits one page has the heading and its rows alone; a page short of the whole
    family, or one read from an offset above 0, states its span and names the
    call for the next page, the last page and an offset past the end ending
    ``End of list``. A name is shown on one line and cut; an id holding a line
    break or another control character is shown as its JSON string, so each row
    stays one line. So is an id that begins with a double quote. The database warning
    follows the first line in every form."""
    if not isinstance(result, Mapping):
        return json_text(result)
    origin_id, checkpoint_id = result.get("origin_id"), result.get("checkpoint_id")
    rows = [row for row in result.get("units") or [] if isinstance(row, Mapping)]
    if family is None:
        counts: dict[str, int] = {}
        for row in rows:
            counts[str(row.get("family"))] = counts.get(str(row.get("family")), 0) + 1
        lines = [
            # What share.list_contents answers without a family.
            f"Checkpoint {checkpoint_id} of origin {origin_id} lists "
            f"{_count(len(rows), 'unit')} in {_count(len(counts), 'family')}:"
        ]
        lines.extend(f"- {name}: {count}" for name, count in counts.items())
        lines.append(
            f"One family's units: share.list_contents(origin_id='{origin_id}', "
            f"checkpoint_id='{checkpoint_id}', family='<family>')"
        )
    elif not total:
        # What share.list_contents answers for a family listed by none.
        lines = [f"Checkpoint {checkpoint_id} of origin {origin_id} lists no {family} units."]
    else:
        # What share.list_contents answers with a family.
        heading = f"{family} units of checkpoint {checkpoint_id} of origin {origin_id}"
        if offset > 0 and not rows:
            lines = [f"{heading}: {total} total (name order)", "End of list"]
        else:
            paged = offset > 0 or len(rows) < total
            if paged:
                heading += (
                    f": {total} total, showing {offset + 1}–{offset + len(rows)} (name order)"
                )
            else:
                heading += f" ({total}, name order):"
            lines = [heading]
            lines.extend(_contents_row(row) for row in rows)
            if paged:
                next_offset = offset + len(rows)
                if next_offset < total:
                    lines.append(
                        f"Next page: share.list_contents(origin_id='{origin_id}', "
                        f"checkpoint_id='{checkpoint_id}', family='{family}', "
                        f"offset={next_offset})"
                    )
                else:
                    lines.append("End of list")
    if result.get("database_modified") and result.get("database_warning"):
        lines.insert(1, f"  Warning: {result['database_warning']}")
    return "\n".join(lines)


def _contents_row(row: Mapping[str, Any]) -> str:
    """One contents row by name and id, or by id alone where they agree."""
    unit_id = str(row.get("id"))
    shown = _sharing_identifier(unit_id)
    name = row.get("name")
    if name is None or str(name) == unit_id:
        return f"- {shown}"
    return f"- {head_with_remainder(str(name), _CONTENTS_NAME_CHARS)} ({shown})"


def format_share_inspect(result: Any) -> str:
    """Audience: both. ``share.inspect`` /
    ``GET /sharing/origins/{origin_id}/checkpoints/{checkpoint_id}/unit``: the
    unit as the checkpoint holds it, a record's fields, a file's or a member's
    bytes, or a directory's fields and members; then the units a record refers
    to, each with the family and id an inspect call takes."""
    if not isinstance(result, Mapping):
        return json_text(result)
    family = str(result.get("family") or "")
    unit_id = str(result.get("id") or "")
    shape = result.get("shape")
    content = result.get("content") if isinstance(result.get("content"), Mapping) else {}
    where = f"in checkpoint {result.get('checkpoint_id')} of origin {result.get('origin_id')}"
    word = _FAMILY_WORDS.get(family, family)
    shown_id = _sharing_identifier(unit_id)
    shown_path = _sharing_identifier(content.get("path"))
    # Ids and paths stay on one line.
    if shape == "file":
        lines = [f"{word} {shown_path} ({_anchor_text(content.get('anchor'))}) {where}:"]
        lines.extend(_bytes_lines(content))
    elif shape == "directory" and "members" not in content:
        lines = [f"{shown_path}, a member of {word} {shown_id} {where}:"]
        lines.extend(_bytes_lines(content))
    elif shape == "directory":
        lines = [f"{word} {shown_path} {where}:"]
        fields = content.get("fields") if isinstance(content.get("fields"), Mapping) else {}
        lines.extend(_field_lines(fields, skip=("path",)))
        members = [member for member in content.get("members") or [] if isinstance(member, Mapping)]
        lines.append(f"  Members ({len(members)}):" if members else "  Members: none.")
        lines.extend(
            f"    - {_sharing_identifier(member.get('path'))}, {member.get('size')} bytes"
            for member in members
        )
    else:
        # Name the family that served a paper.
        holder = f" ({family})" if word == "paper" else ""
        lines = [f"{word} {shown_id}{holder} {where}:"]
        lines.extend(_field_lines(content, hide=(unit_id,)) or ["  No fields set."])
    if result.get("database_modified") and result.get("database_warning"):
        lines.insert(1, f"  Warning: {result['database_warning']}")
    references = [ref for ref in result.get("references") or [] if isinstance(ref, Mapping)]
    if references:
        lines.append("Refers to:")
        lines.extend(
            f"  - {ref.get('field')}: {_sharing_identifier(one_line(ref.get('name') or ref.get('id')))} "
            f"({ref.get('family')} {_sharing_identifier(ref.get('id'))})"
            for ref in references
        )
    return "\n".join(lines)


def format_share_diff(result: Any) -> str:
    """Audience: both. ``share.diff`` / ``GET /sharing/diff``: what the right
    snapshot holds that the left does not, the reverse, and the units both hold
    that differ, with their differing fields; then the families a checkpoint
    side's scope left out of the comparison."""
    if not isinstance(result, Mapping):
        return json_text(result)
    families = result.get("families") if isinstance(result.get("families"), Mapping) else {}
    only_right: list[str] = []
    only_left: list[str] = []
    changed: list[str] = []
    omitted: dict[str, list[str]] = {"omitted_right": [], "omitted_left": [], "omitted_both": []}
    compared = differing = 0
    for family, entries in families.items():
        if not isinstance(entries, Mapping):
            continue
        coverage = str(entries.get("coverage"))
        if coverage in omitted:
            omitted[coverage].append(str(family))
            continue
        compared += 1
        added = [_diff_entry_text(entry) for entry in entries.get("added") or [] if isinstance(entry, Mapping)]
        removed = [_diff_entry_text(entry) for entry in entries.get("removed") or [] if isinstance(entry, Mapping)]
        differ = [
            _diff_entry_text(entry, fields=True)
            for entry in entries.get("changed") or []
            if isinstance(entry, Mapping)
        ]
        if added or removed or differ:
            differing += 1
        only_right.extend(added)
        only_left.extend(removed)
        changed.extend(differ)
    lines = [f"Diff: left {result.get('left')}; right {result.get('right')}."]
    if result.get("database_modified") and result.get("database_warning"):
        lines.append(f"Warning: {result['database_warning']}")
    for label, items in (
        ("Only on the right", only_right),
        ("Only on the left", only_left),
        ("Changed", changed),
    ):
        if items:
            lines.append(f"{label} ({len(items)}):")
            lines.extend(f"  - {item}" for item in items)
    if not differing:
        lines.append(f"No differences in the {_count(compared, 'family')} compared.")
    elif compared > differing:
        lines.append(f"Also compared, identical: {_count(compared - differing, 'family')}.")
    for coverage, side in (
        ("omitted_right", "the right side's scope"),
        ("omitted_left", "the left side's scope"),
        ("omitted_both", "both sides' scopes"),
    ):
        if omitted[coverage]:
            lines.append(f"Not compared, outside {side}: {', '.join(omitted[coverage])}.")
    return "\n".join(lines)


def format_share_draft(result: Any) -> str:
    """Audience: human. ``openphysics share draft`` /
    ``GET /sharing/origins/{origin_id}/draft``."""
    if not isinstance(result, Mapping):
        return json_text(result)
    lines = [f"Draft of origin {result.get('origin_id')}:", f"  {_sentence(_base_text(result.get('base')))}"]
    scope = _scope_line(result, "  Scope for the next Push")
    if scope:
        lines.append(scope)
    pending = [source for source in result.get("pending_sources") or [] if isinstance(source, Mapping)]
    if not pending:
        lines.append("  Pending sources: none.")
        return "\n".join(lines)
    lines.append("  Pending sources:")
    for source in pending:
        units = [unit for unit in source.get("units") or [] if isinstance(unit, Mapping)]
        retained = sum(1 for unit in units if unit.get("disposition") == "retained")
        rejected = sum(1 for unit in units if unit.get("disposition") == "rejected")
        facts = [_SOURCE_KINDS.get(str(source.get("kind")), str(source.get("kind") or ""))]
        if source.get("revisit"):
            facts.append("Revisit")
        if source.get("considered_at"):
            facts.append(f"considered {source['considered_at']}")
        lines.append(
            f"    - checkpoint {_short(source.get('source'))} ({'; '.join(fact for fact in facts if fact)}): "
            f"{_count(len(units), 'unit')}, {retained} retained, {rejected} rejected"
        )
    return "\n".join(lines)


def format_share_origin(result: Any) -> str:
    """Audience: human. ``openphysics share create`` and ``attach`` /
    ``POST /sharing/origins/create`` and ``/attach``."""
    if not isinstance(result, Mapping):
        return json_text(result)
    if not result.get("ok"):
        return error_block("Not attached", result.get("errors"))
    origin = result.get("origin") or {}
    draft = result.get("draft") or {}
    lines = [
        f"Attached origin {origin.get('origin_id')}: `{origin.get('label')}`, "
        f"{origin.get('audience')}."
    ]
    if isinstance(draft.get("base"), Mapping):
        lines.append(_sentence(_base_text(draft["base"])))
    scope = _scope_line(draft, "Scope for the next Push")
    if scope:
        lines.append(scope)
    return "\n".join(lines)


def format_share_detach(result: Any) -> str:
    """Audience: human. ``openphysics share detach`` /
    ``POST /sharing/origins/{origin_id}/detach``."""
    if not isinstance(result, Mapping):
        return json_text(result)
    if not result.get("ok"):
        return error_block("Not detached", result.get("errors"))
    return f"Detached origin {result.get('origin_id')}." + warnings_block(
        _messages(result.get("warnings"))
    )


def format_share_scope(result: Any) -> str:
    """Audience: human. ``openphysics share scope`` /
    ``POST /sharing/origins/{origin_id}/scope``."""
    if not isinstance(result, Mapping):
        return json_text(result)
    if not result.get("ok"):
        return error_block("Scope not selected", result.get("errors"))
    draft = result.get("draft") or {}
    lead = f"Scope for the next Push to origin {draft.get('origin_id')}"
    return _scope_line(draft, lead) or f"{lead}: none."


def format_share_preview(result: Any) -> str:
    """Audience: human. ``openphysics share pull-preview`` and
    ``move-base-preview`` / ``POST /sharing/origins/{origin_id}/pull/preview``
    and ``/move-base/preview``."""
    if not isinstance(result, Mapping):
        return json_text(result)
    if result.get("ok") is False:
        return error_block("Preview refused", result.get("errors"))
    if result.get("noop"):
        return "Nothing to pull: this checkpoint is already covered."
    return _with_warning(
        _with_warning(_preview_text(result), _conflicts_notice(result)),
        _running_agents_warning(result),
    )


def format_share_apply(result: Any, *, move_base: bool = False) -> str:
    """Audience: human. ``openphysics share pull`` and ``move-base`` /
    ``POST /sharing/origins/{origin_id}/pull`` and ``/move-base``."""
    if not isinstance(result, Mapping):
        return json_text(result)
    if result.get("ok") is False:
        text = error_block("Not applied", result.get("errors"))
        preview = result.get("preview")
        if not isinstance(preview, Mapping):
            return text
        # The refusal's message is the preview's notice, so the preview is
        # rendered without it.
        text += "\n" + _preview_text(preview, with_notice=False)
        return _with_warning(
            _with_warning(text, _conflicts_notice(preview)), _running_agents_warning(preview)
        )
    if result.get("noop"):
        return "Nothing to apply: this checkpoint is already covered."
    if not result.get("applied"):
        return json_text(result)
    checkpoint = _short(result.get("checkpoint_id"))
    origin = result.get("origin_id")
    if move_base:
        receipt = f"Installed checkpoint {checkpoint}; it is now the base of origin {origin}."
    else:
        receipt = f"Pulled checkpoint {checkpoint} from origin {origin}."
    return receipt + warnings_block(_messages(result.get("warnings")))


def format_share_push_preview(result: Any) -> str:
    """Audience: human. ``openphysics share push-preview`` /
    ``POST /sharing/origins/{origin_id}/push/preview``."""
    if not isinstance(result, Mapping):
        return json_text(result)
    if not result.get("ok"):
        return error_block("Push not previewed", result.get("errors"))
    counts = result.get("counts") or {}
    contents = ", ".join(
        _count(int(counts.get(key) or 0), noun)
        for key, noun in (("units", "unit"), ("files", "file"), ("directories", "directory"))
    )
    scope = result.get("scope") or []
    first = f"Push previewed: checkpoint {_short(result.get('checkpoint_id'))} with {contents}"
    first += f"; scope {_scope(scope)}." if scope else "."
    return "\n".join(
        [
            first,
            f"Push: openphysics share push {result.get('origin_id')} {result.get('attempt_id')}",
        ]
    )


def format_share_push(result: Any) -> str:
    """Audience: human. ``openphysics share push`` /
    ``POST /sharing/origins/{origin_id}/push``."""
    if not isinstance(result, Mapping):
        return json_text(result)
    if not result.get("ok"):
        text = error_block("Push refused", result.get("errors"))
        attempt = result.get("attempt")
        if isinstance(attempt, Mapping):
            state, detail = attempt.get("state"), attempt.get("detail")
            if state == "abandoned":
                text += "\nThe attempt is abandoned" + (f" ({detail})." if detail else ".")
            else:
                text += f"\nThe attempt stays {state}; run the same command again."
        return text
    return (
        f"Pushed checkpoint {_short(result.get('checkpoint_id'))} to {result.get('folder')}; "
        f"it is now the base of origin {result.get('origin_id')}."
    )


def format_share_restore(result: Any) -> str:
    """Audience: human. ``openphysics share restore`` /
    ``POST /sharing/restore-workspace``."""
    if not isinstance(result, Mapping):
        return json_text(result)
    if not result.get("ok"):
        return error_block("Not restored", result.get("errors"))
    origin = result.get("origin") or {}
    draft = result.get("draft") or {}
    base = draft.get("base") if isinstance(draft.get("base"), Mapping) else {}
    lines = [
        f"Restored the workspace from checkpoint {_short(base.get('checkpoint_id'))} of origin "
        f"{origin.get('origin_id')}, `{origin.get('label')}`."
    ]
    scope = _scope_line(draft, "Scope for the next Push")
    if scope:
        lines.append(scope)
    restored = [other for other in result.get("restored") or [] if isinstance(other, Mapping)]
    if restored:
        named = [
            f"{other.get('origin_id')} ({_base_text(other.get('base'), brief=True)})"
            for other in restored
        ]
        lines.append(
            "Also restored the drafts of " + _join(named) + "; attach their folders to use them."
        )
    return "\n".join(lines) + warnings_block(_messages(result.get("warnings")))


def format_share_progress(result: Any) -> str:
    """Audience: human. ``openphysics share progress`` /
    ``GET /sharing/origins/{origin_id}/progress``."""
    if not isinstance(result, Mapping):
        return json_text(result)
    if not result.get("active"):
        return "No operation is running for this origin."
    operation = str(result.get("operation") or "")
    return f"{_OPERATION_NAMES.get(operation, operation)}: {stage_line(result)}."


def format_share_note(result: Any) -> str:
    """Audience: human. ``openphysics share note`` /
    ``POST /sharing/origins/{origin_id}/checkpoints/{checkpoint_id}/note``."""
    if not isinstance(result, Mapping):
        return json_text(result)
    if not result.get("ok"):
        return error_block("Note not edited", result.get("errors"))
    note = result.get("note") or {}
    return "\n".join(
        [
            f"Note of checkpoint {_short(result.get('checkpoint_id'))}:",
            f"  Label: {_note_field(note, 'label')}",
            f"  Message: {_note_field(note, 'message')}",
        ]
    )


# --- the pieces ---------------------------------------------------------------

#: A pending source's kind, in words.
_SOURCE_KINDS: Mapping[str, str] = {"full": "whole checkpoint", "units": "selected units"}

#: The word a unit's family goes by in a rendered line, where the family id is
#: not already one; the glossary's spelling (Goal) where it has one.
_FAMILY_WORDS: Mapping[str, str] = {
    "goal": "Goal",
    "research_file": "file",
    "user_note_file": "user note file",
    "main_agent_file": "main agent file",
    "literature_entry": "paper",
    "restricted_literature_entry": "paper",
    "restricted_literature_file": "paper file",
    "record_directory": "record directory",
    "imported_material": "import",
    "guidance_entry": "guidance entry",
    "cluster_graph": "cluster graph",
    "cluster_node": "cluster",
    "research_context": "research context",
    "operational_preferences": "operational preferences",
    "presentation_state": "presentation state",
    "workspace_bookkeeping": "origin draft",
}

#: The families whose display name says what the unit is, so a rendered line
#: carries the name alone: the records about a node, a Goal, a Stage or a
#: session, and the settings families named by what they are.
_SELF_NAMING_FAMILIES: frozenset[str] = frozenset(
    {
        "node_assessment", "node_annotation", "node_provenance", "flag_event",
        "node_review_judgment", "node_edit_proposal", "goal_edit_proposal",
        "product_judgment", "change_event", "communication", "attribution_session",
        "attribution_delegation", "research_context", "operational_preferences",
        "presentation_state", "workspace_bookkeeping",
    }
)


def _unit_text(family: str, name: Any, unit_id: Any) -> str:
    """A unit by its family's word and its display name, the name alone where
    it already says what the unit is, and the id where it has no name."""
    if name and family in _SELF_NAMING_FAMILIES and str(name) != str(unit_id):
        return str(name)
    return f"{_FAMILY_WORDS.get(family, family)} {name or unit_id}"


def _short(checkpoint_id: Any) -> str:
    """A checkpoint named by the first 12 characters of its id, as elsewhere."""
    return str(checkpoint_id or "")[:12]


def _sentence(text: str) -> str:
    """``text`` as a sentence: first letter up, a period at the end."""
    return text[0].upper() + text[1:] + "."


def _count(number: int, noun: str) -> str:
    """``number`` with ``noun``, plural where it is not one."""
    if number == 1:
        return f"1 {noun}"
    return f"{number} {noun[:-1] + 'ies' if noun.endswith('y') else noun + 's'}"


def _join(items: list[str]) -> str:
    """Items as English joins them: ``a``, ``a and b``, ``a, b and c``."""
    if len(items) <= 2:
        return " and ".join(items)
    return ", ".join(items[:-1]) + f" and {items[-1]}"


def _scope(keys: Any) -> str:
    """A scope as its keys, or ``none`` for the empty scope."""
    return ", ".join(str(key) for key in keys) if keys else "none"


def _scope_line(draft: Mapping[str, Any], lead: str) -> str | None:
    """``lead`` with a draft's selected scope and what else its origin allows;
    ``None`` for an origin that allows no scope, where the line says nothing."""
    scope = list(draft.get("scope") or [])
    ceiling = list(draft.get("scope_ceiling") or [])
    if not ceiling:
        return None
    rest = [key for key in ceiling if key not in scope]
    if not rest:
        return f"{lead}: {_scope(scope)} (all this origin allows)."
    if not scope:
        return f"{lead}: none; selectable: {_scope(rest)}."
    return f"{lead}: {_scope(scope)}; also selectable: {_scope(rest)}."


def _messages(warnings: Any) -> list[str]:
    """The message of each ``{message}`` warning an answer carries."""
    return [
        str(warning["message"])
        for warning in warnings or []
        if isinstance(warning, Mapping) and warning.get("message")
    ]


def _base_text(base: Any, *, brief: bool = False) -> str:
    if not isinstance(base, Mapping):
        return "no base"
    text = f"base {_short(base.get('checkpoint_id'))}"
    if base.get("adopted_at") and not brief:
        text += f", adopted {base['adopted_at']}"
    return text


def _note_field(note: Mapping[str, Any], name: str) -> str:
    value = note.get(name) or ""
    when, who = note.get(f"{name}_changed_at"), note.get(f"{name}_changed_by")
    if not when:
        return f"{value} (never set)" if value else "(never set)"
    if not value:
        return f"(cleared by {who} at {when})"
    return f"{value} (set by {who} at {when})"


def _named(ref: Any) -> str:
    """A unit as its family's word and display name, the id where it has no name."""
    if not isinstance(ref, Mapping):
        return str(ref)
    return _unit_text(str(ref.get("family") or ""), ref.get("name"), ref.get("id"))


def _side_aliases(preview: Mapping[str, Any]) -> dict[str, str]:
    """Each incoming side's label, `<origin id>:<checkpoint id>`, to the name the
    rendering calls it by: its collaborator name, with the checkpoint's first
    12 characters where two sides share one."""
    sides = [side for side in preview.get("sides") or [] if isinstance(side, Mapping)]
    names = [str(side.get("collaborator_name") or "unnamed") for side in sides]
    aliases: dict[str, str] = {}
    for side, name in zip(sides, names):
        alias = name if names.count(name) == 1 else f"{name} {_short(side.get('checkpoint_id'))}"
        aliases[str(side.get("side") or "")] = alias
    return aliases


def _side_shorts(preview: Mapping[str, Any]) -> dict[str, str]:
    """Each incoming side's label to the first 12 characters of its checkpoint
    id, the answer that names the side."""
    return {
        str(side.get("side") or ""): _short(side.get("checkpoint_id"))
        for side in preview.get("sides") or []
        if isinstance(side, Mapping)
    }


def _preview_text(preview: Mapping[str, Any], *, with_notice: bool = True) -> str:
    """A Pull or Move Base preview as one block: what it is of, what it read,
    what applying it does, and each choice with its options."""
    operation = str(preview.get("operation") or "")
    name = _OPERATION_NAMES.get(operation, operation or "Preview")
    aliases = _side_aliases(preview)
    checkpoint_id = str(preview.get("checkpoint_id") or "")
    publisher = next(
        (alias for label, alias in aliases.items() if checkpoint_id and label.endswith(checkpoint_id)),
        None,
    )
    head = f"{name} preview {preview.get('preview_id')}: checkpoint {_short(checkpoint_id)}"
    lines = [head + (f" from {publisher}." if publisher else ".")]
    facts = [f"base {_short(preview['base'])}" if preview.get("base") else "no base"]
    if preview.get("scope"):
        facts.append(f"scope {_scope(preview['scope'])}")
    if preview.get("trust_policy") and preview["trust_policy"] != "higher":
        trust = f"trust policy {preview['trust_policy']}"
        if preview.get("prefer_source"):
            trust += f", preferring {preview['prefer_source']}"
        facts.append(trust)
    if preview.get("revisit"):
        facts.append("Revisit")
    lines.append(_sentence("; ".join(facts)))
    if with_notice and preview.get("notice"):
        lines.append(f"Notice: {preview['notice']}")
    if preview.get("database_modified") and preview.get("database_warning"):
        lines.append(f"Warning: {preview['database_warning']}")
    modified = [
        _short(entry.get("checkpoint_id"))
        for entry in preview.get("modified_checkpoints") or []
        if isinstance(entry, Mapping)
    ]
    if modified:
        lines.append("Also read, changed outside OpenPhysics: " + ", ".join(modified) + ".")
    carried = preview.get("carried") or []
    if carried:
        lines.append("Carries: " + ", ".join(_named(unit) for unit in carried) + ".")
    plan = preview.get("plan")
    if isinstance(plan, Mapping):
        effects = [
            (len(plan.get("writes") or {}), "writes", "unit"),
            (len(plan.get("deletions") or []), "deletes", None),
            (len(plan.get("renames") or []), "renames", None),
            (len(plan.get("substitutions") or []), "substitutes", None),
            (len(plan.get("removals") or []), "removes", None),
        ]
        named = [
            f"{verb} {_count(number, noun) if noun else number}"
            for number, verb, noun in effects
            if number
        ]
        lines.append("Applying " + (", ".join(named) if named else "changes nothing") + ".")
    choices = [choice for choice in preview.get("choices") or [] if isinstance(choice, Mapping)]
    unresolved = set(preview.get("unresolved") or [])
    if choices:
        lines.append(f"Choices, {len(unresolved)} unresolved:" if unresolved else "Choices, all answered:")
        for choice in choices:
            options = " | ".join(
                aliases.get(str(option), str(option)) for option in choice.get("options") or []
            )
            selected = choice.get("selected")
            state = (
                "unresolved"
                if choice.get("choice_id") in unresolved or selected is None
                else f"selected {aliases.get(str(selected), str(selected))}"
            )
            line = f"  - {_named(choice.get('unit'))} [{choice.get('kind')}]: {options}; {state}"
            if choice.get("related") is not None:
                line += f"; with {_named(choice.get('related'))}"
            lines.append(line)
            lines.append(f"    id {choice.get('choice_id')}")
        if unresolved and operation in _APPLY_VERBS:
            lines.append(
                f"Answer: openphysics share {_APPLY_VERBS[operation]} {preview.get('origin_id')} "
                f"{preview.get('preview_id')} --choice ID ANSWER"
            )
            shorts = _side_shorts(preview)
            for label, alias in aliases.items():
                short = shorts.get(label, "")
                if short and not alias.endswith(short):
                    lines.append(f"  {alias} = {short}")
    elif "choices" in preview:
        lines.append("Choices: none.")
    return "\n".join(lines)


def _running_agents_warning(preview: Any) -> str | None:
    """The warning a preview's ``running_agents`` gives; ``None`` for an answer
    that is not a preview."""
    if not isinstance(preview, Mapping) or not isinstance(preview.get("running_agents"), Mapping):
        return None
    running = preview["running_agents"]
    named = [f"Goal {goal['label']} ({goal['id']})" for goal in running.get("goals", [])]
    named += [f"main session {session}" for session in running.get("main_sessions", [])]
    if not named:
        return "Make sure no agents are running while this operation is applied."
    return (
        "Agents are running: "
        + "; ".join(named)
        + ". Stop them, and make sure no agents are running while this operation is applied."
    )


def _conflicts_notice(preview: Any) -> str | None:
    """Each set of conflicting answers a preview's plan names; ``None`` where
    it names none or the answer is not a preview."""
    plan = preview.get("plan") if isinstance(preview, Mapping) else None
    conflicts = plan.get("conflicts") if isinstance(plan, Mapping) else None
    if not conflicts:
        return None
    return "\n".join(
        [
            "Conflicting answers; none of them applies. Answer each set again:",
            *(f"  {number}. " + ", ".join(answers) for number, answers in enumerate(conflicts, 1)),
        ]
    )


def _with_warning(text: str, warning: str | None) -> str:
    return text if warning is None else f"{text}\n\n{warning}"


# --- the read payloads --------------------------------------------------------


def _folder_text(origin: Mapping[str, Any]) -> str:
    """An origin's binding on this machine, and when its folder was last read."""
    folder = origin.get("folder")
    if not folder:
        return "no folder bound on this machine"
    text = f"{_sharing_identifier(folder)}, " + (
        "available" if origin.get("available") else "not available: the folder does not hold this origin now"
    )
    if origin.get("last_seen_at"):
        text += f"; last read {origin['last_seen_at']}"
    return text


def _note_value(note: Any, name: str) -> str | None:
    """A note field's text where it is set, else ``None``."""
    value = note.get(name) if isinstance(note, Mapping) else None
    return value if isinstance(value, str) and value.strip() else None


def _note_lines(note: Mapping[str, Any]) -> list[str]:
    """A checkpoint's note: each field set or cleared, with who did so and
    when; one line where neither was ever set."""
    lines: list[str] = []
    for name in ("label", "message"):
        value = _note_value(note, name) or ""
        when, who = note.get(f"{name}_changed_at"), note.get(f"{name}_changed_by")
        if not when:
            continue
        if not value:
            lines.append(f"  Note {name}: (cleared by {who} at {when})")
        elif "\n" in value:
            lines.append(f"  Note {name} (set by {who} at {when}):")
            lines.extend(f"    {line}" for line in value.splitlines())
        else:
            lines.append(f"  Note {name}: {value} (set by {who} at {when})")
    return lines or ["  Note: none."]


def _arrival_text(row: Mapping[str, Any]) -> str:
    """A checkpoint's arrival state, with why it is not complete, or that its
    database was changed outside OpenPhysics."""
    state = str(row.get("arrival") or "?")
    if state == "complete":
        return "complete, changed outside OpenPhysics" if row.get("database_modified") else "complete"
    detail = row.get("detail")
    return f"{state} ({detail})" if detail else state


def _checkpoint_head(row: Mapping[str, Any]) -> str:
    """A checkpoint's line in a listing: its note's label, who pushed it and
    when, then its arrival state, its parents and its scope."""
    label = _note_value(row.get("note"), "label")
    who, when = row.get("collaborator_name"), row.get("created_at")
    pushed = f"pushed by {one_line(who) or '?'} at {one_line(when) or '?'}" if who or when else "manifest unreadable"
    head = f"`{one_line(label)}`, {pushed}" if label else pushed
    facts = [_arrival_text(row)]
    parents = row.get("parents")
    if isinstance(parents, list):
        facts.append(
            "parents " + ", ".join(_short(parent) for parent in parents) if parents else "no parents"
        )
    if row.get("scope"):
        facts.append(f"scope {_scope(row['scope'])}")
    return f"{head}: {'; '.join(facts)}."


def _created_with_text(created_with: Any) -> str | None:
    """The versions a checkpoint was pushed with, as the panel words them."""
    if not isinstance(created_with, Mapping) or not created_with.get("backend"):
        return None
    text = f"engine {created_with['backend']}"
    if created_with.get("frontend"):
        text += f", extension {created_with['frontend']}"
    return text


def _ordinal(number: int) -> str:
    suffix = "th" if 10 <= number % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(number % 10, "th")
    return f"{number}{suffix}"


def _provenance_text(entry: Mapping[str, Any]) -> str:
    """One provenance entry: the source, whether it is a parent, how it came
    in, its scope, and its dispositions counted."""
    kind, order = entry.get("kind"), entry.get("order")
    facts = ["parent" if kind == "full" else "selected units"]
    if kind == "full" and order == 0:
        facts.append("adopted")
    elif isinstance(order, int):
        facts.append(f"considered {_ordinal(order)}")
    if entry.get("scope"):
        facts.append(f"scope {_scope(entry['scope'])}")
    text = f"checkpoint {_short(entry.get('source'))} ({'; '.join(facts)})"
    units = [unit for unit in entry.get("units") or [] if isinstance(unit, Mapping)]
    if units:
        retained = sum(1 for unit in units if unit.get("disposition") == "retained")
        rejected = sum(1 for unit in units if unit.get("disposition") == "rejected")
        text += f": {_count(len(units), 'unit')}, {retained} retained, {rejected} rejected"
    return text


def _anchor_text(anchor: Any) -> str:
    """A file's anchor in words: the project, a Goal's working directory, or
    the folder beside a paper."""
    if not isinstance(anchor, Mapping):
        return str(anchor)
    kind = anchor.get("kind")
    # Identifiers in an inspection heading stay on one line.
    if kind == "working_dir":
        return f"{anchor.get('dir')} of Goal {_sharing_identifier(anchor.get('target'))}"
    if kind == "paper_dir":
        return f"beside paper {_sharing_identifier(anchor.get('paper'))}"
    return str(kind)


def _bytes_lines(content: Mapping[str, Any]) -> list[str]:
    """A file's or a member's bytes as a unit read carries them: text in full,
    or why they are not shown."""
    size = content.get("size")
    encoding = content.get("encoding")
    if encoding == "utf-8":
        return [f"  {size} bytes, text:", str(content.get("data") or "")]
    if encoding == "base64":
        return [f"  {size} bytes, binary; the bytes are not shown."]
    return [f"  {size} bytes; over the 1 MiB inspection limit, so not read."]


def _field_lines(
    fields: Mapping[str, Any], *, skip: tuple[str, ...] = (), hide: tuple[str, ...] = ()
) -> list[str]:
    """A record's set fields, one labelled line each, its multi-line text last;
    ``skip`` names fields the heading already states, ``hide`` their values."""
    lines: list[str] = []
    blocks: list[str] = []
    for key, value in fields.items():
        if key in skip or value is None or value == "" or value == [] or value == {} or value in hide:
            continue
        if isinstance(value, str) and "\n" in value:
            blocks.append(f"  {key}:\n{value}")
        elif isinstance(value, list) and all(isinstance(item, (str, int, float, bool)) for item in value):
            lines.append(f"  {key}: {', '.join(str(item) for item in value)}")
        elif isinstance(value, (list, Mapping)):
            lines.append(f"  {key}: " + json_text(value).replace("\n", "\n    "))
        else:
            lines.append(f"  {key}: {value}")
    return lines + blocks


def _diff_entry_text(entry: Mapping[str, Any], *, fields: bool = False) -> str:
    """A Diff entry: the unit by its family's word and display name, with the id
    an inspect call takes where that differs from the name, and the fields that
    differ where asked. A file's id is the JSON pair of its anchor and path."""
    family = str(entry.get("family") or "")
    name, unit_id = entry.get("name"), entry.get("id")
    # A display name stays on one line, and the id
    # retains the exact value the inspection takes.
    if "path" in entry and unit_id is None:
        shown_name = _sharing_identifier(one_line(name)) if name else _sharing_identifier(entry.get("path"))
        text = f"{_FAMILY_WORDS.get(family, family)} {shown_name}"
        try:
            unit_id = canonical_json([entry.get("anchor"), entry.get("path")]).decode("utf-8")
        except Exception:  # an anchor the encoder refuses: the name alone stands
            pass
        else:
            text += f" ({_sharing_identifier(unit_id)})"
    else:
        shown_id = _sharing_identifier(unit_id)
        shown_name = _sharing_identifier(one_line(name)) if name and str(name) != str(unit_id) else None
        text = _unit_text(family, shown_name, shown_id)
        if shown_name is not None and unit_id:
            text += f" ({shown_id})"
    if family in _SELF_NAMING_FAMILIES or _FAMILY_WORDS.get(family, family) != family:
        # The family argument for inspection.
        text += f" [{family}]"
    if fields and entry.get("fields"):
        text += ": " + ", ".join(str(field) for field in entry["fields"])
    return text
