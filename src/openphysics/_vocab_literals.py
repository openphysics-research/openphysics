# Generated from openphysics/vocab.py. Do not edit by hand.
# Regenerate: python -P -m openphysics.vocab_codegen
"""Python ``Literal`` aliases projected from the vocabulary registry."""

from typing import Literal

Actor = Literal["agent", "human", "system"]
Status = Literal["prenode", "provisional", "verified", "locked"]
ReviewState = Literal["unreviewed", "local_verified"]
FlagSource = Literal["direct", "inherited"]
DraftResolutionState = Literal["open", "resolved", "abandoned"]
AttributionStatus = Literal["certain", "probable", "ambiguous", "unattributed"]
ReadinessStatus = Literal["ready", "warning", "unknown", "blocking"]
ReadinessSeverity = Literal["info", "warning", "error"]
TargetState = Literal["draft", "ready", "queued", "inflight", "blocked", "completed"]
TargetType = Literal["essential", "stretch"]
CommunicationsKind = Literal["brief", "report", "relay"]
SessionKind = Literal["main", "subagent", "unknown"]
