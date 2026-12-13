"""Claude Code transcript-parsing module constants.

The transcript-handling methods themselves remain on
:class:`ClaudeCodeAdapter` in ``adapter.py`` (they cross-reference
provider-wide helpers like ``_resolve_source_id`` and ``_logger``);
The standalone constants + dataclass live here so the
transcript surface is locatable in its own file.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from openphysics.providers.base import ObservedSession, ToolCallObservation


_TRANSCRIPT_ENCODING = "utf-8"


# Keys whose VALUE names a target, on either side of the match the attribution
# matcher scores: a transcript call's arguments (``label``, a paper's
# ``identifiers``, …) and a ``change_log`` row's own columns
# (``node_label_snapshot``, ``target_label_snapshot`` — the latter carrying the
# paper key on every ``target_kind='paper'`` row).
_LABEL_KEYS = {
    "label",
    "labels",
    "node_label",
    "node_labels",
    "node_label_snapshot",
    "target_label",
    "target_labels",
    "target_label_snapshot",
    "draft_handle",
    "draft_handles",
    "depends_on",
    "targets",
    "identifier",
    "identifiers",
    "paper_key",
}


# Argument keys whose value identifies the call's PRIMARY write target — i.e.
# the label this call is trying to create or modify. Matches against these are
# strong evidence of attribution. Other label-shaped strings in the arguments
# (e.g. entries in ``dependencies``) are mere references and yield only a weak
# match signal.
_PRIMARY_LABEL_KEYS = {
    "label",
    "label_stem",
    "draft_handle",
    "identifier",
    "identifiers",
    "paper_key",
}


_UPPER_LABEL_RE = re.compile(r"^[A-Z][A-Z0-9_:.-]*$")


@dataclass(slots=True)
class _ScoredCandidate:
    score: float
    call: ToolCallObservation
    session: ObservedSession
    labels: list[str]
    time_delta_seconds: float | None
