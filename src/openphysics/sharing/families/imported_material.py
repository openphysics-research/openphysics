"""The `imported_material` family: one import root, carried whole.

Shape `directory`, identity the manifest row's born-with `import_id`. A
non-standard literature import
has an identity independent of its filename: nothing about a copied file or a
rendered conversation is canonical the way a citation is.

One unit per `wizard.onboarded_files` row and one per `wizard.onboarded_transcripts`
row whose status is `imported`. A transcript row that failed, was a duplicate, or
named an unsupported source has no directory on disk and is not a unit. What the
row records about *this machine's* import — the host path it was copied from, the
as-typed URL, the status and the error — stays local; the conversation's own
metadata travels from the import's `import.json`.

An import root copied from a single file is carried as that one file: its listing
holds one entry under the file's own name, and the unit's `root_kind` says the
root is the file rather than a directory holding it.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path, PurePath, PurePosixPath
from typing import Any

from ...errors import ValidationError
from ..origin import is_contained_path
from . import _rows
from .research_file import base_kind, path_kind, read_file
from ..types import (
    CaptureContext,
    DirectoryPlan,
    FamilyCategory,
    FamilyShape,
    ReferenceKind,
    SharedRow,
)


#: The `source` value each manifest supplies: a copied file or directory, or an
#: imported conversation.
COPY_SOURCE = "copy"
SHARE_SOURCE = "share"

#: The field a `copy` unit carries when its import root is one copied file, and
#: its value. A file root lists one entry under its own name, which is also what
#: a directory of that name holding one file of that name lists, so the field is
#: what tells the two apart; a directory root carries no such field.
ROOT_KIND_FIELD = "root_kind"
FILE_ROOT = "file"

#: The metadata file a share import writes beside its rendered transcript. Its
#: keys are the conversation's own facts, so they travel from here rather than
#: from the manifest row.
IMPORT_METADATA_NAME = "import.json"

#: The published fields a `share` unit takes from `import.json`, as
#: `(published name, metadata key)`.
SHARE_FIELDS: tuple[tuple[str, str], ...] = (
    ("share_url", "share_url"),
    ("share_source", "source"),
    ("title", "title"),
    ("fetched_at", "fetched_at"),
    ("raw_sha256", "raw_sha256"),
    ("turn_count", "turn_count"),
    ("omitted_count", "omitted_count"),
)

#: The import root's parent directory, and the directory under it holding the
#: share imports.
IMPORTS_DIR = "openphysics-imports"
SHARE_DIR = "transcripts"

#: The published object's fields and their shapes. `root_kind` is present on a
#: file root alone, and the share fields on a `share` unit alone.
_FIELDS: Mapping[str, _rows.Shape] = {
    "import_id": _rows.TEXT,
    "source": _rows.one_of(COPY_SOURCE, SHARE_SOURCE),
    "build_policy": _rows.TEXT,
    "root": _rows.TEXT,
    ROOT_KIND_FIELD: _rows.TEXT,
    "entries": _rows.MEMBER_LISTING,
    "share_url": _rows.TEXT,
    "share_source": _rows.TEXT,
    "title": _rows.TEXT,
    "fetched_at": _rows.TEXT,
    "raw_sha256": _rows.TEXT,
    "turn_count": _rows.INTEGER,
    "omitted_count": _rows.INTEGER,
}

#: The fields a unit may leave out.
_CONDITIONAL: tuple[str, ...] = (
    ROOT_KIND_FIELD,
    *(published for published, _ in SHARE_FIELDS),
)

#: The family's rows of the Reference Classification table.
REFERENCES: Mapping[str, ReferenceKind] = {
    "root": "snapshot",
    "share_url": "snapshot",
    "raw_sha256": "snapshot",
    "title": "prose",
}


def _read_import_metadata(directory: Path) -> dict[str, Any]:
    """The import's own `import.json`, or an empty mapping where it holds none.

    A file that is not there, does not parse or is not an object holds no
    metadata; one that cannot be read refuses, naming it.
    """
    raw = read_file(directory / IMPORT_METADATA_NAME)
    if raw is None:
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _member_metadata(
    entries: list[list[str]], read: Callable[[str], bytes]
) -> dict[str, Any]:
    """A share import's `import.json` read from its member's object, or an empty
    mapping where the root holds none or it does not parse or is not an object,
    as `_read_import_metadata` reads the file."""
    member = next(
        (object_hash for path, object_hash in entries if path == IMPORT_METADATA_NAME),
        None,
    )
    if member is None:
        return {}
    try:
        data = json.loads(read(member).decode("utf-8"))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _posix(relative: str) -> str:
    """A manifest row's stored path in the POSIX form a unit publishes.

    The path is read as this platform writes one, so a row stored with the
    platform's own separator publishes under `/`.
    """
    return PurePath(relative).as_posix() if relative else ""


def _base_there(root: Path, relative: str) -> bool:
    """Whether the base an import root sits in is a directory, links followed.

    The base (`openphysics-imports/`, or its share directory) is followed where
    it is a link; the root itself is not (`sharing.md` §"Capture").
    """
    parent = PurePosixPath(relative).parent.as_posix()
    return parent == "." or base_kind(root, parent) == "directory"


def _copy_plans(context: CaptureContext, family: str) -> list[DirectoryPlan]:
    """One plan per copied import root the files manifest records."""
    root = context.paths.root
    plans: list[DirectoryPlan] = []
    with _rows.read_connection(context) as conn:
        rows = context.store.onboarded_files_in_conn(conn)
    for row in rows:
        import_id = str(row.get("import_id") or "").strip()
        relative = _posix(str(row.get("path") or "").strip())
        if not import_id or not relative or not _base_there(root, relative):
            continue
        source = root / relative
        kind = path_kind(source)
        if kind not in ("file", "directory"):
            continue
        fields: dict[str, Any] = {
            "import_id": import_id,
            "source": COPY_SOURCE,
            "build_policy": str(row.get("build_policy") or "do_not_build"),
            "root": relative,
        }
        if kind == "file":
            fields[ROOT_KIND_FIELD] = FILE_ROOT
        plans.append(
            DirectoryPlan(
                family=family,
                unit_id=import_id,
                path=relative,
                source=str(source),
                fields=fields,
            )
        )
    return plans


def _share_plans(context: CaptureContext, family: str) -> list[DirectoryPlan]:
    """One plan per imported conversation the transcripts manifest records."""
    root = context.paths.root
    plans: list[DirectoryPlan] = []
    with _rows.read_connection(context) as conn:
        rows = context.store.onboarded_transcripts_in_conn(conn)
    for row in rows:
        if str(row.get("status")) != "imported":
            continue
        import_id = str(row.get("import_id") or "").strip()
        relative = _posix(str(row.get("dir") or "").strip())
        if not import_id or not relative or not _base_there(root, relative):
            continue
        source = root / relative
        if path_kind(source) != "directory":
            continue
        fields: dict[str, Any] = {
            "import_id": import_id,
            "source": SHARE_SOURCE,
            "build_policy": str(row.get("build_policy") or "do_not_build"),
            "root": relative,
        }
        metadata = _read_import_metadata(source)
        for published, key in SHARE_FIELDS:
            value = metadata.get(key)
            if value is not None and _FIELDS[published].problem(value, published) is None:
                fields[published] = value
        plans.append(
            DirectoryPlan(
                family=family,
                unit_id=import_id,
                path=relative,
                source=str(source),
                fields=fields,
            )
        )
    return plans


class _ImportedMaterialFamily:
    """The import roots under `openphysics-imports/`, each carried whole."""

    name = "imported_material"
    root_field = "root"
    category: FamilyCategory = "research_state"
    shape: FamilyShape = "directory"
    APPLY: str | None = "apply_shared_imported_materials"
    references = REFERENCES

    def plans(self, context: CaptureContext) -> tuple[DirectoryPlan, ...]:
        plans = [*_copy_plans(context, self.name), *_share_plans(context, self.name)]
        return tuple(sorted(plans, key=lambda plan: plan.unit_id))

    def root_is_file(self, unit: Mapping[str, Any]) -> bool:
        """Whether the import root a plan's fields or a published unit names is one file.

        `root_kind` is `file` on a `copy` unit whose root is one copied file and
        absent on a directory root. Any other value, or `file` on a `share` unit,
        is a kind this family does not admit.
        """
        if ROOT_KIND_FIELD not in unit:
            return False
        kind = unit[ROOT_KIND_FIELD]
        source = unit.get("source")
        if kind != FILE_ROOT or source != COPY_SOURCE:
            raise ValidationError(
                f"imported_material: {ROOT_KIND_FIELD} is {FILE_ROOT!r} on a "
                f"{COPY_SOURCE!r} unit or absent, not {kind!r} on a {source!r} unit."
            )
        return True

    def file_root_object(self, listing: Mapping[str, Any]) -> str | None:
        """The object a published file root is, or `None` for a directory root.

        A file root lists exactly one entry, under the root's own name, and that
        entry's object is the file written at the root itself — by a
        materialization at the manifest entry's path, and by an install at the
        root's installed path.
        """
        if not self.root_is_file(listing):
            return None
        name = PurePosixPath(str(listing.get("root") or "")).name
        entries = listing.get("entries")
        if (
            not isinstance(entries, list)
            or len(entries) != 1
            or not isinstance(entries[0], list)
            or len(entries[0]) != 2
            or entries[0][0] != name
            or not isinstance(entries[0][1], str)
        ):
            raise ValidationError(
                f"imported_material: the file root {listing.get('import_id')!r} "
                f"does not list exactly its own file, {name!r}."
            )
        return entries[0][1]

    def deserialize(self, payload: Mapping[str, Any]) -> SharedRow:
        """One published object as the row `apply_shared_imported_materials` takes.

        The member listing is the install's file phase's business; what the owner
        needs is the manifest side, which it projects back into the row shape
        `wizard.onboarded_files` or `wizard.onboarded_transcripts` holds. The
        object is checked against the field list first, its root against the
        import root's path class, and its root kind with them.
        """
        _rows.check_shape(payload, self.name, _FIELDS, optional=_CONDITIONAL)
        if not payload["import_id"].strip():
            raise ValidationError(f"{self.name}: 'import_id' is empty.")
        source = payload["source"]
        if source == COPY_SOURCE:
            carried = [published for published, _ in SHARE_FIELDS if published in payload]
            if carried:
                raise ValidationError(
                    f"{self.name}: {carried[0]!r} is a field of a {SHARE_SOURCE!r} "
                    f"unit, not of a {COPY_SOURCE!r} one."
                )
        self.root_is_file(payload)
        if not root_in_class(payload["root"], source):
            raise ValidationError(
                f"{self.name}: the {source} import {payload['import_id']!r} names the "
                f"root {payload['root']!r}, which is not an import root."
            )
        return {key: value for key, value in payload.items() if key != "entries"}

    def published(
        self,
        context: CaptureContext,
        roots: Mapping[str, tuple[str | None, list[list[str]]]],
        read: Callable[[str], bytes],
    ) -> dict[str, dict[str, Any]]:
        """Every import a checkpoint's database holds, as published.

        The import's own fields come from its manifest row, as the plans read
        them in a workspace; its root row says whether the root is one file, and
        its member rows are a directory root's listing. A share import's fields
        are read from its `import.json` member, as the plans read that file in a
        workspace: ``read`` gives the member's bytes by their hash. A row whose
        import has no root row, or a root row naming no import, is refused.
        """
        rows: dict[str, tuple[str, Mapping[str, Any]]] = {}
        with _rows.read_connection(context) as conn:
            for row in context.store.onboarded_files_in_conn(conn):
                rows[str(row.get("import_id") or "").strip()] = (COPY_SOURCE, row)
            for row in context.store.onboarded_transcripts_in_conn(conn):
                if str(row.get("status")) == "imported":
                    rows[str(row.get("import_id") or "").strip()] = (SHARE_SOURCE, row)
        rows.pop("", None)
        stray = sorted(set(roots) - set(rows))
        if stray:
            raise ValidationError(
                f"{self.name}: the root {stray[0]!r} names no import the checkpoint holds."
            )
        units: dict[str, dict[str, Any]] = {}
        for import_id, (source, row) in sorted(rows.items()):
            if import_id not in roots:
                raise ValidationError(
                    f"{self.name}: the import {import_id!r} has no root in the checkpoint."
                )
            root_object, entries = roots[import_id]
            root = _posix(str(row.get("path" if source == COPY_SOURCE else "dir") or ""))
            payload: dict[str, Any] = {
                "import_id": import_id,
                "source": source,
                "build_policy": str(row.get("build_policy") or "do_not_build"),
                "root": root,
            }
            if root_object is not None:
                payload[ROOT_KIND_FIELD] = FILE_ROOT
                entries = [[PurePosixPath(root).name, root_object]]
            if source == SHARE_SOURCE:
                metadata = _member_metadata(entries, read)
                for published, key in SHARE_FIELDS:
                    value = metadata.get(key)
                    if value is not None and _FIELDS[published].problem(value, published) is None:
                        payload[published] = value
            payload["entries"] = entries
            units[import_id] = payload
        return units


def root_in_class(root: str, source: str) -> bool:
    """Whether ``root`` is an import root of ``source``'s path class.

    A `copy` root is `openphysics-imports/<name>`, one component other than the
    share directory; a `share` root is `openphysics-imports/transcripts/<slug>`.
    """
    if not is_contained_path(root):
        return False
    parts = root.split("/")
    if source == COPY_SOURCE:
        return len(parts) == 2 and parts[0] == IMPORTS_DIR and parts[1] != SHARE_DIR
    return len(parts) == 3 and parts[:2] == [IMPORTS_DIR, SHARE_DIR]


FAMILY = _ImportedMaterialFamily()

#: The store method that takes this family's rows: a directory family with a
#: manifest row behind it, so the import's own record is written even though its
#: files are staged (`sharing.md` §"Bulk helpers and their order", step 15).
APPLY = FAMILY.APPLY


__all__ = [
    "APPLY",
    "COPY_SOURCE",
    "FAMILY",
    "FILE_ROOT",
    "IMPORTS_DIR",
    "IMPORT_METADATA_NAME",
    "REFERENCES",
    "ROOT_KIND_FIELD",
    "SHARE_DIR",
    "SHARE_FIELDS",
    "SHARE_SOURCE",
]
