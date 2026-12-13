"""The ``changed since`` list of a lapsed verdict, on the Critic's worklist and
on the author's reads.

The Critic's row names the first eight entries and counts the rest; the
author's lapse line names the same list in the same words.
"""

from __future__ import annotations

from types import SimpleNamespace

from openphysics.formatting import format_comm_get_brief, format_my_prenodes

REF = "code/one-loop.1"


def _critic_row(changed: list[str]) -> str:
    """The Critic's worklist row for one lapsed product, through the brief."""
    entry = {
        "ref": REF,
        "kind": "directory",
        "hash": "abc",
        "counts": False,
        "approved": False,
        "vanished": False,
        "verdict": "NOISSUE",
        "round": 1,
        "changed_since": changed,
    }
    text = format_comm_get_brief(
        {
            "brief": {
                "target_id": "target-1",
                "role_set": "coder-critic",
                "payload": {"objective": "judge the round"},
            },
            "startup": None,
            "critic_products": {"to_judge": [entry], "standing": []},
        }
    )
    (row,) = [line for line in text.splitlines() if line.startswith(f"  {REF}")]
    return row


def _author_line(changed: list[str]) -> str:
    """The author's worklist line for one lapsed verdict."""
    record = SimpleNamespace(
        draft_handle="draft:ALPHA", description="residue", dependencies=[], hash=None
    )
    judgment = {
        "critic_role_set": "calculator-critic",
        "round": 1,
        "verdict": "NOISSUE",
        "counts": False,
        "changed_since": changed,
    }
    text = format_my_prenodes([record], judgments={"draft:ALPHA": [judgment]})
    (line,) = [line for line in text.splitlines() if "changed since" in line]
    return line


def _files(count: int) -> list[str]:
    return [f"{REF}/f{index}.py" for index in range(count)]


def test_the_critic_worklist_row_names_a_short_list_whole() -> None:
    assert _critic_row(_files(2)) == (
        f"  {REF}  —  abc  —  NOISSUE (round 1) — changed since: "
        f"{REF}/f0.py, {REF}/f1.py"
    )


def test_the_critic_worklist_row_names_a_list_at_the_cap_whole() -> None:
    assert _critic_row(_files(8)) == (
        f"  {REF}  —  abc  —  NOISSUE (round 1) — changed since: "
        + ", ".join(_files(8))
    )


def test_the_critic_worklist_row_counts_what_passes_the_cap() -> None:
    assert _critic_row(_files(9)) == (
        f"  {REF}  —  abc  —  NOISSUE (round 1) — changed since: "
        + ", ".join(_files(8))
        + " (+1 more)"
    )


def test_the_author_and_the_critic_name_the_same_list() -> None:
    for count in (1, 2, 8, 9, 11):
        changed = _files(count)
        critic = _critic_row(changed).split(" — changed since", 1)[1]
        author = _author_line(changed).split(" — lapsed: changed since", 1)[1]
        assert author == critic
