"""Multi-layer config cascade primitives.

Helpers for the 3-layer settings cascade — install-default → user-global →
project, deep-merged. The merge/diff/provenance primitives are pure; the
legacy-key alias is the one exception (it writes a one-line notice to stderr).
Each non-default scope stores only its *deviations* from the layer below
(sparse), which is what makes the cascade behave the way the Settings webview
needs:

- an untouched key inherits from the layer below, so "set once at user scope,
  follows you" works — a project that has not changed a key simply does not
  carry it, and the user-global value shows through;
- a setting's *provenance* is just "which scope explicitly carries this leaf";
- reset-to-inherit is "drop the leaf from this scope".

The merge mirrors the historical ``project._merge_defaults`` recursion (recurse
into dict/dict, else replace) generalized to N layers; ``deep_diff`` is its
inverse — the sparse deviation set a scope writer persists.
"""

from __future__ import annotations

import json
import sys
import threading
from collections.abc import Iterator, Mapping
from typing import Any

# Renamed ``workflow.*`` leaves, old spelling -> current spelling. A project
# written before the rename carries the old key; the alias below honors its
# value on read so a live project's settings survive the upgrade. The writers
# (``ProjectPaths._write_config_unlocked`` and the user-global writer) strip the
# old spelling, so the first write after the upgrade retires it.
LEGACY_WORKFLOW_KEY_ALIASES: dict[str, str] = {
    "autopilot": "auto_target",
    "allow_agent_flag_clearing": "auto_flag_clearing",
    "repair_mode": "flag_repair_mode",
}

# One notice per (process, layer) — the alias runs on every config read, and a
# line per read would bury the log it is meant to inform.
_ALIAS_NOTICED: set[str] = set()
_ALIAS_NOTICED_LOCK = threading.Lock()


def _notice_once(key: str, message: str) -> None:
    with _ALIAS_NOTICED_LOCK:
        if key in _ALIAS_NOTICED:
            return
        _ALIAS_NOTICED.add(key)
    try:
        sys.stderr.write(message.rstrip() + "\n")
        sys.stderr.flush()
    except Exception:
        pass


def alias_legacy_workflow_keys(layer: Mapping[str, Any] | None, origin: str) -> dict[str, Any]:
    """Return ``layer`` with the renamed ``workflow.*`` leaves under their
    current names.

    Applied to each **raw** cascade layer before the merge, never to the merged
    result: a user-global ``autopilot: true`` aliased after merging would land
    beside ``DEFAULT_CONFIG``'s ``auto_target`` rather than overriding it, and
    the user's setting would be silently lost. Within a layer the current
    spelling wins — an explicit new-named value is the later decision — and the
    old key is dropped from the returned copy either way.

    ``origin`` names the layer in the notice (a path, or the user-global
    store's label).
    """
    if not layer:
        return dict(layer or {})
    workflow = layer.get("workflow")
    if not isinstance(workflow, Mapping):
        return dict(layer)
    present = [old for old in LEGACY_WORKFLOW_KEY_ALIASES if old in workflow]
    if not present:
        return dict(layer)
    updated = dict(workflow)
    honored: list[str] = []
    for old in present:
        new = LEGACY_WORKFLOW_KEY_ALIASES[old]
        value = updated.pop(old)
        if new not in updated:
            updated[new] = value
            honored.append(f"workflow.{old} -> workflow.{new}")
    if honored:
        _notice_once(
            origin,
            f"[openphysics config] {origin}: honoring renamed setting(s) "
            + ", ".join(sorted(honored))
            + "; the old name is dropped on the next settings write.",
        )
    return {**layer, "workflow": updated}


