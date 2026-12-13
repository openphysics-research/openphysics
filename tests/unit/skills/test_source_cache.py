"""Builtin skill-source accessors share one signature-keyed cache (DF2-3).

The bundled section registry, source library, and fragment registry are cached
against ``skill_source_signature()``: repeated loads reuse the result while the
tree is unchanged and re-derive when the signature moves. Caching is a property
of the source, not of each accessor.

The signature is a stat walk over the whole tree, so the observed value is itself
held for a short TTL between walks.
"""

from __future__ import annotations

import pytest

import openphysics.daemon as daemon
import openphysics.skills._source_cache as source_cache
from openphysics.skills._source_cache import (
    cached_by_source_signature,
    current_source_signature,
    reset_source_cache,
)
from openphysics.skills.fragments import load_builtin_fragment_registry
from openphysics.skills.library import load_builtin_source_library
from openphysics.skills.sections import get_builtin_section_registry


@pytest.fixture(autouse=True)
def _clean_cache():
    reset_source_cache()
    yield
    reset_source_cache()


def _pin_signature(monkeypatch, holder: dict) -> None:
    monkeypatch.setattr(daemon, "skill_source_signature", lambda: holder["sig"])


def _expire_signature_memo() -> None:
    """Age out the memoized signature, as the TTL does between requests."""
    source_cache._signature_memo = None


def test_reuses_result_until_signature_changes(monkeypatch) -> None:
    holder = {"sig": (1, 0.0)}
    _pin_signature(monkeypatch, holder)
    loads = []

    def load() -> object:
        loads.append(1)
        return object()

    first = cached_by_source_signature("k", load)
    assert cached_by_source_signature("k", load) is first
    assert len(loads) == 1

    holder["sig"] = (2, 1.0)
    _expire_signature_memo()
    second = cached_by_source_signature("k", load)
    assert second is not first
    assert len(loads) == 2


def test_signature_is_walked_once_per_ttl_window(monkeypatch) -> None:
    """Many accessor reads inside one request share a single tree walk."""
    walks = []

    def _walk() -> tuple[int, float]:
        walks.append(1)
        return (1, 0.0)

    monkeypatch.setattr(daemon, "skill_source_signature", _walk)

    for _ in range(10):
        cached_by_source_signature("k", object)
    assert len(walks) == 1


def test_signature_memo_expires(monkeypatch) -> None:
    """A tree edit lands once the TTL window closes."""
    holder = {"sig": (1, 0.0)}
    _pin_signature(monkeypatch, holder)
    clock = {"now": 1000.0}
    monkeypatch.setattr(source_cache.time, "monotonic", lambda: clock["now"])

    assert current_source_signature() == (1, 0.0)
    holder["sig"] = (2, 1.0)
    clock["now"] += source_cache._SIGNATURE_TTL_SECONDS / 2
    assert current_source_signature() == (1, 0.0)

    clock["now"] += source_cache._SIGNATURE_TTL_SECONDS
    assert current_source_signature() == (2, 1.0)


def test_section_library_accessors_cache_their_results(monkeypatch) -> None:
    holder = {"sig": (1, 0.0)}
    _pin_signature(monkeypatch, holder)

    assert get_builtin_section_registry() is get_builtin_section_registry()
    assert load_builtin_source_library() is load_builtin_source_library()


def test_fragment_registry_cached_but_diagnostics_copied(monkeypatch) -> None:
    holder = {"sig": (1, 0.0)}
    _pin_signature(monkeypatch, holder)

    reg1, diags1 = load_builtin_fragment_registry()
    reg2, diags2 = load_builtin_fragment_registry()

    assert reg1 is reg2  # the frozen registry is shared from cache
    assert diags1 is not diags2  # diagnostics list is copied per call
