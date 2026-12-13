"""``list_papers(author=…)``: one author's name holds every word of the argument.

Both sides are normalized alike (casefolded, punctuation to spaces), and each
word of the argument must be a whole word of one author's name, in any order.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.errors import ValidationError
from openphysics.store import ensure_project


@pytest.fixture()
def store(project_root: Path):
    store = ensure_project(project_root)
    store.upsert_paper_metadata(
        {
            "inspire_texkey": "Damgaard:2023ttc",
            "title": "Family name first",
            "authors": ["Damgaard, Poul H.", "Cheung, Clifford"],
        }
    )
    store.upsert_paper_metadata(
        {
            "arxiv_id": "2401.00001",
            "title": "Given name first",
            "authors": ["Poul H. Damgaard"],
        }
    )
    store.upsert_paper_metadata(
        {
            "inspire_texkey": "Kimura:2020abc",
            "title": "A longer family name",
            "authors": ["Kimura, Taro"],
        }
    )
    return store


def _keys(store, author: str) -> list[str]:
    return [paper["paper_key"] for paper in store.list_papers(author=author)]


def test_a_family_name_alone_finds_both_orders_of_the_name(store) -> None:
    assert _keys(store, "Damgaard") == ["Damgaard:2023ttc", "2401.00001"]


def test_the_whole_name_as_stored(store) -> None:
    assert _keys(store, "Damgaard, Poul H.") == ["Damgaard:2023ttc", "2401.00001"]


@pytest.mark.parametrize("author", ["Poul Damgaard", "Damgaard Poul", "h. DAMGAARD poul"])
def test_several_words_in_any_order(store, author: str) -> None:
    assert _keys(store, author) == ["Damgaard:2023ttc", "2401.00001"]


def test_a_prefix_of_a_word_is_no_match(store) -> None:
    assert _keys(store, "Damg") == []
    assert _keys(store, "Kim") == []
    assert _keys(store, "Kimura") == ["Kimura:2020abc"]


def test_words_of_two_authors_of_one_paper_are_no_match(store) -> None:
    assert _keys(store, "Cheung") == ["Damgaard:2023ttc"]
    assert _keys(store, "Damgaard Cheung") == []


@pytest.mark.parametrize("author", ["D_mgaard", "Damg%", "%", "_"])
def test_wildcard_characters_are_taken_literally(store, author: str) -> None:
    assert _keys(store, author) == []


@pytest.mark.parametrize("author", ["...", " , ", "-"])
def test_an_argument_that_normalizes_to_nothing_matches_no_paper(
    store, author: str
) -> None:
    assert _keys(store, author) == []


def test_more_than_twenty_distinct_words_are_refused(store) -> None:
    words = " ".join(f"w{index}" for index in range(21))
    with pytest.raises(ValidationError) as refused:
        store.list_papers(author=words)
    assert str(refused.value) == "author takes one author's name, of at most 20 words."


def test_twenty_distinct_words_are_taken(store) -> None:
    assert _keys(store, " ".join(f"w{index}" for index in range(20))) == []


def test_a_repeated_word_is_counted_once(store) -> None:
    assert _keys(store, " ".join(["Damgaard", "Poul"] * 1000)) == [
        "Damgaard:2023ttc",
        "2401.00001",
    ]


def test_an_empty_argument_is_no_filter(store) -> None:
    assert _keys(store, "") == ["Damgaard:2023ttc", "2401.00001", "Kimura:2020abc"]


def test_a_blank_argument_matches_no_paper(store) -> None:
    assert _keys(store, " ") == []


def test_a_paper_two_of_whose_authors_match_is_listed_once(store) -> None:
    store.upsert_paper_metadata(
        {
            "inspire_texkey": "Lee:2021xyz",
            "title": "Two authors of one family name",
            "authors": ["Lee, Alice", "Lee, Bob"],
        }
    )
    assert _keys(store, "Lee") == ["Lee:2021xyz"]
