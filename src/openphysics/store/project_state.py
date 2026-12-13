"""Table owner for `project_state_values`, `project_state_revisions`, and
`version_transitions`.

A configuration write moves the ``settings`` and ``staffing`` revisions where
it changed the file and the roster, so the daemon's change-detection sees it
and a write that changes nothing moves nothing; project-state init seeds both
tables.
The key/value side stores wizard / dashboard / system inputs that don't
fit cleanly in `config.json` (the predicate composer reads from
here). `version_transitions` is the project's version lineage: an
append-only record of every (backend, frontend) pair that has opened it,
whose newest row is also the last-seen pair the next opener compares
against."""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Callable, Collection, Mapping, NamedTuple, Sequence

from ..common import Actor, staff_member_roles, utc_now
from ..errors import StagedEditRefused, ValidationError
from ..vocab import PROJECT_STATE_SOURCE, PROVIDER
from ._internal import (
    REVISION_KEYS,
    STAGED_SETTINGS_CHANGED,
    _count_settings_move,
    new_uid,
    staged_edit_token,
    staged_value_text,
)


_ALLOWED_STATE_SOURCES = frozenset(PROJECT_STATE_SOURCE.members)


def _nullable_positive_int(dotted: str, value: Any) -> Any:
    """A positive integer, or ``None`` meaning "no bound".

    The generic branch below types a path against its install default, which for
    the CAS timeouts is an int — so it would refuse the very ``null`` that
    removes the bound. This is that path's own validator rather than a loosening
    of the generic int branch, which every other int-defaulted knob relies on to
    refuse ``null``.
    """
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{dotted} expects an integer or null (no bound).")
    if value < 1:
        raise ValidationError(f"{dotted} must be at least 1, or null for no bound.")
    return value


def _count_or_no_limit(dotted: str, value: Any) -> Any:
    """An integer that is not negative, or ``-1`` meaning "no limit".

    The generic branch below refuses every negative for a path whose install
    default is an int; ``-1`` is the one negative this path takes.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{dotted} expects an integer.")
    if value < -1:
        raise ValidationError(f"{dotted} must be >= 0, or -1 for no limit.")
    return value


# Config dotted path -> the validator a scoped patch runs for it: a wizard
# validator field name (validators.py), so the path validates exactly as the
# wizard / typed setters do, or a callable for a path the wizard has no field
# for. Everything else falls through to the type/enum check in
# `_validate_config_value`.
_VALIDATED_CONFIG_PATHS: dict[str, str | Callable[[str, Any], Any]] = {
    "provider": "provider",
    "research_question": "research_question",
    "conventions": "conventions",
    "workflow.make_plan_if_none_present": "make_plan_if_none_present",
    "workflow.knowledge_source_strictness": "knowledge_source_strictness",
    "workflow.max_rounds": "max_rounds",
    "workflow.verdict_threshold": "verdict_threshold",
    "workflow.review_threshold": "review_threshold",
    "capabilities.mathematica.timeout_seconds": _nullable_positive_int,
    "capabilities.maple.timeout_seconds": _nullable_positive_int,
    "capabilities.literature.citation_result_limit": _count_or_no_limit,
}


def _split_config_path(path: Any) -> list[str]:
    parts = [segment for segment in str(path or "").split(".") if segment]
    if not parts:
        raise ValidationError("config path must be a non-empty dotted string.")
    return parts


def _config_default_at(default: Mapping[str, Any], parts: list[str]) -> tuple[bool, Any]:
    cursor: Any = default
    for segment in parts:
        if not isinstance(cursor, Mapping) or segment not in cursor:
            return False, None
        cursor = cursor[segment]
    return True, cursor


def _is_config_group(default_value: Any) -> bool:
    """Whether a path whose install default is ``default_value`` is a group of
    settings: its default is a mapping with keys. ``search_weights`` and
    ``staff_memory`` default to an empty mapping and are single values."""
    return isinstance(default_value, Mapping) and bool(default_value)


class ConfigSetting(NamedTuple):
    """One setting of a config write.

    ``path`` is the normalized dotted path, or, for a key of a mapping that
    normalizes to no path segment, the parent's path and the key as written.
    ``exists`` says whether the install defaults hold the path; ``default`` is
    the default there when they do.
    """

    path: str
    value: Any
    exists: bool
    default: Any


def _config_write_settings(path: Any, value: Any) -> list[ConfigSetting]:
    """The settings a write of ``value`` to ``path`` writes, in the mapping's order.

    A group (:func:`_is_config_group`) written with a non-empty mapping is taken
    apart key by key, and again where a key is itself a group; a setting the
    mapping does not name keeps its value. Each joined path is normalized as a
    written path is, so a key that holds a dot names the path it normalizes to.
    A key that normalizes to no segment names no setting: its entry does not
    exist and nothing under it is taken. Where one mapping names a setting
    twice, the later value holds. Anything else is one setting: the written
    path itself, so a group written with an empty mapping or with a value that
    is no mapping reaches the validator as that group's own value.

    Only a group of the defaults is descended, so the depth is the defaults'.
    Raises for an empty ``path`` as :func:`_split_config_path` does.
    """
    from ..project import DEFAULT_CONFIG

    settings: dict[str, ConfigSetting] = {}

    def take(parts: list[str], written: Any) -> None:
        dotted = ".".join(parts)
        exists, default_value = _config_default_at(DEFAULT_CONFIG, parts)
        if exists and _is_config_group(default_value) and isinstance(written, Mapping) and written:
            for key, child in written.items():
                key_parts = [segment for segment in str(key).split(".") if segment]
                if not key_parts:
                    raw = f"{dotted}.{key}"
                    settings[raw] = ConfigSetting(raw, child, False, None)
                    continue
                take([*parts, *key_parts], child)
            return
        settings[dotted] = ConfigSetting(dotted, written, exists, default_value)

    take(_split_config_path(path), value)
    return list(settings.values())


class ConfigReset(NamedTuple):
    """One setting a reset clears: its dotted path, the value in force before
    the reset, and the value in force after it."""

    path: str
    before: Any
    after: Any


def _config_reset_settings(paths: Any, path: Any, scope: str) -> list[ConfigReset]:
    """The settings a reset of ``path`` at ``scope`` clears, in the layer's order.

    A reset clears the path at the scope, a group with every key under it. A
    path that is no group is one setting, whatever the layer holds there. A
    group's settings are what the scope's layer holds under it, taken apart as a
    write is (:func:`_config_write_settings`), keys the defaults do not hold
    among them; a group the layer holds nothing under clears none.

    ``paths`` is the project's ``ProjectPaths``. Reads the layers and writes
    nothing. Raises for an unknown scope or an empty ``path`` as the reset does.
    """
    from .. import global_config
    from ..config_cascade import deep_merge_layers
    from ..project import DEFAULT_CONFIG

    if scope not in ("project", "user"):
        raise ValidationError("scope must be 'user' or 'project'.")
    parts = _split_config_path(path)
    dotted = ".".join(parts)
    user = global_config.load_global_config()
    project = paths._read_project_overrides()
    before = deep_merge_layers(DEFAULT_CONFIG, user, project)
    if scope == "project":
        layer = project
        after = deep_merge_layers(DEFAULT_CONFIG, user)
    else:
        layer = user
        remaining = deep_merge_layers(user)
        _nested_delete(remaining, parts)
        after = deep_merge_layers(DEFAULT_CONFIG, remaining, project)
    exists, default_value = _config_default_at(DEFAULT_CONFIG, parts)
    if exists and _is_config_group(default_value):
        held, value = _config_default_at(layer, parts)
        names = (
            [setting.path for setting in _config_write_settings(dotted, value)]
            if held
            else []
        )
    else:
        names = [dotted]
    return [
        ConfigReset(
            name,
            _nested_get_or_none(before, name.split(".")),
            _nested_get_or_none(after, name.split(".")),
        )
        for name in names
    ]


def _name_config_refusal(path: str, message: str) -> str:
    """``message`` as a line that names ``path`` once: unchanged where it already
    names the path, prefixed with it where it does not."""
    return message if path in message else f"{path}: {message}"


def _nested_get(source: Mapping[str, Any], parts: list[str]) -> Any:
    cursor: Any = source
    for segment in parts:
        cursor = cursor[segment]
    return cursor


def merge_config_values(base: Mapping[str, Any], patch: Mapping[str, Any]) -> dict[str, Any]:
    """``base`` with ``patch`` merged in: a key ``patch`` names overwrites, except
    that a mapping merges key-wise into a staged mapping, recursively. Scalars
    and lists replace. The pending config edit's accumulation rule."""
    merged: dict[str, Any] = dict(base)
    for key, value in patch.items():
        current = merged.get(key)
        if isinstance(value, Mapping) and isinstance(current, Mapping):
            merged[key] = merge_config_values(current, value)
        else:
            merged[key] = value
    return merged


def _config_value_snapshot(value: Any) -> str | None:
    """Render a config value for a ``change_log`` ``old_value``/``new_value``.

    Scalars stringify; lists and dicts serialize as canonical JSON (sorted keys)
    so two renders of the same value compare equal. ``None`` stays ``None`` — the
    column is nullable and an absent value is not the string ``"None"``.
    """
    if value is None:
        return None
    if isinstance(value, (str, int, float, bool)):
        return str(value)
    return json.dumps(value, sort_keys=True)


def _pending_config_edit_of(value: Any) -> dict[str, Any] | None:
    """The staged settings edit a stored value holds, with its ``edit_token``,
    or ``None`` where it holds none."""
    if not isinstance(value, Mapping):
        return None
    fields = value.get("fields")
    if not isinstance(fields, Mapping) or not fields:
        return None
    return {**value, "edit_token": staged_edit_token(fields)}


