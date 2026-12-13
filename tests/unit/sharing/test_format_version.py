"""The one format version this build reads: the format is at version 1, and a
checkpoint at any other version is unsupported. What a file family carries,
the record roots and the bound on a value's nesting are part of the format:
the constants they are read from change only with its version. The refusals a
reader makes of a checkpoint read the constants of the second statement, which
change only with the number of the reader's rules."""

from __future__ import annotations

from typing import Any

import pytest

from openphysics.errors import CheckpointInvalidError, CheckpointUnsupportedError
from openphysics.sharing import READER_RULES, SHARING_FORMAT_VERSION, canonical, database
from openphysics.sharing.canonical import canonical_json, object_hash
from openphysics.sharing.families import (
    FAMILY_REGISTRY,
    main_agent_file,
    record_directory,
    research_file,
    user_note_file,
)
from openphysics.sharing.origin import parse_checkpoint
from openphysics.store import sessions

import checkpoint_lab

#: One empty checkpoint database the payloads name.
_DATABASE = checkpoint_lab.a_database()


def a_payload(**overrides: Any) -> dict[str, Any]:
    payload = checkpoint_lab.payload(checkpoint_lab.a_manifest(checkpoint_lab.record(_DATABASE)))
    payload.update(overrides)
    return payload


def _parse(payload: dict[str, Any]):
    raw = canonical_json(payload)
    return parse_checkpoint(object_hash(raw), raw)


def test_the_format_version_is_the_first() -> None:
    assert SHARING_FORMAT_VERSION == 1


def test_a_payload_at_the_current_version_reads() -> None:
    assert _parse(a_payload()).format_version == SHARING_FORMAT_VERSION


def test_a_version_above_this_builds_is_unsupported() -> None:
    with pytest.raises(CheckpointUnsupportedError):
        _parse(a_payload(format_version=SHARING_FORMAT_VERSION + 1))


def test_a_version_below_this_builds_is_unsupported() -> None:
    with pytest.raises(CheckpointUnsupportedError):
        _parse(a_payload(format_version=SHARING_FORMAT_VERSION - 1))


def test_a_version_that_is_not_an_integer_is_a_structural_fault() -> None:
    with pytest.raises(CheckpointInvalidError):
        _parse(a_payload(format_version="1"))


#: The format version the statement below is of.
_STATED_AT = 1

#: The constants a file family's `carries`, the record roots and the bound on a
#: value's nesting are read from, as they stand at format version `_STATED_AT`
#: (sharing.md § Format versioning): each file family's anchor kinds, its path
#: class, the record roots, and the bound.
_CARRIED: dict[str, Any] = {
    "anchors": {
        "research_file": ("project", "working_dir", "paper_dir"),
        "user_note_file": ("project",),
        "main_agent_file": ("project",),
        "restricted_literature_file": ("paper_dir",),
    },
    "PROJECT_ROOT_FILES": ("Manifest.toml", "Project.toml", "requirements.txt"),
    "PREAMBLE_PATH": ".openphysics/preamble.tex",
    "WRITE_UP_BASE": "write-up",
    "user_note_file.BASE": "user-notes",
    "main_agent_file.BASE": ".openphysics/main_agent",
    "LOCAL_DIR_NAMES": frozenset(
        {".venv", "build", "dist", "out", "node_modules", "__pycache__", ".pytest_cache"}
    ),
    "TARGET_STAMP_NAME": ".openphysics-target",
    "WORKING_DIR_KINDS": ("calculations", "code"),
    "PAPER_NOTE_SUFFIX": ".md",
    "RECORD_BASES": (".openphysics/record/calculations", ".openphysics/record/code"),
    "NESTING_BOUND": 100,
}


def _carried() -> dict[str, Any]:
    """The same constants as this build holds them."""
    return {
        "anchors": {
            name: family.anchors
            for name, family in FAMILY_REGISTRY.items()
            if family.shape == "file"
        },
        "PROJECT_ROOT_FILES": research_file.PROJECT_ROOT_FILES,
        "PREAMBLE_PATH": research_file.PREAMBLE_PATH,
        "WRITE_UP_BASE": research_file.WRITE_UP_BASE,
        "user_note_file.BASE": user_note_file.BASE,
        "main_agent_file.BASE": main_agent_file.BASE,
        "LOCAL_DIR_NAMES": research_file.LOCAL_DIR_NAMES,
        "TARGET_STAMP_NAME": research_file.TARGET_STAMP_NAME,
        "WORKING_DIR_KINDS": research_file.WORKING_DIR_KINDS,
        "PAPER_NOTE_SUFFIX": research_file.PAPER_NOTE_SUFFIX,
        "RECORD_BASES": record_directory.RECORD_BASES,
        "NESTING_BOUND": canonical.NESTING_BOUND,
    }


