"""Adapter generator entry point.

Composes the canonical role/main-agent source into per-harness
instruction bundles via :func:`openphysics.skills.compose_instruction_bundles`,
then renders those bundles through each harness adapter's
``render_skill_artifacts`` surface. Idempotency is verified by
:func:`check_idempotent` (or ``openphysics adapters --check``).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from openphysics.errors import OpenPhysicsError
from openphysics.project import ProjectPaths
from openphysics.providers import _harness_files
from openphysics.providers.base import RenderTarget
from openphysics.skills import (
    ComposeState,
    CompositionResult,
    SkillCompositor,
    load_builtin_source_library,
)
from openphysics.skills.composer import known_tool_ids

from .drift import sentinel_for_token

from openphysics.providers.claude_code import ClaudeCodeAdapter
from openphysics.providers.codex import CodexAdapter
from openphysics.providers.opencode import OpenCodeAdapter


HARNESS_DIR_NAMES: dict[str, str] = {
    "claude_code": "claude_code",
    "codex": "codex",
    "opencode": "opencode",
}


def _render_claude_code(
    bundle_set: Any,
    paths: Any,
    role_summaries: dict[str, Any] | None = None,
    canon_body: str = "",
) -> list[RenderTarget]:
    return ClaudeCodeAdapter().render_skill_artifacts(
        bundle_set, paths, role_summaries=role_summaries,
        canon_body=canon_body,
    )


def _render_codex(
    bundle_set: Any,
    paths: Any,
    role_summaries: dict[str, Any] | None = None,
    canon_body: str = "",
) -> list[RenderTarget]:
    return CodexAdapter().render_skill_artifacts(
        bundle_set, paths, role_summaries=role_summaries,
        canon_body=canon_body,
    )


def _render_opencode(
    bundle_set: Any,
    paths: Any,
    role_summaries: dict[str, Any] | None = None,
    canon_body: str = "",
) -> list[RenderTarget]:
    return OpenCodeAdapter().render_skill_artifacts(
        bundle_set, paths, role_summaries=role_summaries,
        canon_body=canon_body,
    )


# Render goes straight to the provider adapters (the same render path the daemon's
# live compose uses via ``service.provider.render_skill_artifacts``). The provider
# owns the render contract — paths, hooks registration, the per-harness adapter-dir
# target — so the regen CLI and the live compose can never diverge.
_RENDERERS: dict[str, Any] = {
    "claude_code": _render_claude_code,
    "codex": _render_codex,
    "opencode": _render_opencode,
}

_ADAPTER_CLASSES: dict[str, Any] = {
    "claude_code": ClaudeCodeAdapter,
    "codex": CodexAdapter,
    "opencode": OpenCodeAdapter,
}

_AGENTS_DIR: dict[str, Any] = {
    "claude_code": lambda paths: paths.agents_dir / "claude_code",
    "codex": lambda paths: paths.agents_dir / "codex",
    "opencode": lambda paths: paths.agents_dir / "opencode",
}


@dataclass(slots=True)
class HarnessAdapterResult:
    """Per-harness regeneration outcome."""

    harness: str
    targets: list[RenderTarget]
    #: Destination → sha256 hex, for each target the adapter wrote
    #: (``overwrite`` or ``merge``) whose destination reads back.
    written_files: dict[str, str]
    diagnostics: list[str] = field(default_factory=list)


@dataclass(slots=True)
class RegenerationResult:
    """Full adapter-regeneration outcome."""

    composition: CompositionResult
    per_harness: dict[str, HarnessAdapterResult] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.composition.ok and all(
            not result.diagnostics for result in self.per_harness.values()
        )


class AdapterDriftError(RuntimeError):
    """Raised by :func:`check_idempotent` when a second pass of the render
    produces different bytes, or when a harness of either pass carries a
    diagnostic: a harness that failed to render, or an output that could not
    be read back, has not been compared."""


def harness_agents_dir(harness: str, project_root: Path) -> Path:
    if harness not in _AGENTS_DIR:
        raise ValueError(f"Unknown harness '{harness}'")
    return _AGENTS_DIR[harness](ProjectPaths(project_root))


def regenerate(
    project_root: Path,
    *,
    staff: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    capabilities: dict[str, Any],
    harnesses: Iterable[str] = ("claude_code", "codex", "opencode"),
    compose_state: ComposeState | None = None,
) -> RegenerationResult:
    """Compose source bundles and render them through each harness adapter.

    Idempotence: calling :func:`regenerate` twice with identical inputs leaves
    the filesystem in the same byte-state. The underlying adapters render the
    same content for the same inputs and clean up outputs a previous pass wrote
    that the current one no longer produces.
    """
    requested_harnesses = tuple(harnesses)
    if not requested_harnesses:
        library = load_builtin_source_library()
        compositor = SkillCompositor(library, known_tool_ids=known_tool_ids())
        return RegenerationResult(
            composition=compositor.compose(
                staff, capabilities, compose_state=compose_state
            )
        )
    return _render_compositions(
        project_root,
        harnesses=requested_harnesses,
        compositions=_compose_for_harnesses(
            staff=staff,
            capabilities=capabilities,
            harnesses=requested_harnesses,
            compose_state=compose_state,
            project_root=project_root,
        ),
    )


def _compose_for_harnesses(
    *,
    staff: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    capabilities: dict[str, Any],
    harnesses: tuple[str, ...],
    compose_state: ComposeState | None,
    project_root: Path | None = None,
) -> dict[str, CompositionResult]:
    """One composition per requested harness.

    Harness is compose-time state: provider-specific fragments and canon
    conditionals must be resolved independently before their adapters render.
    A caller may request both providers while its supplied snapshot names only
    the currently configured one.

    When OpenCode is among the harnesses its installed version is resolved
    once, first: composition precedes the render, so in a one-shot process the
    version memo would otherwise be cold when the skill prefix is chosen.
    """
    if "opencode" in harnesses:
        OpenCodeAdapter().resolve_harness_version(project_root)
    library = load_builtin_source_library()
    compositor = SkillCompositor(library, known_tool_ids=known_tool_ids())
    return {
        harness: compositor.compose(
            staff,
            capabilities,
            compose_state=_compose_state_for_harness(compose_state, harness),
        )
        for harness in harnesses
    }


def _render_compositions(
    project_root: Path,
    *,
    harnesses: tuple[str, ...],
    compositions: dict[str, CompositionResult],
) -> RegenerationResult:
    """Write ``compositions`` through each harness's adapter."""
    failed = next(
        (composition for composition in compositions.values() if not composition.ok),
        None,
    )
    result = RegenerationResult(composition=failed or compositions[harnesses[0]])
    if failed is not None:
        return result

    for harness in harnesses:
        composition = compositions[harness]
        try:
            result.per_harness[harness] = regenerate_for_harness(
                harness,
                composition=composition,
                project_root=project_root,
                canon_body=composition.canon_body,
            )
        except (OSError, ValueError, RecursionError, OpenPhysicsError) as exc:
            # One harness's failure is reported on its own result, and the pass
            # goes on to the next; any other exception is a defect and ends it.
            result.per_harness[harness] = HarnessAdapterResult(
                harness=harness,
                targets=[],
                written_files={},
                diagnostics=[f"{harness}: the render failed: {exc}"],
            )
    return result