# The change-log operation for a config write, by the cascade layer it landed
# in. Project writes keep the plain ``update`` name every reader already uses;
# the user-global layer gets its own so the two are separable. They must be:
# ``change_log`` is per-project while the user layer is one file shared by every
# project, so a user-scope row happens to be here only because this project's
# daemon served the write — it says nothing about *this* project's settings.
_CONFIG_UPDATE_OPERATION = "update"
_CONFIG_UPDATE_USER_SCOPE_OPERATION = "update_user_scope"


def _user_config_bytes() -> bytes | None:
    """The user-global config file's bytes, or ``None`` where it cannot be read:
    what a write at the user scope compares to tell whether it changed the
    layer. A file that is not there is an empty layer, read as the bytes the
    user-global writer gives one, so a write that leaves the layer empty
    changes nothing though it creates the file."""
    from .. import global_config

    try:
        return global_config.global_config_path().read_bytes()
    except FileNotFoundError:
        return (json.dumps({}, indent=2, sort_keys=True) + "\n").encode("utf-8")
    except OSError:
        return None


def _config_write_operation(scope: str) -> str:
    return (
        _CONFIG_UPDATE_OPERATION
        if scope == "project"
        else _CONFIG_UPDATE_USER_SCOPE_OPERATION
    )


#: How many compute-timeout timestamps one capability's record keeps. The record
#: answers "did calls time out since the ceiling was last set", so it needs a
#: recent window rather than a history; the cap keeps a runaway loop from growing
#: the row without bound.
COMPUTE_TIMEOUT_HISTORY = 20


def compute_timeout_state_key(capability_id: str) -> str:
    """``project_state_values`` key holding one capability's recent compute
    timeouts.

    Compute runs in the MCP process and the poke is derived in the daemon, so
    the two share only SQLite — the same seam the license verdict crosses.
    """
    return f"compute_timeouts.{capability_id}"


#: ``project_state_values`` key holding the path of the package snapshot a
#: project-environment rebuild wrote, while that rebuild is unfinished.
#:
#: Durable rather than in-process precisely because the failure it reports is a
#: daemon that stopped mid-rebuild: the environment it left behind resolves,
#: runs, and reads as ready while being empty, so nothing else in the envelope
#: would ever mention it. Cleared on a clean finish.
VENV_REBUILD_SNAPSHOT_KEY = "venv_rebuild_snapshot"


#: ``project_state_values`` key holding the graph viewer's frozen fold state
#: (strands, lanes, leans) as an opaque blob the webview owns the schema of. The
#: `presentation_state` unit family publishes it verbatim.
GRAPH_FOLD_STATE_KEY = "extension.graph_fold_state"


def _nested_get_or_none(source: Mapping[str, Any], parts: list[str]) -> Any:
    """``_nested_get`` that answers ``None`` for an absent path.

    A sparse cascade layer legitimately lacks a key (inheritance is represented
    by absence), so the audit read of a pre-write value must not raise.
    """
    try:
        return _nested_get(source, parts)
    except (KeyError, TypeError):
        return None


def _nested_set(target: dict[str, Any], parts: list[str], value: Any) -> None:
    cursor = target
    for segment in parts[:-1]:
        nxt = cursor.get(segment)
        if not isinstance(nxt, dict):
            nxt = {}
            cursor[segment] = nxt
        cursor = nxt
    cursor[parts[-1]] = value


def _nested_delete(target: dict[str, Any], parts: list[str]) -> None:
    stack: list[tuple[dict[str, Any], str]] = []
    cursor: Any = target
    for segment in parts[:-1]:
        if not isinstance(cursor, dict) or segment not in cursor:
            return
        stack.append((cursor, segment))
        cursor = cursor[segment]
    if isinstance(cursor, dict):
        cursor.pop(parts[-1], None)
    for parent, key in reversed(stack):
        child = parent.get(key)
        if isinstance(child, dict) and not child:
            del parent[key]


# Whole-map paths with a dedicated setter of their own. The roster's setters run
# `_validate_main_staffing`, which this generic path has no equivalent for (a
# bare write accepts a roster with no Orchestrator on any main), so the roster
# is refused on every surface that writes or clears a path, and no caller —
# agent tool, HTTP route, or a future one — can reach the unvalidated write by
# any spelling of the path. The refusal names both roster writers: members
# added, replaced or removed go to one, a member patch to the other.
_STRUCTURED_PATHS_REQUIRING_DEDICATED_SETTER: dict[str, str] = {
    # The roster's writers a refusal names.
    "staff": (
        "POST /settings/staff to add, change or remove members, or a member "
        "patch for a model or an effort"
    ),
}

# Leaves the daemon keeps for itself. Refused here rather than in the service so
# the refusal binds every write surface — the agent's `setting.set_config` and
# the human `POST /settings/patch` alike — and the daemon reaches the value
# through its own setter.
_DAEMON_OWNED_PATHS: dict[str, str] = {
    "capability_host_screened": (
        "Only first-run setup can write the capability screen stamp."
    ),
    "staff_memory": (
        "The per-harness staffing memory is written by the daemon when the "
        "provider changes; it is not a setting."
    ),
    # The bootstrap stop condition, not an ordinary knob: it gates the
    # once-only Finish-Setup effects (git workspace, paper auto-registration)
    # and the bootstrap-scoped surfaces. Finishing bootstrap is the user's act.
    "wizard_active": (
        "Bootstrap ends when the user presses Finish Setup, not by an agent "
        "write."
    ),
    # The daemon writes the once-only seeding guard in the same commit as the
    # default roster, or stamps the project when it first sees a customized roster.
    "staff_seeded_preset": (
        "The seeding guard is written by the daemon when it seeds the "
        "roster; it is not a setting."
    ),
    # The harness is switched, never patched. `update_provider_setting` is the
    # daemon's own way in and does not pass through here, so `POST
    # /settings/provider` and the CLI that posts to it keep working.
    "provider": (
        "Changing the harness is a switch, not a settings write — it retires "
        "the outgoing harness's artifacts, configures the incoming one, "
        "restores its staffing, and composes. Use POST /settings/provider."
    ),
}


def _refuse_structured_root(dotted: str) -> None:
    """Raise when ``dotted`` is a structured root with its own setter.

    The reset and every write call this for the roster
    (:data:`_STRUCTURED_PATHS_REQUIRING_DEDICATED_SETTER`), for the same reason
    :func:`_refuse_daemon_owned` is called: the semantic validator the roster
    needs lives in its dedicated setter, so any generic route reaching it — a
    patch, or a reset that reverts it to `DEFAULT_CONFIG` — skips it. Reset is
    not the harmless half: clearing `staff` silently discards the user's roster
    for a default one that is valid by construction, which is why nothing
    downstream notices.
    """
    setter = _STRUCTURED_PATHS_REQUIRING_DEDICATED_SETTER.get(dotted)
    if setter is not None:
        raise ValidationError(
            f"{dotted} is not writable through the generic config patch — it has "
            f"semantic validation this path cannot run. Use {setter}."
        )


def _refuse_daemon_owned(dotted: str) -> None:
    """Raise when ``dotted`` is a leaf the daemon keeps for itself.

    Every write surface calls this, which is what makes ``_DAEMON_OWNED_PATHS``
    a property of the leaf rather than of the route that happened to reach it:
    the agent's ``set_config`` and the human ``POST /settings/patch`` through
    :func:`_validate_config_value`, and ``POST /settings/reset`` — with the CLI
    ``openphysics settings reset`` that posts to it — through
    :meth:`_Store.reset_config`, which runs no value validation of its own
    because it writes no value.
    """
    daemon_owned = _DAEMON_OWNED_PATHS.get(dotted)
    if daemon_owned is not None:
        raise ValidationError(daemon_owned)


def _validate_config_value(
    dotted: str,
    default_value: Any,
    value: Any,
    *,
    daemon_owned_write: bool = False,
) -> Any:
    """``value`` checked for the one setting at ``dotted``, whose install default
    is ``default_value``; returns the value as it is stored.

    A write is taken apart (:func:`_config_write_settings`) before its settings
    are validated, so a group reaches this only with a value that names none of
    its settings: an empty mapping, refused, or a value that is no mapping,
    refused as the wrong type. A group handed a mapping of its settings is a
    caller that skipped the taking apart, and raises as a wiring bug.

    Its first test is the sharing bound on the value's nesting, so that a value
    nested deeper is answered in the bound's words whatever the setting's type.
    """
    from ..sharing.canonical import NESTING_BOUND, nesting

    if nesting(value) > NESTING_BOUND:
        # The bound's refusal at a writer, the sharing
        # library's sentence.
        raise ValidationError(f"{dotted!r} nests deeper than {NESTING_BOUND} levels")
    _refuse_structured_root(dotted)
    if daemon_owned_write:
        # The bypass is for the leaves it names and nothing else. Scoped here
        # rather than trusted at the call site, so a future caller that reaches
        # for it to write an ordinary path fails where it is written.
        if dotted not in _DAEMON_OWNED_PATHS:
            raise ValidationError(
                f"daemon_owned_write carries the daemon's own write of a leaf in "
                f"_DAEMON_OWNED_PATHS; {dotted} is not one. This is a wiring bug "
                "at the caller, not a bad value."
            )
    else:
        _refuse_daemon_owned(dotted)
    field = _VALIDATED_CONFIG_PATHS.get(dotted)
    if callable(field):
        return field(dotted, value)
    if field is not None:
        from ..wizard import validators as _validators

        try:
            return _validators._VALIDATORS[field](value)
        except _validators.ValidationIssue as issue:
            raise ValidationError(issue.message) from issue
    # Generic type compatibility against the install default at this path.
    if isinstance(default_value, bool):
        if not isinstance(value, bool):
            raise ValidationError(f"{dotted} expects a boolean.")
    elif isinstance(default_value, int):
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValidationError(f"{dotted} expects an integer.")
        if value < 0:
            raise ValidationError(f"{dotted} must be >= 0.")
    elif isinstance(default_value, float):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValidationError(f"{dotted} expects a number.")
        value = float(value)
        if value < 0:
            raise ValidationError(f"{dotted} must be >= 0.")
    elif isinstance(default_value, str):
        if not isinstance(value, str):
            raise ValidationError(f"{dotted} expects a string.")
    elif isinstance(default_value, list):
        if not isinstance(value, list):
            raise ValidationError(f"{dotted} expects a list.")
    elif isinstance(default_value, dict):
        if not isinstance(value, dict):
            raise ValidationError(f"{dotted} expects an object.")
        if _is_config_group(default_value):
            if value:
                raise TypeError(
                    f"{dotted} is a group of settings and was handed a mapping of "
                    "them: take the write apart with _config_write_settings before "
                    "validating it."
                )
            raise ValidationError(f"{dotted} is a group of settings; the value names none.")
    elif default_value is None:
        if value is not None and not isinstance(value, str):
            raise ValidationError(f"{dotted} expects a string or null.")
    return value