def strip_legacy_workflow_keys(layer: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return ``layer`` without the retired ``workflow.*`` spellings.

    The read-side alias hands callers the current names, but a sparse layer
    written back out could still carry an old key that entered by another path.
    Both scope writers strip on persist, so the first write after the upgrade
    retires the old spelling from disk.
    """
    if not layer:
        return dict(layer or {})
    workflow = layer.get("workflow")
    if not isinstance(workflow, Mapping):
        return dict(layer)
    if not any(old in workflow for old in LEGACY_WORKFLOW_KEY_ALIASES):
        return dict(layer)
    cleaned = {k: v for k, v in workflow.items() if k not in LEGACY_WORKFLOW_KEY_ALIASES}
    return {**layer, "workflow": cleaned}


def _clone(value: Any) -> Any:
    """A JSON-deep copy, so a merged/diffed result never aliases a source
    layer's mutable lists or dicts (``DEFAULT_CONFIG`` in particular)."""
    return json.loads(json.dumps(value))


def deep_merge_layers(*layers: Mapping[str, Any]) -> dict[str, Any]:
    """Deep-merge ``layers`` left-to-right; later layers win.

    Nested dicts merge recursively; lists and scalars replace wholesale. A
    ``None`` layer is treated as empty. The result shares no mutable structure
    with any input layer.
    """
    merged: dict[str, Any] = {}

    def merge_into(target: dict[str, Any], source: Mapping[str, Any]) -> None:
        for key, value in source.items():
            if isinstance(value, Mapping) and isinstance(target.get(key), dict):
                merge_into(target[key], value)
            else:
                target[key] = _clone(value)

    for layer in layers:
        if layer:
            merge_into(merged, layer)
    return merged


def deep_diff(full: Mapping[str, Any], base: Mapping[str, Any]) -> dict[str, Any]:
    """The sparse deviation of ``full`` from ``base``.

    Returns only the keys whose value differs from ``base`` — for nested dicts,
    only the differing sub-keys; a key absent from ``base`` is included whole.
    For json-like data whose key structure is a superset of ``base`` (the config
    case, where every layer shares the ``DEFAULT_CONFIG`` schema), this is the
    inverse of the merge: ``deep_merge_layers(base, deep_diff(full, base))`` ==
    ``full``.
    """
    out: dict[str, Any] = {}
    for key, value in full.items():
        if key not in base:
            out[key] = _clone(value)
            continue
        base_value = base[key]
        if isinstance(value, Mapping) and isinstance(base_value, Mapping):
            sub = deep_diff(value, base_value)
            if sub:
                out[key] = sub
        elif value != base_value:
            out[key] = _clone(value)
    return out


def iter_leaf_paths(config: Mapping[str, Any], prefix: str = "") -> Iterator[str]:
    """Yield a dotted path for every non-dict leaf (lists and scalars are
    leaves; nested dicts recurse)."""
    for key, value in config.items():
        path = f"{prefix}{key}"
        if isinstance(value, Mapping):
            yield from iter_leaf_paths(value, prefix=f"{path}.")
        else:
            yield path


def _carries_leaf(layer: Mapping[str, Any], path: str) -> bool:
    """Whether a sparse ``layer`` explicitly carries the leaf at dotted
    ``path``. The terminal node must itself be a leaf (not a dict), so a layer
    that only partially overrides a nested block does not claim its siblings."""
    cursor: Any = layer
    for part in path.split("."):
        if not isinstance(cursor, Mapping) or part not in cursor:
            return False
        cursor = cursor[part]
    return not isinstance(cursor, Mapping)


def config_provenance(
    default: Mapping[str, Any],
    user: Mapping[str, Any],
    project: Mapping[str, Any],
) -> dict[str, str]:
    """Per-leaf provenance: the topmost scope that explicitly carries each leaf.

    ``user`` and ``project`` are sparse (deviations only), so "present" means
    "set at this scope". Leaves are enumerated over the merged effective config.
    """
    effective = deep_merge_layers(default, user, project)
    provenance: dict[str, str] = {}
    for path in iter_leaf_paths(effective):
        if _carries_leaf(project, path):
            provenance[path] = "project"
        elif _carries_leaf(user, path):
            provenance[path] = "user"
        else:
            provenance[path] = "default"
    return provenance


def resolve_with_provenance(
    default: Mapping[str, Any],
    user: Mapping[str, Any],
    project: Mapping[str, Any],
) -> dict[str, Any]:
    """Return the Settings-webview read payload: the effective merged config, the
    three raw layers (so the UI can show the override stack), and per-leaf
    provenance. ``user``/``project`` are the sparse scope dicts."""
    return {
        "effective": deep_merge_layers(default, user, project),
        "layers": {
            "default": _clone(dict(default)),
            "user": _clone(dict(user)),
            "project": _clone(dict(project)),
        },
        "provenance": config_provenance(default, user, project),
    }
