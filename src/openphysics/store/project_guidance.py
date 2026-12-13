"""Project-guidance owner: `project_guidance`, `project_guidance_entries`, rendered mirror, config helpers."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..common import (
    AUDIENCE_TAG_PREFIX,
    MAIN_AUDIENCE,
    Actor,
    effective_workflow_flag,
    read_tag_audiences,
    utc_now,
)
from ..errors import InstallInProgressError, ValidationError
from ..render.guidance_md import render_guidance_markdown
from ..vocab import ACTOR
from ._internal import GUIDANCE_ID, GUIDANCE_RENDERED_PATH


_AUTHOR_KINDS = frozenset(ACTOR.members)


def _is_sequence(value: Any) -> bool:
    """Whether a save's part is a sequence: a list, a tuple, any other
    ``Sequence`` but text."""
    return isinstance(value, Sequence) and not isinstance(value, (str, bytes))


def _guidance_entry_name(entry_id: str | None, index: int) -> str:
    """How a refusal names an entry of a save: by its id, or by its place in
    the body where it has none."""
    # How a refusal names an entry with no id.
    return f"Entry {entry_id}" if entry_id is not None else f"The entry at index {index}"


def _file_bytes(path: Path) -> bytes | None:
    """A file's bytes, or ``None`` where it cannot be read."""
    try:
        return path.read_bytes()
    except OSError:
        return None


def _roster_text(config: Mapping[str, Any]) -> str:
    """The ``staff`` leaf as serialised text, its keys sorted: what a config
    write compares to tell whether it changed the roster."""
    return json.dumps(config.get("staff"), sort_keys=True)


def _decode_tags(value: str | None) -> Any:
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return value


def _tag_list(value: str | None) -> list[Any]:
    """A row's stored ``tags`` as the list it holds, each item as stored."""
    if not value:
        return []
    parsed = _decode_tags(value)
    return parsed if isinstance(parsed, list) else [parsed]


def _tags_differ(written: str | None, stored: str | None) -> bool:
    """Whether two stored ``tags`` values hold different lists, each read as
    the list it holds (:func:`_tag_list`), so a stored value that is no JSON
    list equals the list of its one item."""
    if written == stored:
        return False
    return _tag_list(written) != _tag_list(stored)


def _stored_or_trimmed(entry_id: str, stored: Mapping[str, Any]) -> str | None:
    """The row a save's id names: the id as given where a row is stored under
    it, else the id trimmed, and ``None`` where that is blank. A row whose id
    has white space round it, as an install writes one it is given, is named
    by its id as stored."""
    if entry_id in stored:
        return entry_id
    return entry_id.strip() or None


