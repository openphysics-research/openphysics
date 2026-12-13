"""A staff member holding both forms of one datum is served the full form alone.

A member's subscription set is the union of its roles' lists. The pairs of a
summary and a full form (``flagged``/``flagged_summary``,
``readiness``/``readiness_summary``, ``prenode_queue``/``prenode_queue_summary``)
are two catalog ids for one datum; where the union holds both, the summary id
is dropped, so the serve runs the producer once and renders one block.
"""

from __future__ import annotations

import copy
import re
import shutil
from pathlib import Path
from typing import Any

from openphysics.formatting import format_workflow_get_status
from openphysics.project import DEFAULT_CONFIG
from openphysics.service import BackendService
from openphysics.skills import (
    compose_instruction_bundles,
    load_builtin_source_library,
    load_source_library,
)
from openphysics.skills.fragments import load_builtin_fragment_registry, load_fragments
from openphysics.skills.roots import skill_source_root
from openphysics.skills.state_subscriptions import known_state_subscription_ids
from openphysics.store import ensure_project

_PREFIX = "state_subscription."


def _entry(uid: str, slot: str, roles: list[str]) -> dict[str, Any]:
    return {
        "uid": uid,
        "slot": slot,
        "enabled": True,
        "roles": roles,
        "model": None,
        "effort": None,
    }


def _capabilities() -> dict[str, Any]:
    return copy.deepcopy(DEFAULT_CONFIG)["capabilities"]


def _subs_by_roleset(result) -> dict[frozenset, list[str]]:
    return {
        frozenset(entry["roles"]): list(entry["state_subscriptions"])
        for entry in result.manifest.bundle_subscriptions
    }


def _bundle_for(result, roles: set[str]):
    (bundle,) = [
        bundle
        for bundle in result.bundles
        if bundle.bundle_kind == "staff" and set(bundle.roles) == roles
    ]
    return bundle


# --------------------------------------------------------------- the joint main


def test_the_joint_main_keeps_the_full_readiness_form() -> None:
    result = compose_instruction_bundles(
        load_builtin_source_library(),
        [_entry("main", "main", ["orchestrator", "assistant"])],
        _capabilities(),
    )
    assert result.ok is True

    bundle = _bundle_for(result, {"orchestrator", "assistant"})
    assert f"{_PREFIX}readiness" in bundle.state_subscriptions
    assert f"{_PREFIX}readiness_summary" not in bundle.state_subscriptions
    manifest = _subs_by_roleset(result)[frozenset({"orchestrator", "assistant"})]
    assert f"{_PREFIX}readiness" in manifest
    assert f"{_PREFIX}readiness_summary" not in manifest


def test_the_joint_main_set_is_the_roles_union_in_order_less_the_summary_form() -> None:
    library = load_builtin_source_library()
    result = compose_instruction_bundles(
        library,
        [_entry("main", "main", ["orchestrator", "assistant"])],
        _capabilities(),
    )
    bundle = _bundle_for(result, {"orchestrator", "assistant"})
    expected: list[str] = []
    for role_id in bundle.roles:
        for subscription in library.get_role_metadata(role_id).startup_state_subscription:
            if subscription not in expected:
                expected.append(subscription)
    expected.remove(f"{_PREFIX}readiness_summary")

    assert list(bundle.state_subscriptions) == expected
    assert _subs_by_roleset(result)[frozenset({"orchestrator", "assistant"})] == expected


def test_a_split_assistant_keeps_the_summary_form() -> None:
    result = compose_instruction_bundles(
        load_builtin_source_library(),
        [
            _entry("main-orchestrator", "main", ["orchestrator"]),
            _entry("main-assistant", "main", ["assistant"]),
        ],
        _capabilities(),
    )
    assert result.ok is True

    assistant = _subs_by_roleset(result)[frozenset({"assistant"})]
    assert f"{_PREFIX}readiness_summary" in assistant
    orchestrator = _subs_by_roleset(result)[frozenset({"orchestrator"})]
    assert f"{_PREFIX}readiness" in orchestrator


