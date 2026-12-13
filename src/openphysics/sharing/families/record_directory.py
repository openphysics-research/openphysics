"""The `record_directory` family: one immutable per-round record directory.

Shape `directory`, identity the directory's project-relative path. A round's
record directory is what
its report cites, and reports cite it as a whole, so it is one unit rather than
one unit per file: a conflicting incoming record directory is renamed entire and
its members keep their relative paths inside it.

A directory is captured only once its round is closed — a `communications` row of
`kind='report'` names it in its `artifacts` list (`sharing.md` §"Capture"). A
directory an open round is still writing into has no report to cite it and waits
for the next checkpoint. A report's citation is a live reference: the reports
that arrive with a directory a Pull kept both of cite its deterministic rename,
and a report both sides held keeps citing the original name, so the rename of a
cited directory is closed too.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Container, Mapping
from typing import Any

from ...errors import ValidationError
from ..canonical import is_contained_path
from . import _rows
from .research_file import base_kind, listed, path_kind
from ..types import (
    CaptureContext,
    DirectoryPlan,
    FamilyCategory,
    FamilyShape,
    ReferenceKind,
)


#: The two project-relative roots holding per-round record directories. A cited
#: path outside them is not this family's: `.openphysics/record/` is the only
#: place the record convention writes.
RECORD_BASES: tuple[str, ...] = (
    ".openphysics/record/calculations",
    ".openphysics/record/code",
)

#: The report-payload artifact kind naming a record directory rather than a
#: written file.
RECORD_DIR_ARTIFACT_KIND = "record_dir"

#: The suffix a keep-both rename appends to a record directory's name: `_<c8>`,
#: then `_<n>` from 2 while that name holds other content (`sharing.md`
#: §"Deterministic renames").
_KEPT_BOTH_SUFFIX = re.compile(r"_[0-9a-f]{8}(?:_[2-9]|_[1-9][0-9]+)?$")

#: Reports read per page while collecting citations.
_REPORT_PAGE = 500

#: The family's rows of the Reference Classification table.
REFERENCES: Mapping[str, ReferenceKind] = {"path": "snapshot"}

#: The published directory object's fields and their shapes.
_FIELDS: Mapping[str, _rows.Shape] = {
    "path": _rows.TEXT,
    "entries": _rows.MEMBER_LISTING,
}


def cited_record_directories(context: CaptureContext) -> tuple[str, ...]:
    """Every record directory a report cites, as sorted project-relative paths.

    The citation is the closure signal: a report names the directory its round
    recorded into, which is also what binds an incoming report's cited path to
    the directory the install wrote. The reports are read on the capture's
    snapshot, so a directory is planned only with the report that closes it.
    """
    cited: set[str] = set()
    after: int | None = None
    with _rows.read_connection(context) as conn:
        while True:
            page = context.store.list_communications(
                kind="report",
                limit=_REPORT_PAGE,
                after_rowid=after,
                include_rowid=True,
                conn=conn,
            )
            if not page:
                break
            for report in page:
                payload = report.get("payload") or {}
                for artifact in payload.get("artifacts") or []:
                    reference = _cited(artifact)
                    if reference:
                        cited.add(reference)
            after = page[-1].get("_rowid")
            if after is None:
                break
    return tuple(sorted(cited))


def rebind_citations(payload: Mapping[str, Any], renames: Mapping[str, str]) -> dict[str, Any]:
    """A report's payload whose record-directory citations follow ``renames``.

    A `record_dir` artifact names its directory by path as a live reference, so
    reports that arrive with a kept-both directory cite its rename.
    ``renames`` maps a
    directory's path to the path it was installed under; every other artifact
    and key is as written.
    """
    artifacts = payload.get("artifacts")
    if not renames or not isinstance(artifacts, list):
        return dict(payload)
    rebound: list[Any] = []
    for artifact in artifacts:
        reference = _cited(artifact)
        if reference in renames:
            artifact = dict(artifact, ref=renames[reference])
        rebound.append(artifact)
    return dict(payload, artifacts=rebound)


def _cited(artifact: Any) -> str | None:
    """The record directory one report artifact cites, as a project-relative path."""
    if not isinstance(artifact, Mapping) or artifact.get("kind") != RECORD_DIR_ARTIFACT_KIND:
        return None
    reference = str(artifact.get("ref") or "").strip()
    return reference.replace("\\", "/") or None


def check_root(unit_id: str) -> None:
    """Refuse a record directory's unit id that is no root the family has.

    A record directory's root is a stored path naming one directory directly
    under one of `RECORD_BASES`, its parts taken by `/` alone, as `plans` names
    a directory there. Raises `ValidationError` for a unit id that is no path
    inside the project, and for one naming no directory under a record root.
    """
    if not is_contained_path(unit_id):
        raise ValidationError(
            f"record_directory: {unit_id!r} is not a path inside the project."
        )
    base, _, directory = unit_id.rpartition("/")
    if base not in RECORD_BASES or not directory:
        raise ValidationError(
            # The refusal of a record directory outside the record roots.
            f"record_directory: {unit_id!r} is not a directory under a record root."
        )


def is_closed(reference: str, cited: Container[str]) -> bool:
    """Whether the round a record directory records is closed.

    A report cites it, or cites the directory it is the keep-both rename of: a
    report both sides held keeps citing the original name, so a rename is
    followed back to it, through as many keep-both renames as the name carries.
    """
    candidate = reference
    while candidate not in cited:
        original = _KEPT_BOTH_SUFFIX.sub("", candidate, count=1)
        if original == candidate:
            return False
        candidate = original
    return True


class _RecordDirectoryFamily:
    """The closed rounds' record directories, each carried whole."""

    name = "record_directory"
    root_field = "path"
    category: FamilyCategory = "research_state"
    shape: FamilyShape = "directory"
    APPLY: str | None = None
    references = REFERENCES

    def plans(self, context: CaptureContext) -> tuple[DirectoryPlan, ...]:
        """One plan per directory under a record root whose round is closed."""
        root = context.paths.root
        cited = frozenset(cited_record_directories(context))
        plans: list[DirectoryPlan] = []
        for base in RECORD_BASES:
            records = root / base
            if base_kind(root, base) != "directory":
                continue
            for directory in listed(records) or ():
                if path_kind(directory) != "directory":
                    continue
                reference = f"{base}/{directory.name}"
                if not is_closed(reference, cited):
                    continue
                plans.append(
                    DirectoryPlan(
                        family=self.name,
                        unit_id=reference,
                        path=reference,
                        source=str(directory),
                        fields={"path": reference},
                    )
                )
        return tuple(sorted(plans, key=lambda plan: plan.unit_id))

    def root_is_file(self, unit: Mapping[str, Any]) -> bool:
        """A record directory is always a directory.

        Its field list is `path` and `entries`: a unit carrying a root kind
        claims a shape this family does not have, and is refused.
        """
        if "root_kind" in unit:
            raise ValidationError(
                "record_directory: a record directory carries no root_kind, "
                f"not {unit['root_kind']!r}."
            )
        return False

    def file_root_object(self, listing: Mapping[str, Any]) -> str | None:
        """A record directory is always a directory, so it is never one file.

        The published object is checked against the field list here, where every
        published record directory is placed: the family has no `deserialize`.
        """
        _rows.check_shape(listing, self.name, _FIELDS)
        return None

    def published(
        self,
        context: CaptureContext,
        roots: Mapping[str, tuple[str | None, list[list[str]]]],
        read: Callable[[str], bytes],
    ) -> dict[str, dict[str, Any]]:
        """Every record directory a checkpoint's database holds, as published.

        A record directory has no row of its own: its root row names it by its
        path, which is its one field, and its members are its listing. A root
        row carrying an object claims a file root, which this family does not
        have, and its path is a root `check_root` admits.
        """
        units: dict[str, dict[str, Any]] = {}
        for unit_id, (root_object, entries) in sorted(roots.items()):
            check_root(unit_id)
            payload: dict[str, Any] = {"path": unit_id, "entries": entries}
            if root_object is not None:
                self.root_is_file({"root_kind": "file"})
            self.file_root_object(payload)
            units[unit_id] = payload
        return units


FAMILY = _RecordDirectoryFamily()

#: A directory family's object is its member listing and its own fields, and a
#: record directory has no database row: nothing takes shared rows for it.
APPLY = FAMILY.APPLY


__all__ = [
    "APPLY",
    "FAMILY",
    "RECORD_BASES",
    "RECORD_DIR_ARTIFACT_KIND",
    "REFERENCES",
    "check_root",
    "cited_record_directories",
    "is_closed",
    "rebind_citations",
]
