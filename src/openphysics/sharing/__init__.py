"""Sharing: checkpoints, their origins, and the published unit families.

The sharing contract owns the portable format and the four operations — Push,
Pull, Move Base and Diff — and the data-model contract owns the families' field
lists. This package is the store-level library that realizes them: every
process with store access can call it, and in the first release the daemon is
the only caller of the operations that change the workspace or publish.
"""

from __future__ import annotations

#: The storage format this build writes: a checkpoint's manifest beside its own
#: database, and its files as objects (sharing.md §"Format versioning").
#: The format is at version 1, the only one this build reads: a checkpoint at
#: any other version is an unsupported history entry.
SHARING_FORMAT_VERSION = 1

#: The number of the rules a checkpoint is read under. It moves when a rule
#: comes to refuse a checkpoint the rules took. A materialization's `state.json`
#: records the number it was built under, and one built under another number is
#: built again at its next use.
READER_RULES = 1


__all__ = [
    "READER_RULES",
    "SHARING_FORMAT_VERSION",
]
