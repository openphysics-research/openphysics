"""The guidance block of ``workflow.get_status``: a main's lessons, whole, once.

The block renders the entries served to the caller in full, and collapses on
what the session was shown: the serve cursor's digest keeps each served
entry's id with a hash of its title and content, and a delta serve renders the
block only where the set it would serve differs — headed as replacing the
earlier list, or as one line where none is left in effect.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.service import BackendService

_MAIN_KEY = "orchestrator--assistant"  # the default joint-AO composed main


def _backend(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    service.compose_skills()
    return service


def _render(
    service: BackendService,
    session_id: str | None = "s1",
    role_set: str = _MAIN_KEY,
    **kwargs,
) -> str:
    result = service.get_workflow_status(
        role_set=role_set, session_id=session_id, **kwargs
    )
    return service.formatting.format_workflow_get_status(result)


_LESSONS = [
    {
        "id": "eps",
        "enabled": True,
        "title": "Epsilon expansion",
        "content": "Never expand in epsilon before the integral.",
        "tags": ["only-main"],
    },
    {
        "id": "cost",
        "enabled": True,
        "title": "Costly dispatches",
        "content": "Ask before dispatching anything expensive.",
    },
    {
        "id": "calc",
        "enabled": True,
        "title": "Calculator only",
        "content": "Keep every Step in the calculation file.",
        "tags": ["only-calculator"],
    },
]


def _seed(service: BackendService, lessons=None) -> None:
    service.store.update_project_guidance(lessons or _LESSONS, actor="human")


def _entries(service: BackendService) -> list[dict]:
    return service.store.get_project_guidance()["entries"]


def _save(service: BackendService, changes: dict[str, dict]) -> None:
    """The user's save echoing every stored entry, ``changes`` applied by id."""
    entries = []
    for entry in _entries(service):
        entry = {**entry, **changes.get(entry["id"], {})}
        entries.append(entry)
    service.store.update_project_guidance(entries, actor="human")


def test_a_first_serve_carries_the_mains_lessons_whole(project_root: Path) -> None:
    service = _backend(project_root)
    _seed(service)
    text = _render(service)
    assert (
        "Project guidance: 2 lessons.\n"
        "  Epsilon expansion\n"
        "    Never expand in epsilon before the integral.\n"
        "  Costly dispatches\n"
        "    Ask before dispatching anything expensive."
    ) in text
    assert "Keep every Step" not in text


def test_the_second_serve_carries_none(project_root: Path) -> None:
    service = _backend(project_root)
    _seed(service)
    _render(service)
    assert "Project guidance" not in _render(service)


def test_quiet_serves_after_the_first_carry_none(project_root: Path) -> None:
    service = _backend(project_root)
    _seed(service)
    shown = ["Project guidance" in _render(service) for _ in range(5)]
    assert shown == [True, False, False, False, False]


def test_a_change_to_a_served_lessons_title_alone_serves_the_list_again(
    project_root: Path,
) -> None:
    service = _backend(project_root)
    _seed(service)
    _render(service)
    service.store.propose_guidance_entries(
        [
            {
                "id": "cost",
                "title": "Expensive dispatches",
                "content": "Ask before dispatching anything expensive.",
            }
        ],
        actor="agent",
    )
    text = _render(service)
    assert "Project guidance, replacing the earlier list: 2 lessons." in text
    assert "  Expensive dispatches\n    Ask before dispatching anything expensive." in text


def test_a_first_lesson_after_a_list_that_held_none_is_no_replacement(
    project_root: Path,
) -> None:
    service = _backend(project_root)
    assert "Project guidance" not in _render(service)
    _seed(service)
    text = _render(service)
    assert "Project guidance: 2 lessons." in text
    assert "replacing" not in text
    # And after a list the session was shown was withdrawn whole.
    _save(service, {"eps": {"enabled": False}, "cost": {"enabled": False}})
    assert "Project guidance: none in effect now." in _render(service)
    _save(service, {"cost": {"enabled": True}})
    text = _render(service)
    assert "Project guidance: 1 lesson.\n  Costly dispatches" in text
    assert "replacing" not in text


def test_a_change_to_a_served_lesson_serves_the_list_again(project_root: Path) -> None:
    service = _backend(project_root)
    _seed(service)
    _render(service)
    service.store.propose_guidance_entries(
        [{"id": "cost", "title": "Costly dispatches", "content": "Ask before any expensive dispatch."}],
        actor="agent",
    )
    text = _render(service)
    assert "Project guidance, replacing the earlier list: 2 lessons." in text
    assert "    Ask before any expensive dispatch." in text
    assert "    Never expand in epsilon before the integral." in text
    # And through the user's save.
    _save(service, {"eps": {"content": "Expand only after the integral."}})
    assert "    Expand only after the integral." in _render(service)