def test_the_joint_main_status_renders_one_failing_checks_block(
    project_root: Path,
) -> None:
    """The reproduction: a joint main's ``workflow.get_status`` with one failing
    readiness check renders the block once."""
    ensure_project(project_root)
    backend = BackendService(project_root)
    config = backend.store.load_config()
    config["staff"] = [_entry("main-merged", "main", ["assistant", "orchestrator"])]
    backend.store.save_config(config)
    backend.compose_skills()
    backend._store_readiness(
        {
            "project_root": str(project_root),
            "provider": "claude_code",
            "overall_status": "warning",
            "checks": [
                {
                    "id": "capability_mathematica_kernel",
                    "label": "Mathematica kernel",
                    "status": "warning",
                    "severity": "warning",
                    "message": "The kernel could not be identified.",
                }
            ],
            "setup_actions": [],
        }
    )

    status = backend.get_workflow_status(role_set="orchestrator--assistant")
    text = format_workflow_get_status(status)

    assert "readiness" in status["subscriptions"]
    assert "readiness_summary" not in status["subscriptions"]
    assert len(re.findall(r"Failing environment checks", text)) == 1


# ------------------------------------------------------------ synthetic pairs


def _library_with(tmp_path: Path, additions: dict[str, list[str]]):
    """The built-in source tree, copied, with subscriptions added to roles."""
    root = tmp_path / "skill-source"
    shutil.copytree(skill_source_root(), root)
    for role_id, subscriptions in additions.items():
        path = root / "roles" / f"{role_id}.md"
        text = path.read_text(encoding="utf-8")
        anchor = "startup_state_subscription:\n"
        assert text.count(anchor) == 1
        lines = "".join(f"  - {_PREFIX}{sub}\n" for sub in subscriptions)
        path.write_text(text.replace(anchor, anchor + lines), encoding="utf-8")
    return load_source_library(root)


def _member_subscriptions(library, roles: list[str]) -> list[str]:
    result = compose_instruction_bundles(
        library,
        [
            _entry("main-orchestrator", "main", ["orchestrator"]),
            _entry("main-assistant", "main", ["assistant"]),
            _entry("sub", "subagent", roles),
        ],
        _capabilities(),
    )
    assert not [d for d in result.diagnostics if d.severity == "error"], [
        d.code for d in result.diagnostics
    ]
    by_roleset = _subs_by_roleset(result)
    assert list(_bundle_for(result, set(roles)).state_subscriptions) == by_roleset[
        frozenset(roles)
    ]
    return by_roleset[frozenset(roles)]


def test_a_role_pair_declaring_both_flagged_forms_keeps_the_full_form(
    tmp_path: Path,
) -> None:
    # The Digester declares ``flagged_summary``; the Scout is given ``flagged``.
    library = _library_with(tmp_path, {"scout": ["flagged"]})

    subscriptions = _member_subscriptions(library, ["digester", "scout"])

    assert f"{_PREFIX}flagged" in subscriptions
    assert f"{_PREFIX}flagged_summary" not in subscriptions
    assert f"{_PREFIX}project_guidance" in subscriptions


def test_a_role_pair_declaring_both_prenode_queue_forms_keeps_the_full_form(
    tmp_path: Path,
) -> None:
    # The Curator declares ``prenode_queue``; the Scout is given the summary.
    library = _library_with(tmp_path, {"scout": ["prenode_queue_summary"]})

    subscriptions = _member_subscriptions(library, ["curator", "scout"])

    assert f"{_PREFIX}prenode_queue" in subscriptions
    assert f"{_PREFIX}prenode_queue_summary" not in subscriptions


def test_one_role_declaring_both_prenode_queue_forms_keeps_the_full_form(
    tmp_path: Path,
) -> None:
    library = _library_with(tmp_path, {"curator": ["prenode_queue_summary"]})

    subscriptions = _member_subscriptions(library, ["curator"])

    assert f"{_PREFIX}prenode_queue" in subscriptions
    assert f"{_PREFIX}prenode_queue_summary" not in subscriptions