class _ProjectGuidanceMixin:
    """Project-guidance writes/reads + config-file load/save passthroughs."""

    def load_config(self) -> dict[str, Any]:
        return self.paths.load_config()

    def save_config(self, config: dict[str, Any]) -> None:
        try:
            with self._config_write_transaction():
                self.paths._save_config_file(config)
        except InstallInProgressError:
            raise
        except Exception as exc:
            self.logger.error(
                "store",
                "config_save_failed",
                "Failed to persist project configuration.",
                context={
                    "path": self.paths.config_path,
                    "exception_type": type(exc).__name__,
                    "exception": str(exc),
                },
            )
            raise

    def update_config(
        self,
        update: Callable[[dict[str, Any]], dict[str, Any] | None],
        *,
        actor: Actor = "human",
    ) -> dict[str, Any]:
        """Change the project's ``config.json`` through ``update`` in one config
        write transaction, and move the revisions of what the write changed.

        ``settings`` moves where the file's bytes changed, read under the
        file's lock before the write and, after it, inside the store's write
        transaction, which every configuration writer of the project holds;
        ``staffing`` where the
        roster changed, told by the ``staff`` leaf's serialised text, its keys
        sorted, taken before ``update`` runs and after it, so that a member
        edited in place moves it and a roster the file states redundantly does
        not. Each move records ``actor``. A write that changes nothing moves
        nothing.

        Given up: the revisions move after the file is written, so a revision
        write that fails leaves the file changed, as a commit that fails after
        the write already does; a write tried again after such a failure finds
        the bytes in place and moves nothing; and a write that changes nothing
        over a file a person reformatted moves ``settings`` once, as it
        rewrites the file. A database with no schema yet, which a first
        initialization that was killed leaves, is passed over by the move.
        """
        config_path = self.paths.config_path
        seen: dict[str, Any] = {}

        def observed(config: dict[str, Any]) -> dict[str, Any] | None:
            # Runs under the file's lock, before the write.
            seen["bytes"] = _file_bytes(config_path)
            seen["roster"] = _roster_text(config)
            updated = update(config)
            seen["roster_after"] = _roster_text(config if updated is None else updated)
            return updated

        try:
            with self._config_write_transaction() as conn:
                result = self.paths._update_config_file(observed)
                moved = []
                if _file_bytes(config_path) != seen["bytes"]:
                    moved.append("settings")
                if seen["roster_after"] != seen["roster"]:
                    moved.append("staffing")
                self._move_config_revisions(conn, moved, actor=actor)
                return result
        except (ValidationError, InstallInProgressError):
            # A refusal raised by the caller's own closure — the roster
            # validator runs inside the lock — is the write declining to
            # happen, not the file failing to take it.
            raise
        except Exception as exc:
            self.logger.error(
                "store",
                "config_save_failed",
                "Failed to persist project configuration.",
                context={
                    "path": self.paths.config_path,
                    "exception_type": type(exc).__name__,
                    "exception": str(exc),
                },
            )
            raise

    def _initialize_project_guidance(self, conn) -> None:
        """Seed the singleton project_guidance row inside an existing transaction."""
        conn.execute(
            """
            INSERT OR IGNORE INTO project_guidance (guidance_id, rendered_path, updated_at, updated_by)
            VALUES (?, ?, ?, 'system')
            """,
            (GUIDANCE_ID, GUIDANCE_RENDERED_PATH, utc_now()),
        )

    def render_project_guidance(self) -> Path:
        """Render the enabled entries to the guidance file, written only where
        its bytes differ from the rendering (a missing file is written)."""
        self._require_initialized()
        with self._connect() as conn:
            entries = conn.execute(
                """
                SELECT title, content
                FROM project_guidance_entries
                WHERE enabled = 1
                ORDER BY ordering ASC, created_at ASC, id ASC
                """
            ).fetchall()

        markdown = render_guidance_markdown(
            [(row["title"], row["content"]) for row in entries]
        )
        encoded = markdown.encode("utf-8")
        path = self.paths.project_guidance_path
        try:
            unchanged = path.read_bytes() == encoded
        except OSError:
            unchanged = False
        if not unchanged:
            self.paths.generated_dir.mkdir(parents=True, exist_ok=True)
            path.write_bytes(encoded)
        return path

    def get_project_guidance(self) -> dict[str, Any]:
        self._require_initialized()
        with self._connect() as conn:
            guidance = conn.execute(
                "SELECT guidance_id, rendered_path, updated_at, updated_by FROM project_guidance WHERE guidance_id = ?",
                (GUIDANCE_ID,),
            ).fetchone()
            entries = [
                self._entry_row_to_dict(row)
                for row in conn.execute(
                    """
                    SELECT id, title, content, enabled, ordering,
                           author_kind, author_role, tags, created_at, updated_at
                    FROM project_guidance_entries
                    ORDER BY ordering ASC, created_at ASC, id ASC
                    """
                ).fetchall()
            ]
        return {
            "guidance_id": guidance["guidance_id"] if guidance else GUIDANCE_ID,
            "rendered_path": guidance["rendered_path"] if guidance else GUIDANCE_RENDERED_PATH,
            "entries": entries,
        }

    def update_project_guidance(
        self,
        entries: Sequence[Mapping[str, Any]] | None = (),
        *,
        delete: Sequence[str] | None = (),
        order: Sequence[str] | None = None,
        actor: Actor = "human",
    ) -> dict[str, Any]:
        """The user's save: the entries, the deletions and the order its body names.

        ``entries`` adds or changes entries. An entry whose ``id`` a row carries
        sets the fields it carries (``title``, ``content``, ``enabled``,
        ``author_role``, ``tags``) and leaves the row's others; ``title: None``
        clears the title, and ``None`` in another field is the field left out.
        Two entries for one row apply in the body's order, and the audience
        rule judges each against the row as it stood before the call. An entry
        is new where it has no ``id`` (it needs ``content`` and is enabled
        unless it says otherwise; a collision-proof id is minted, never one
        derived from list position) or where no row carries its ``id`` (it
        needs ``content`` and ``enabled``, so an edit of an entry deleted
        meanwhile is refused rather than creating it again). A new entry goes
        to the end, in the body's order, with ``author_kind`` the one it
        supplies or ``actor``; an existing row's ``author_kind`` is write-once.

        An entry may carry ``audience`` in place of ``tags``: names, each
        ``main``, a role id, or a name one of the row's audience tags held
        before the call. The row's audience tags become those names, edited
        in place: every other tag stays where it stands, an audience tag whose
        name the list holds stays as stored, and a name the row lacks is added
        after its last tag. A new entry's tags are its audience's.

        ``delete`` names the ids to remove; ``order`` names ids, each once,
        which take the first positions in its order after ``entries`` and
        ``delete`` apply, every other row following in the order it stood in.
        An id no row carries is passed over in both. A row the body names in
        none of the three keeps its fields.

        An id of the three names the row stored under it as given, and where
        no row is, the row of its trimmed form; a blank id is none. An id saved
        and deleted, and an id ordered twice, are judged on the ids so read.

        A row's ``updated_at`` moves only where one of the five fields changed.
        Where the rows that remain keep their order and every new row follows
        them, only the new rows are numbered, above every stored ``ordering``;
        otherwise, where the remaining rows' values are distinct and no new row
        stands before or between them, they take those values in the new order;
        otherwise every row is numbered by its place, which heals a tie. The
        bookkeeping row and the ``guidance`` revision move only where a row was
        added, changed, moved or removed.
        """
        self._require_initialized()
        self._validate_actor(actor)
        body, delete_ids, order_ids = self._guidance_save_parts(entries, delete, order)
        now = utc_now()
        role_ids = self._audience_role_ids([entry for _, entry in body])
        with self._write_transaction(expected=(ValidationError,)) as conn:
            rows = {
                row["id"]: dict(row)
                for row in conn.execute(
                    "SELECT id, title, content, enabled, ordering, author_kind, "
                    "author_role, tags, created_at FROM project_guidance_entries"
                ).fetchall()
            }
            body, delete_ids, order_ids = self._resolved_save_ids(
                body, delete_ids, order_ids, rows
            )
            before = sorted(
                rows, key=lambda row_id: (rows[row_id]["ordering"], rows[row_id]["created_at"], row_id)
            )
            state = {row_id: dict(row) for row_id, row in rows.items()}
            new_rows: dict[str, dict[str, Any]] = {}
            replace_tags: set[str] = set()
            for index, (entry_id, entry) in enumerate(body):
                named = _guidance_entry_name(entry_id, index)
                if entry_id is not None and entry_id in rows:
                    self._apply_guidance_fields(
                        state[entry_id],
                        entry,
                        stored_tags=rows[entry_id]["tags"],
                        role_ids=role_ids,
                        named=named,
                    )
                    if entry.get("tags") is not None:
                        replace_tags.add(entry_id)
                    continue
                if entry_id is not None:
                    if entry_id in new_rows:
                        # A refusal of a malformed save.
                        raise ValidationError(f"Entry {entry_id} is new and appears twice.")
                    if entry.get("content") is None or entry.get("enabled") is None:
                        # A refusal of a malformed save.
                        raise ValidationError(
                            f"Entry {entry_id} is not in the list; it may have been "
                            "deleted. A new entry needs content and enabled."
                        )
                new_id = self._normalize_optional_identifier(entry_id, prefix="guidance")
                supplied_author_kind = entry.get("author_kind")
                if supplied_author_kind is not None and not isinstance(supplied_author_kind, str):
                    # The refusal of a new entry's
                    # author_kind of the wrong type.
                    raise ValidationError(f"{named}: author_kind must be text.")
                author_kind = supplied_author_kind if supplied_author_kind is not None else actor
                self._validate_author_kind(author_kind)
                enabled = entry.get("enabled")
                audience = entry.get("audience")
                new_rows[new_id] = {
                    "title": self._normalize_title(entry.get("title")),
                    "content": self._require_text("content", str(entry.get("content") or "")),
                    "enabled": 0 if enabled is not None and not enabled else 1,
                    "author_kind": author_kind,
                    "author_role": self._normalize_author_role(entry.get("author_role")),
                    "tags": (
                        self._audience_tags_json(
                            None, audience, stored=None, role_ids=role_ids, named=named
                        )
                        if audience is not None
                        else self._normalize_tags_json(entry.get("tags"), role_ids=role_ids)
                    ),
                }
            deleted = [row_id for row_id in dict.fromkeys(delete_ids) if row_id in rows]
            for row_id in deleted:
                del state[row_id]

            remaining = [row_id for row_id in before if row_id in state]
            arranged = remaining + list(new_rows)
            if order_ids is not None:
                named = [row_id for row_id in order_ids if row_id in state or row_id in new_rows]
                named_set = set(named)
                arranged = named + [row_id for row_id in arranged if row_id not in named_set]
            orderings = self._guidance_orderings(rows, remaining, arranged)

            changed = bool(deleted) or bool(new_rows)
            for row_id in remaining:
                stored = rows[row_id]
                current = state[row_id]
                tags_changed = _tags_differ(current["tags"], stored["tags"]) or (
                    row_id in replace_tags and not isinstance(_decode_tags(stored["tags"]), list)
                )
                fields_changed = any(
                    current[field] != stored[field]
                    for field in ("title", "content", "enabled", "author_role")
                ) or tags_changed
                if fields_changed:
                    conn.execute(
                        """
                        UPDATE project_guidance_entries
                        SET title = ?, content = ?, enabled = ?, ordering = ?,
                            author_role = ?, tags = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            current["title"],
                            current["content"],
                            current["enabled"],
                            orderings[row_id],
                            current["author_role"],
                            current["tags"] if tags_changed else stored["tags"],
                            now,
                            row_id,
                        ),
                    )
                    changed = True
                elif orderings[row_id] != stored["ordering"]:
                    conn.execute(
                        "UPDATE project_guidance_entries SET ordering = ? WHERE id = ?",
                        (orderings[row_id], row_id),
                    )
                    changed = True
            for row_id, row in new_rows.items():
                conn.execute(
                    """
                    INSERT INTO project_guidance_entries (
                        id, title, content, enabled, ordering,
                        author_kind, author_role, tags, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        row_id,
                        row["title"],
                        row["content"],
                        row["enabled"],
                        orderings[row_id],
                        row["author_kind"],
                        row["author_role"],
                        row["tags"],
                        now,
                        now,
                    ),
                )
            for row_id in deleted:
                conn.execute("DELETE FROM project_guidance_entries WHERE id = ?", (row_id,))
            if changed:
                conn.execute(
                    "UPDATE project_guidance SET rendered_path = ?, updated_at = ?, updated_by = ? WHERE guidance_id = ?",
                    (GUIDANCE_RENDERED_PATH, now, actor, GUIDANCE_ID),
                )
                self._bump_revision_in_conn(conn, "guidance", actor=actor)
        self.render_project_guidance()
        return self.get_project_guidance()

    def _guidance_save_parts(
        self, entries: Any, delete: Any, order: Any
    ) -> tuple[list[tuple[str | None, Mapping[str, Any]]], list[str], list[str] | None]:
        """A save's three parts, read and checked for their types before its
        transaction opens.

        ``None`` is a part left out. Ids are kept as given, for
        :meth:`_resolved_save_ids` to read against the stored rows; an entry
        with no id has ``None``.
        """
        if entries is None:
            entries = ()
        if not _is_sequence(entries) or not all(
            isinstance(entry, Mapping) for entry in entries
        ):
            # A refusal of a malformed save.
            raise ValidationError("entries must be a list of entries.")
        body: list[tuple[str | None, Mapping[str, Any]]] = []
        for index, entry in enumerate(entries):
            supplied = entry.get("id")
            if supplied is not None and not isinstance(supplied, str):
                # A refusal of a malformed save.
                raise ValidationError("An entry's id must be a string.")
            self._check_guidance_field_types(entry, (supplied or "").strip() or None, index)
            body.append((supplied, entry))
        if delete is None:
            delete = ()
        if not _is_sequence(delete) or not all(
            isinstance(entry_id, str) for entry_id in delete
        ):
            # A refusal of a malformed save.
            raise ValidationError("delete must be a list of entry ids.")
        order_ids: list[str] | None = None
        if order is not None:
            if not _is_sequence(order) or not all(
                isinstance(entry_id, str) for entry_id in order
            ):
                # A refusal of a malformed save.
                raise ValidationError("order must be a list of entry ids, each once.")
            order_ids = list(order)
        return body, list(delete), order_ids

    @staticmethod
    def _resolved_save_ids(
        body: Sequence[tuple[str | None, Mapping[str, Any]]],
        delete_ids: Sequence[str],
        order_ids: Sequence[str] | None,
        rows: Mapping[str, Any],
    ) -> tuple[list[tuple[str | None, Mapping[str, Any]]], list[str], list[str] | None]:
        """The save's ids read against the stored ``rows``: each names the row
        stored under it as given, else its trimmed form (:func:`_stored_or_trimmed`);
        a blank id is none, and a blank id of ``delete`` or ``order`` is dropped.
        The checks of the ids, an id saved and deleted and an id ordered twice,
        are made on the ids so read."""
        resolved_body = [
            (None if entry_id is None else _stored_or_trimmed(entry_id, rows), entry)
            for entry_id, entry in body
        ]
        resolved_delete = [
            row_id
            for row_id in (_stored_or_trimmed(entry_id, rows) for entry_id in delete_ids)
            if row_id is not None
        ]
        resolved_order: list[str] | None = None
        if order_ids is not None:
            resolved_order = [
                row_id
                for row_id in (_stored_or_trimmed(entry_id, rows) for entry_id in order_ids)
                if row_id is not None
            ]
            if len(set(resolved_order)) != len(resolved_order):
                # A refusal of a malformed save.
                raise ValidationError("order must be a list of entry ids, each once.")
        deleting = set(resolved_delete)
        for entry_id, _entry in resolved_body:
            if entry_id is not None and entry_id in deleting:
                # A refusal of a malformed save.
                raise ValidationError(f"Entry {entry_id} is both saved and deleted.")
        return resolved_body, resolved_delete, resolved_order

    @staticmethod
    def _check_guidance_field_types(
        entry: Mapping[str, Any], entry_id: str | None, index: int
    ) -> None:
        """Refuse a field of an entry whose value is of the wrong type; ``None``
        is a field left out (``title: None`` clears) and passes."""
        named = _guidance_entry_name(entry_id, index)
        enabled = entry.get("enabled")
        tags = entry.get("tags")
        # The refusals of an entry's field of the wrong type.
        if enabled is not None and not isinstance(enabled, bool):
            raise ValidationError(f"{named}: enabled must be true or false.")
        if entry.get("content") is not None and not isinstance(entry.get("content"), str):
            raise ValidationError(f"{named}: content must be text.")
        if entry.get("title") is not None and not isinstance(entry.get("title"), str):
            raise ValidationError(f"{named}: title must be text or null.")
        if tags is not None and not (
            _is_sequence(tags) and all(isinstance(tag, str) for tag in tags)
        ):
            raise ValidationError(f"{named}: tags must be a list of text.")
        if entry.get("author_role") is not None and not isinstance(entry.get("author_role"), str):
            raise ValidationError(f"{named}: author_role must be text or null.")
        audience = entry.get("audience")
        # The refusals of an entry's audience.
        if audience is not None and not (
            _is_sequence(audience) and all(isinstance(name, str) for name in audience)
        ):
            raise ValidationError(f"{named}: audience must be a list of text.")
        if tags is not None and audience is not None:
            raise ValidationError(f"{named}: send tags or audience, not both.")

    def _apply_guidance_fields(
        self,
        row: dict[str, Any],
        entry: Mapping[str, Any],
        *,
        stored_tags: str | None,
        role_ids: Sequence[str],
        named: str,
    ) -> None:
        """Set on ``row`` the fields ``entry`` carries; ``title: None`` clears
        the title, ``None`` in another field leaves it as it is. ``audience``
        edits the audience tags of ``row`` as the entries before it left them."""
        if "title" in entry:
            row["title"] = self._normalize_title(entry["title"])
        if entry.get("content") is not None:
            row["content"] = self._require_text("content", str(entry["content"]))
        if entry.get("enabled") is not None:
            row["enabled"] = 1 if entry["enabled"] else 0
        if entry.get("author_role") is not None:
            row["author_role"] = self._normalize_author_role(entry["author_role"])
        if entry.get("tags") is not None:
            row["tags"] = self._normalize_tags_json(
                entry["tags"], stored=stored_tags, role_ids=role_ids
            )
        if entry.get("audience") is not None:
            row["tags"] = self._audience_tags_json(
                row["tags"], entry["audience"], stored=stored_tags, role_ids=role_ids, named=named
            )

    @staticmethod
    def _audience_tags_json(
        current: str | None,
        names: Sequence[str],
        *,
        stored: str | None,
        role_ids: Sequence[str],
        named: str,
    ) -> str:
        """The tags ``current`` holds with its audience set to ``names``, as JSON.

        A name is trimmed and read in lower case, and must be ``main``, a role
        of ``role_ids``, or a name an audience tag of ``stored`` (the row as it
        stood before the call) holds, trimmed. A tag that is no audience tag
        stays where it stands; an audience tag whose name, trimmed, ``names``
        holds stays where it stands, as stored; every other audience tag goes;
        a name no tag holds is added as ``only-<name>`` after the last tag, in
        the order of ``names``, once.
        """
        known = {MAIN_AUDIENCE, *(str(role_id).lower() for role_id in role_ids)}
        known |= {
            name.strip()
            for name in read_tag_audiences(_tag_list(stored) if stored else (), ()).names
        }
        wanted: list[str] = []
        for name in names:
            text = name.strip()
            if text.lower() not in known:
                # The refusal of a name that is no audience.
                raise ValidationError(
                    f"{named}: '{text}' is no audience: use main, or one of "
                    f"{', '.join(role_ids)}."
                )
            if text.lower() not in wanted:
                wanted.append(text.lower())
        kept: list[Any] = []
        held: set[str] = set()
        for tag in _tag_list(current) if current else ():
            reading = read_tag_audiences([tag], ())
            if not reading.names:
                kept.append(tag)
                continue
            (name,) = reading.names
            if name.strip() in wanted:
                kept.append(tag)
                held.add(name.strip())
        kept.extend(f"{AUDIENCE_TAG_PREFIX}{name}" for name in wanted if name not in held)
        return json.dumps(kept)

    @staticmethod
    def _guidance_orderings(
        rows: Mapping[str, Mapping[str, Any]],
        remaining: Sequence[str],
        arranged: Sequence[str],
    ) -> dict[str, int]:
        """The ``ordering`` of every row of ``arranged``, the list as the save
        leaves it; ``remaining`` holds the stored rows that stay, in the order
        they stood in, and ``rows`` every stored row as it stood."""
        above = max((int(row["ordering"]) for row in rows.values()), default=-1) + 1
        count = len(remaining)
        head, tail = list(arranged[:count]), list(arranged[count:])
        if head == list(remaining):
            orderings = {row_id: int(rows[row_id]["ordering"]) for row_id in remaining}
        else:
            stored = [int(rows[row_id]["ordering"]) for row_id in remaining]
            if len(set(stored)) != len(stored) or set(head) != set(remaining):
                return {row_id: place for place, row_id in enumerate(arranged)}
            orderings = dict(zip(head, sorted(stored)))
        orderings.update({row_id: above + place for place, row_id in enumerate(tail)})
        return orderings

    def propose_guidance_entries(
        self,
        entries: Sequence[Mapping[str, Any]],
        *,
        actor: Actor = "agent",
    ) -> dict[str, Any]:
        """Merge proposed entries by id; never delete unsubmitted rows.

        The agent write path (`guidance.propose`). Each submitted entry is
        upserted: an entry whose `id` matches an existing row updates it in place
        (the row stored under the id as given, else under its trimmed form);
        otherwise a new row is inserted with a freshly minted collision-proof id.
        Rows absent from `entries` are left untouched, as by
        `update_project_guidance`, the user's save.

        The agent controls only lesson *content* — `content`, `title`, `tags`,
        `author_role`. It does **not** control `enabled`, `author_kind`, or
        `ordering`: a new lesson lands `enabled=0` (pending the user's approval,
        so it does not compose until enabled) unless the effective
        `workflow.auto_guidance` is on, in which case the server enables it. It
        lands with `author_kind=actor`, appended at the end; an existing row
        preserves its stored `enabled` / `author_kind` / `ordering`, so an agent
        refine never re-disables a user-approved lesson or rewrites its
        attribution. Enable / disable / reorder / delete are user actions on the
        dashboard (`update_project_guidance`).

        A refine sets the fields its entry carries; a `title`, `tags` or
        `author_role` it leaves out keeps the row's.

        A refine writes its row, with ``updated_at``, only where it changes one
        of the row's fields as the entries before it in the call left them, and
        the bookkeeping row and the ``guidance`` revision move only where a row
        was added or changed.
        """
        self._require_initialized()
        self._validate_actor(actor)
        if not isinstance(entries, (list, tuple)):
            raise ValidationError("entries must be a list of guidance objects.")
        now = utc_now()
        # The user delegates lesson approval with the effective
        # ``workflow.auto_guidance``: a new lesson then composes at once, and the
        # guidance panel is where it is reviewed. The caller never supplies
        # ``enabled`` — the payload contract rejects it — so the value is the
        # server's either way.
        enabled_value = 1 if effective_workflow_flag(self.load_config(), "auto_guidance") else 0
        role_ids = self._audience_role_ids(entries)
        with self._write_transaction() as conn:
            existing_rows = {
                row["id"]: dict(row)
                for row in conn.execute(
                    "SELECT id, title, content, enabled, ordering, author_kind, "
                    "author_role, tags FROM project_guidance_entries"
                ).fetchall()
            }
            changed = False
            next_ordering = conn.execute(
                "SELECT COALESCE(MAX(ordering), -1) + 1 AS next FROM project_guidance_entries"
            ).fetchone()["next"]
            for entry in entries:
                supplied_id = entry.get("id")
                lookup_id = (
                    _stored_or_trimmed(str(supplied_id), existing_rows)
                    if supplied_id is not None
                    else None
                )
                content = self._require_text("content", str(entry.get("content", "")))
                supplied_author_role = entry.get("author_role")
                supplied_tags = entry.get("tags")
                existing = existing_rows.get(lookup_id) if lookup_id is not None else None
                if existing is not None:
                    # Refine in place: agent-controlled fields update, the rest
                    # (enabled / author_kind / ordering) stay as stored. A
                    # title the entry leaves out keeps the row's; `title: None`
                    # clears it.
                    title = (
                        self._normalize_title(entry["title"])
                        if "title" in entry
                        else existing["title"]
                    )
                    author_role = (
                        self._normalize_author_role(supplied_author_role)
                        if supplied_author_role is not None
                        else existing["author_role"]
                    )
                    tags_json = (
                        self._normalize_tags_json(
                            supplied_tags, stored=existing["tags"], role_ids=role_ids
                        )
                        if supplied_tags is not None
                        else existing["tags"]
                    )
                    if (
                        title == existing["title"]
                        and content == existing["content"]
                        and author_role == existing["author_role"]
                        and not _tags_differ(tags_json, existing["tags"])
                    ):
                        continue
                    conn.execute(
                        """
                        UPDATE project_guidance_entries
                        SET title = ?, content = ?, author_role = ?, tags = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (title, content, author_role, tags_json, now, existing["id"]),
                    )
                    changed = True
                    # Reflect the write so a later same-call entry with this id
                    # refines rather than collides.
                    existing.update(content=content, title=title, author_role=author_role, tags=tags_json)
                else:
                    # New lesson: agent-attributed, appended, pending unless the
                    # user delegated approval. id minted collision-proof (never
                    # derived from ordering).
                    new_id = self._normalize_optional_identifier(lookup_id, prefix="guidance")
                    title = self._normalize_title(entry.get("title"))
                    author_role = self._normalize_author_role(supplied_author_role)
                    tags_json = self._normalize_tags_json(supplied_tags, role_ids=role_ids)
                    ordering = next_ordering
                    next_ordering += 1
                    conn.execute(
                        """
                        INSERT INTO project_guidance_entries (
                            id, title, content, enabled, ordering,
                            author_kind, author_role, tags, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (new_id, title, content, enabled_value, ordering, actor, author_role, tags_json, now, now),
                    )
                    changed = True
                    existing_rows[new_id] = {
                        "id": new_id,
                        "enabled": enabled_value,
                        "ordering": ordering,
                        "author_kind": actor,
                        "author_role": author_role,
                        "tags": tags_json,
                        "content": content,
                        "title": title,
                    }
            if changed:
                conn.execute(
                    "UPDATE project_guidance SET rendered_path = ?, updated_at = ?, updated_by = ? WHERE guidance_id = ?",
                    (GUIDANCE_RENDERED_PATH, now, actor, GUIDANCE_ID),
                )
                self._bump_revision_in_conn(conn, "guidance", actor=actor)
        self.render_project_guidance()
        return self.get_project_guidance()

    def _validate_author_kind(self, author_kind: str) -> None:
        if author_kind not in _AUTHOR_KINDS:
            raise ValidationError(
                f"author_kind must be one of {sorted(_AUTHOR_KINDS)}; got {author_kind!r}."
            )

    def _normalize_title(self, value: Any) -> str | None:
        """An entry's title, trimmed; ``None`` for a null or blank one."""
        if value is None:
            return None
        return str(value).strip() or None

    def _normalize_author_role(self, value: Any) -> str | None:
        if value is None:
            return None
        cleaned = str(value).strip()
        return cleaned or None

    def _normalize_tags_json(
        self,
        value: Any,
        *,
        stored: str | None = None,
        role_ids: Sequence[str] = (),
    ) -> str:
        """The tags a write stores, as JSON: trimmed, an audience tag in lower
        case, a repeat dropped after that, in the order given.

        A write that adds an audience tag naming neither ``main`` nor a role of
        ``role_ids`` is refused. An entry's ``stored`` tags, read trimmed and in
        lower case, are not added by the write that echoes them, so a list
        holding a tag a sharing install wrote as it came is taken as before.
        """
        if value is None:
            return "[]"
        reading = read_tag_audiences(value, role_ids)
        held = {str(tag).strip().lower() for tag in self._load_json_string_list(stored)}
        for tag in reading.unknown:
            if tag.lower() not in held:
                raise ValidationError(
                    f"tag '{tag}' names no audience: use `only-main`, or "
                    f"`only-<role_id>` with one of {', '.join(role_ids)}."
                )
        return json.dumps(self._normalize_ordered_text_list(list(reading.tags)))

    def _audience_role_ids(self, entries: Any) -> tuple[str, ...]:
        """The role catalogue's ids, in its order, where a submitted entry
        carries an audience tag, or an ``audience`` name, naming something
        other than ``main``; empty otherwise.

        Read here, before the write's transaction opens, and never when this
        module loads: the write hook imports the store, and loading the
        catalogue costs a process its first such write.
        """
        if isinstance(entries, (str, bytes)) or not isinstance(entries, Sequence):
            return ()
        for entry in entries:
            if not isinstance(entry, Mapping):
                continue
            tags = entry.get("tags")
            audience = entry.get("audience")
            names = (
                [name for name in audience if isinstance(name, str)]
                if _is_sequence(audience)
                else []
            )
            if (tags is not None and read_tag_audiences(tags, ()).unknown) or any(
                name.strip().lower() != MAIN_AUDIENCE for name in names
            ):
                from ..skills import load_builtin_source_library

                return tuple(
                    meta.role_id
                    for meta in load_builtin_source_library().list_role_metadata()
                )
        return ()

    def _entry_row_to_dict(self, row: Any) -> dict[str, Any]:
        return {
            "id": row["id"],
            "title": row["title"],
            "content": row["content"],
            "enabled": bool(row["enabled"]),
            "ordering": row["ordering"],
            "author_kind": row["author_kind"],
            "author_role": row["author_role"],
            "tags": self._load_json_string_list(row["tags"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    # --- shared-material install ------------------------------------------

    def apply_shared_guidance_entries(
        self, rows: Sequence[Mapping[str, Any]]
    ) -> None:
        """Write one `project_guidance_entries` row per `guidance_entry` unit.

        `id` is a portable identity, so the write is an upsert. The rendered
        guidance file is a projection of the rows: the install renders it once
        its journal is replayed, before its marker clears (sharing.md
        §"Installing Pull and Move Base").
        """
        if not rows:
            return
        with self._write_transaction() as conn:
            for row in rows:
                conn.execute(
                    """
                    INSERT INTO project_guidance_entries (
                        id, title, content, enabled, ordering, author_kind,
                        author_role, author_user, tags, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        title = excluded.title,
                        content = excluded.content,
                        enabled = excluded.enabled,
                        ordering = excluded.ordering,
                        author_kind = excluded.author_kind,
                        author_role = excluded.author_role,
                        author_user = excluded.author_user,
                        tags = excluded.tags,
                        created_at = excluded.created_at,
                        updated_at = excluded.updated_at
                    """,
                    (
                        str(row["id"]),
                        row.get("title"),
                        row.get("content"),
                        row.get("enabled"),
                        row.get("ordering"),
                        row.get("author_kind"),
                        row.get("author_role"),
                        row.get("author_user"),
                        json.dumps(list(row.get("tags") or [])),
                        row.get("created_at"),
                        row.get("updated_at"),
                    ),
                )

    def delete_shared_guidance_entries(self, unit_ids: Sequence[str]) -> None:
        """Delete the `project_guidance_entries` rows a sharing install's result drops.

        One row per `guidance_entry` unit, by its portable identity (sharing.md
        §"Bulk helpers and their order").

        The rendered guidance file is a projection of the rows: the install
        renders it once its journal is replayed, before its marker clears
        (sharing.md §"Installing Pull and Move Base").
        """
        ids = sorted({str(unit_id) for unit_id in unit_ids})
        if not ids:
            return
        with self._write_transaction() as conn:
            conn.executemany(
                "DELETE FROM project_guidance_entries WHERE id = ?", [(unit_id,) for unit_id in ids]
            )
