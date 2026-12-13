"""Per-harness model and effort catalogs for the staffing UI.

The one authoritative location for every hand-maintained model list and
effort-level list. Adapters import their catalog from here, the config
guide's ``{{system:model_candidates}}`` token renders it, the provider
contract tests pin internal consistency against it, and the maintainers'
release tooling fingerprints it and requires a fresh verification stamp when
it changes or the stamp ages out. When a harness's model or effort offering
changes, update its catalog here and re-stamp.

The dropdowns are a convenience surface, not an authority: the staffing
panel's free-text entry reaches the harness verbatim, so a model absent
from its catalog remains fully usable by its exact harness string.
"""

from __future__ import annotations

from typing import Any, Final

# Model ids the staffing UI offers for a Claude Code subagent row. `inherit`
# (the default) is NOT listed here — it is the panel's empty/default dropdown
# option (stored as null, which the adapter's ``_resolve_model`` maps to
# inherit), so the two spellings do not diverge. The coarse aliases come
# first, then the current versioned ids. Both runs are ordered strongest
# first: the candidate order is the model strength order the presets rank by
# (``staffing_presets._rank``), and the dropdown follows it.
CLAUDE_CODE_MODEL_CANDIDATES: Final[tuple[str, ...]] = (
    "fable",
    "opus",
    "sonnet",
    "haiku",
    "claude-fable-5-2",
    "claude-fable-5-1",
    "claude-fable-5",
    "claude-opus-5-5",
    "claude-opus-5",
    "claude-opus-4-8",
    "claude-sonnet-5-5",
    "claude-sonnet-5",
    "claude-haiku-5-5",
    "claude-haiku-4-5",
)

# Normalizations from OpenPhysics staffing model values to the Claude Code
# frontmatter form, keyed lowercase. Every value must itself be a valid
# Claude Code model string; a staffing value matching no key reaches the
# agent frontmatter verbatim, where Claude Code validates it.
CLAUDE_CODE_MODEL_ALIASES: Final[dict[str, str]] = {
    "sonnet": "sonnet",
    "opus": "opus",
    "haiku": "haiku",
    "fable": "fable",
    "claude-sonnet": "sonnet",
    "claude-opus": "opus",
    "claude-haiku": "haiku",
    "claude-fable": "fable",
}

# Per-subagent effort levels Claude Code accepts in the agent ``effort:``
# frontmatter field (sub-agents.md). The current Fable, Opus, Sonnet, and
# Haiku models support all five. Claude Code accepts the field for older
# models too, but effective support depends on the model and provider:
# Haiku 4.5, for example, does not support effort.
CLAUDE_CODE_EFFORT_CANDIDATES: Final[tuple[str, ...]] = (
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
)

# Claude Code staffing presets: a named layout of the subagent roles over
# (model, effort), applied to a roster as one staff patch
# (``providers/staffing_presets.py`` owns how a preset meets a roster).
# Cheapest first. The models are the coarse aliases, so a preset follows
# whichever build Claude Code currently points each alias at. Effort follows
# the role's need for deliberation: it climbs with the model only on the roles
# whose failures are skipped steps — derivation, code, planning, review. The
# induced Critic of an author role copies the author's model and effort, so an
# author's row prices its critic too. Every model here is a catalog candidate
# and every effort one Claude Code offers for every alias; the release gate
# refuses to stamp otherwise.
CLAUDE_CODE_STAFFING_PRESETS: Final[tuple[dict[str, Any], ...]] = (
    {
        "id": "economy",
        "label": "Economy",
        "description": "Lowest cost: lighter models at moderate effort.",
        "assignments": {
            "scout": {"model": "sonnet", "effort": "low"},
            "analyst": {"model": "sonnet", "effort": "high"},
            "digester": {"model": "sonnet", "effort": "medium"},
            "calculator": {"model": "sonnet", "effort": "high"},
            "coder": {"model": "sonnet", "effort": "high"},
            "curator": {"model": "sonnet", "effort": "medium"},
            "reviewer": {"model": "sonnet", "effort": "medium"},
            "editor": {"model": "sonnet", "effort": "medium"},
            "writer": {"model": "sonnet", "effort": "medium"},
            "cartographer": {"model": "haiku", "effort": "low"},
        },
    },
    {
        "id": "balanced",
        "label": "Balanced",
        "description": (
            "The default: strong models on derivation and review, lighter elsewhere."
        ),
        "assignments": {
            "scout": {"model": "sonnet", "effort": "medium"},
            "analyst": {"model": "opus", "effort": "high"},
            "digester": {"model": "sonnet", "effort": "high"},
            "calculator": {"model": "opus", "effort": "xhigh"},
            "coder": {"model": "opus", "effort": "xhigh"},
            "curator": {"model": "sonnet", "effort": "medium"},
            "reviewer": {"model": "opus", "effort": "high"},
            "editor": {"model": "sonnet", "effort": "medium"},
            "writer": {"model": "opus", "effort": "medium"},
            "cartographer": {"model": "sonnet", "effort": "low"},
        },
    },
    {
        "id": "high_end",
        "label": "High-end",
        "description": "Higher capability at a higher cost.",
        "assignments": {
            "scout": {"model": "opus", "effort": "medium"},
            "analyst": {"model": "fable", "effort": "xhigh"},
            "digester": {"model": "opus", "effort": "high"},
            "calculator": {"model": "fable", "effort": "max"},
            "coder": {"model": "fable", "effort": "max"},
            "curator": {"model": "opus", "effort": "high"},
            "reviewer": {"model": "fable", "effort": "high"},
            "editor": {"model": "opus", "effort": "medium"},
            "writer": {"model": "opus", "effort": "high"},
            "cartographer": {"model": "sonnet", "effort": "medium"},
        },
    },
)

