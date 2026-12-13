"""``guidance.get_guidance``: every entry in effect, whole, whoever it is for."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import openphysics.formatting as _formatting
from openphysics.formatting import format_guidance_get_guidance
from openphysics.mcp import guidance_tools
from openphysics.mcp.registry import collect_registry
from openphysics.store import ensure_project


def test_an_entry_in_effect_is_shown_with_its_content() -> None:
    text = format_guidance_get_guidance(
        {
            "entries": [
                {
                    "id": "guidance-4e21",
                    "title": "Epsilon expansion",
                    "content": "Never expand in epsilon before the integral.",
                    "enabled": True,
                    "author_kind": "agent",
                    "tags": ["only-calculator"],
                },
                {
                    "id": "guidance-9c07",
                    "title": "Costly dispatches",
                    "content": "Ask before dispatching anything expensive.",
                    "enabled": True,
                    "author_kind": "human",
                    "tags": ["only-main"],
                },
                {
                    "id": "guidance-b3d5",
                    "title": "Declined",
                    "content": "Never shown.",
                    "enabled": False,
                    "author_kind": "agent",
                    "tags": [],
                },
            ]
        }
    )
    assert text == (
        "Project Guidance\n"
        "- guidance-4e21 [lesson] Epsilon expansion tags=only-calculator\n"
        "    Never expand in epsilon before the integral.\n"
        "- guidance-9c07 [guidance] Costly dispatches tags=only-main\n"
        "    Ask before dispatching anything expensive.\n"
        "Not in effect: guidance-b3d5."
    )


def test_content_lines_and_a_title_of_two_lines() -> None:
    text = format_guidance_get_guidance(
        {
            "entries": [
                {
                    "id": "g1",
                    "title": "Two\nlines",
                    "content": "First.\n\nAfter an empty line.",
                    "enabled": True,
                    "author_kind": "human",
                    "tags": [],
                }
            ]
        }
    )
    assert text == (
        "Project Guidance\n"
        "- g1 [guidance] Two lines\n"
        "    First.\n"
        "\n"
        "    After an empty line."
    )


def test_the_read_lists_every_entry_whoever_it_is_for(project_root: Path) -> None:
    store = ensure_project(project_root)
    store.update_project_guidance(
        [
            {"id": "calc", "enabled": True, "content": "For the Calculator.", "tags": ["only-calculator"]},
            {"id": "main", "enabled": True, "content": "For the mains.", "tags": ["only-main"]},
            {"id": "off", "content": "Disabled.", "enabled": False},
        ],
        actor="human",
    )
    backend = SimpleNamespace(store=store, formatting=_formatting)
    text = guidance_tools.guidance_get_guidance(backend)
    assert "- calc [guidance] tags=only-calculator\n    For the Calculator." in text
    assert "- main [guidance] tags=only-main\n    For the mains." in text
    assert "Disabled." not in text
    assert "Not in effect: off." in text


def test_a_null_title_is_stored_as_no_title_and_read_as_none(project_root: Path) -> None:
    store = ensure_project(project_root)
    store.update_project_guidance(
        [{"id": "saved", "enabled": True, "title": None, "content": "Saved untitled."}],
        actor="human",
    )
    store.propose_guidance_entries(
        [
            {"id": "saved", "title": None, "content": "Refined untitled."},
            {"title": None, "content": "Proposed untitled."},
        ],
        actor="agent",
    )
    entries = store.get_project_guidance()["entries"]
    assert [entry["title"] for entry in entries] == [None, None]
    store.update_project_guidance(
        [{**entry, "enabled": True} for entry in entries], actor="human"
    )
    assert [entry["title"] for entry in store.get_project_guidance()["entries"]] == [
        None,
        None,
    ]
    backend = SimpleNamespace(store=store, formatting=_formatting)
    text = guidance_tools.guidance_get_guidance(backend)
    assert "- saved [guidance]\n    Refined untitled." in text
    assert "[lesson]\n    Proposed untitled." in text
    assert "None" not in text


def test_the_read_tool_says_what_it_shows() -> None:
    metadata, _ = collect_registry([guidance_tools])["guidance.get_guidance"]
    assert metadata.description == (
        "Read the project-guidance entries (the list guidance.propose adds to or "
        "updates): each entry in effect with its id, tags and content, whoever "
        "it is addressed to."
    )