def test_what_a_file_family_carries_changes_only_with_the_format_version() -> None:
    """A build that carries more or less than these writes checkpoints another
    build reads as `invalid`, so the constants stand as stated while the format
    is at the version the statement is of; a change to one is a change of the
    format, which states them anew at its own version."""
    if SHARING_FORMAT_VERSION == _STATED_AT:
        assert _carried() == _CARRIED


#: The number of the reader's rules the statement below is of.
_RULES_STATED_AT = 1

#: The constants the refusals of a checkpoint's reader read, as they stand at
#: `READER_RULES` `_RULES_STATED_AT`: those a file family carries by, the record
#: roots and the bound, and what a checkpoint's database leaves empty, the
#: placeholder roster a session's helper writes there among it.
_READ_UNDER: dict[str, Any] = {
    **_CARRIED,
    "_EMPTY_TABLES": (
        "project_guidance",
        "project_state_revisions",
        "provider_artifact_manifests",
        "version_transitions",
        "turns",
        "session_artifact_records",
        "paper_old_folders",
        "sharing_publish_attempts",
        "sharing_install_state",
    ),
    "_EMPTY_COLUMNS": {
        "agent_sessions": (
            "transcript_path",
            "session_id_from_transcript",
            "role_attribution_from_transcript",
            "attribution_drift_diagnostic",
            "current_turn_started_at",
            "full_snapshot_served_at",
            "composed_bundle_hash",
            "last_served_revisions",
            "last_served_settings",
            "last_served_at",
            "last_served_instructions",
            "last_served_digest",
        ),
        "delegation_events": ("child_session_id_from_transcript", "attribution_drift_diagnostic"),
        "change_log": ("turn_id",),
        "sharing_origins": ("folder_path", "last_seen_at"),
    },
    "_SHARED_STATE_KEYS": (
        "extension.graph_fold_state",
        "wizard.onboarded_files",
        "wizard.onboarded_transcripts",
        "composition.role_set_key_spine",
    ),
    "_LOCAL_IMPORT_KEYS": {
        "wizard.onboarded_files": ("origin",),
        "wizard.onboarded_transcripts": ("input_url", "error"),
    },
    "_TRANSCRIPTS_KEY": "wizard.onboarded_transcripts",
    "_IMPORTED": "imported",
    "SHARED_STAFFING_PLACEHOLDER_JSON": '{"unavailable": true}',
}


def _read_under() -> dict[str, Any]:
    """The same constants as this build holds them."""
    return {
        **_carried(),
        "_EMPTY_TABLES": database._EMPTY_TABLES,
        "_EMPTY_COLUMNS": dict(database._EMPTY_COLUMNS),
        "_SHARED_STATE_KEYS": database._SHARED_STATE_KEYS,
        "_LOCAL_IMPORT_KEYS": dict(database._LOCAL_IMPORT_KEYS),
        "_TRANSCRIPTS_KEY": database._TRANSCRIPTS_KEY,
        "_IMPORTED": database._IMPORTED,
        "SHARED_STAFFING_PLACEHOLDER_JSON": sessions.SHARED_STAFFING_PLACEHOLDER_JSON,
    }


def test_what_a_reader_refuses_changes_only_with_the_number_of_its_rules() -> None:
    """A reader whose refusals read other constants than these refuses what the
    rules took, or takes what they refused, so a materialization made under the
    one is not the other's to reuse: the constants stand as stated while the
    reader's rules are at the number the statement is of, and a change to one
    moves the number, which states them anew at its own."""
    if READER_RULES == _RULES_STATED_AT:
        moved = sorted(
            name for name, value in _READ_UNDER.items() if _read_under().get(name) != value
        )
        assert not moved, (
            f"{', '.join(moved)} moved while the reader's rules stand at "
            f"READER_RULES = {_RULES_STATED_AT}: a change to what a reader refuses moves "
            "READER_RULES, and this statement is made anew at the new number"
        )
        assert set(_read_under()) == set(_READ_UNDER)