def _validate_workflow_flag(name: str, enabled: Any) -> Any:
    """``enabled`` checked for the boolean setting ``workflow.<name>`` by
    :func:`_validate_config_value`, as a patch of that setting is checked."""
    from ..project import DEFAULT_CONFIG

    return _validate_config_value(
        f"workflow.{name}", DEFAULT_CONFIG["workflow"][name], enabled
    )


# The staffing member patch: a mapping keyed by member role-set key ("--"-joined
# roles) over these fields. Pure roster manipulation, so it lives beside the
# roster writer rather than in the service that decides who may send one.
STAFF_PATCH_FIELDS: frozenset[str] = frozenset({"model", "effort"})


def apply_staff_patch(
    roster: list[Any], patch: Mapping[str, Any], *, subagents_only: bool = False,
) -> list[Any]:
    """The roster with ``patch`` applied — members matched by role set."""
    updates = {
        frozenset(str(key).split("--") if key else ()): dict(fields)
        for key, fields in patch.items()
        if isinstance(fields, Mapping)
    }
    patched: list[Any] = []
    for entry in roster:
        if isinstance(entry, Mapping):
            fields = (
                updates.get(frozenset(staff_member_roles(entry)))
                if not subagents_only or entry.get("slot") == "subagent" else None
            )
            if fields:
                entry = {**entry, **{
                    name: fields[name]
                    for name in STAFF_PATCH_FIELDS
                    if name in fields
                }}
            else:
                entry = dict(entry)
        patched.append(entry)
    return patched


