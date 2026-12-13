"""Revision-keyed read cache.

Derived read state that is a pure function of a revisioned subsystem can be
memoized per process and validated against that subsystem's revision counter
(`store.get_revision(key)`). A write bumps the revision, so the next read misses
and recomputes — invalidation is implicit, no explicit eviction. Seven
subsystems expose `get_revision(...)`; this is the shared mechanism their heavy
derived reads use.

Keep a cache keyed so its revision space belongs to one project: include the
project (e.g. the db path) in the key, since a per-process cache may serve
several projects (tests) and the revision counter is per-project.
"""

from __future__ import annotations

from typing import Any, Callable, Hashable


class RevisionCache:
    """A `{key: (revision, value)}` memo validated against a revision counter."""

    def __init__(self) -> None:
        self._entries: dict[Hashable, tuple[int, Any]] = {}

    def get(
        self, key: Hashable, revision: int, compute: Callable[[], Any]
    ) -> Any:
        """Return the cached value for ``key`` if it was computed at
        ``revision``; otherwise call ``compute``, store, and return it."""
        entry = self._entries.get(key)
        if entry is not None and entry[0] == revision:
            return entry[1]
        value = compute()
        self._entries[key] = (revision, value)
        return value

    def cached_revision(self, key: Hashable) -> int | None:
        """The revision the cached value for ``key`` was computed at, or
        ``None`` if absent. Lets a caller gate side effects (e.g. a disk
        re-render) on whether a read was a fresh compute."""
        entry = self._entries.get(key)
        return entry[0] if entry is not None else None