def test_two_edits_within_one_second_are_both_shown(project_root: Path) -> None:
    service = _backend(project_root)
    _seed(service)
    _render(service)
    for content in ("First edit.", "Second edit."):
        service.store.propose_guidance_entries(
            [{"id": "cost", "title": "Costly dispatches", "content": content}],
            actor="agent",
        )
        assert f"    {content}" in _render(service)


def test_a_pending_proposal_and_a_change_for_another_role_serve_nothing(
    project_root: Path, monkeypatch
) -> None:
    import itertools

    import openphysics.store.project_guidance as guidance_module

    # Each guidance write a second later than the one before, so a row's time
    # of change, were a save to stamp a row it did not change, would move.
    seconds = itertools.count(10)
    monkeypatch.setattr(
        guidance_module, "utc_now", lambda: f"2026-11-01T00:00:{next(seconds):02d}Z"
    )
    service = _backend(project_root)
    _seed(service)
    _render(service)
    service.store.propose_guidance_entries(
        [{"content": "A pending lesson.", "tags": ["only-main"]}], actor="agent"
    )
    assert "Project guidance" not in _render(service)
    service.store.propose_guidance_entries(
        [{"id": "calc", "title": "Calculator only", "content": "Changed.", "tags": ["only-calculator"]}],
        actor="agent",
    )
    assert "Project guidance" not in _render(service)
    # A save of every row that changes another role's lesson, and one that
    # changes nothing, serve nothing.
    _save(service, {"calc": {"content": "Changed again."}})
    assert "Project guidance" not in _render(service)
    _save(service, {})
    assert "Project guidance" not in _render(service)


def test_a_lesson_withdrawn_while_another_stays_heads_the_list_as_replacing(
    project_root: Path,
) -> None:
    service = _backend(project_root)
    _seed(service)
    _render(service)
    _save(service, {"eps": {"enabled": False}})
    text = _render(service)
    assert (
        "Project guidance, replacing the earlier list: 1 lesson.\n"
        "  Costly dispatches\n"
        "    Ask before dispatching anything expensive."
    ) in text
    assert "Never expand in epsilon" not in text


def test_the_last_lesson_withdrawn_reads_one_line_once(project_root: Path) -> None:
    service = _backend(project_root)
    _seed(service)
    _render(service)
    _save(service, {"eps": {"enabled": False}, "cost": {"enabled": False}})
    assert "Project guidance: none in effect now." in _render(service)
    assert "Project guidance" not in _render(service)


def test_full_true_shows_the_lessons_and_no_line_for_what_is_gone(
    project_root: Path,
) -> None:
    service = _backend(project_root)
    _seed(service)
    _render(service)
    assert "Project guidance: 2 lessons." in _render(service, full=True)
    _save(service, {"eps": {"enabled": False}, "cost": {"enabled": False}})
    assert "Project guidance" not in _render(service, full=True)


def test_a_cursor_whose_digest_holds_no_set_is_served_the_lessons(
    project_root: Path,
) -> None:
    service = _backend(project_root)
    _seed(service)
    _render(service)
    cursor = service.store.load_serve_cursor("s1")
    digest = dict(cursor["digest"])
    digest.pop("guidance")
    service.store.write_serve_cursor(
        "s1",
        revisions=cursor["revisions"],
        settings=cursor["settings"],
        instructions=cursor["instructions"],
        digest=digest,
    )
    text = _render(service)
    assert "Project guidance: 2 lessons." in text
    assert "Project guidance" not in _render(service)


@pytest.mark.parametrize("value", ["x", {}, [["a", "b", "c"]]])
def test_a_cursor_whose_digest_holds_a_set_of_another_shape_is_served_the_lessons(
    project_root: Path, value
) -> None:
    service = _backend(project_root)
    _seed(service)
    _render(service)
    cursor = service.store.load_serve_cursor("s1")
    service.store.write_serve_cursor(
        "s1",
        revisions=cursor["revisions"],
        settings=cursor["settings"],
        instructions=cursor["instructions"],
        digest={**cursor["digest"], "guidance": value},
    )
    text = _render(service)
    assert "Project guidance: 2 lessons." in text
    assert "Project guidance" not in _render(service)