# Codex models the staffing UI offers for a subagent row, keyed by the slug
# written verbatim into the custom-agent file's ``model`` key, each with the
# reasoning levels Codex accepts for it. Both come from the roster Codex's
# own picker reads (``~/.codex/models_cache.json`` ``models[]``: the slugs
# with ``visibility == "list"``, each entry's
# ``supported_reasoning_levels``; the app-server ``model/list`` request serves
# the same). Order them by capability, strongest first, because
# ``staffing_presets._rank`` uses this order to resolve multi-role members.
# The upstream recommendation priority puts 6.2 Sol ahead of 6.2 Astra, so it
# is not a capability ranking. Hidden entries are not offered. Codex refuses a
# spawn whose effort its model does not take
# (``validate_spawn_agent_reasoning_effort``), so the staffing panel offers
# only a model's own levels. Codex has no alias vocabulary — a slug is the
# whole id — so the alias map stays empty. `inherit` is again the panel's
# empty option: unset omits ``model`` and the role runs on the Codex session
# model.
CODEX_MODEL_EFFORTS: Final[dict[str, tuple[str, ...]]] = {
    "gpt-6.3-astra": ("low", "medium", "high", "xhigh", "max", "ultra", "persistent"),
    "gpt-6.2-astra": ("low", "medium", "high", "xhigh", "max", "ultra"),
    "gpt-6-astra": ("low", "medium", "high", "xhigh", "max", "ultra"),
    "gpt-6.2-sol": ("low", "medium", "high", "xhigh", "max", "ultra"),
    "gpt-6.1-sol": ("low", "medium", "high", "xhigh", "max", "ultra"),
    "gpt-6-sol": ("low", "medium", "high", "xhigh", "max", "ultra"),
    "gpt-6.1-terra": ("low", "medium", "high", "xhigh", "max", "ultra"),
    "gpt-6-luna": ("low", "medium", "high", "xhigh", "max"),
    "gpt-5.6-luna": ("low", "medium", "high", "xhigh", "max"),
}
CODEX_MODEL_CANDIDATES: Final[tuple[str, ...]] = tuple(CODEX_MODEL_EFFORTS)


def _levels_every_model_takes(matrix: dict[str, tuple[str, ...]]) -> tuple[str, ...]:
    """The levels common to every model, in the first model's order."""
    if not matrix:
        return ()
    first, *rest = matrix.values()
    return tuple(level for level in first if all(level in levels for levels in rest))


# Effort levels offered while a Codex row's model is inherit (or off-catalog):
# the spawn validates the effort against whichever model the role ends up on,
# so only a level every listed model takes is safe to offer without knowing it.
CODEX_EFFORT_CANDIDATES: Final[tuple[str, ...]] = _levels_every_model_takes(CODEX_MODEL_EFFORTS)