def declared_substitution_sentinels(library: Any) -> dict[str, str]:
    """Every ``provides_substitutions`` token in ``library`` → its sentinel.

    Capabilities and guides are the two declaring kinds. The map covers what is
    *declared*, not what a particular bundle references, so one map serves every
    bundle of a sentinel compose.
    """
    tokens: set[str] = set()
    for capability in library.list_capability_metadata():
        for source in capability.provides_substitutions:
            tokens.add(source.token)
    for guide in library.list_guide_metadata():
        for source in guide.provides_substitutions:
            tokens.add(source.token)
    return {token: sentinel_for_token(token) for token in sorted(tokens)}


def compose_with_substitution_sentinels(
    *,
    staff: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    capabilities: dict[str, Any],
    harness: str,
    compose_state: ComposeState | None = None,
) -> tuple[CompositionResult, dict[str, str]]:
    """Compose ``harness``'s bundles with every substitution token sentinelled.

    Returns the composition plus the token → sentinel map it was composed
    under. Because the overrides cover every declared token, no substitution
    source is imported or invoked: the pass runs zero host probes, and the
    OpenCode skill prefix is the version memo's answer, resolved by nothing
    here. Nothing is
    written to disk — the result exists to be rendered in memory and read as a
    drift-comparison template (:mod:`openphysics.adapters.drift`).
    """
    library = load_builtin_source_library()
    sentinels = declared_substitution_sentinels(library)
    compositor = SkillCompositor(library, known_tool_ids=known_tool_ids())
    composition = compositor.compose(
        staff,
        capabilities,
        compose_state=_compose_state_for_harness(compose_state, harness),
        substitution_overrides=sentinels,
    )
    return composition, sentinels


