"""Signature-keyed cache for the bundled skill-source accessors.

The builtin loaders (section registry, source library, fragment registry) all
re-derive from the same on-disk ``skill-source/`` tree. Each result is cached
against ``skill_source_signature()`` so a load re-runs exactly when the tree
changes and is reused otherwise — caching is a property of the source, not of
each accessor.

The signature itself is a stat walk over the whole tree, and the accessors are
consulted many times inside a single request, so the observed signature is held
for :data:`_SIGNATURE_TTL_SECONDS` between walks.
"""

from __future__ import annotations

import time
from typing import Any, Callable, TypeVar

T = TypeVar("T")

# How long an observed source signature is reused before the tree is re-walked.
# Short enough that an edit reaches a fresh load while the author is still
# looking at the result.
_SIGNATURE_TTL_SECONDS = 2.0

_cache: dict[str, tuple[tuple[int, float], Any]] = {}
_signature_memo: tuple[float, tuple[int, float]] | None = None


def current_source_signature() -> tuple[int, float]:
    """The skill-source signature, re-walked at most once per TTL window."""
    global _signature_memo
    from ..daemon import skill_source_signature

    now = time.monotonic()
    memo = _signature_memo
    if memo is not None and now - memo[0] < _SIGNATURE_TTL_SECONDS:
        return memo[1]
    signature = skill_source_signature()
    _signature_memo = (now, signature)
    return signature


def cached_by_source_signature(key: str, load: Callable[[], T]) -> T:
    """Return ``load()``'s result, recomputed only when the source tree changes.

    ``key`` namespaces the entry; ``load`` is the uncached loader. The current
    ``skill_source_signature()`` is the cache key — a changed signature (a
    ``skill-source`` edit) forces a reload on the next access in any process.
    """
    signature = current_source_signature()
    entry = _cache.get(key)
    if entry is not None and entry[0] == signature:
        return entry[1]
    value = load()
    _cache[key] = (signature, value)
    return value


def reset_source_cache() -> None:
    """Drop all cached builtin skill-source loads and the memoized signature."""
    global _signature_memo
    _cache.clear()
    _signature_memo = None
