"""Substitution values reach only the surfaces the upgrade guard can mask.

``openphysics upgrade`` excludes the byte spans a ``provides_substitutions``
token produces from its block-or-not comparison, and it locates those spans by
formatting a sentinel composition through each adapter's *standalone skill file*
formatter. Two properties have to hold for that to stay correct, and neither is
enforced by the masking code itself:

1. A substituted value renders only into a ``capability_standalone`` or
   ``guide_standalone`` bundle. `skill-authoring.md` §4.2 lets body prose
   anywhere reference an attached capability's tokens, so a fragment, a role
   body, or the canon block could start carrying one — and the guard, which
   never looks at those bundles, would silently under-cover.
2. No substituted value lands in a ``write_policy="merge"`` target. Those are
   the regions holding user-authored prose; the masking trade-off (an edit
   inside a substituted span is indistinguishable from probe variance and is
   overwritten on apply) is only acceptable while substitution spans stay out
   of them.

Both are asserted by composing the live library with every declared token
replaced by its sentinel and looking for the sentinels. The overrides cover
every declared token, so the compose runs no host probes.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.adapters import declared_substitution_sentinels, regenerate
from openphysics.skills import (
    ComposeState,
    SkillCompositor,
    load_builtin_source_library,
)
from openphysics.skills.composer import known_tool_ids
from openphysics.skills.composer.state_namespaces import (
    CAPABILITY_IDS,
    COMPOSE_STATE_KEYS,
)


HARNESSES = ("claude_code", "codex")
MASKED_BUNDLE_KINDS = frozenset({"capability_standalone", "guide_standalone"})


def _staff_every_role(library) -> list[dict]:
    """One staff member per authored role; Critics arrive through induction."""
    return [
        {
            "uid": f"span-sweep-{meta.role_id}",
            "slot": "main" if meta.must_be_main else "subagent",
            "enabled": True,
            "roles": [meta.role_id],
            "model": None,
            "effort": None,
        }
        for meta in library.list_role_metadata()
        if not meta.reviews
    ]


def _compose_state(harness: str) -> ComposeState:
    """Every compose-state key on, so every capability is active and every
    predicate-gated surface that can carry a token does carry it."""
    state: dict[str, object] = dict.fromkeys(COMPOSE_STATE_KEYS, True)
    state["state.harness"] = harness
    state["state.knowledge_source_strictness"] = "graph-papers-or-llm"
    state["state.merged_main"] = False
    return ComposeState(state=state)


def _sentinels() -> dict[str, str]:
    sentinels = declared_substitution_sentinels(load_builtin_source_library())
    assert sentinels, "the live library declares no provides_substitutions tokens"
    return sentinels


def _compose(harness: str, sentinels: dict[str, str]):
    library = load_builtin_source_library()
    result = SkillCompositor(library, known_tool_ids=known_tool_ids()).compose(
        _staff_every_role(library),
        {capability_id: {"enabled": True} for capability_id in CAPABILITY_IDS},
        compose_state=_compose_state(harness),
        substitution_overrides=sentinels,
    )
    assert result.ok, [d for d in result.diagnostics if d.severity == "error"]
    return result


def _hits(text: str, sentinels: dict[str, str]) -> list[str]:
    return [token for token, sentinel in sentinels.items() if sentinel in text]


@pytest.mark.parametrize("harness", HARNESSES)
def test_substituted_values_render_only_into_maskable_bundles(harness: str) -> None:
    sentinels = _sentinels()
    result = _compose(harness, sentinels)

    assert not _hits(result.canon_body, sentinels), (
        "the canon body carries a substituted value; root guidance is not a "
        "surface the upgrade guard can mask"
    )

    offenders: list[str] = []
    covered: list[str] = []
    for bundle in result.bundles:
        surfaces = {"body": str(bundle.body)}
        summary = getattr(bundle, "skill_summary", None)
        if summary:
            surfaces["skill_summary"] = summary
        for section_id, bodies in bundle.report_checklist.items():
            for index, body in enumerate(bodies):
                surfaces[f"{section_id}[{index}]"] = body
        for name, text in surfaces.items():
            for token in _hits(text, sentinels):
                where = f"{bundle.bundle_id} ({bundle.bundle_kind}) {name}: {token}"
                if bundle.bundle_kind in MASKED_BUNDLE_KINDS:
                    covered.append(where)
                else:
                    offenders.append(where)

    assert not offenders, (
        "a substituted value renders outside the bundle kinds the upgrade "
        "guard masks; either move the reference or widen the masking: "
        + "; ".join(sorted(offenders))
    )
    # Not a scope assertion — a guard against the sweep passing because nothing
    # composed at all.
    assert covered, "no substituted value rendered anywhere; the sweep proved nothing"


def test_no_substituted_value_reaches_a_merge_policy_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``merge`` targets hold user-authored prose beside adapter-owned content.

    The whole tree is regenerated with the sentinel overrides in force, so a
    substituted value that did reach a merge-managed region would be sitting in
    the file this reads back.
    """
    sentinels = _sentinels()
    original_compose = SkillCompositor.compose

    def compose_with_sentinels(self, staff, capabilities, **kwargs):
        kwargs["substitution_overrides"] = sentinels
        return original_compose(self, staff, capabilities, **kwargs)

    monkeypatch.setattr(SkillCompositor, "compose", compose_with_sentinels)

    library = load_builtin_source_library()
    result = regenerate(
        tmp_path,
        staff=_staff_every_role(library),
        capabilities={
            capability_id: {"enabled": True} for capability_id in CAPABILITY_IDS
        },
        harnesses=HARNESSES,
        compose_state=_compose_state("claude_code"),
    )
    assert result.composition.ok

    merge_targets = [
        target
        for per_harness in result.per_harness.values()
        for target in per_harness.targets
        if target.write_policy == "merge"
    ]
    assert merge_targets, "the render produced no merge-policy target to check"

    offenders: list[str] = []
    for target in merge_targets:
        destination = Path(target.destination)
        if not destination.is_file():
            continue
        text = destination.read_text(encoding="utf-8", errors="replace")
        for token in _hits(text, sentinels):
            offenders.append(f"{target.target_id} -> {destination.name}: {token}")

    assert not offenders, (
        "a substituted value landed in a merge-policy target, where user prose "
        "lives: " + "; ".join(sorted(offenders))
    )