def _compose_state_for_harness(
    compose_state: ComposeState | None,
    harness: str,
) -> ComposeState:
    """Copy a compose-state snapshot with the requested render harness set.

    The skill prefix follows the harness too: a snapshot carries the configured
    provider's ``state.skill_prefix``, and each harness's text must spell its
    own — the prefix of the adapter that renders it, which for OpenCode is the
    class the version memo selects (``@`` on OpenCode 2, ``/`` on OpenCode 1).
    """
    base = compose_state or ComposeState()
    return ComposeState(
        state={
            **base.state,
            "state.harness": harness,
            "state.skill_prefix": _skill_prefix_for(harness),
        },
        staffing=base.staffing,
        brief=base.brief,
        startup_brief_has=base.startup_brief_has,
    )


def _skill_prefix_for(harness: str) -> str:
    """The skill-invocation character of the adapter that renders ``harness``."""
    adapter_class = _ADAPTER_CLASSES.get(harness)
    if adapter_class is None:
        return ""
    # An instance, not the class: the OpenCode class selects its implementation
    # at construction, from the memo, with no probe.
    return str(getattr(adapter_class(), "skill_command_prefix", "") or "")


#: The write policies of a target the adapter wrote.
_WRITTEN_POLICIES = frozenset({"overwrite", "merge"})


def regenerate_for_harness(
    harness: str,
    *,
    composition: CompositionResult,
    project_root: Path,
    canon_body: str = "",
) -> HarnessAdapterResult:
    """Render ``composition``'s bundles through ``harness``'s adapter, and
    hash what it wrote: each ``overwrite`` and ``merge`` target's destination,
    read back. A written destination the system refuses to read back is named
    in the result's diagnostics."""
    if harness not in _RENDERERS:
        raise ValueError(f"Unknown harness '{harness}'")
    renderer = _RENDERERS[harness]
    paths = ProjectPaths(project_root)
    # Pass the per-role summary/delegation lookup exactly as the daemon's live
    # compose does (service.compose_skills), so the regen path renders
    # byte-identical agent `description:` frontmatter — Claude Code's
    # auto-delegation routing surface. Without it the adapter falls back to
    # a generic description
    # and the regenerated files diverge from the daemon-composed ones.
    role_summaries = {
        rid: {
            "role_summary": composition.role_summaries.summaries.get(rid, ""),
            "delegation_summary": composition.role_summaries.delegation_summaries.get(
                rid, ""
            ),
        }
        for rid in composition.role_summaries.summaries
    }
    targets = renderer(list(composition.bundles), paths, role_summaries, canon_body)
    written: dict[str, str] = {}
    diagnostics: list[str] = []
    for target in targets:
        if target.write_policy not in _WRITTEN_POLICIES:
            # A ``manual`` or ``unavailable`` target's destination is left as
            # it stood, and its note says why: there is nothing the adapter
            # wrote to read back.
            continue
        destination = Path(target.destination)
        digest = _file_hash(destination)
        if isinstance(digest, _harness_files.Cannot):
            # A destination that is absent, is no regular file (a directory
            # among them) or is larger than 16 MiB has nothing to compare; one
            # the system refuses to read, or cannot inspect, is named.
            if digest.kind == _harness_files.REFUSED:
                diagnostics.append(f"unreadable adapter output {destination}: {digest.detail}")
            continue
        written[str(destination)] = digest
    return HarnessAdapterResult(
        harness=harness,
        targets=list(targets),
        written_files=written,
        diagnostics=diagnostics,
    )