_REPOINTED_LESSONS = [
    {"id": "all", "enabled": True, "title": "For every agent", "content": "Untagged."},
    {
        "id": "assistant",
        "enabled": True,
        "title": "For the Assistant",
        "content": "The Assistant's lesson.",
        "tags": ["only-assistant"],
    },
    {
        "id": "orchestrator",
        "enabled": True,
        "title": "For the Orchestrator",
        "content": "The Orchestrator's lesson.",
        "tags": ["only-orchestrator"],
    },
]


def test_a_main_re_pointed_between_the_joint_and_the_split_staffing_is_shown_its_list(
    project_root: Path,
) -> None:
    service = _backend(project_root)
    _seed(service, _REPOINTED_LESSONS)
    service.store.bind_main_session_role(session_id="s1", role_set=_MAIN_KEY)
    assert "Project guidance: 3 lessons." in _render(service)

    service.set_assistant_orchestrator("split")
    service.compose_skills()
    service.store.bind_main_session_role(session_id="s1", role_set="assistant")
    text = _render(service, role_set="assistant")
    assert "Project guidance, replacing the earlier list: 2 lessons." in text
    assert "    The Assistant's lesson." in text
    assert "The Orchestrator's lesson." not in text
    assert "Project guidance" not in _render(service, role_set="assistant")

    service.set_assistant_orchestrator("joint")
    service.compose_skills()
    service.store.bind_main_session_role(session_id="s1", role_set=_MAIN_KEY)
    text = _render(service)
    assert "Project guidance, replacing the earlier list: 3 lessons." in text
    assert "    The Orchestrator's lesson." in text
    assert "Project guidance" not in _render(service)


def test_a_block_the_budget_shed_is_served_at_the_next_call(
    project_root: Path, monkeypatch
) -> None:
    import openphysics.service as service_module

    service = _backend(project_root)
    _seed(service)
    shipped = service_module.STATUS_RENDER_BUDGET_BYTES

    # Shed on the session's first serve: no set is kept.
    monkeypatch.setattr(service_module, "STATUS_RENDER_BUDGET_BYTES", 1)
    first = service.get_workflow_status(role_set=_MAIN_KEY, session_id="s1")
    assert "project_guidance" in first["serve"]["dropped"]
    monkeypatch.setattr(service_module, "STATUS_RENDER_BUDGET_BYTES", shipped)
    assert "Project guidance: 2 lessons." in _render(service)

    # Shed on a delta serve after a change: the earlier set is kept.
    service.store.propose_guidance_entries(
        [{"id": "cost", "title": "Costly dispatches", "content": "Changed."}],
        actor="agent",
    )
    monkeypatch.setattr(service_module, "STATUS_RENDER_BUDGET_BYTES", 1)
    shed = service.get_workflow_status(role_set=_MAIN_KEY, session_id="s1")
    assert "project_guidance" in shed["serve"]["dropped"]
    monkeypatch.setattr(service_module, "STATUS_RENDER_BUDGET_BYTES", shipped)
    text = _render(service)
    assert "Project guidance, replacing the earlier list: 2 lessons." in text
    assert "    Changed." in text


def test_a_call_with_no_session_carries_the_block_every_time(project_root: Path) -> None:
    service = _backend(project_root)
    _seed(service)
    for _ in range(2):
        assert "Project guidance: 2 lessons." in _render(service, session_id=None)


def test_two_sessions_of_one_main_are_each_served_once(project_root: Path) -> None:
    service = _backend(project_root)
    _seed(service)
    assert "Project guidance: 2 lessons." in _render(service, session_id="s1")
    assert "Project guidance: 2 lessons." in _render(service, session_id="s2")
    assert "Project guidance" not in _render(service, session_id="s1")
    assert "Project guidance" not in _render(service, session_id="s2")


def test_a_lesson_saved_with_a_null_title_renders_with_no_title(project_root: Path) -> None:
    service = _backend(project_root)
    _seed(
        service,
        [{"id": "quote", "enabled": True, "title": None, "content": "Quote every result with its node label."}],
    )
    # The dashboard echoes what it read back through the save.
    _save(service, {})
    text = _render(service)
    assert "Project guidance: 1 lesson.\n  Quote every result with its node label." in text
    assert "None" not in text


def test_no_lesson_renders_no_line(project_root: Path) -> None:
    service = _backend(project_root)
    assert "Project guidance" not in _render(service)
    _seed(service, [{"id": "calc", "enabled": True, "content": "Calculator only.", "tags": ["only-calculator"]}])
    assert "Project guidance" not in _render(service)