def test_a_summary_id_with_no_full_form_in_the_set_stays(tmp_path: Path) -> None:
    library = _library_with(tmp_path, {"scout": ["flagged_summary"]})

    subscriptions = _member_subscriptions(library, ["scout"])

    assert f"{_PREFIX}flagged_summary" in subscriptions


# -------------------------------------------------------- the built-in library


def _full_form_pairs() -> set[str]:
    """Bare summary ids whose full form is also a catalog id."""
    bare = {sub[len(_PREFIX) :] for sub in known_state_subscription_ids()}
    return {
        sub for sub in bare if sub.endswith("_summary") and sub[: -len("_summary")] in bare
    }


def test_the_catalog_holds_the_three_pairs() -> None:
    assert _full_form_pairs() == {
        "flagged_summary",
        "readiness_summary",
        "prenode_queue_summary",
    }


def test_no_built_in_status_instruction_or_predicate_names_a_droppable_summary_id() -> None:
    droppable = _full_form_pairs()
    registry, _diagnostics = load_builtin_fragment_registry()
    offenders: list[str] = []
    for fragment in registry.fragments:
        attaches_to = fragment.metadata.get("attaches_to") or []
        offenders.extend(
            f"{fragment.fragment_id} attaches to {block}"
            for block in attaches_to
            if str(block) in droppable
        )
        applies_when = fragment.metadata.get("applies_when") or {}
        named = applies_when.get("startup_brief_has") if isinstance(applies_when, dict) else None
        names = named if isinstance(named, list) else [named] if named else []
        offenders.extend(
            f"{fragment.fragment_id} gates on startup_brief_has {name}"
            for name in names
            if str(name).removeprefix(_PREFIX) in droppable
        )
    assert offenders == []


# ------------------------------------------- an instruction on a dropped form


_INSTRUCTION = """---
fragment_id: status_instruction.readiness_stale
display_name: "Readiness is stale"
render: on_entry
attaches_to: [readiness_summary]
applies_when:
  state.first_serve: true
---

Re-check readiness before you dispatch.
"""


def _with_an_instruction_on_the_summary_form(tmp_path: Path):
    """The built-in tree, copied, with an instruction attached to
    ``readiness_summary`` declared on the Assistant."""
    root = tmp_path / "skill-source"
    shutil.copytree(skill_source_root(), root)
    (root / "fragments" / "status_instruction" / "readiness_stale.md").write_text(
        _INSTRUCTION, encoding="utf-8"
    )
    assistant = root / "roles" / "assistant.md"
    text = assistant.read_text(encoding="utf-8")
    anchor = "status_instructions:\n"
    assert text.count(anchor) == 1
    assistant.write_text(
        text.replace(anchor, anchor + "  - status_instruction.readiness_stale\n"),
        encoding="utf-8",
    )
    registry, diagnostics = load_fragments(root / "fragments")
    assert not [d for d in diagnostics if d.severity == "error"], diagnostics
    return load_source_library(root), registry


def _unreachable(result) -> list[str]:
    return [
        d.message
        for d in result.diagnostics
        if d.code == "status_instruction_unreachable_attachment"
        and "status_instruction.readiness_stale" in d.message
    ]


def test_an_instruction_on_a_dropped_summary_form_is_reported_unreachable(
    tmp_path: Path,
) -> None:
    """The drop precedes the status-instruction merge: the joint member no
    longer holds ``readiness_summary``, so the instruction cannot render there."""
    library, registry = _with_an_instruction_on_the_summary_form(tmp_path)

    joint = compose_instruction_bundles(
        library,
        [_entry("main", "main", ["orchestrator", "assistant"])],
        _capabilities(),
        fragment_registry=registry,
    )
    split = compose_instruction_bundles(
        library,
        [
            _entry("main-orchestrator", "main", ["orchestrator"]),
            _entry("main-assistant", "main", ["assistant"]),
        ],
        _capabilities(),
        fragment_registry=registry,
    )

    assert len(_unreachable(joint)) == 1
    assert _unreachable(split) == []
