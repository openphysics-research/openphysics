"""How the literature capability reads ``citation_result_limit``.

A negative limit, as the setting or as a call's ``max_results``, shows every
hit the read fetched; a call's limit is capped by the setting's unless one of
them is negative. Read on the capability object itself, with no request.
"""

from __future__ import annotations

import json

import pytest

from openphysics.capabilities.literature import Identifiers, SearchHit
from openphysics.capabilities.literature.capability import LiteratureCapability
from openphysics.project import ProjectPaths


def _capability(paths: ProjectPaths, limit: int) -> LiteratureCapability:
    paths.openphysics_dir.mkdir(parents=True, exist_ok=True)
    (paths.openphysics_dir / "config.json").write_text(
        json.dumps(
            {"capabilities": {"literature": {"enabled": True, "citation_result_limit": limit}}}
        ),
        encoding="utf-8",
    )
    return LiteratureCapability(paths, store=None)


def _hits(count: int) -> list[SearchHit]:
    return [
        SearchHit(identifiers=Identifiers(inspire_texkey=f"Hit:{index}"), title=f"Hit {index}")
        for index in range(count)
    ]


def test_a_setting_of_minus_one_shows_every_fetched_hit(project_paths: ProjectPaths) -> None:
    payload = _capability(project_paths, -1)._citation_payload(
        _hits(4), total=4, max_results=None
    )
    assert payload["shown_count"] == 4
    assert payload["omitted_count"] == 0
    assert payload["truncated"] is False


def test_a_setting_of_two_shows_two(project_paths: ProjectPaths) -> None:
    payload = _capability(project_paths, 2)._citation_payload(
        _hits(4), total=4, max_results=None
    )
    assert payload["shown_count"] == 2
    assert payload["truncated"] is True


@pytest.mark.parametrize(
    ("setting", "max_results", "shown"),
    [(2, -1, 4), (-1, 3, 3)],
)
def test_a_calls_max_results_against_the_setting(
    project_paths: ProjectPaths, setting: int, max_results: int, shown: int
) -> None:
    payload = _capability(project_paths, setting)._citation_payload(
        _hits(4), total=4, max_results=max_results
    )
    assert payload["shown_count"] == shown


def test_a_calls_max_results_above_the_setting_is_cut_to_the_setting(
    project_paths: ProjectPaths,
) -> None:
    capability = _capability(project_paths, 2)
    assert capability._citation_limit(3) == 2
    payload = capability._citation_payload(_hits(4), total=4, max_results=3)
    assert payload["shown_count"] == 2
    assert payload["truncated"] is True