def check_idempotent(
    project_root: Path,
    *,
    staff: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    capabilities: dict[str, Any],
    harnesses: Iterable[str] = ("claude_code", "codex", "opencode"),
    compose_state: ComposeState | None = None,
) -> RegenerationResult:
    """Render one composition twice and raise :class:`AdapterDriftError` if
    the second pass changes any rendered file, or if a harness of either pass
    carries a diagnostic.

    Drift is a difference in the rendered *set* as well as in any file's
    content. ``written_files`` holds only the targets the pass wrote that are
    still on disk after it, so a file the first pass wrote and the second
    dropped — a stale-cleanup that lands on pass two — is a disappearance, and
    iterating one pass's outputs alone would never look at it. Both directions
    are compared, for harnesses and for destinations alike.

    **One composition, two renders.** The property under test is that rendering
    is a function of its composition: same bundles in, same bytes out, stale
    outputs cleaned the same way. Composing twice would put a second property
    under the same assertion — that two composes of one source agree — and that
    one is false by design at exactly one place. Composed bundles embed
    ``provides_substitutions`` values, several of which are live host probes
    (``{{mathematica:version}}`` starts a short-lived kernel), so a probe that
    answers on one compose and times out on the next renders ``"unavailable"``
    instead, and the byte comparison reads host weather as non-idempotent
    rendering. The set comparison below is unchanged; only the second compose
    is gone.
    """
    requested_harnesses = tuple(harnesses)
    if not requested_harnesses:
        # Nothing is rendered, so there is nothing to compare; the compose is
        # still run so a caller checking a source tree gets its diagnostics.
        return regenerate(
            project_root,
            staff=staff,
            capabilities=capabilities,
            harnesses=(),
            compose_state=compose_state,
        )
    compositions = _compose_for_harnesses(
        staff=staff,
        capabilities=capabilities,
        harnesses=requested_harnesses,
        compose_state=compose_state,
        project_root=project_root,
    )
    first = _render_compositions(
        project_root, harnesses=requested_harnesses, compositions=compositions
    )
    second = _render_compositions(
        project_root, harnesses=requested_harnesses, compositions=compositions
    )
    diagnostics: list[str] = []
    for result in (first, second):
        for per in result.per_harness.values():
            for message in per.diagnostics:
                if message not in diagnostics:
                    diagnostics.append(message)
    drifted: list[str] = []
    for harness in sorted(set(first.per_harness) | set(second.per_harness)):
        first_result = first.per_harness.get(harness)
        second_result = second.per_harness.get(harness)
        if first_result is None:
            drifted.append(f"harness {harness} not present in first pass")
            continue
        if second_result is None:
            drifted.append(f"harness {harness} not present in second pass")
            continue
        first_files = first_result.written_files
        second_files = second_result.written_files
        for dest in sorted(set(first_files) | set(second_files)):
            if dest not in first_files:
                drifted.append(f"{harness}:{dest} (added by the second pass)")
            elif dest not in second_files:
                drifted.append(f"{harness}:{dest} (dropped by the second pass)")
            elif first_files[dest] != second_files[dest]:
                drifted.append(f"{harness}:{dest}")
    if diagnostics or drifted:
        # Each distinct diagnostic once, ahead of any drift found beside it.
        parts = list(diagnostics)
        if drifted:
            parts.append(
                "Adapter regeneration is not idempotent; drift detected at: "
                + ", ".join(drifted)
            )
        raise AdapterDriftError("; ".join(parts))
    return second


def _file_hash(path: Path) -> str | _harness_files.Cannot:
    """The SHA-256 of a destination's bytes, through the harness-file module:
    read in pieces and never held in memory whole; a file larger than 16 MiB
    is refused without being read through, and nothing but a regular file is
    opened."""
    return _harness_files.file_hash(path)