class _ProjectStateMixin:
    """project_state_values + project_state_revisions writers/readers + config-backed setting bumpers."""

    def get_project_state_revision_snapshot(self) -> dict[str, dict[str, Any]]:
        self._require_initialized()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT revision_key, revision, updated_at, updated_by
                FROM project_state_revisions
                ORDER BY revision_key ASC
                """
            ).fetchall()
        return {
            row["revision_key"]: {
                "revision": row["revision"],
                "updated_at": row["updated_at"],
                "updated_by": row["updated_by"],
            }
            for row in rows
        }

    def set_loop_request(self, target_id: str, request: dict | None) -> None:
        key = f"loop_dispatch.{target_id}"
        with self._write_transaction() as conn:
            saved = self.get_state_value(key, conn=conn) or {}
            expired = set(saved.pop(":expired", []))
            current = dict(request or {})
            kept = {r["id"] for r in current.values()}
            expired.update(r["id"] for r in saved.values() if r["id"] not in kept)
            if expired:
                current[":expired"] = sorted(expired)
            self._write_state_value_in_conn(conn, key, current)
            self._bump_revision_in_conn(conn, "briefs", actor="system")

    def loop_request_targets(self) -> list[str]:
        prefix = "loop_dispatch."
        with self._connect() as conn:
            return [r[0][len(prefix):] for r in conn.execute(
                "SELECT key FROM project_state_values WHERE key GLOB ? "
                "AND EXISTS (SELECT 1 FROM json_each(value_json) WHERE key != ':expired')",
                (prefix + "*",),
            )]

    def _delete_loop_requests_in_conn(self, conn: sqlite3.Connection, target_id: str) -> None:
        """Drop the target's requests, allowances and expired IDs with its row."""
        conn.execute("DELETE FROM project_state_values WHERE key = ?", (f"loop_dispatch.{target_id}",))

    def get_state_value(
        self, key: str, *, conn: sqlite3.Connection | None = None
    ) -> Any | None:
        """One state value, or None; on ``conn``'s snapshot when handed one."""
        self._require_initialized()
        with self._reading(conn) as reading:
            row = reading.execute(
                "SELECT value_json FROM project_state_values WHERE key = ?",
                (key,),
            ).fetchone()
        if row is None:
            return None
        return json.loads(row["value_json"])

    def _write_state_value_in_conn(
        self,
        conn: sqlite3.Connection,
        key: str,
        value: Any,
        *,
        source: str = "system",
    ) -> None:
        """The ``project_state_values`` upsert, on a caller-owned transaction.

        Lets a writer put a state row and its ``change_log`` rows in one
        transaction; :meth:`set_state_value` is the standalone form.
        """
        if source not in _ALLOWED_STATE_SOURCES:
            raise ValidationError(
                f"source must be one of {sorted(_ALLOWED_STATE_SOURCES)}."
            )
        conn.execute(
            """
            INSERT INTO project_state_values (key, value_json, source, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value_json = excluded.value_json,
                source = excluded.source,
                updated_at = excluded.updated_at
            """,
            (key, json.dumps(value, sort_keys=True), source, utc_now()),
        )

    def _delete_state_value_in_conn(self, conn: sqlite3.Connection, key: str) -> None:
        conn.execute("DELETE FROM project_state_values WHERE key = ?", (key,))

    def set_state_value(self, key: str, value: Any, *, source: str = "system") -> None:
        """Write one state value. The graph fold state, which the
        `presentation_state` family publishes, is refused where it nests
        deeper than the sharing bound."""
        self._require_initialized()
        if key == GRAPH_FOLD_STATE_KEY:
            from ..sharing.canonical import NESTING_BOUND, nesting

            if nesting(value) > NESTING_BOUND:
                # The bound's refusal at a writer, the
                # sharing library's sentence.
                raise ValidationError(
                    f"{'graph_fold_state'!r} nests deeper than {NESTING_BOUND} levels"
                )
        if source not in _ALLOWED_STATE_SOURCES:
            raise ValidationError(
                f"source must be one of {sorted(_ALLOWED_STATE_SOURCES)}."
            )
        now = utc_now()
        payload = json.dumps(value, sort_keys=True)
        with self._write_transaction() as conn:
            previous = self._stored_state_json(conn, key)
            conn.execute(
                """
                INSERT INTO project_state_values (key, value_json, source, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    source = excluded.source,
                    updated_at = excluded.updated_at
                """,
                (key, payload, source, now),
            )
            self._bump_published_state_value(conn, key, previous, payload)

    @staticmethod
    def _stored_state_json(conn: sqlite3.Connection, key: str) -> str | None:
        row = conn.execute(
            "SELECT value_json FROM project_state_values WHERE key = ?", (key,)
        ).fetchone()
        return None if row is None else str(row["value_json"])

    def _bump_published_state_value(
        self, conn: sqlite3.Connection, key: str, previous: str | None, current: str
    ) -> None:
        """Move the revision a unit family signs when a state value it publishes changed.

        The graph fold state is part of the `presentation_state` unit and the two
        import manifests hold the `imported_material` units' own fields
        (sharing.md §"Preview validity"). Every other state value is local.
        """
        revision = {
            GRAPH_FOLD_STATE_KEY: "presentation",
            self._ONBOARDED_FILES_KEY: "literature",
            self._ONBOARDED_TRANSCRIPTS_KEY: "literature",
        }.get(key)
        if revision is not None and previous != current:
            self._bump_revision_in_conn(conn, revision, actor="human")

    def record_compute_timeout(
        self, capability_id: str, *, at: str | None = None
    ) -> None:
        """Append one compute timeout to ``capability_id``'s recent-timeout row.

        Read-modify-write inside one transaction, so two kernels timing out at
        once cannot lose each other's entry. The list is trimmed to
        :data:`COMPUTE_TIMEOUT_HISTORY`, newest last.
        """
        self._require_initialized()
        key = compute_timeout_state_key(capability_id)
        now = at or utc_now()
        with self._write_transaction() as conn:
            row = conn.execute(
                "SELECT value_json FROM project_state_values WHERE key = ?",
                (key,),
            ).fetchone()
            stamps: list[str] = []
            if row is not None:
                try:
                    stored = json.loads(row["value_json"])
                except (TypeError, ValueError):
                    stored = None
                if isinstance(stored, list):
                    stamps = [str(item) for item in stored]
            stamps.append(now)
            self._write_state_value_in_conn(
                conn, key, stamps[-COMPUTE_TIMEOUT_HISTORY:], source="system"
            )

    def record_venv_rebuild_snapshot(self, path: str | None) -> None:
        """Record — or, with ``path`` ``None``, clear — the package snapshot an
        unfinished project-environment rebuild left behind."""
        self.set_state_value(
            VENV_REBUILD_SNAPSHOT_KEY, str(path) if path is not None else None
        )

    def venv_rebuild_snapshot(self) -> str | None:
        """The recorded snapshot path of an unfinished rebuild, or ``None``."""
        stored = self.get_state_value(VENV_REBUILD_SNAPSHOT_KEY)
        return str(stored) if isinstance(stored, str) and stored else None

    def get_compute_timeouts(self, capability_id: str) -> list[str]:
        """``capability_id``'s recent compute-timeout timestamps, oldest first."""
        stored = self.get_state_value(compute_timeout_state_key(capability_id))
        if not isinstance(stored, list):
            return []
        return [str(item) for item in stored]

    def latest_config_write_at(self, dotted: str) -> str | None:
        """When ``dotted`` was last written, in either cascade layer.

        The acknowledgement half of the compute-timeout poke: the user setting
        the ceiling is what retires the timeouts recorded before it.
        """
        self._require_initialized()
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT MAX(created_at) AS created_at FROM change_log
                WHERE target_kind = 'config' AND target_id = ?
                  AND operation IN (?, ?)
                """,
                (
                    dotted,
                    _CONFIG_UPDATE_OPERATION,
                    _CONFIG_UPDATE_USER_SCOPE_OPERATION,
                ),
            ).fetchone()
        return row["created_at"] if row is not None else None

    def list_state_values(self) -> dict[str, dict[str, Any]]:
        self._require_initialized()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT key, value_json, source, updated_at FROM project_state_values ORDER BY key ASC"
            ).fetchall()
        return {
            row["key"]: {
                "value": json.loads(row["value_json"]),
                "source": row["source"],
                "updated_at": row["updated_at"],
            }
            for row in rows
        }

    # ---- Version lineage ------------------------------------------------

    def record_version_transition(
        self, *, backend_version: str, frontend_version: str | None
    ) -> dict[str, Any] | None:
        """Append a row when the observed version pair differs from the recorded one.

        Returns the appended row, or ``None`` when the pair is unchanged.
        A ``frontend_version`` of ``None`` reads as *unobserved*, not "no
        frontend": it never counts as a frontend move and never displaces the
        last frontend version the table has seen, so a bare-CLI daemon start
        between two extension-spawned ones is not two transitions.
        """
        self._require_initialized()
        backend_version = self._require_text("backend_version", backend_version)
        # Read and append under one write transaction: the comparison is only
        # exactly-once if no other opener can land a row between them.
        with self._write_transaction() as conn:
            recorded = conn.execute(
                """
                SELECT
                    (SELECT backend_version FROM version_transitions
                     ORDER BY id DESC LIMIT 1) AS backend_version,
                    (SELECT frontend_version FROM version_transitions
                     WHERE frontend_version IS NOT NULL
                     ORDER BY id DESC LIMIT 1) AS frontend_version
                """
            ).fetchone()
            previous_backend = recorded["backend_version"]
            previous_frontend = recorded["frontend_version"]
            if previous_backend is None:
                changed = "initial"
            else:
                backend_moved = backend_version != previous_backend
                frontend_moved = (
                    frontend_version is not None
                    and frontend_version != previous_frontend
                )
                if not backend_moved and not frontend_moved:
                    return None
                if backend_moved and frontend_moved:
                    changed = "both"
                else:
                    changed = "backend" if backend_moved else "frontend"
            recorded_at = utc_now()
            conn.execute(
                """
                INSERT INTO version_transitions (
                    backend_version, frontend_version,
                    previous_backend_version, previous_frontend_version,
                    changed, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    backend_version,
                    frontend_version,
                    previous_backend,
                    previous_frontend,
                    changed,
                    recorded_at,
                ),
            )
        return {
            "backend_version": backend_version,
            "frontend_version": frontend_version,
            "previous_backend_version": previous_backend,
            "previous_frontend_version": previous_frontend,
            "changed": changed,
            "recorded_at": recorded_at,
        }

    def list_version_transitions(self) -> list[dict[str, Any]]:
        """Every recorded version observation for this project, oldest first."""
        self._require_initialized()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT backend_version, frontend_version,
                       previous_backend_version, previous_frontend_version,
                       changed, recorded_at
                FROM version_transitions
                ORDER BY id ASC
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def update_provider_setting(
        self, provider: str, *, prepare: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        if provider not in frozenset(PROVIDER.members):
            raise ValidationError(
                f"provider must be one of {sorted(PROVIDER.members)}."
            )
        def update(config: dict[str, Any]) -> dict[str, Any]:
            if prepare is not None:
                prepare(config)
            config["provider"] = provider
            return config

        return self.update_config(update)

    def update_staff_memory(
        self, provider: str, entries: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Record ``provider``'s subagent roster in ``staff_memory``.

        ``entries`` is keyed by member role-set key over ``model`` / ``effort``
        — the snapshot a provider switch takes of the harness it is leaving.
        Like every configuration write, it moves the ``settings`` revision
        where it changed the file (:meth:`update_config`).
        """
        def update(config: dict[str, Any]) -> dict[str, Any]:
            memory = dict(config.get("staff_memory") or {})
            memory[str(provider)] = {
                str(key): {
                    "model": fields.get("model"),
                    "effort": fields.get("effort"),
                }
                for key, fields in entries.items()
                if isinstance(fields, Mapping)
            }
            config["staff_memory"] = memory
            return config

        return self.update_config(update)

    def update_staff_roster(
        self,
        mutator: Callable[[list[Any]], list[Any]],
        *,
        validate: Callable[[list[Any]], None] | None = None,
        seed_preset: str | None = None,
    ) -> dict[str, Any]:
        """Read-modify-write the roster under the config lock.

        The single roster write path. ``mutator`` receives the roster as it
        stands inside the lock and returns the one to persist, so a writer that
        changes one member's field never carries a stale copy of the others —
        the read a caller would otherwise do outside the lock is where a second
        edit's window opens. ``validate`` runs on the result, still inside the
        lock: it raises to abort, and nothing is written. The write moves the
        ``settings`` and ``staffing`` revisions where it changed the file and
        the roster (:meth:`update_config`), so a roster written as it stood
        moves neither. A default seed also stamps its preset in this write,
        provided the roster is still untouched and unseeded.
        """
        def update(config: dict[str, Any]) -> dict[str, Any]:
            roster = list(config.get("staff") or [])
            if seed_preset is not None:
                from ..providers.staffing_presets import roster_is_untouched

                if config.get("staff_seeded_preset") is not None:
                    return config
                if not roster_is_untouched(roster):
                    config["staff_seeded_preset"] = "custom"
                    return config
                config["staff_seeded_preset"] = seed_preset
            roster = mutator(roster)
            if validate is not None:
                validate(roster)
            config["staff"] = roster
            # Strip the legacy role-keyed block on every save; the daemon ignores
            # it but leaving it on disk creates ambiguity in audits.
            config.pop("staffing", None)
            return config

        return self.update_config(update)

    def update_staff_setting(self, staff: list[Any]) -> dict[str, Any]:
        return self.update_staff_roster(lambda _roster: list(staff))

    def update_flag_repair_mode(self, enabled: Any = None) -> dict[str, Any]:
        """Write ``workflow.flag_repair_mode``. ``enabled`` is judged by the settings
        validator the patch asks for the same setting, before anything is
        written; one that is no boolean, or none, is refused."""
        checked = _validate_workflow_flag("flag_repair_mode", enabled)

        def update(config: dict[str, Any]) -> dict[str, Any]:
            config.setdefault("workflow", {})
            config["workflow"]["flag_repair_mode"] = checked
            return config

        return self.update_config(update)

    def update_agent_flag_clearing(self, enabled: Any = None) -> dict[str, Any]:
        """Write ``workflow.auto_flag_clearing``. ``enabled`` is judged by the settings
        validator the patch asks for the same setting, before anything is
        written; one that is no boolean, or none, is refused."""
        checked = _validate_workflow_flag("auto_flag_clearing", enabled)

        def update(config: dict[str, Any]) -> dict[str, Any]:
            config.setdefault("workflow", {})
            config["workflow"]["auto_flag_clearing"] = checked
            return config

        return self.update_config(update)

    def update_labels_locked(self, enabled: Any = None) -> dict[str, Any]:
        """Write ``workflow.labels_locked``. ``enabled`` is judged by the settings
        validator the patch asks for the same setting, before anything is
        written; one that is no boolean, or none, is refused."""
        checked = _validate_workflow_flag("labels_locked", enabled)

        def update(config: dict[str, Any]) -> dict[str, Any]:
            config.setdefault("workflow", {})
            config["workflow"]["labels_locked"] = checked
            return config

        return self.update_config(update)

    def update_user_config(
        self,
        update: Callable[[dict[str, Any]], dict[str, Any]],
        *,
        actor: Actor = "human",
    ) -> None:
        """Change the user-global config layer through ``update`` in one
        config write transaction, and move ``settings`` where the layer
        changed (:func:`_user_config_bytes`), with ``actor``.

        ``update`` receives the layer as it stands and returns the one to
        write. The user-scope write of a patch and of a reset passes here, and
        so does the integration consent an initialization records on a project
        that has its database.
        """
        from .. import global_config

        with self._config_write_transaction() as conn:
            written = _user_config_bytes()
            global_config.save_global_config(update(global_config.load_global_config()))
            if _user_config_bytes() != written:
                self._move_config_revisions(conn, ["settings"], actor=actor)

    def patch_config(
        self,
        path: str,
        value: Any,
        scope: str = "project",
        *,
        actor: Actor = "human",
        daemon_owned_write: bool = False,
    ) -> dict[str, Any]:
        """Write scoped config after validating each setting the write names
        against the config schema (reusing the wizard per-field validators where
        they apply, otherwise a type/enum check) and route the write to the chosen
        cascade layer: ``project`` -> the project ``config.json``, ``user`` -> the
        user-global store. The ``settings`` revision moves where the write
        changed the layer it wrote, the project file or the user-global file,
        so ``settings_changed`` fires for either scope; return the resolved
        (full effective) config.

        The store's one writer of a setting. A mapping written to a group of
        settings is the writing of its settings (:func:`_config_write_settings`):
        each is validated as it is when written alone, and where one fails the
        write raises one error naming each failing setting, a line each, and
        writes nothing. Otherwise every setting lands in one write of the file,
        with one audit row each under the setting's own path, a setting written
        again at its value among them, and at most one move of the revision.
        A single setting written alone fails with its own message.

        Appends a ``target_kind='config'`` ``change_log`` row per setting
        recording the before/after, so a settings mutation is auditable like a
        graph or target one. ``actor`` attributes it; this method applies
        unconditionally for every actor — the agent-write staging policy lives in
        the service (``BackendService.set_config``), mirroring how the target gate
        sits in ``service.target_update`` rather than in the store writer.

        ``daemon_owned_write`` is how the daemon writes one of the leaves it
        owns (``_DAEMON_OWNED_PATHS``) through this route, for the bookkeeping
        the route carries. Neither write surface passes it, which is what makes
        the refusal hold on both of them.

        The config write (a file, under ``FileLock``) and the audit rows (SQLite)
        are separate stores, so they are not one transaction. The write lands
        first: a failure to log leaves the value applied but unaudited, which is
        the safe direction — the reverse would audit a change that never happened.
        """
        if scope not in ("project", "user"):
            raise ValidationError("scope must be 'user' or 'project'.")
        settings = _config_write_settings(path, value)
        alone = len(settings) == 1 and settings[0].path == ".".join(
            _split_config_path(path)
        )
        return self._patch_config_settings(
            settings, scope=scope, actor=actor,
            daemon_owned=lambda _: daemon_owned_write, alone=alone,
        )

    def record_capability_host_screen(self, absent: list[str]) -> None:
        stamp = "capability_host_screened"
        settings = _config_write_settings(stamp, True)
        for cap in absent:
            settings.extend(_config_write_settings(f"capabilities.{cap}.enabled", False))
        self._patch_config_settings(
            settings, scope="project", actor="system", daemon_owned=lambda path: path == stamp,
            alone=False,
        )

    def _patch_config_settings(
        self, settings: list[ConfigSetting], *, scope: str, actor: Actor,
        daemon_owned: Callable[[str], bool], alone: bool,
    ) -> dict[str, Any]:
        from ..config_cascade import deep_diff, deep_merge_layers
        from ..project import DEFAULT_CONFIG

        writes: list[tuple[list[str], str, Any]] = []
        refusals: list[str] = []
        for setting in settings:
            try:
                if not setting.exists:
                    raise ValidationError(f"unknown config path: {setting.path!r}.")
                checked = _validate_config_value(
                    setting.path,
                    setting.default,
                    setting.value,
                    daemon_owned_write=daemon_owned(setting.path),
                )
            except ValidationError as exc:
                if alone:
                    raise
                refusals.append(_name_config_refusal(setting.path, str(exc)))
                continue
            writes.append((setting.path.split("."), setting.path, checked))
        if refusals:
            raise ValidationError("\n".join(refusals))
        with self._config_write_transaction() as conn:
            current = self.load_config()
            befores = [_nested_get_or_none(current, parts) for parts, _, _ in writes]
            if scope == "project":
                def update(config: dict[str, Any]) -> dict[str, Any]:
                    for parts, _dotted, checked in writes:
                        _nested_set(config, parts, checked)
                    return config

                self.update_config(update, actor=actor)
            else:
                def update_user(overrides: dict[str, Any]) -> dict[str, Any]:
                    for parts, _dotted, checked in writes:
                        _nested_set(overrides, parts, checked)
                    # Keep the user layer sparse: drop anything equal to the install default.
                    return deep_diff(deep_merge_layers(DEFAULT_CONFIG, overrides), DEFAULT_CONFIG)

                self.update_user_config(update_user, actor=actor)
            operation = _config_write_operation(scope)
            for (_parts, dotted, checked), before in zip(writes, befores):
                self._log_config_change(
                    conn,
                    path=dotted,
                    operation=operation,
                    actor=actor,
                    old_value=_config_value_snapshot(before),
                    new_value=_config_value_snapshot(checked),
                )
            result = self.load_config()
        return result

    def reset_config(
        self, path: str, scope: str = "project", *, actor: Actor = "human"
    ) -> dict[str, Any]:
        """Clear a path's override at ``scope`` so it inherits from the layer
        below (the Settings reset/inherit behavior), a group with every key under
        it. Moves the ``settings`` revision where the reset changed the layer it
        cleared, the project file or the user-global file; returns the resolved
        config.

        Logs an ``update`` row whose ``new_value`` is the inherited value the path
        falls back to — a reset is a value change like any other from an auditor's
        point of view, and recording the landing value keeps the log replayable
        without the reader re-deriving the cascade. A group's reset logs a row for
        each setting it cleared at the scope (:func:`_config_reset_settings`),
        under the setting's own path, which is where the agent-edit staging gate
        looks for the user's decision.

        A leaf the daemon owns is refused here too. Clearing an override is a
        write: it moves the value, and it moves it with none of the sequence the
        leaf's own setter carries — resetting ``provider`` would put the project
        on another harness without retiring the outgoing one's artifacts,
        configuring the incoming one, restoring its staffing or composing. This
        route runs no value validation, because it writes no value, so the
        refusal is made here rather than inherited from
        :func:`_validate_config_value`.

        The clear (a file, under ``FileLock``) and the audit rows (SQLite) are
        not one transaction. The clear lands first: a failure logging the rows
        leaves the path cleared, no row of the reset logged and the revision
        where it was, as :meth:`patch_config` leaves a write.
        """
        from .. import global_config
        from ..config_cascade import deep_merge_layers
        from ..project import DEFAULT_CONFIG

        if scope not in ("project", "user"):
            raise ValidationError("scope must be 'user' or 'project'.")
        parts = _split_config_path(path)
        dotted = ".".join(parts)
        exists, _ = _config_default_at(DEFAULT_CONFIG, parts)
        if not exists:
            raise ValidationError(f"unknown config path: {dotted!r}.")
        _refuse_structured_root(dotted)
        _refuse_daemon_owned(dotted)
        with self._config_write_transaction() as conn:
            current = self.load_config()
            cleared = [
                setting.path for setting in _config_reset_settings(self.paths, dotted, scope)
            ]
            if scope == "project":
                below = deep_merge_layers(DEFAULT_CONFIG, global_config.load_global_config())
                inherited = _nested_get(below, parts)

                def update(config: dict[str, Any]) -> dict[str, Any]:
                    _nested_set(config, parts, inherited)
                    return config

                self.update_config(update, actor=actor)
            else:
                def clear_user(overrides: dict[str, Any]) -> dict[str, Any]:
                    _nested_delete(overrides, parts)
                    return overrides

                self.update_user_config(clear_user, actor=actor)
            landed = self.load_config()
            for name in cleared:
                setting_parts = name.split(".")
                self._log_config_change(
                    conn,
                    path=name,
                    operation=_config_write_operation(scope),
                    actor=actor,
                    old_value=_config_value_snapshot(_nested_get_or_none(current, setting_parts)),
                    new_value=_config_value_snapshot(_nested_get_or_none(landed, setting_parts)),
                )
            result = self.load_config()
        return result

    # ---- Agent config-edit gate + pending edit -------------------------
    #
    # The read-only classifier and the stager, mirroring the target
    # precedent (``store.target_update_gate`` / ``stage_target_pending_edit``,
    # which ``store.target_update`` runs inside its own transaction when
    # ``service.target_update`` asks it to gate). The store holds no actor
    # policy: it answers "would this stage?" and stages when told, while the
    # service decides.

    _PENDING_CONFIG_EDIT_KEY = "project.pending_config_edit"

    def config_update_gate(self, path: str) -> str:
        """``"stage"`` when ``path`` has already been decided, else ``"apply"``.

        A leaf nobody has spoken for is "empty" in the creation-vs-edit sense, so
        an agent write is creation and applies. Once it has been decided, an
        agent write is an edit and gates.

        Two signals, either of which gates, because neither sees the whole set:

        - **A project-scope override.** ``_write_config_unlocked`` persists only
          deviations from the layer below, so presence in the sparse project
          layer means the value was deliberately set here — by the user or by an
          earlier agent write.
        - **A human project-scope config write in the change log.** The override
          set cannot see a value the user deliberately set *equal to its
          default*: the sparse diff drops it, leaving a real decision
          indistinguishable from an untouched knob. The log is exact where the
          layer is a proxy — it records the act, not its residue — and it also
          holds a human ``reset`` to the inherited value, which is the same
          decision stated the other way.

        Both signals describe the **project** layer, which is the one an agent
        write lands in. A user-global decision is not consulted: it is a
        different layer, and the per-project log could only see the ones this
        project's daemon happened to serve.

        The log read is one lookup on ``idx_changelog_target`` per gated path,
        against a dict lookup; the gated path is about to be written to a file
        either way.
        """
        self._require_initialized()
        parts = _split_config_path(path)
        dotted = ".".join(parts)
        overrides = self.paths._read_project_overrides()
        cursor: Any = overrides
        for segment in parts:
            if not isinstance(cursor, Mapping) or segment not in cursor:
                break
            cursor = cursor[segment]
        else:
            return "stage"
        return "stage" if self._human_has_written_config_path(dotted) else "apply"

    def _human_has_written_config_path(self, dotted: str) -> bool:
        """Whether the change log records a human project-scope write to ``dotted``.

        Project-scope ``update`` rows only: they are the writes that landed a
        value in this project's layer (``patch_config`` and ``reset_config``,
        including the ``patch_config`` calls an accepted agent proposal runs as
        the user). A staging row is the agent's proposal and an accept/reject row
        is a disposition of one, so neither is the user speaking for the knob;
        a user-scope row belongs to a layer this gate does not govern.
        """
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM change_log
                WHERE target_kind = 'config'
                  AND target_id = ?
                  AND operation = ?
                  AND actor = 'human'
                LIMIT 1
                """,
                (dotted, _CONFIG_UPDATE_OPERATION),
            ).fetchone()
        return row is not None

    def stage_config_edit(
        self, fields: Mapping[str, Any], *, actor: Actor = "agent"
    ) -> dict[str, Any]:
        """Stage a ``{dotted_path: value}`` patch for the user to accept.

        One pending edit per project. A later staging merges into it: the
        paths it names overwrite their staged values, paths it does not name
        stay staged, and a mapping value merges key-wise into a staged mapping
        (recursively — so a partial patch such as the staffing patch, keyed by
        member then field, accumulates across calls instead of replacing).
        (A target's pending edit replaces whole — it is one proposal about one
        target; a config edit is a set of independent paths, and an agent's
        second proposal must not silently discard its first.) The read of the
        staged edit happens inside the write transaction, so two concurrent
        stagings cannot each merge onto the same stale base. Values are stored
        as supplied — they are re-validated by ``patch_config`` on accept, so a
        value that becomes invalid in the meantime fails there rather than
        being applied blindly.
        """
        self._require_initialized()
        if not fields:
            raise ValidationError("A pending config edit must carry at least one path.")
        now = utc_now()
        with self._write_transaction() as conn:
            row = conn.execute(
                "SELECT value_json FROM project_state_values WHERE key = ?",
                (self._PENDING_CONFIG_EDIT_KEY,),
            ).fetchone()
            existing = json.loads(row[0]) if row is not None else None
            staged = (existing or {}).get("fields") if isinstance(existing, dict) else None
            merged = merge_config_values(staged if isinstance(staged, dict) else {}, fields)
            payload = {
                "fields": merged,
                "proposed_at": now,
                "actor": actor,
            }
            self._write_state_value_in_conn(
                conn, self._PENDING_CONFIG_EDIT_KEY, payload, source="system"
            )
            for path, value in fields.items():
                self._log_config_change(
                    conn,
                    path=path,
                    operation="stage_config_edit",
                    actor=actor,
                    new_value=_config_value_snapshot(value),
                    created_at=now,
                )
            self._bump_revision_in_conn(conn, "settings", actor=actor)
        return payload

    def get_pending_config_edit(self) -> dict[str, Any] | None:
        """The staged patch with its ``edit_token``, or ``None`` when nothing
        is pending. The token is derived here from the staged ``fields`` and
        stored nowhere."""
        self._require_initialized()
        value = self.get_state_value(self._PENDING_CONFIG_EDIT_KEY)
        return _pending_config_edit_of(value)

    def clear_pending_config_edit(
        self,
        *,
        accepted: bool,
        actor: Actor = "human",
        applied: Mapping[str, Any] | None = None,
        edit_token: str | None = None,
        paths: Collection[str] | None = None,
    ) -> dict[str, Any] | None:
        """Clear the staged patch, or part of it, after an accept or a reject,
        logging the disposition, and return what was staged when it took
        effect, or ``None`` where nothing was staged, which leaves nothing to
        do.

        **Clearing does not apply anything** — the accept applies each field
        through ``patch_config`` first and calls this afterwards with the
        fields it applied, so a failed apply leaves the staged edit intact and
        re-acceptable. That ordering is forced by config living in a file while
        this row lives in SQLite: the two cannot share a transaction, so the
        durable value is written before the record of it is dropped.

        The staged edit is read again inside this write's transaction. An
        accept clears it whole where it is still the edit ``applied`` is; where
        it was staged again while the accept applied, only the paths whose
        staged value is the one applied leave it, each logged as accepted, and
        every other path stays staged with the ``proposed_at`` and ``actor``
        the later staging gave it. "The one applied" is told by the values'
        canonical text, as the token is. A reject that names ``edit_token``
        clears only the edit that token names: where the edit was staged again
        since, it raises :class:`StagedEditRefused` and clears nothing. A
        reject that names none clears whatever is staged.

        A reject that names ``paths`` clears only the staged paths among
        them; every other path stays staged with the edit's ``proposed_at``
        and ``actor``, and where none of them is staged it clears nothing. An
        accept names what it clears through ``applied``, so ``paths`` with
        ``accepted`` raises :class:`ValidationError`, as does a bare string
        for ``paths``.
        """
        if paths is not None:
            if accepted:
                raise ValidationError(
                    "An accept names the paths it clears through applied, not paths."
                )
            if isinstance(paths, str):
                raise ValidationError("paths must be a collection of paths, not one string.")
            paths = frozenset(paths)
        self._require_initialized()
        now = utc_now()
        operation = "accept_config_edit" if accepted else "reject_config_edit"
        with self._write_transaction(expected=(StagedEditRefused,)) as conn:
            row = conn.execute(
                "SELECT value_json FROM project_state_values WHERE key = ?",
                (self._PENDING_CONFIG_EDIT_KEY,),
            ).fetchone()
            pending = _pending_config_edit_of(json.loads(row[0]) if row is not None else None)
            if pending is None:
                return None
            staged = dict(pending["fields"])
            if accepted and applied is not None:
                if staged_edit_token(applied) == pending["edit_token"]:
                    cleared = staged
                else:
                    cleared = {
                        path: value
                        for path, value in staged.items()
                        if path in applied
                        and staged_value_text(value) == staged_value_text(applied[path])
                    }
            else:
                if edit_token is not None and edit_token != pending["edit_token"]:
                    raise StagedEditRefused(STAGED_SETTINGS_CHANGED)
                if paths is None:
                    cleared = staged
                else:
                    cleared = {path: value for path, value in staged.items() if path in paths}
            if not cleared:
                # Every path the accept applied was staged again with another
                # value, or none of the paths the reject names is staged:
                # nothing this call settles is staged any more.
                return pending
            remaining = {path: value for path, value in staged.items() if path not in cleared}
            if remaining:
                kept = {key: value for key, value in pending.items() if key != "edit_token"}
                kept["fields"] = remaining
                self._write_state_value_in_conn(
                    conn, self._PENDING_CONFIG_EDIT_KEY, kept, source="system"
                )
            else:
                self._write_state_value_in_conn(
                    conn, self._PENDING_CONFIG_EDIT_KEY, {"fields": {}}, source="system"
                )
            for path, value in cleared.items():
                # Legacy staged text can contain surrogates. Escape these in
                # the audit row so discarding an invalid edit can still commit.
                snapshot = _config_value_snapshot(value)
                self._log_config_change(
                    conn,
                    path=path.encode("utf-8", "backslashreplace").decode("utf-8"),
                    operation=operation,
                    actor=actor,
                    old_value=(
                        snapshot.encode("utf-8", "backslashreplace").decode("utf-8")
                        if snapshot is not None else None
                    ),
                    created_at=now,
                )
            self._bump_revision_in_conn(conn, "settings", actor=actor)
        return pending


    def update_workflow_settings(self, **fields: Any) -> dict[str, Any]:
        """Persist workflow settings:
        ``max_rounds``, ``verdict_threshold``, ``review_threshold``,
        ``make_plan_if_none_present``,
        and ``knowledge_source_strictness`` — all under ``workflow``. Each field
        is validated by the same per-key validator the wizard uses so dashboard
        writes and wizard writes share one validation surface
        (``wizard/validators.py``). Moves the ``settings`` revision where the
        write changed the file, so the SSE generator emits ``settings_changed``. (The split-AO / joint-AO choice is
        not a workflow setting — it is a staffing edit via
        ``set_assistant_orchestrator``.)

        ``plan_granularity``, ``parallelism_budget``, and
        ``workflow_modules`` are reserved by the contract for later
        phases (no consumer or ``DEFAULT_CONFIG`` slot at v0.1) and are
        rejected until the predicate consumer ships.
        """
        from ..wizard import validators as _validators

        accepted = {
            "max_rounds",
            "verdict_threshold",
            "review_threshold",
            "make_plan_if_none_present",
            "knowledge_source_strictness",
        }
        unknown = set(fields) - accepted
        if unknown:
            raise ValidationError(
                f"unknown workflow settings: {sorted(unknown)} (accepted at v0.1: {sorted(accepted)})"
            )
        normalized: dict[str, Any] = {}
        for key, value in fields.items():
            validator = _validators._VALIDATORS.get(key)
            if validator is None:
                raise ValidationError(f"no validator registered for {key}")
            try:
                normalized[key] = validator(value)
            except _validators.ValidationIssue as exc:
                raise ValidationError(str(exc)) from exc
        if not normalized:
            return self.load_config()

        def update(config: dict[str, Any]) -> dict[str, Any]:
            config.setdefault("workflow", {})
            config["workflow"].update(normalized)
            return config

        return self.update_config(update)

    def update_workflow_feature_settings(self, **fields: Any) -> dict[str, Any]:
        """Persist workflow-feature toggles.

        Accepted keys:
        - ``digester.notes_enabled`` (bool)
        - ``digester.emit_prenodes`` (bool)
        - ``cartography.enabled`` (bool)
        - ``cartography.suggest_when_unclustered_count_exceeds`` (int)

        Moves the ``settings`` revision where the write changed the file.
        """
        bool_keys = {
            "digester.notes_enabled",
            "digester.emit_prenodes",
            "cartography.enabled",
        }
        int_keys = {"cartography.suggest_when_unclustered_count_exceeds"}
        accepted = bool_keys | int_keys
        unknown = set(fields) - accepted
        if unknown:
            raise ValidationError(
                f"unknown workflow-feature settings: {sorted(unknown)} (accepted: {sorted(accepted)})"
            )
        normalized: dict[str, Any] = {}
        for key, value in fields.items():
            if key in bool_keys:
                if not isinstance(value, bool):
                    raise ValidationError(f"{key} must be a boolean.")
            elif key in int_keys:
                if isinstance(value, bool) or not isinstance(value, int):
                    raise ValidationError(f"{key} must be an integer.")
                if value < 0:
                    raise ValidationError(f"{key} must be >= 0.")
            normalized[key] = value
        if not normalized:
            return self.load_config()

        def update(config: dict[str, Any]) -> dict[str, Any]:
            for key, value in normalized.items():
                section, name = key.split(".", 1)
                # `cartography.*` are capability knobs surfaced on the phase
                # card: the UI key keeps its short form, the value lives at
                # `capabilities.cartography.*` with the other capabilities.
                if section == "cartography":
                    config.setdefault("capabilities", {}).setdefault("cartography", {})[
                        name
                    ] = value
                    continue
                config.setdefault(section, {})
                config[section][name] = value
            return config

        return self.update_config(update)

    # ---- Import manifests ------------------------------------------------
    # What the user brought into the project: copied files and imported chat
    # transcripts. Step-2 field values are not here — they are written live to
    # `config.json`.

    _ONBOARDED_FILES_KEY = "wizard.onboarded_files"
    _ONBOARDED_TRANSCRIPTS_KEY = "wizard.onboarded_transcripts"

    @staticmethod
    def _mint_missing_import_ids(rows: list[dict[str, Any]]) -> bool:
        """Give every manifest row an ``import_id``; say whether one was minted.

        The id is the import's portable identity — what the `imported_material`
        unit family travels under (`sharing.md`), so it has to be stable across
        every later read of the same row. Imports written since the field
        landed carry it from the writer; a row from before it is minted here,
        once, and the caller persists the manifest so the id it published is
        the id it keeps. Every row gets one, including a transcript row whose
        import failed: the id names the manifest row, and the family decides
        which rows are units.
        """
        minted = False
        for row in rows:
            if not str(row.get("import_id") or "").strip():
                row["import_id"] = new_uid("imp")
                minted = True
        return minted

    def _manifest_value(
        self, conn: sqlite3.Connection, key: str
    ) -> list[Any]:
        """The raw list one import manifest holds, on the caller's connection."""
        row = conn.execute(
            "SELECT value_json FROM project_state_values WHERE key = ?", (key,)
        ).fetchone()
        if row is None:
            return []
        value = json.loads(row["value_json"])
        return value if isinstance(value, list) else []

    def _read_manifest(
        self, key: str, normalize: Callable[[list[Any]], list[dict[str, Any]]]
    ) -> list[dict[str, Any]]:
        """One import manifest, every row carrying its ``import_id``.

        The common path is a single read. A manifest written before the field
        existed is backfilled instead: the read is repeated inside
        ``BEGIN IMMEDIATE`` and the minted ids are written there, so two readers
        racing on such a manifest agree on the ids one of them minted rather
        than each returning its own.

        The first read takes its own connection, so it answers from before any
        open write batch. That is why the install's merge reads through
        :meth:`_merge_manifest_in_conn` instead of through this method.
        """
        self._require_initialized()
        with self._connect() as conn:
            rows = normalize(self._manifest_value(conn, key))
        if all(row.get("import_id") for row in rows):
            return rows
        with self._write_transaction() as conn:
            rows = normalize(self._manifest_value(conn, key))
            if self._mint_missing_import_ids(rows):
                self._write_state_value_in_conn(conn, key, rows, source="wizard")
        return rows

    @staticmethod
    def _normalize_onboarded_files(value: list[Any]) -> list[dict[str, Any]]:
        """The onboarded-files manifest's rows, one mapping each."""
        rows: list[dict[str, Any]] = []
        for item in value:
            if not isinstance(item, dict):
                rows.append({"path": str(item), "build_policy": "do_not_build"})
                continue
            normalized: dict[str, Any] = {
                "path": str(item.get("path") or ""),
                "build_policy": str(item.get("build_policy") or "do_not_build"),
            }
            if item.get("origin") is not None:
                normalized["origin"] = str(item["origin"])
            if str(item.get("import_id") or "").strip():
                normalized["import_id"] = str(item["import_id"]).strip()
            rows.append(normalized)
        return rows

    @staticmethod
    def _normalize_onboarded_transcripts(value: list[Any]) -> list[dict[str, Any]]:
        """The onboarded-transcripts manifest's rows, one mapping each."""
        return [dict(item) for item in value if isinstance(item, dict)]

    def get_onboarded_files(self) -> list[dict[str, Any]]:
        """``{import_id, path, build_policy}`` entries copied into the import folder.

        ``import_id`` is the row's born-with portable identity; ``path`` is
        project-relative; ``build_policy`` is the user's per-item stance
        (``buildable`` | ``do_not_build``). Written by the import path and read
        by the wizard state surface and the Literature panel. A row is rebuilt
        from those keys plus the machine-local ``origin``, so any other key it
        carries is dropped. Empty when the user has imported nothing.
        """
        return self._read_manifest(
            self._ONBOARDED_FILES_KEY, self._normalize_onboarded_files
        )

    def set_onboarded_files(self, entries: list[dict[str, Any]]) -> None:
        """Record the onboarded-files manifest.

        A changed manifest bumps `literature`, the revision a sharing preview
        signs for the `imported_material` units whose fields it holds.
        """
        self._require_initialized()
        payload = json.dumps(list(entries), sort_keys=True)
        with self._write_transaction() as conn:
            previous = self._stored_state_json(conn, self._ONBOARDED_FILES_KEY)
            conn.execute(
                """
                INSERT INTO project_state_values (key, value_json, source, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    source = excluded.source,
                    updated_at = excluded.updated_at
                """,
                (self._ONBOARDED_FILES_KEY, payload, "wizard", utc_now()),
            )
            self._bump_published_state_value(
                conn, self._ONBOARDED_FILES_KEY, previous, payload
            )

    def get_onboarded_transcripts(self) -> list[dict[str, Any]]:
        """The imported-transcripts manifest, cumulative across imports.

        One entry per submitted share link:
        ``{import_id, share_url, source, title, status, dir?, transcript?,
        raw?, error?}`` with ``status`` one of
        ``imported | failed | unsupported`` and ``import_id`` the row's
        born-with portable identity. Read by the wizard state surface and the
        Literature panel; empty when the user submitted no links.
        """
        return self._read_manifest(
            self._ONBOARDED_TRANSCRIPTS_KEY, self._normalize_onboarded_transcripts
        )

    def ensure_import_ids(self) -> None:
        """Mint the ``import_id`` of every import-manifest row still without one.

        The one-time backfill both manifest reads carry, on its own: a sharing
        capture runs it before it opens its read transaction, which writes
        nothing, and then reads the manifests on that transaction's connection.
        """
        self.get_onboarded_files()
        self.get_onboarded_transcripts()

    def onboarded_files_in_conn(
        self, conn: sqlite3.Connection
    ) -> list[dict[str, Any]]:
        """The onboarded-files manifest on the caller's connection, as it stands.

        Nothing is minted: a row still without an ``import_id`` comes back
        without one. :meth:`ensure_import_ids` is what backfills it.
        """
        return self._normalize_onboarded_files(
            self._manifest_value(conn, self._ONBOARDED_FILES_KEY)
        )

    def onboarded_transcripts_in_conn(
        self, conn: sqlite3.Connection
    ) -> list[dict[str, Any]]:
        """The imported-transcripts manifest on the caller's connection, as it stands.

        Nothing is minted, as :meth:`onboarded_files_in_conn`.
        """
        return self._normalize_onboarded_transcripts(
            self._manifest_value(conn, self._ONBOARDED_TRANSCRIPTS_KEY)
        )

    def set_onboarded_transcripts(self, entries: list[dict[str, Any]]) -> None:
        """Record the imported-transcripts manifest; a change bumps `literature`."""
        self._require_initialized()
        payload = json.dumps(list(entries), sort_keys=True)
        with self._write_transaction() as conn:
            previous = self._stored_state_json(conn, self._ONBOARDED_TRANSCRIPTS_KEY)
            conn.execute(
                """
                INSERT INTO project_state_values (key, value_json, source, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    source = excluded.source,
                    updated_at = excluded.updated_at
                """,
                (self._ONBOARDED_TRANSCRIPTS_KEY, payload, "wizard", utc_now()),
            )
            self._bump_published_state_value(
                conn, self._ONBOARDED_TRANSCRIPTS_KEY, previous, payload
            )

    # ---- Shared-state install helpers ------------------------------------
    # The bulk helpers the sharing install and a materialization dispatch to
    # for the families this module's tables carry (`sharing.md` §"Bulk helpers
    # and their order", step 15). Raw SQL for another owner's table stays in
    # that owner: the layout and the ack-set are written through their owners'
    # connection-scoped helpers so all three parts of one unit land in one
    # transaction.

    def apply_shared_presentation_states(
        self, rows: Sequence[Mapping[str, Any]]
    ) -> None:
        """Install the `presentation_state` family: layout, fold state, dismissals.

        The family is one unit per project, so ``rows`` carries at most one.
        ``layout`` names each node by uid and ``dismissed_attention`` each
        retired inbox item by id; ``graph_fold_state`` is stored verbatim, the
        webview owning its schema. Absent keys leave their part of the workspace
        alone — the family is a selection over workspace state, not a
        replacement of it.
        """
        if not rows:
            return
        self._require_initialized()
        with self._write_transaction() as conn:
            for row in rows:
                self._apply_shared_node_layout_in_conn(
                    conn, row.get("layout") or ()
                )
                self._apply_shared_attention_acks_in_conn(
                    conn, row.get("dismissed_attention") or ()
                )
                if row.get("graph_fold_state") is not None:
                    self._write_state_value_in_conn(
                        conn,
                        GRAPH_FOLD_STATE_KEY,
                        row["graph_fold_state"],
                        source="extension",
                    )

    def apply_shared_imported_materials(
        self, rows: Sequence[Mapping[str, Any]]
    ) -> None:
        """Install the `imported_material` family's manifest rows.

        Each row is one published import in the family's own field shape: a
        ``copy`` unit joins `wizard.onboarded_files` and a ``share`` unit joins
        `wizard.onboarded_transcripts`, keyed by ``import_id`` so a repeated
        install updates the row it wrote rather than adding a second one. The
        import root's files are staged by the install's file phase; this is the
        manifest side, and it rebuilds the parts that do not travel — the
        per-row ``status``, and the ``transcript`` / ``raw`` paths inside the
        root. A row this workspace holds keeps its machine-local source, which
        no unit carries: a copy's ``origin``, a share's ``input_url``.
        """
        copies = [row for row in rows if str(row.get("source")) == "copy"]
        shares = [row for row in rows if str(row.get("source")) == "share"]
        if not copies and not shares:
            return
        self._require_initialized()
        # The merge reads the manifest on the write transaction's own connection:
        # a read on a second connection would see the snapshot from before this
        # install began, so the rows it merged into would be the pre-install ones.
        with self._write_transaction() as conn:
            if copies:
                self._merge_manifest_in_conn(
                    conn,
                    self._ONBOARDED_FILES_KEY,
                    self._normalize_onboarded_files,
                    [self._onboarded_file_row(row) for row in copies],
                    local_keys=("origin",),
                )
            if shares:
                self._merge_manifest_in_conn(
                    conn,
                    self._ONBOARDED_TRANSCRIPTS_KEY,
                    self._normalize_onboarded_transcripts,
                    [self._onboarded_transcript_row(row) for row in shares],
                    local_keys=("input_url",),
                )

    def delete_shared_imported_materials(self, import_ids: Sequence[str]) -> None:
        """Drop the import manifest rows a sharing install's result drops.

        One `imported_material` unit per row of either manifest, by its
        `import_id`; the import root's files are removed by the install's file
        phase (sharing.md §"Bulk helpers and their order").
        """
        ids = {str(import_id) for import_id in import_ids}
        if not ids:
            return
        self._require_initialized()
        with self._write_transaction() as conn:
            for key, normalize in (
                (self._ONBOARDED_FILES_KEY, self._normalize_onboarded_files),
                (self._ONBOARDED_TRANSCRIPTS_KEY, self._normalize_onboarded_transcripts),
            ):
                current = normalize(self._manifest_value(conn, key))
                kept = [row for row in current if str(row.get("import_id")) not in ids]
                if len(kept) != len(current):
                    self._write_state_value_in_conn(conn, key, kept, source="wizard")

    def bump_revisions(self, keys: Sequence[str], *, actor: str = "system") -> None:
        """Bump each named revision, inside the caller's transaction where one is open.

        A service that writes several owners' rows in one `atomic_write_batch` —
        a sharing install above all — moves the revisions of the domains it
        touched with those rows, so every reader of a revision sees the new
        state (sharing.md §"Installing Pull and Move Base").
        """
        names = sorted({str(key) for key in keys})
        unknown = [key for key in names if key not in REVISION_KEYS]
        if unknown:
            raise ValidationError(f"unknown revision keys: {unknown}")
        if not names:
            return
        with self._write_transaction() as conn:
            for key in names:
                self._bump_revision_in_conn(conn, key, actor=actor)

    def _merge_manifest_in_conn(
        self,
        conn: sqlite3.Connection,
        key: str,
        normalize: Callable[[list[Any]], list[dict[str, Any]]],
        incoming: list[dict[str, Any]],
        *,
        local_keys: Sequence[str],
    ) -> None:
        """Merge published rows into one import manifest by ``import_id``.

        A local row still without an id is minted one here, in the same write, so
        the merge has a key for every row it keeps.
        """
        current = normalize(self._manifest_value(conn, key))
        self._mint_missing_import_ids(current)
        self._write_state_value_in_conn(
            conn,
            key,
            self._merged_manifest(current, incoming, local_keys=local_keys),
            source="wizard",
        )

    @staticmethod
    def _merged_manifest(
        current: list[dict[str, Any]],
        incoming: list[dict[str, Any]],
        *,
        local_keys: Sequence[str],
    ) -> list[dict[str, Any]]:
        """``current`` with ``incoming`` merged in by ``import_id``.

        An id already present is replaced in place, so the manifest keeps the
        order the user's own imports gave it; a new id appends. The replaced
        row's ``local_keys`` carry over: the published fields are the unit's,
        and the machine-local ones this workspace's.
        """
        merged = list(current)
        positions = {
            str(row.get("import_id")): index
            for index, row in enumerate(merged)
            if row.get("import_id")
        }
        for row in incoming:
            index = positions.get(str(row["import_id"]))
            if index is None:
                positions[str(row["import_id"])] = len(merged)
                merged.append(row)
            else:
                held = merged[index]
                merged[index] = {
                    **row,
                    **{name: held[name] for name in local_keys if name in held},
                }
        return merged

    @staticmethod
    def _onboarded_file_row(unit: Mapping[str, Any]) -> dict[str, Any]:
        """One published ``copy`` unit as a `wizard.onboarded_files` row."""
        return {
            "import_id": str(unit["import_id"]),
            "path": str(unit["root"]),
            "build_policy": str(unit.get("build_policy") or "do_not_build"),
        }

    @staticmethod
    def _onboarded_transcript_row(unit: Mapping[str, Any]) -> dict[str, Any]:
        """One published ``share`` unit as a `wizard.onboarded_transcripts` row.

        ``status`` is ``imported`` by construction — a row that failed or named
        an unsupported source has no directory and is not published — and the
        two file paths are derived from the root rather than carried.
        """
        root = str(unit["root"])
        row: dict[str, Any] = {
            "import_id": str(unit["import_id"]),
            "build_policy": str(unit.get("build_policy") or "do_not_build"),
            "status": "imported",
            "dir": root,
            "transcript": f"{root}/transcript.md",
            "raw": f"{root}/raw.json",
        }
        if unit.get("share_url"):
            row["share_url"] = str(unit["share_url"])
        if unit.get("share_source"):
            row["source"] = str(unit["share_source"])
        if unit.get("title") is not None:
            row["title"] = unit["title"]
        return row

    def get_revision(self, key: str) -> int:
        """Return the persisted revision counter for ``key`` (0 if unseen, or if the
        project database does not exist yet).

        The DB-existence guard — rather than ``_require_initialized`` — matters in
        authoring mode, where the install repo is "initialized" by marker presence
        but has no research ``graph.db``: every research revision is naturally 0
        there, so revision reads (the SSE loop, the compositor's input snapshot)
        must return 0 instead of raising.
        """
        if not self.paths.db_path.exists():
            return 0
        with self._connect() as conn:
            row = conn.execute(
                "SELECT revision FROM project_state_revisions WHERE revision_key = ?",
                (key,),
            ).fetchone()
        return int(row["revision"]) if row is not None else 0

    def get_revision_snapshot(self) -> dict[str, int]:
        """Every persisted revision counter in one read — the stored rows as a
        ``{revision_key: revision}`` mapping (absent keys simply missing; the
        caller defaults them to 0).

        One connection for the whole row set, so a per-tick poller (the SSE
        loop reads ~10 keys every 2s per client) pays one WAL-contended
        connection instead of one per key. Point-in-time consistent: all keys
        come from the same statement. Same DB-existence guard as
        :meth:`get_revision`.
        """
        if not self.paths.db_path.exists():
            return {}
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT revision_key, revision FROM project_state_revisions"
            ).fetchall()
        return {row["revision_key"]: int(row["revision"]) for row in rows}

    def _initialize_project_state(self, conn: sqlite3.Connection) -> None:
        self._initialize_project_guidance(conn)
        self._initialize_revision_rows(conn)

    def _initialize_revision_rows(self, conn: sqlite3.Connection) -> None:
        now = utc_now()
        for key in REVISION_KEYS:
            conn.execute(
                """
                INSERT OR IGNORE INTO project_state_revisions (revision_key, revision, updated_at, updated_by)
                VALUES (?, 0, ?, 'system')
                """,
                (key, now),
            )

    def bump_settings_revision(self, *, actor: str = "system") -> None:
        """Bump the ``settings`` revision row outside a config write.

        The Install action's completion signal: the capabilities report
        changed (``install_state`` / availability) with no ``config.json`` write to
        carry the bump, and the ``settings_changed`` SSE must still fire so the
        Settings panel refreshes.
        """
        with self._write_transaction() as conn:
            self._bump_revision_in_conn(conn, "settings", actor=actor)

    def _bump_revision_in_conn(
        self,
        conn: sqlite3.Connection,
        key: str,
        *,
        actor: str = "system",
        amount: int = 1,
    ) -> None:
        """Bump a project_state_revisions row inside an existing transaction.

        Used by other owner modules that need to record a revision bump
        atomically with their own writes (provider_manifests on adapter_bundle,
        project_guidance on guidance, etc.)."""
        moved = conn.execute(
            """
            UPDATE project_state_revisions
            SET revision = revision + ?, updated_at = ?, updated_by = ?
            WHERE revision_key = ?
            """,
            (amount, utc_now(), actor, key),
        ).rowcount
        # Only a statement that moved a row is a move: a database that holds no
        # revision row (a checkpoint's materialization) moves nothing.
        if key == "settings" and moved:
            for _ in range(amount):
                _count_settings_move(conn)

    def _move_config_revisions(
        self,
        conn: sqlite3.Connection,
        keys: Sequence[str],
        *,
        actor: str,
    ) -> None:
        """Move ``keys`` for a configuration write, in its transaction ``conn``.

        A database whose schema is not there yet has no revision to move: the
        move passes it over, as the store's reads of a missing table do. Every
        other database error is the write's failure.
        """
        if not keys:
            return
        try:
            for key in keys:
                self._bump_revision_in_conn(conn, key, actor=actor)
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc):
                raise
