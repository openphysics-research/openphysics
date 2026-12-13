"""Author-count (``ac``) injection policy for ``search_inspire``.

Exercises :py:meth:`LiteratureCapability._apply_author_count` directly against
a minimal ``self`` stub — it reads only ``self.config.default_max_authors`` —
so the rule table is locked without network or a fully configured capability.
"""

from __future__ import annotations

from types import SimpleNamespace

from openphysics.capabilities.literature.capability import LiteratureCapability


_apply = LiteratureCapability._apply_author_count


def _cap(default_max_authors: int = 20) -> SimpleNamespace:
    return SimpleNamespace(config=SimpleNamespace(default_max_authors=default_max_authors))


def test_unset_appends_default_when_no_ac_present() -> None:
    assert _apply(_cap(), "author:Witten", None) == "author:Witten and ac 1->20"


def test_unset_leaves_query_with_existing_ac_unaltered() -> None:
    query = "author:Witten and ac 1->5"
    assert _apply(_cap(), query, None) == query


def test_explicit_positive_appends_that_bound() -> None:
    assert _apply(_cap(), "author:Witten", 50) == "author:Witten and ac 1->50"


def test_explicit_positive_appends_even_when_ac_already_present() -> None:
    # INSPIRE AND-intersects the two ac clauses; the tighter bound wins there.
    assert (
        _apply(_cap(), "author:Witten and ac 1->100", 50)
        == "author:Witten and ac 1->100 and ac 1->50"
    )


def test_zero_disables_filter_entirely() -> None:
    assert _apply(_cap(), "author:Witten", 0) == "author:Witten"


def test_zero_default_means_no_injection_when_unset() -> None:
    # A project configured with default_max_authors=0 never injects on unset.
    assert _apply(_cap(default_max_authors=0), "author:Witten", None) == "author:Witten"


def test_empty_or_whitespace_query_is_left_untouched() -> None:
    # No content to AND an ac clause onto; injecting one would produce the
    # malformed ' and ac 1->20'. Applies whether or not max_authors is set.
    assert _apply(_cap(), "", None) == ""
    assert _apply(_cap(), "   ", None) == "   "
    assert _apply(_cap(), "", 50) == ""


def test_ac_detection_does_not_falsely_trigger_on_substring() -> None:
    # 'compact' / 'Maccarone' contain the letters 'ac' but no ac operator;
    # the word-boundary detector must still inject the default.
    assert (
        _apply(_cap(), 'title:"compact objects"', None)
        == 'title:"compact objects" and ac 1->20'
    )
    assert _apply(_cap(), "author:Maccarone", None) == "author:Maccarone and ac 1->20"
