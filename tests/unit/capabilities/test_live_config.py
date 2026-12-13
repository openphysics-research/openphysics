"""Capability config is read live per call, not frozen at construction.

`architecture.md` §Capability plugins: "Each capability reads its config live per
call (not frozen at construction), so a config-value change takes effect on the
next tool call with no restart. Only the enable/disable toolset change needs a
restart."

The daemon holds one long-lived instance of each capability, so a capability that
snapshots its config in ``__init__`` makes every one of its tunables require a
daemon/MCP restart. These tests rewrite ``config.json`` under a live instance and
assert the next read sees the new value — the whole built-in set together, so a
newly added capability that regresses to a construction-time snapshot is caught
by the same test rather than needing its own.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from openphysics.capabilities.cartography.capability import CartographyCapability
from openphysics.capabilities.latex import LatexCapability
from openphysics.capabilities.literature.capability import LiteratureCapability
from openphysics.capabilities.maple import MapleCapability
from openphysics.capabilities.mathematica import MathematicaCapability
from openphysics.project import ProjectPaths


def _write_config(paths: ProjectPaths, capabilities: dict) -> None:
    paths.openphysics_dir.mkdir(parents=True, exist_ok=True)
    (paths.openphysics_dir / "config.json").write_text(
        json.dumps({"capabilities": capabilities}), encoding="utf-8"
    )


def test_literature_config_is_read_live(project_paths: ProjectPaths) -> None:
    _write_config(project_paths, {"literature": {"enabled": True, "search_default_limit": 20}})
    cap = LiteratureCapability(project_paths, store=None)
    assert cap.config.search_default_limit == 20

    _write_config(
        project_paths,
        {"literature": {"enabled": True, "search_default_limit": 99, "include_abstracts": True}},
    )
    assert cap.config.search_default_limit == 99
    assert cap.config.include_abstracts is True


def test_cartography_config_is_read_live(project_paths: ProjectPaths) -> None:
    _write_config(
        project_paths,
        {"cartography": {"enabled": True, "suggest_when_unclustered_count_exceeds": 50}},
    )
    cap = CartographyCapability(project_paths)
    assert cap.config.suggest_when_unclustered_count_exceeds == 50

    _write_config(
        project_paths,
        {"cartography": {"enabled": True, "suggest_when_unclustered_count_exceeds": 7}},
    )
    assert cap.config.suggest_when_unclustered_count_exceeds == 7


def test_latex_config_is_read_live(project_paths: ProjectPaths) -> None:
    _write_config(project_paths, {"latex": {"enabled": True, "engine": "pdflatex"}})
    cap = LatexCapability(project_paths)
    assert cap.config.engine == "pdflatex"

    _write_config(project_paths, {"latex": {"enabled": True, "engine": "xelatex"}})
    assert cap.config.engine == "xelatex"


@pytest.mark.parametrize(
    ("factory", "block", "key", "before", "after"),
    [
        (MathematicaCapability, "mathematica", "timeout_seconds", 60, 5),
        (MapleCapability, "maple", "ram_limit_mb", 4096, 128),
    ],
)
def test_cas_capability_config_is_read_live(
    project_paths: ProjectPaths, factory, block: str, key: str, before: int, after: int
) -> None:
    _write_config(project_paths, {block: {"enabled": True, key: before}})
    cap = factory(project_paths)
    assert getattr(cap.config, key) == before

    _write_config(project_paths, {block: {"enabled": True, key: after}})
    assert getattr(cap.config, key) == after


def test_injected_config_pins_the_value(project_paths: ProjectPaths) -> None:
    """The injected-config seam is the one exception: a test or caller that hands a
    config in wants that config, not whatever is on disk."""
    from openphysics.capabilities.literature.capability import LiteratureConfig

    _write_config(project_paths, {"literature": {"enabled": True, "search_default_limit": 20}})
    cap = LiteratureCapability(
        project_paths, store=None, config=LiteratureConfig(enabled=True, search_default_limit=5)
    )
    _write_config(project_paths, {"literature": {"enabled": True, "search_default_limit": 99}})
    assert cap.config.search_default_limit == 5


# --- Literature limiters: rebuild on config change (C90) --------------------
#
# The scalar knobs go live through the `config` property; the limiters and
# concurrency gates cannot, because they are objects carrying state (a bucket's
# remaining tokens, a semaphore's outstanding permits) rather than values.
# Re-deriving one per access would reset that state on every call and defeat the
# throttle. So they are rebuilt only when the config value that sizes them
# changes, preserving each limiter's accumulated state across unrelated reads.


def _literature(paths: ProjectPaths, **literature) -> LiteratureCapability:
    _write_config(paths, {"literature": {"enabled": True, **literature}})
    return LiteratureCapability(paths, store=None)


def test_limiters_are_stable_while_their_knob_is_unchanged(
    project_paths: ProjectPaths,
) -> None:
    """The throttle state has to survive ordinary calls: a fresh bucket per
    access would hand every call a full burst allowance."""
    cap = _literature(project_paths, inspire_rate_tokens=14, arxiv_min_interval_s=3.0)
    assert cap._inspire_bucket is cap._inspire_bucket
    assert cap._arxiv_limiter is cap._arxiv_limiter
    assert cap._inspire_semaphore is cap._inspire_semaphore
    assert cap._arxiv_semaphore is cap._arxiv_semaphore

    # An unrelated config edit does not disturb them either.
    _write_config(
        project_paths,
        {
            "literature": {
                "enabled": True,
                "inspire_rate_tokens": 14,
                "arxiv_min_interval_s": 3.0,
                "search_default_limit": 99,
            }
        },
    )
    before = cap._inspire_bucket
    assert cap.config.search_default_limit == 99
    assert cap._inspire_bucket is before


def test_inspire_bucket_rebuilds_when_its_token_budget_changes(
    project_paths: ProjectPaths,
) -> None:
    cap = _literature(project_paths, inspire_rate_tokens=14)
    before = cap._inspire_bucket
    _write_config(
        project_paths, {"literature": {"enabled": True, "inspire_rate_tokens": 3}}
    )
    after = cap._inspire_bucket
    assert after is not before
    assert after._capacity == 3
    # And settles again at the new value.
    assert cap._inspire_bucket is after


def test_arxiv_limiter_rebuilds_when_its_interval_changes(
    project_paths: ProjectPaths,
) -> None:
    cap = _literature(project_paths, arxiv_min_interval_s=3.0)
    before = cap._arxiv_limiter
    _write_config(
        project_paths, {"literature": {"enabled": True, "arxiv_min_interval_s": 0.5}}
    )
    after = cap._arxiv_limiter
    assert after is not before
    assert cap._arxiv_limiter is after


def test_concurrency_gates_rebuild_at_their_new_size(
    project_paths: ProjectPaths,
) -> None:
    cap = _literature(project_paths, inspire_concurrency=2, arxiv_concurrency=2)
    inspire_before = cap._inspire_semaphore
    arxiv_before = cap._arxiv_semaphore
    _write_config(
        project_paths,
        {
            "literature": {
                "enabled": True,
                "inspire_concurrency": 5,
                "arxiv_concurrency": 1,
            }
        },
    )
    assert cap._inspire_semaphore is not inspire_before
    assert cap._arxiv_semaphore is not arxiv_before
    assert cap._inspire_semaphore._value == 5
    assert cap._arxiv_semaphore._value == 1


def test_a_rebuilt_limiter_does_not_hand_back_spent_tokens(
    project_paths: ProjectPaths, tmp_path: Path, monkeypatch
) -> None:
    """The rebuild must not be a quota reset. The real state lives in the shared
    XDG cache file, not the object, so a rebuilt bucket re-reads what was already
    spent rather than granting a fresh burst."""
    import asyncio

    from openphysics.capabilities.literature import _rate_limit_state

    state_dir = tmp_path / "ratelimit"
    state_dir.mkdir()
    monkeypatch.setattr(
        _rate_limit_state, "state_file", lambda name: state_dir / f"{name}.json"
    )

    cap = _literature(project_paths, inspire_rate_tokens=2)
    asyncio.run(cap._inspire_bucket.take())
    asyncio.run(cap._inspire_bucket.take())
    spent = json.loads((state_dir / "inspire.json").read_text(encoding="utf-8"))

    _write_config(
        project_paths, {"literature": {"enabled": True, "inspire_rate_tokens": 2}}
    )
    # Force a rebuild by changing the size, then back — the file is untouched.
    _write_config(
        project_paths, {"literature": {"enabled": True, "inspire_rate_tokens": 9}}
    )
    assert cap._inspire_bucket._capacity == 9
    assert (
        json.loads((state_dir / "inspire.json").read_text(encoding="utf-8")) == spent
    )


def test_an_in_flight_holder_keeps_the_object_it_acquired(
    project_paths: ProjectPaths,
) -> None:
    """The in-flight concern: a client captures the object it was constructed
    with and both acquires and releases *that* reference, so a mid-flight rebuild
    cannot leave a request acquiring one semaphore and releasing another. The
    request finishes under the limit it started with; the next one takes the new
    limit."""
    import asyncio

    cap = _literature(project_paths, inspire_concurrency=2)
    held = cap._inspire_semaphore

    async def scenario() -> None:
        await held.acquire()
        _write_config(
            project_paths, {"literature": {"enabled": True, "inspire_concurrency": 5}}
        )
        # The capability now hands out a different object...
        assert cap._inspire_semaphore is not held
        # ...while the in-flight holder still releases the one it took, which is
        # the only object whose count it ever changed.
        held.release()
        assert held._value == 2

    asyncio.run(scenario())


def test_clients_are_built_with_the_current_limiters(
    project_paths: ProjectPaths,
) -> None:
    """The property is only useful if the per-call client actually reads it."""
    cap = _literature(project_paths, inspire_rate_tokens=14, arxiv_min_interval_s=3.0)
    assert cap._inspire_client()._bucket is cap._inspire_bucket
    assert cap._arxiv_client()._limiter is cap._arxiv_limiter

    _write_config(
        project_paths,
        {
            "literature": {
                "enabled": True,
                "inspire_rate_tokens": 3,
                "arxiv_min_interval_s": 0.5,
            }
        },
    )
    assert cap._inspire_client()._bucket._capacity == 3
    assert cap._arxiv_client()._limiter is cap._arxiv_limiter


def test_the_scholar_gate_takes_no_config_and_is_built_once(
    project_paths: ProjectPaths,
) -> None:
    """Scholar is fully serialized by design, with no knob to change, so it stays
    a plain construction-time object."""
    cap = _literature(project_paths)
    assert cap._scholar_semaphore is cap._scholar_semaphore
    assert cap._scholar_semaphore._value == 1
