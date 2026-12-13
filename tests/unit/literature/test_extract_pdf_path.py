"""``lit.extract_pdf_text`` reads a PDF under the project's ``literature/``
tree only, and refuses a path under an unknown user's ``~`` as it refuses
any other path outside it."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from openphysics.capabilities.literature.capability import (
    LiteratureCapability,
    LiteratureConfig,
)
from openphysics.errors import ValidationError
from openphysics.store import ensure_project

_REFUSAL = "PDF extraction is restricted to the project literature/ tree."


def _capability(project_root: Path) -> LiteratureCapability:
    store = ensure_project(project_root)
    return LiteratureCapability(store.paths, store, config=LiteratureConfig(enabled=True))


def _unknown_user() -> str:
    name = "openphysics-no-such-user"
    if sys.platform == "win32":
        return name
    import pwd

    for suffix in range(1000):
        candidate = f"{name}-{suffix}"
        try:
            pwd.getpwnam(candidate)
        except KeyError:
            return candidate
    raise AssertionError("every candidate name is a user of this host")


@pytest.mark.asyncio
async def test_a_pdf_under_an_unknown_users_tilde_is_refused_as_outside_the_project(
    project_root: Path, tmp_path: Path
) -> None:
    capability = _capability(project_root)

    with pytest.raises(ValidationError) as outside:
        await capability.extract_pdf_text(str(tmp_path / "elsewhere" / "paper.pdf"))
    with pytest.raises(ValidationError) as unknown:
        await capability.extract_pdf_text(f"~{_unknown_user()}/papers/paper.pdf")

    assert str(outside.value) == _REFUSAL
    assert str(unknown.value) == _REFUSAL


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "written", ["literature/a\x00b/paper.pdf", "/a\x00b/paper.pdf", "~no\x00body/paper.pdf"]
)
async def test_a_pdf_path_that_holds_a_null_character_is_refused(
    project_root: Path, written: str
) -> None:
    capability = _capability(project_root)

    with pytest.raises(ValidationError) as refused:
        await capability.extract_pdf_text(written)

    assert str(refused.value) == _REFUSAL
