"""Literature metadata: papers, authors, tags, folder renames.

Owns the `papers`, `paper_authors`, `paper_tags`, and
`paper_old_folders` tables. Session 2 will add `paper_notes`.

Literature metadata sits *outside* the knowledge / assertion graph
per-row identifier-keyed records, queryable
without entering the dependency graph. Paper-change audit rows route
through `_log_target_change(target_kind='paper', …)` so the change_log
remains the single audit-log surface.
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any, Mapping, Sequence

from ..common import Actor, stable_hash, utc_now
from ..errors import ConflictError, NotFoundError, ValidationError
from ._internal import IDENTIFIER_FIELDS

#: The most distinct words an author filter takes; each is one clause of the query.
_MAX_AUTHOR_WORDS = 20


def match_do_not_build_refs(refs: Sequence[str], prefixes: Sequence[str]) -> list[str]:
    """The subset of ``refs`` belonging to a paper in ``prefixes``.

    A reference belongs to a paper when it equals one of the paper's identifier
    strings or extends it with ``:`` (the ``paperKEY:file:line[:eq]`` shape).
    """
    if not prefixes:
        return []
    return [
        ref
        for ref in refs
        if any(ref == prefix or ref.startswith(prefix + ":") for prefix in prefixes)
    ]


class _PapersMixin:
    """Paper-row CRUD + identifier normalization + duplicate-merge + audit."""

    def list_papers(
        self,
        *,
        tier: int | None = None,
        tag: str | None = None,
        author: str | None = None,
        year: int | None = None,
        limit: int | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Papers in the order they were added; on ``conn``'s snapshot when handed one."""
        self._require_initialized()
        clauses: list[str] = []
        params: list[Any] = []
        joins: list[str] = []
        if tier is not None:
            if tier not in (1, 2):
                raise ValidationError("tier must be 1 or 2.")
            clauses.append("p.tier = ?")
            params.append(tier)
        if tag:
            joins.append("JOIN paper_tags pt_filter ON pt_filter.paper_id = p.paper_id")
            clauses.append("pt_filter.tag = ?")
            params.append(tag.strip())
        if author:
            # One author row holds every word of the argument as a whole word of
            # its normalized name, in any order.
            words = list(dict.fromkeys(self._normalize_author_name(author).split()))
            if len(words) > _MAX_AUTHOR_WORDS:
                raise ValidationError("author takes one author's name, of at most 20 words.")
            joins.append("JOIN paper_authors pa_filter ON pa_filter.paper_id = p.paper_id")
            if not words:
                clauses.append("0")
            for word in words:
                clauses.append("instr(' ' || pa_filter.name_normalized || ' ', ?) > 0")
                params.append(f" {word} ")
        if year is not None:
            clauses.append("p.publication_year = ?")
            params.append(int(year))
        query = ["SELECT DISTINCT p.* FROM papers p"]
        query.extend(joins)
        if clauses:
            query.append("WHERE " + " AND ".join(clauses))
        query.append("ORDER BY p.added_at ASC, p.paper_id ASC")
        if limit is not None:
            query.append("LIMIT ?")
            params.append(int(limit))
        with self._reading(conn) as reading:
            rows = reading.execute("\n".join(query), tuple(params)).fetchall()
            return [self._paper_row_to_dict(reading, row) for row in rows]

    def paper_ids_by_folder(self) -> dict[str, int]:
        """``{papers.folder: paper_id}`` over the whole catalogue, read from those
        two columns alone."""
        self._require_initialized()
        with self._reading(None) as reading:
            rows = reading.execute("SELECT paper_id, folder FROM papers").fetchall()
        return {
            str(row["folder"]): int(row["paper_id"]) for row in rows if row["folder"]
        }

    def find_paper(
        self,
        identifiers: Mapping[str, Any],
        *,
        conn: sqlite3.Connection | None = None,
    ) -> dict[str, Any] | None:
        """The paper ``identifiers`` name, or None; on ``conn``'s snapshot when handed one."""
        self._require_initialized()
        ids = self._normalize_paper_identifiers(identifiers)
        with self._reading(conn) as reading:
            row = self._find_paper_row(reading, ids)
            return self._paper_row_to_dict(reading, row) if row else None

    def upsert_paper_metadata(self, paper: Mapping[str, Any], *, actor: Actor = "agent") -> dict[str, Any]:
        self._require_initialized()
        self._validate_actor(actor)
        payload = self._normalize_paper_payload(paper)
        now = utc_now()
        projection: dict[str, Any] = {}
        with self._write_transaction() as conn:
            matches = self._find_paper_rows(conn, payload["identifiers"])
            existing = matches[0] if matches else None
            if existing is None:
                initial_relevance = payload["relevance"] or payload["relevance_if_new"]
                folder = self._unique_paper_folder(
                    conn,
                    payload["folder_base"],
                    self._paper_key(payload["identifiers"]),
                )
                conn.execute(
                    """
                    INSERT INTO papers (
                        inspire_texkey, arxiv_id, doi, folder, title, authors_json,
                        abstract, publication_year, bibtex, relevance, tier, build_policy,
                        main_tex, eq_index_status, added_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        payload["identifiers"]["inspire_texkey"],
                        payload["identifiers"]["arxiv_id"],
                        payload["identifiers"]["doi"],
                        folder,
                        payload["title"],
                        json.dumps(payload["authors"]),
                        payload["abstract"],
                        payload["publication_year"],
                        payload["bibtex"],
                        initial_relevance,
                        payload["tier"],
                        payload["build_policy"],
                        payload["main_tex"],
                        payload["eq_index_status"],
                        payload["added_at"] or now,
                        now,
                    ),
                )
                paper_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
                self._replace_paper_authors(conn, paper_id, payload["authors"])
                self._replace_paper_tags(conn, paper_id, payload["tags"])
                self._insert_old_folders(conn, paper_id, payload["old_folders"])
                paper_key = self._paper_key(payload["identifiers"])
                self._log_paper_change(
                    conn,
                    paper_id,
                    paper_key,
                    "paper_register",
                    actor,
                    field="paper",
                    new_value=paper_key,
                    created_at=now,
                )
                projection = {"write_bibtex": bool(payload["bibtex"])}
                row = self._get_paper_row(conn, paper_id)
                result = self._paper_row_to_dict(conn, row)
                result["_projection"] = projection
                return result

            if len(matches) > 1:
                existing = self._merge_duplicate_paper_rows(conn, existing, matches[1:], actor=actor, created_at=now)

            paper_id = int(existing["paper_id"])
            current = self._paper_row_to_dict(conn, existing)
            merged_ids = self._merge_identifier_dicts(self._identifiers_from_row(existing), payload["identifiers"])
            changes: list[tuple[str, Any, Any]] = []
            update_values: dict[str, Any] = {}
            for field_name in IDENTIFIER_FIELDS:
                if merged_ids[field_name] != existing[field_name]:
                    update_values[field_name] = merged_ids[field_name]
                    changes.append((field_name, existing[field_name], merged_ids[field_name]))

            new_key = self._paper_key(merged_ids)
            old_folder = existing["folder"]
            new_folder = old_folder
            if new_key != self._paper_key(self._identifiers_from_row(existing)):
                new_folder = self._unique_paper_folder(conn, self._sanitize_paper_folder(new_key), new_key, paper_id)
                if new_folder != old_folder:
                    update_values["folder"] = new_folder
                    changes.append(("folder", old_folder, new_folder))
                    self._insert_old_folders(conn, paper_id, [old_folder])
                    projection.update({"old_folder": old_folder, "new_folder": new_folder})

            scalar_fields = (
                "title",
                "abstract",
                "publication_year",
                "bibtex",
                "relevance",
                "tier",
                "main_tex",
                "eq_index_status",
            )
            for field_name in scalar_fields:
                incoming = payload[field_name]
                if incoming in (None, "", []):
                    continue
                old = existing[field_name]
                if field_name == "tier":
                    incoming = max(int(old), int(incoming))
                if incoming != old:
                    update_values[field_name] = incoming
                    changes.append((field_name, old, incoming))
                    if field_name == "bibtex":
                        projection["write_bibtex"] = True

            # `relevance_if_new` backfills an empty note and never touches a
            # curated one; unlike `relevance` it does not join the
            # overwrite-on-difference merge above.
            if payload["relevance_if_new"] and not existing["relevance"]:
                update_values["relevance"] = payload["relevance_if_new"]
                changes.append(("relevance", existing["relevance"], payload["relevance_if_new"]))

            if payload["authors"] and payload["authors"] != current["authors"]:
                self._replace_paper_authors(conn, paper_id, payload["authors"])
                update_values["authors_json"] = json.dumps(payload["authors"])
                changes.append(("authors", current["authors"], payload["authors"]))
            merged_tags = sorted(set(current["tags"]) | set(payload["tags"]))
            if merged_tags != current["tags"]:
                self._replace_paper_tags(conn, paper_id, merged_tags)
                changes.append(("tags", current["tags"], merged_tags))
            if payload["old_folders"]:
                self._insert_old_folders(conn, paper_id, payload["old_folders"])

            if update_values:
                update_values["updated_at"] = now
                assignments = ", ".join(f"{key} = ?" for key in update_values)
                conn.execute(
                    f"UPDATE papers SET {assignments} WHERE paper_id = ?",
                    (*update_values.values(), paper_id),
                )
            paper_key = new_key
            for field_name, old, new in changes:
                self._log_paper_change(
                    conn,
                    paper_id,
                    paper_key,
                    "paper_update",
                    actor,
                    field=field_name,
                    old_value=self._audit_value(old),
                    new_value=self._audit_value(new),
                    created_at=now,
                )
            row = self._get_paper_row(conn, paper_id)
            result = self._paper_row_to_dict(conn, row)
            result["_projection"] = projection
            return result

    def update_paper(
        self,
        identifiers: Mapping[str, Any],
        *,
        relevance: str | None = None,
        add_tags: Sequence[str] | None = None,
        remove_tags: Sequence[str] | None = None,
        set_tier: int | None = None,
        set_build_policy: str | None = None,
        main_tex: str | None = None,
        eq_index_status: str | None = None,
        operation: str = "paper_update",
        actor: Actor = "agent",
    ) -> dict[str, Any]:
        self._require_initialized()
        self._validate_actor(actor)
        ids = self._normalize_paper_identifiers(identifiers)
        if set_tier is not None and set_tier not in (1, 2):
            raise ValidationError("tier must be 1 or 2.")
        if set_build_policy is not None and set_build_policy not in ("buildable", "do_not_build"):
            raise ValidationError("build_policy must be 'buildable' or 'do_not_build'.")
        now = utc_now()
        with self._write_transaction() as conn:
            row = self._find_paper_row(conn, ids)
            if row is None:
                raise NotFoundError(f"Paper not found: {self._paper_key(ids)}")
            paper_id = int(row["paper_id"])
            current = self._paper_row_to_dict(conn, row)
            update_values: dict[str, Any] = {}
            changes: list[tuple[str, Any, Any]] = []

            cleaned_relevance = self._optional_text(relevance)
            if cleaned_relevance is not None and cleaned_relevance != row["relevance"]:
                update_values["relevance"] = cleaned_relevance
                changes.append(("relevance", row["relevance"], cleaned_relevance))
            if set_tier is not None and int(set_tier) != int(row["tier"]):
                update_values["tier"] = int(set_tier)
                changes.append(("tier", row["tier"], int(set_tier)))
            if set_build_policy is not None and set_build_policy != row["build_policy"]:
                update_values["build_policy"] = set_build_policy
                changes.append(("build_policy", row["build_policy"], set_build_policy))
            cleaned_main_tex = self._optional_text(main_tex)
            if cleaned_main_tex is not None and cleaned_main_tex != row["main_tex"]:
                update_values["main_tex"] = cleaned_main_tex
                changes.append(("main_tex", row["main_tex"], cleaned_main_tex))
            cleaned_eq_index_status = self._optional_text(eq_index_status)
            if (
                cleaned_eq_index_status is not None
                and cleaned_eq_index_status != row["eq_index_status"]
            ):
                update_values["eq_index_status"] = cleaned_eq_index_status
                changes.append(
                    ("eq_index_status", row["eq_index_status"], cleaned_eq_index_status)
                )

            tags = set(current["tags"])
            original_tags = sorted(tags)
            for tag_value in self._normalize_text_list(add_tags):
                tags.add(tag_value)
            for tag_value in self._normalize_text_list(remove_tags):
                tags.discard(tag_value)
            updated_tags = sorted(tags)
            if updated_tags != original_tags:
                self._replace_paper_tags(conn, paper_id, updated_tags)
                changes.append(("tags", original_tags, updated_tags))

            if update_values:
                update_values["updated_at"] = now
                assignments = ", ".join(f"{key} = ?" for key in update_values)
                conn.execute(
                    f"UPDATE papers SET {assignments} WHERE paper_id = ?",
                    (*update_values.values(), paper_id),
                )
            paper_key = self._paper_key(self._identifiers_from_row(row))
            for field_name, old, new in changes:
                self._log_paper_change(
                    conn,
                    paper_id,
                    paper_key,
                    operation,
                    actor,
                    field=field_name,
                    old_value=self._audit_value(old),
                    new_value=self._audit_value(new),
                    created_at=now,
                )
            result = self._paper_row_to_dict(conn, self._get_paper_row(conn, paper_id))
            result["_projection"] = {}
            return result

    def _do_not_build_prefixes(self, conn: sqlite3.Connection) -> list[str]:
        """Identifier strings (texkey / arXiv id / DOI / folder) of every paper
        marked ``do_not_build`` — the deviation set, usually empty. Whole-graph
        reads take these once and match every node against them."""
        rows = conn.execute(
            "SELECT inspire_texkey, arxiv_id, doi, folder FROM papers"
            " WHERE build_policy = 'do_not_build'"
        ).fetchall()
        return [
            str(value)
            for row in rows
            for value in (row["inspire_texkey"], row["arxiv_id"], row["doi"], row["folder"])
            if value
        ]

    def _match_do_not_build_refs(
        self, conn: sqlite3.Connection, refs: Sequence[str]
    ) -> list[str]:
        """The subset of ``refs`` citing a paper marked ``do_not_build``."""
        if not refs:
            return []
        return match_do_not_build_refs(refs, self._do_not_build_prefixes(conn))

    def _get_paper_row(self, conn: sqlite3.Connection, paper_id: int) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM papers WHERE paper_id = ?", (paper_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"Paper not found: {paper_id}")
        return row

    def _paper_row_to_dict(self, conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        paper_id = int(row["paper_id"])
        author_rows = conn.execute(
            """
            SELECT name
            FROM paper_authors
            WHERE paper_id = ?
            ORDER BY position ASC
            """,
            (paper_id,),
        ).fetchall()
        authors = [author["name"] for author in author_rows]
        if not authors:
            try:
                parsed = json.loads(row["authors_json"] or "[]")
                authors = [str(author) for author in parsed if str(author).strip()]
            except json.JSONDecodeError:
                authors = []
        tags = [
            item["tag"]
            for item in conn.execute(
                "SELECT tag FROM paper_tags WHERE paper_id = ? ORDER BY tag ASC",
                (paper_id,),
            ).fetchall()
        ]
        old_folders = [
            item["old_folder"]
            for item in conn.execute(
                "SELECT old_folder FROM paper_old_folders WHERE paper_id = ? ORDER BY old_folder ASC",
                (paper_id,),
            ).fetchall()
        ]
        identifiers = self._identifiers_from_row(row)
        return {
            "paper_id": paper_id,
            "paper_key": self._paper_key(identifiers),
            "inspire_texkey": row["inspire_texkey"],
            "arxiv_id": row["arxiv_id"],
            "doi": row["doi"],
            "folder": row["folder"],
            "title": row["title"],
            "authors": authors,
            "abstract": row["abstract"],
            "publication_year": row["publication_year"],
            "bibtex": row["bibtex"],
            "relevance": row["relevance"],
            "tier": row["tier"],
            "build_policy": row["build_policy"],
            "main_tex": row["main_tex"],
            "eq_index_status": row["eq_index_status"],
            "added_at": row["added_at"],
            "updated_at": row["updated_at"],
            "tags": tags,
            "old_folders": old_folders,
        }

    def _normalize_paper_payload(self, paper: Mapping[str, Any]) -> dict[str, Any]:
        identifiers = self._normalize_paper_identifiers(paper)
        title = self._require_text("title", str(paper.get("title") or ""))
        authors = self._normalize_ordered_text_list(paper.get("authors"))  # type: ignore[arg-type]
        publication_year = paper.get("publication_year")
        if publication_year in ("", None):
            normalized_year = None
        else:
            try:
                normalized_year = int(publication_year)
            except (TypeError, ValueError) as exc:
                raise ValidationError("publication_year must be an integer.") from exc
        tier = int(paper.get("tier") or 1)
        if tier not in (1, 2):
            raise ValidationError("tier must be 1 or 2.")
        build_policy = str(paper.get("build_policy") or "buildable")
        if build_policy not in ("buildable", "do_not_build"):
            raise ValidationError("build_policy must be 'buildable' or 'do_not_build'.")
        paper_key = self._paper_key(identifiers)
        folder_base = self._optional_text(str(paper.get("folder_base") or paper.get("folder") or "")) or self._sanitize_paper_folder(paper_key)
        return {
            "identifiers": identifiers,
            "folder_base": self._sanitize_paper_folder(folder_base),
            "title": title,
            "authors": authors,
            "abstract": str(paper.get("abstract") or ""),
            "publication_year": normalized_year,
            "bibtex": str(paper.get("bibtex") or ""),
            "relevance": self._optional_text(paper.get("relevance")),
            "relevance_if_new": self._optional_text(paper.get("relevance_if_new")),
            "tier": tier,
            "build_policy": build_policy,
            "main_tex": self._optional_text(paper.get("main_tex")),
            "eq_index_status": self._optional_text(paper.get("eq_index_status")),
            "added_at": self._optional_text(paper.get("added_at")),
            "updated_at": self._optional_text(paper.get("updated_at")),
            "tags": self._normalize_text_list(paper.get("tags")),  # type: ignore[arg-type]
            "old_folders": self._normalize_text_list(paper.get("old_folders")),  # type: ignore[arg-type]
        }

    def _normalize_paper_identifiers(self, identifiers: Mapping[str, Any]) -> dict[str, str | None]:
        normalized = {
            field_name: self._optional_text(identifiers.get(field_name))
            for field_name in IDENTIFIER_FIELDS
        }
        if not any(normalized.values()):
            raise ValidationError("Paper identifiers must include inspire_texkey, arxiv_id, or doi.")
        return normalized

    def _identifiers_from_row(self, row: sqlite3.Row) -> dict[str, str | None]:
        return {field_name: row[field_name] for field_name in IDENTIFIER_FIELDS}

    def _merge_identifier_dicts(
        self,
        current: Mapping[str, str | None],
        incoming: Mapping[str, str | None],
    ) -> dict[str, str | None]:
        merged: dict[str, str | None] = {}
        for field_name in IDENTIFIER_FIELDS:
            old = current.get(field_name)
            new = incoming.get(field_name)
            if old and new and old != new:
                raise ConflictError(f"Identifier conflict on {field_name}: {old!r} vs {new!r}")
            merged[field_name] = old or new
        return merged

    def _paper_key(self, identifiers: Mapping[str, str | None]) -> str:
        for field_name in IDENTIFIER_FIELDS:
            value = identifiers.get(field_name)
            if value:
                return value
        raise ValidationError("Paper identifiers must include inspire_texkey, arxiv_id, or doi.")

    def _sanitize_paper_folder(self, value: str) -> str:
        cleaned = "".join("_" if ord(char) < 32 or char in ':<>"|?*/\\' else char for char in value.strip())
        cleaned = re.sub(r"_+", "_", cleaned).strip(" ._")
        if not cleaned:
            cleaned = "paper"
        device_stem = cleaned.split(".", 1)[0].upper()
        reserved = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
        if device_stem in reserved:
            cleaned = f"{cleaned}_"
        return cleaned

    def _unique_paper_folder(
        self,
        conn: sqlite3.Connection,
        folder_base: str,
        paper_key: str,
        current_paper_id: int | None = None,
    ) -> str:
        base = self._sanitize_paper_folder(folder_base)
        suffix = stable_hash({"paper_key": paper_key})[:8]
        candidates = [base, f"{base}__{suffix}"]
        candidates.extend(f"{base}__{suffix}_{idx}" for idx in range(2, 100))
        for candidate in candidates:
            row = conn.execute("SELECT paper_id FROM papers WHERE folder = ?", (candidate,)).fetchone()
            if row is None or (current_paper_id is not None and int(row["paper_id"]) == current_paper_id):
                return candidate
        raise ConflictError(f"Could not allocate a unique literature folder for {paper_key!r}.")

    def _find_paper_row(
        self,
        conn: sqlite3.Connection,
        identifiers: Mapping[str, str | None],
    ) -> sqlite3.Row | None:
        rows = self._find_paper_rows(conn, identifiers)
        return rows[0] if rows else None

    def _find_paper_rows(
        self,
        conn: sqlite3.Connection,
        identifiers: Mapping[str, str | None],
    ) -> list[sqlite3.Row]:
        rows: list[sqlite3.Row] = []
        seen: set[int] = set()
        for field_name in IDENTIFIER_FIELDS:
            value = identifiers.get(field_name)
            if not value:
                continue
            row = conn.execute(f"SELECT * FROM papers WHERE {field_name} = ?", (value,)).fetchone()
            if row is not None and int(row["paper_id"]) not in seen:
                seen.add(int(row["paper_id"]))
                rows.append(row)
        return rows

    def _merge_duplicate_paper_rows(
        self,
        conn: sqlite3.Connection,
        primary: sqlite3.Row,
        duplicates: Sequence[sqlite3.Row],
        *,
        actor: Actor,
        created_at: str,
    ) -> sqlite3.Row:
        primary_id = int(primary["paper_id"])
        merged_ids = self._identifiers_from_row(primary)
        merged_from: list[int] = []
        folders_before = set(self._paper_row_to_dict(conn, primary)["old_folders"])
        for duplicate in duplicates:
            duplicate_id = int(duplicate["paper_id"])
            merged_ids = self._merge_identifier_dicts(merged_ids, self._identifiers_from_row(duplicate))
            duplicate_payload = self._paper_row_to_dict(conn, duplicate)
            # The duplicate's *current* folder inserts, unless a third paper
            # already records that name as one of its own `old_folders` — the
            # global UNIQUE admits a single owner and INSERT OR IGNORE leaves it
            # with the paper that holds it. The duplicate's historical rows
            # already exist under `duplicate_id`, so re-inserting them under
            # `primary_id` would hit the same UNIQUE and then be cascade-deleted
            # with the duplicate row. Re-parent them instead, so the merge
            # preserves the history the literature contract requires.
            self._insert_old_folders(conn, primary_id, [duplicate["folder"]])
            self._reparent_old_folders(conn, duplicate_id, primary_id)
            for tag in duplicate_payload["tags"]:
                conn.execute(
                    "INSERT OR IGNORE INTO paper_tags (paper_id, tag) VALUES (?, ?)",
                    (primary_id, tag),
                )
            if not primary["relevance"] and duplicate["relevance"]:
                conn.execute(
                    "UPDATE papers SET relevance = COALESCE(relevance, ?) WHERE paper_id = ?",
                    (duplicate["relevance"], primary_id),
                )
            if not primary["bibtex"] and duplicate["bibtex"]:
                conn.execute(
                    "UPDATE papers SET bibtex = COALESCE(NULLIF(bibtex, ''), ?) WHERE paper_id = ?",
                    (duplicate["bibtex"], primary_id),
                )
            if not primary["abstract"] and duplicate["abstract"]:
                conn.execute(
                    "UPDATE papers SET abstract = COALESCE(NULLIF(abstract, ''), ?) WHERE paper_id = ?",
                    (duplicate["abstract"], primary_id),
                )
            if not primary["publication_year"] and duplicate["publication_year"]:
                conn.execute(
                    "UPDATE papers SET publication_year = COALESCE(publication_year, ?) WHERE paper_id = ?",
                    (duplicate["publication_year"], primary_id),
                )
            conn.execute("DELETE FROM papers WHERE paper_id = ?", (duplicate_id,))
            merged_from.append(duplicate_id)
        conn.execute(
            """
            UPDATE papers
            SET inspire_texkey = ?, arxiv_id = ?, doi = ?, updated_at = ?
            WHERE paper_id = ?
            """,
            (
                merged_ids["inspire_texkey"],
                merged_ids["arxiv_id"],
                merged_ids["doi"],
                created_at,
                primary_id,
            ),
        )
        paper_key = self._paper_key(merged_ids)
        self._log_paper_change(
            conn,
            primary_id,
            paper_key,
            "paper_update",
            actor,
            field="merge",
            old_value=self._audit_value(merged_from),
            new_value=str(primary_id),
            created_at=created_at,
        )
        # The folder history the merge carried over, so the audit spine records
        # the projection names the survivor became answerable for — the disk
        # link `check_literature_consistency` resolves against.
        folders_after = set(self._paper_row_to_dict(conn, self._get_paper_row(conn, primary_id))["old_folders"])
        if folders_after != folders_before:
            self._log_paper_change(
                conn,
                primary_id,
                paper_key,
                "paper_update",
                actor,
                field="old_folders",
                old_value=self._audit_value(sorted(folders_before)),
                new_value=self._audit_value(sorted(folders_after)),
                created_at=created_at,
            )
        return self._get_paper_row(conn, primary_id)

    def _replace_paper_authors(self, conn: sqlite3.Connection, paper_id: int, authors: Sequence[str]) -> None:
        conn.execute("DELETE FROM paper_authors WHERE paper_id = ?", (paper_id,))
        for index, author in enumerate(authors):
            conn.execute(
                """
                INSERT INTO paper_authors (paper_id, position, name, name_normalized)
                VALUES (?, ?, ?, ?)
                """,
                (paper_id, index, author, self._normalize_author_name(author)),
            )

    def _replace_paper_tags(self, conn: sqlite3.Connection, paper_id: int, tags: Sequence[str]) -> None:
        conn.execute("DELETE FROM paper_tags WHERE paper_id = ?", (paper_id,))
        for tag in tags:
            conn.execute("INSERT OR IGNORE INTO paper_tags (paper_id, tag) VALUES (?, ?)", (paper_id, tag))

    def _insert_old_folders(self, conn: sqlite3.Connection, paper_id: int, old_folders: Sequence[str]) -> None:
        for folder in self._normalize_text_list(old_folders):
            conn.execute(
                "INSERT OR IGNORE INTO paper_old_folders (paper_id, old_folder) VALUES (?, ?)",
                (paper_id, folder),
            )

    def _reparent_old_folders(
        self, conn: sqlite3.Connection, from_paper_id: int, to_paper_id: int
    ) -> None:
        """Move `from_paper_id`'s folder history onto `to_paper_id`. Used by the
        duplicate merge, where the rows already exist and `old_folder` is globally
        UNIQUE — so they must be re-parented, not re-inserted. The same UNIQUE
        keeps the move collision-free: a folder `to_paper_id` records cannot also
        be held by `from_paper_id`."""
        conn.execute(
            "UPDATE paper_old_folders SET paper_id = ? WHERE paper_id = ?",
            (to_paper_id, from_paper_id),
        )

    def _log_paper_change(
        self,
        conn: sqlite3.Connection,
        paper_id: int,
        paper_key: str,
        operation: str,
        actor: Actor,
        *,
        field: str | None = None,
        old_value: str | None = None,
        new_value: str | None = None,
        created_at: str | None = None,
    ) -> None:
        """Log one paper change, and move the revision the literature families sign.

        Every paper write logs each field it changed here, so this is where the
        `literature` revision moves (sharing.md §"Preview validity").
        """
        self._log_target_change(
            conn,
            target_kind="paper",
            target_id=str(paper_id),
            target_label_snapshot=paper_key,
            operation=operation,
            actor=actor,
            field=field,
            old_value=old_value,
            new_value=new_value,
            created_at=created_at,
        )
        self._bump_revision_in_conn(conn, "literature", actor=actor)

    def _normalize_author_name(self, value: str) -> str:
        lowered = value.casefold()
        lowered = re.sub(r"[^\w\s]", " ", lowered, flags=re.UNICODE)
        return re.sub(r"\s+", " ", lowered).strip()

    # ---- Shared-state install helpers ------------------------------------

    def apply_shared_literature_entries(
        self, rows: Sequence[Mapping[str, Any]]
    ) -> tuple[dict[str, str], ...]:
        """Install the `literature_entry` family.

        One row per published paper, in the family's field shape: the citation
        identifiers,
        the project-authored metadata, and the `authors`, `tags` and `notes`
        child collections. A row sharing any canonical identifier with a paper
        this workspace already holds *is* that paper, through the same
        identifier-merge path the interactive upsert uses; a row matching none
        is registered, and one whose identifiers name more than one paper is
        refused with `ConflictError`. `folder` does not travel — the receiving side allocates
        its own — and neither does the retrieved source material, which is
        reconstructed from the citation. A paper's `tier`, `main_tex` and
        `eq_index_status` are this workspace's own, and no row's `tier` key is
        read: a written row keeps the three as it holds them, and a registered
        paper takes the column defaults, tier 1 among them.

        Returns the projection-folder renames the merges caused, as
        ``{old_folder, new_folder}`` pairs in the shape ``_projection`` uses.
        Moving a directory is a filesystem operation and this runs inside the
        install's write transaction, so the caller performs each move —
        `LiteratureCatalog.move_projection_folder` — in the `finishing` phase
        (`sharing.md` §"Bulk helpers and their order").
        """
        return self._apply_shared_papers(rows)

    def apply_shared_restricted_literature_entries(
        self, rows: Sequence[Mapping[str, Any]]
    ) -> tuple[dict[str, str], ...]:
        """Install the `restricted_literature_entry` family.

        The `literature_entry` field list over the `do_not_build` rows, so the
        same write and the same folder renames returned; the family is separate
        because its scope key gates it.
        """
        return self._apply_shared_papers(rows)

    def delete_shared_literature_entries(
        self, identities: Sequence[Mapping[str, str]]
    ) -> tuple[str, ...]:
        """Delete the `buildable` papers a sharing install's result drops.

        Each paper is named by its canonical identifiers, `{column: value}`, and
        is the row sharing any of them. Its authors, tags, old folders and note
        rows go with it. Returns the projection folders of the deleted papers,
        which the install removes in its `finishing` phase (sharing.md §"Bulk
        helpers and their order").
        """
        return self._delete_shared_papers(identities)

    def delete_shared_restricted_literature_entries(
        self, identities: Sequence[Mapping[str, str]]
    ) -> tuple[str, ...]:
        """Delete the `do_not_build` papers a sharing install's result drops.

        The same deletion as `delete_shared_literature_entries`, over the family
        its scope key gates.
        """
        return self._delete_shared_papers(identities)

    def _delete_shared_papers(
        self, identities: Sequence[Mapping[str, str]]
    ) -> tuple[str, ...]:
        if not identities:
            return ()
        self._require_initialized()
        folders: list[str] = []
        with self._write_transaction() as conn:
            for identifiers in identities:
                for row in self._find_paper_rows(conn, identifiers):
                    folders.append(str(row["folder"]))
                    conn.execute(
                        "DELETE FROM papers WHERE paper_id = ?", (int(row["paper_id"]),)
                    )
        return tuple(sorted(set(folders)))

    def _apply_shared_papers(
        self, rows: Sequence[Mapping[str, Any]]
    ) -> tuple[dict[str, str], ...]:
        """Register or update each published paper and replace its child rows."""
        if not rows:
            return ()
        self._require_initialized()
        now = utc_now()
        renames: list[dict[str, str]] = []
        with self._write_transaction() as conn:
            for row in rows:
                identifiers = self._normalize_paper_identifiers(row)
                try:
                    matches = self._find_paper_rows(conn, identifiers)
                    merged = self._merge_shared_paper_identity(conn, matches, identifiers)
                except ConflictError as exc:
                    # Name the unit: one conflicting literature row otherwise
                    # rolls the whole install back with a column name and no
                    # way to attribute it to a checkpoint's unit.
                    raise ConflictError(
                        f"literature_entry {self._paper_key(identifiers)!r}: {exc}"
                    ) from exc
                if merged is not None:
                    existing, merged_ids = merged
                    paper_id = int(existing["paper_id"])
                    folder, rename = self._shared_paper_folder(
                        conn, existing, merged_ids
                    )
                    if rename is not None:
                        renames.append(rename)
                        self._reparent_shared_paper_notes_in_conn(
                            conn,
                            paper_id=paper_id,
                            old_folder=rename["old_folder"],
                            new_folder=rename["new_folder"],
                        )
                    conn.execute(
                        """
                        UPDATE papers SET
                            inspire_texkey = ?, arxiv_id = ?, doi = ?, folder = ?,
                            title = ?, authors_json = ?, abstract = ?,
                            publication_year = ?, bibtex = ?, relevance = ?,
                            build_policy = ?, added_at = ?, updated_at = ?
                        WHERE paper_id = ?
                        """,
                        (
                            *self._shared_paper_values(row, merged_ids, folder),
                            paper_id,
                        ),
                    )
                else:
                    paper_key = self._paper_key(identifiers)
                    folder = self._unique_paper_folder(
                        conn, self._sanitize_paper_folder(paper_key), paper_key
                    )
                    conn.execute(
                        """
                        INSERT INTO papers (
                            inspire_texkey, arxiv_id, doi, folder, title,
                            authors_json, abstract, publication_year, bibtex,
                            relevance, build_policy, added_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        self._shared_paper_values(row, identifiers, folder),
                    )
                    paper_id = int(
                        conn.execute("SELECT last_insert_rowid()").fetchone()[0]
                    )
                self._replace_paper_authors(
                    conn, paper_id, self._shared_paper_authors(row)
                )
                self._replace_paper_tags(
                    conn, paper_id, self._normalize_text_list(row.get("tags"))
                )
                self._apply_shared_paper_notes_in_conn(
                    conn,
                    paper_id=paper_id,
                    folder=folder,
                    notes=row.get("notes") or (),
                )
        return tuple(renames)

    def _merge_shared_paper_identity(
        self,
        conn: sqlite3.Connection,
        matches: Sequence[sqlite3.Row],
        identifiers: Mapping[str, str | None],
    ) -> tuple[sqlite3.Row, dict[str, str | None]] | None:
        """The local row a published unit *is*, with the merged identifiers.

        ``None`` when this workspace holds no row sharing any of the unit's
        canonical identifiers, which is a registration rather than a merge. A
        unit whose identifiers name more than one row is refused: an install
        never merges two rows (`sharing.md` §"Bulk helpers and their order").
        """
        if not matches:
            return None
        if len(matches) > 1:
            raise ConflictError(
                "its identifiers name "
                + str(len(matches))
                + " papers in this workspace, "
                + ", ".join(sorted(str(row["folder"]) for row in matches))
                + "; an install never merges two papers into one. Remove one of "
                "them, or change its identifiers, and apply again."
            )
        existing = matches[0]
        merged_ids = self._merge_identifier_dicts(
            self._identifiers_from_row(existing), identifiers
        )
        return existing, merged_ids

    def _shared_paper_folder(
        self,
        conn: sqlite3.Connection,
        existing: sqlite3.Row,
        merged_ids: Mapping[str, str | None],
    ) -> tuple[str, dict[str, str] | None]:
        """The folder the row keeps, reallocated when a merge raised its key.

        A published unit may carry a higher-priority identifier than the local
        row holds, which moves the `paper_key` the projection folder is named
        for; the old name joins `paper_old_folders` so the disk link stays
        resolvable. Returns the folder and, when it moved, the rename for the
        caller to perform on disk.
        """
        folder = str(existing["folder"])
        current_key = self._paper_key(self._identifiers_from_row(existing))
        merged_key = self._paper_key(merged_ids)
        if merged_key == current_key:
            return folder, None
        candidate = self._unique_paper_folder(
            conn,
            self._sanitize_paper_folder(merged_key),
            merged_key,
            int(existing["paper_id"]),
        )
        if candidate == folder:
            return folder, None
        self._insert_old_folders(conn, int(existing["paper_id"]), [folder])
        return candidate, {"old_folder": folder, "new_folder": candidate}

    def _shared_paper_values(
        self,
        row: Mapping[str, Any],
        identifiers: Mapping[str, str | None],
        folder: str,
    ) -> tuple[Any, ...]:
        """The `papers` column values one published unit writes, in column order."""
        build_policy = str(row.get("build_policy") or "buildable")
        if build_policy not in ("buildable", "do_not_build"):
            raise ValidationError("build_policy must be 'buildable' or 'do_not_build'.")
        authors = self._shared_paper_authors(row)
        year = row.get("publication_year")
        return (
            identifiers["inspire_texkey"],
            identifiers["arxiv_id"],
            identifiers["doi"],
            folder,
            self._require_text("title", str(row.get("title") or "")),
            json.dumps(authors),
            str(row.get("abstract") or ""),
            None if year in ("", None) else int(year),
            str(row.get("bibtex") or ""),
            self._optional_text(row.get("relevance")),
            build_policy,
            str(row.get("added_at") or utc_now()),
            str(row.get("updated_at") or utc_now()),
        )

    @staticmethod
    def _shared_paper_authors(row: Mapping[str, Any]) -> list[str]:
        """The published `authors` collection as names in position order."""
        entries = [
            entry for entry in (row.get("authors") or []) if isinstance(entry, Mapping)
        ]
        ordered = sorted(entries, key=lambda entry: int(entry.get("position") or 0))
        return [str(entry.get("name") or "") for entry in ordered]
