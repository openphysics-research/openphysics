"""User-global Codex config (`~/.codex/config.toml`) edits OpenPhysics owns.

Codex resolves a project root by walking ``cwd`` up to the first directory
containing a ``project_root_markers`` entry (default ``[".git"]``,
``config/src/project_root_markers.rs``). When a **subdirectory** of an
OpenPhysics project is opened as the VS Code workspace, that walk must also
stop at ``.openphysics`` so ``<root>/.codex/config.toml`` and ``<root>/AGENTS.md``
are found. ``project_root_markers`` is read only from non-project config layers
(the project's own ``.codex/config.toml`` is excluded, ``agents_md.rs:163-171`` /
``loader/mod.rs:301-318``), so the marker must live here in the user-global file
— a once-per-machine setting, not per-project init. When ``cwd`` already *is* the
project root, no marker is needed (``cwd`` is always searched).

The file is read through the Codex TOML editor's guarded read and edited
through its markers operation (:mod:`openphysics.providers.codex_toml`).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from . import codex_toml
from .codex_paths import resolve_codex_paths


# Codex's default markers are ``[".git"]``; OpenPhysics additionally needs
# ``.openphysics`` recognized. Required markers are unioned into any existing
# list (never overwriting the user's set, and never to an empty array — an
# empty ``project_root_markers`` disables root detection entirely,
# ``project_root_markers.rs:30-32``).
_REQUIRED_PROJECT_ROOT_MARKERS: tuple[str, ...] = (".git", ".openphysics")
_DEFAULT_PROJECT_ROOT_MARKERS: tuple[str, ...] = (".git",)

_config_writes: ContextVar[set[Path] | None] = ContextVar("codex_config_writes", default=None)


@contextmanager
def track_config_writes() -> Iterator[set[Path]]:
    """Collect writes to the shared config during this regeneration."""
    writes: set[Path] = set()
    token = _config_writes.set(writes)
    try:
        yield writes
    finally:
        _config_writes.reset(token)


def apply_global_config(path: Path, operation: codex_toml.BoundOperation) -> tuple[bool, str]:
    wrote, content = codex_toml.apply(path, operation)
    writes = _config_writes.get()
    if wrote and writes is not None:
        writes.add(path.absolute())
    return wrote, content


def load_project_root_markers(*, codex_home: Path | None = None) -> tuple[str, ...]:
    """Read Codex's effective non-project ``project_root_markers`` value.

    A missing key uses Codex's built-in ``[".git"]`` default. An explicitly
    empty list remains empty because Codex uses it to disable root detection.
    Invalid TOML or an invalid value is intentionally not guessed around; the
    discovery caller fails closed when this function raises: a
    :class:`~openphysics.providers.codex_toml.CodexTomlRefused` for a file the
    guarded read refuses, a ``ValueError`` for a value that is not a list of
    non-empty strings.
    """

    config_path = resolve_codex_paths(codex_home=codex_home).config_path
    parsed = codex_toml.read_toml_file(config_path)
    if parsed is None:
        return _DEFAULT_PROJECT_ROOT_MARKERS
    current = parsed.get("project_root_markers")
    if current is None:
        return _DEFAULT_PROJECT_ROOT_MARKERS
    if not isinstance(current, list) or not all(
        isinstance(marker, str) and marker for marker in current
    ):
        raise ValueError("project_root_markers must be an array of non-empty strings")
    return tuple(current)


def _desired_markers(current: Any) -> list[str] | None:
    """The markers to write over ``current``, or ``None`` when every required
    marker is already listed. The user's own markers come first, in their
    order, the empty strings among them left out."""
    if isinstance(current, list) and all(
        marker in current for marker in _REQUIRED_PROJECT_ROOT_MARKERS
    ):
        return None
    desired: list[str] = (
        [marker for marker in current if isinstance(marker, str) and marker]
        if isinstance(current, list)
        else []
    )
    for marker in _REQUIRED_PROJECT_ROOT_MARKERS:
        if marker not in desired:
            desired.append(marker)
    return desired


def project_root_markers_edit(
    *, codex_home: Path | None = None
) -> codex_toml.BoundOperation | None:
    """The markers write :func:`ensure_project_root_markers` would make, bound
    for :func:`~openphysics.providers.codex_toml.apply` and
    :func:`~openphysics.providers.codex_toml.can_apply`; ``None`` where it makes
    none: the required markers are listed, or the file is one the guarded read
    refuses, which is left alone."""
    config_path = resolve_codex_paths(codex_home=codex_home).config_path
    try:
        parsed = codex_toml.read_toml_file(config_path)
    except codex_toml.CodexTomlRefused:
        return None
    desired = _desired_markers((parsed or {}).get("project_root_markers"))
    if desired is None:
        return None
    return codex_toml.bind(codex_toml.set_project_root_markers, desired)


def ensure_project_root_markers(*, codex_home: Path | None = None) -> tuple[Path, bool]:
    """Ensure ``~/.codex/config.toml`` recognizes ``.openphysics`` (and ``.git``)
    as project-root markers.

    Read-checked and idempotent: a no-op when the markers already satisfy the
    requirement, so the global cross-project file is not rewritten on every
    compose (compose runs at startup, every phase advance, and the read-only
    ``adapters --check`` double pass). Returns ``(config_path, wrote)``,
    ``wrote`` being the editor's own answer. A file the guarded read refuses
    (one that does not parse, is not UTF-8, cannot be read or is over the size
    cap) is left untouched and is not read further. Otherwise the markers are
    written through the editor, which raises
    :class:`~openphysics.providers.codex_toml.CodexTomlRefused` for an edit it
    will not make, with the file as it stood.
    """
    config_path = resolve_codex_paths(codex_home=codex_home).config_path
    operation = project_root_markers_edit(codex_home=codex_home)
    if operation is None:
        return config_path, False
    wrote, _text = apply_global_config(config_path, operation)
    return config_path, wrote