# Staffing presets: a named layout of the subagent roles over (model, effort),
# applied to a roster as one staff patch (``providers/staffing_presets.py``
# owns how a preset meets a roster). Cheapest first. The induced Critic of an
# author role copies the author's model and effort, so an author's row prices
# its critic too. Every model here is a catalog candidate and every effort is
# one its model takes; the release gate refuses to stamp otherwise.
CODEX_STAFFING_PRESETS: Final[tuple[dict[str, Any], ...]] = (
    {
        "id": "economy",
        "label": "Economy",
        "description": (
            "Derivation, code, review, planning, and curation on Sol; "
            "everything else on Luna at full effort."
        ),
        "assignments": {
            "calculator": {"model": "gpt-6.2-sol", "effort": "high"},
            "coder": {"model": "gpt-6.2-sol", "effort": "high"},
            "reviewer": {"model": "gpt-6.2-sol", "effort": "high"},
            "analyst": {"model": "gpt-6.2-sol", "effort": "medium"},
            "curator": {"model": "gpt-6.2-sol", "effort": "medium"},
            "digester": {"model": "gpt-6-luna", "effort": "xhigh"},
            "editor": {"model": "gpt-6-luna", "effort": "xhigh"},
            "writer": {"model": "gpt-6-luna", "effort": "xhigh"},
            "cartographer": {"model": "gpt-6-luna", "effort": "xhigh"},
            "scout": {"model": "gpt-6-luna", "effort": "xhigh"},
        },
    },
    {
        "id": "balanced",
        "label": "Balanced",
        "description": (
            "Derivation, code, and review on Astra; planning, curation, and text "
            "roles on Sol; scouting and cartography on Luna at full effort."
        ),
        "assignments": {
            "calculator": {"model": "gpt-6.3-astra", "effort": "high"},
            "coder": {"model": "gpt-6.3-astra", "effort": "high"},
            "reviewer": {"model": "gpt-6.3-astra", "effort": "high"},
            "analyst": {"model": "gpt-6.2-sol", "effort": "high"},
            "curator": {"model": "gpt-6.2-sol", "effort": "medium"},
            "digester": {"model": "gpt-6.2-sol", "effort": "medium"},
            "editor": {"model": "gpt-6.2-sol", "effort": "medium"},
            "writer": {"model": "gpt-6.2-sol", "effort": "medium"},
            "cartographer": {"model": "gpt-6-luna", "effort": "xhigh"},
            "scout": {"model": "gpt-6-luna", "effort": "xhigh"},
        },
    },
    {
        "id": "high_end",
        "label": "High-end",
        "description": (
            "Derivation, code, and review on Astra at xhigh; planning on Astra; "
            "curation, text roles, scouting, and cartography on Sol."
        ),
        "assignments": {
            "calculator": {"model": "gpt-6.3-astra", "effort": "xhigh"},
            "coder": {"model": "gpt-6.3-astra", "effort": "xhigh"},
            "reviewer": {"model": "gpt-6.3-astra", "effort": "xhigh"},
            "analyst": {"model": "gpt-6.3-astra", "effort": "high"},
            "curator": {"model": "gpt-6.2-sol", "effort": "high"},
            "digester": {"model": "gpt-6.2-sol", "effort": "medium"},
            "editor": {"model": "gpt-6.2-sol", "effort": "medium"},
            "writer": {"model": "gpt-6.2-sol", "effort": "medium"},
            "cartographer": {"model": "gpt-6.2-sol", "effort": "medium"},
            "scout": {"model": "gpt-6.2-sol", "effort": "medium"},
        },
    },
)

# OpenCode accepts any ``provider/model`` string, resolves it against whichever
# providers the user has authenticated, and reports an invalid one itself. There
# is no fixed list to offer, so the staffing panel's free-text entry is the whole
# surface and a staffing value reaches the agent frontmatter verbatim.
OPENCODE_MODEL_CANDIDATES: Final[tuple[str, ...]] = ()

# Everything the release tooling fingerprints, keyed by provider name.
# ``efforts`` is the list offered when the row's model is inherit or absent
# from ``efforts_by_model``; ``efforts_by_model`` narrows it per model where
# the harness's levels vary by model; ``presets`` are the staffing presets
# offered on the harness, cheapest first, and ``default_preset`` the one an
# untouched roster is seeded with (``service.seed_default_staffing``) — None
# leaves the seeded roster at inherit. The candidate order doubles as the
# model strength order the presets rank by (strongest first).
CATALOGS: Final[dict[str, dict[str, object]]] = {
    "claude_code": {
        "candidates": CLAUDE_CODE_MODEL_CANDIDATES,
        "aliases": CLAUDE_CODE_MODEL_ALIASES,
        "efforts": CLAUDE_CODE_EFFORT_CANDIDATES,
        "efforts_by_model": {},
        "presets": CLAUDE_CODE_STAFFING_PRESETS,
        "default_preset": "balanced",
    },
    "codex": {
        "candidates": CODEX_MODEL_CANDIDATES,
        "aliases": {},
        "efforts": CODEX_EFFORT_CANDIDATES,
        "efforts_by_model": CODEX_MODEL_EFFORTS,
        "presets": CODEX_STAFFING_PRESETS,
        "default_preset": "balanced",
    },
    "opencode": {
        "candidates": OPENCODE_MODEL_CANDIDATES,
        "aliases": {},
        "efforts": (),
        "efforts_by_model": {},
        "presets": (),
        "default_preset": None,
    },
}
