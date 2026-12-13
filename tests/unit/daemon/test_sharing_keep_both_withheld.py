"""A choice that offers no `keep_both` for a file says so, per
daemon-api-contract.md §Sharing and sharing.md § Keep-both, removals and
support.

`keep_both_withheld` is served on every choice of a Pull or Move Base preview:
true on the `unit:` choice of a file the workspace holds whose family does not
carry the renamed path a kept copy would take, false on every other. The
command line's rendering of a preview does not read it.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest

from openphysics import formatting
from openphysics.sharing.canonical import file_unit_id
from openphysics.sharing.types import FileAnchor

from sharing_fixtures import Workspace, create_origin, workspace


PROJECT = FileAnchor(kind="project")
REQUIREMENTS = f"unit:research_file:{file_unit_id(PROJECT, 'requirements.txt')}"
WRITE_UP = f"unit:research_file:{file_unit_id(PROJECT, 'write-up/a.tex')}"
DELETED_HERE = f"unit:research_file:{file_unit_id(PROJECT, 'write-up/b.tex')}"


def _write(ws: Workspace, relative: str, body: str) -> None:
    path = ws.store.paths.root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


def _push(ws: Workspace, origin_id: str) -> str:
    previewed = ws.client.post(
        f"/sharing/origins/{origin_id}/push/preview", json={"collaborator_name": "Ada"}
    ).json()
    assert previewed["ok"] is True, previewed
    confirmed = ws.client.post(
        f"/sharing/origins/{origin_id}/push", json={"attempt_id": previewed["attempt_id"]}
    ).json()
    assert confirmed["ok"] is True, confirmed
    return confirmed["checkpoint_id"]


def _pull_preview(ws: Workspace, origin_id: str, checkpoint: str) -> dict[str, Any]:
    answer = ws.client.post(
        f"/sharing/origins/{origin_id}/pull/preview", json={"checkpoint": checkpoint}
    ).json()
    assert answer["ok"] is True, answer
    return answer


def _apply(ws: Workspace, origin_id: str, preview_id: str, choices: dict[str, str]) -> dict[str, Any]:
    return ws.client.post(
        f"/sharing/origins/{origin_id}/pull", json={"preview_id": preview_id, "choices": choices}
    ).json()


def _withheld(preview: dict[str, Any]) -> dict[str, bool]:
    """Each choice's served `keep_both_withheld`, which every choice carries."""
    for choice in preview["choices"]:
        assert isinstance(choice.get("keep_both_withheld"), bool), choice["choice_id"]
    return {choice["choice_id"]: choice["keep_both_withheld"] for choice in preview["choices"]}


def _without_the_key(answer: dict[str, Any]) -> dict[str, Any]:
    stripped = copy.deepcopy(answer)
    preview = stripped.get("preview", stripped)
    for choice in preview["choices"]:
        del choice["keep_both_withheld"]
    return stripped


@pytest.fixture()
def diverged(tmp_path: Path) -> tuple[Workspace, str, dict[str, Any]]:
    """`theirs` published three files and `ours` pulled them; both changed the
    requirements file and the write-up file, `theirs` changed the second
    write-up file and `ours` deleted it. The Pull preview of `theirs`."""
    theirs = workspace(tmp_path / "theirs")
    folder = tmp_path / "group"
    origin_id = create_origin(theirs, folder)
    for relative in ("requirements.txt", "write-up/a.tex", "write-up/b.tex"):
        _write(theirs, relative, "base\n")
    first = _push(theirs, origin_id)
    ours = workspace(tmp_path / "ours")
    attached = ours.client.post("/sharing/origins/attach", json={"folder": str(folder)}).json()
    assert attached["ok"] is True, attached
    pulled = _pull_preview(ours, origin_id, first)
    assert _apply(ours, origin_id, pulled["preview_id"], {})["ok"] is True
    for relative in ("requirements.txt", "write-up/a.tex", "write-up/b.tex"):
        _write(theirs, relative, "theirs\n")
    second = _push(theirs, origin_id)
    for relative in ("requirements.txt", "write-up/a.tex"):
        _write(ours, relative, "ours\n")
    (ours.store.paths.root / "write-up" / "b.tex").unlink()
    return ours, origin_id, _pull_preview(ours, origin_id, second)


def test_every_choice_is_served_the_key_and_only_the_held_file_refused_keep_both_says_so(
    diverged: tuple[Workspace, str, dict[str, Any]],
) -> None:
    _, _, preview = diverged
    choices = {choice["choice_id"]: choice for choice in preview["choices"]}
    assert "keep_both" not in choices[REQUIREMENTS]["options"]
    assert "keep_both" in choices[WRITE_UP]["options"]
    assert (choices[DELETED_HERE]["kind"], "keep_both" in choices[DELETED_HERE]["options"]) == (
        "alternatives", False
    )
    withheld = _withheld(preview)
    assert withheld[REQUIREMENTS] is True
    assert withheld[WRITE_UP] is False
    assert withheld[DELETED_HERE] is False
    assert [choice_id for choice_id, value in withheld.items() if value] == [REQUIREMENTS]


def test_the_key_stands_through_an_answer_a_resolve_and_a_refresh(
    diverged: tuple[Workspace, str, dict[str, Any]],
) -> None:
    ours, origin_id, preview = diverged

    # An answer that leaves choices open: the preview resolved under it.
    answered = _apply(ours, origin_id, preview["preview_id"], {WRITE_UP: "workspace"})
    assert answered["ok"] is False and "preview" in answered, answered
    assert _withheld(answered["preview"])[REQUIREMENTS] is True

    resolved = ours.client.post(
        f"/sharing/origins/{origin_id}/pull/resolve",
        json={"preview_id": answered["preview"]["preview_id"], "choices": {REQUIREMENTS: "workspace"}},
    ).json()
    assert resolved["ok"] is True, resolved
    assert resolved["answers"] == {REQUIREMENTS: "workspace"}
    assert _withheld(resolved)[REQUIREMENTS] is True

    # A local edit the preview's signature covers: the apply answers the refresh.
    _write(ours, "requirements.txt", "ours, again\n")
    refreshed = _apply(
        ours, origin_id, resolved["preview_id"], {REQUIREMENTS: "workspace", WRITE_UP: "workspace"}
    )
    assert refreshed["ok"] is False and "preview" in refreshed, refreshed
    assert refreshed["preview"]["preview_id"] != resolved["preview_id"]
    withheld = _withheld(refreshed["preview"])
    assert (withheld[REQUIREMENTS], withheld[WRITE_UP], withheld[DELETED_HERE]) == (True, False, False)


def test_the_command_lines_rendering_of_a_preview_does_not_read_the_key(
    diverged: tuple[Workspace, str, dict[str, Any]],
) -> None:
    ours, origin_id, preview = diverged
    assert formatting.format_share_preview(preview) == formatting.format_share_preview(
        _without_the_key(preview)
    )
    answered = _apply(ours, origin_id, preview["preview_id"], {WRITE_UP: "workspace"})
    assert "preview" in answered, answered
    assert formatting.format_share_apply(answered) == formatting.format_share_apply(
        _without_the_key(answered)
    )
