"""Unit tests for :mod:`openphysics.mcp.report_tools`.

This module owns:

- the four completion checks inside ``report.write`` (summary not
  ``INCOMPLETE``, success items satisfied, failure items negated,
  artifacts resolve on disk),
- the two-path subagent-attribution resolver
  (``hooks-and-scripts.md`` §"Subagent Attribution"), and
- the backend-fill of ``_attribution_layer`` into the report row's
  payload JSON so the transcript watcher can verify attribution
  assumptions still hold.

The MCP signature contract is unchanged: callers supply
``payload`` / ``state``; the harness PreToolUse hook may inject
``subagent_session_id`` (backend-injected, Layer 1). ``judge_prenode``
takes ``label / verdict / feedback / suggested_diff`` plus the same
backend-injected ``subagent_session_id`` kwarg.
"""

from __future__ import annotations

from contextlib import nullcontext

import re

from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

import openphysics.formatting as _formatting
from openphysics.errors import ValidationError
from openphysics.mcp import comm_tools
from openphysics.mcp.registry import collect_registry
from openphysics.service import BackendService


class _RecordingCommunicationsStore:
    def require_live_brief(self, brief_id, *, conn):
        pass

    def atomic_write_batch(self, **kwargs):
        return nullcontext()

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self._artifact_rows: list[dict] = []
        self._artifact_seq = 0
        self._existing_judgments: set[str] = {"judgment-1"}
        self._existing_nodes: set[str] = set()
        self.recorded_artifacts: list[dict] = []
        self._node_provenance: dict[str, str] = {}
        #: What the round-cap exhaustion check reads through the store.
        self.unapproved_products: list[str] = []
        #: The target every prenode of this double belongs to.
        self.prenode_owner: str | None = "target-1"

    def unapproved_products_for_target(self, **kwargs) -> list[str]:
        return list(self.unapproved_products)

    def queue_session_artifacts(self, artifacts: list[dict]) -> None:
        """Seed pending artifact records (what ``list_session_artifacts`` serves,
        until ``delete_session_artifact_records`` removes them by id)."""
        for item in artifacts:
            self._artifact_seq += 1
            self._artifact_rows.append({"record_id": self._artifact_seq, **dict(item)})

    def upsert_communication(self, **kwargs):
        self.calls.append(("upsert_communication", kwargs))
        return {
            "id": "report-1",
            "kind": kwargs["kind"],
            "role_set": kwargs.get("role_set"),
            "target_id": kwargs.get("target_id"),
            "round": kwargs.get("round"),
            "state": kwargs.get("state", "open"),
            "payload": dict(kwargs.get("payload") or {}),
        }

    def last_upsert_payload(self) -> dict:
        """Payload of the most recent ``upsert_communication`` call."""
        for name, kwargs in reversed(self.calls):
            if name == "upsert_communication":
                return kwargs.get("payload") or {}
        raise AssertionError("no upsert_communication call recorded")

    def get_communication(self, communication_id):
        return {"id": communication_id, "kind": "report", "payload": {}}

    def newest_provider_artifact_manifest_id(self, *, conn=None) -> str:
        return "manifest-fake"

    def list_manifest_role_set_entries(self, *, conn=None):
        # Minimal keying spine so the real ``_role_set_is_critic`` resolves the
        # role-set keys these tests use (#60). Each entry maps the key (as the
        # tests spell it, mixed-case included) to its real lowercase role ids so
        # the library ``reviews`` lookup matches.
        return [
            {"key": key, "roles": roles, "state_subscriptions": []}
            for key, roles in (
                ("Calculator", ["calculator"]),
                ("calculator", ["calculator"]),
                ("Calculator-Critic", ["calculator-critic"]),
                ("calculator-critic", ["calculator-critic"]),
                ("Analyst", ["analyst"]),
                ("analyst", ["analyst"]),
            )
        ]

    def get_node(self, label: str):
        if label not in self._existing_nodes:
            raise LookupError(f"node not found: {label}")
        return {"label": label}

    def get_prenode(self, label: str):
        """The ownership read ``comm.judge_prenode`` makes before it writes.

        Every prenode belongs to ``prenode_owner``; a test that sets it to
        another target id exercises the foreign-handle refusal."""
        return SimpleNamespace(draft_handle=label, origin_target_id=self.prenode_owner)

    def target_get(self, target_id: str, *, conn=None):
        return {"id": target_id, "label": f"Target {target_id}"}

    def judge_product(self, **kwargs):
        self.calls.append(("judge_product", kwargs))
        # Mirror the real store return shape (product_judgments.judge_product):
        # the resolved ref and label snapshot, not the raw argument.
        return {
            "judgment_id": "judgment-1",
            "node_id": "node-1",
            "product_kind": kwargs["product_kind"],
            "product_ref": kwargs["product_ref"],
            "node_label_snapshot": kwargs["product_ref"],
            "judged_hash": kwargs["hash"],
            "critic_role_set": kwargs["critic_role_set"],
            "verdict": kwargs["verdict"],
        }

    def record_session_artifact(self, **kwargs):
        self.calls.append(("record_session_artifact", kwargs))
        self.recorded_artifacts.append(dict(kwargs))

    def list_session_artifacts(self, subagent_session_id: str) -> list[dict]:
        self.calls.append((
            "list_session_artifacts",
            {"subagent_session_id": subagent_session_id},
        ))
        return [dict(row) for row in self._artifact_rows]

    def delete_session_artifact_records(self, record_ids) -> int:
        ids = [int(record_id) for record_id in record_ids]
        self.calls.append(
            ("delete_session_artifact_records", {"record_ids": ids})
        )
        before = len(self._artifact_rows)
        self._artifact_rows = [
            row for row in self._artifact_rows if row["record_id"] not in set(ids)
        ]
        return before - len(self._artifact_rows)

    def backfill_provenance_report_id(self, *, label: str, report_id: str) -> bool:
        self.calls.append(
            ("backfill_provenance_report_id", {"label": label, "report_id": report_id})
        )
        if label in self._node_provenance:
            return False
        self._node_provenance[label] = report_id
        return True

    def close_round_judgments(
        self,
        *,
        critic_role_set: str,
        round: int,
        target_id: str | None,
        revision: int | None = None,
        report_id: str,
    ) -> int:
        self.calls.append(
            (
                "close_round_judgments",
                {
                    "critic_role_set": critic_role_set,
                    "round": round,
                    "target_id": target_id,
                    "revision": revision,
                    "report_id": report_id,
                },
            )
        )
        return 1

    # Minimal _connect shim so judgment validation (uses
    # ``store._connect`` directly) can run inline against a tiny in-memory
    # judgments registry.
    def _connect(self):
        store = self

        class _StubConn:
            def __enter__(self_inner):
                return self_inner

            def __exit__(self_inner, *_):
                return False

            def execute(self_inner, _sql, params):
                judgment_id = params[0]
                return _StubCursor(judgment_id in store._existing_judgments)

        class _StubCursor:
            def __init__(self_inner, hit):
                self_inner._hit = hit

            def fetchone(self_inner):
                return ("judgment-id",) if self_inner._hit else None

        return _StubConn()


class _FakeBackend(SimpleNamespace):
    def __init__(self, store: _RecordingCommunicationsStore, project_root: Path) -> None:
        from openphysics.logging import NullProjectLogger

        super().__init__(
            store=store,
            paths=SimpleNamespace(root=project_root),
            formatting=_formatting,
            logger=NullProjectLogger(),
        )
        # Mirrors the durable binding: keyed by subagent id, or "__seq__" for
        # the id-less sequential path.
        self._active_briefs: dict[str, dict] = {}
        # Memo slot the borrowed ``_role_set_key_spine`` keys on.
        self._role_set_spine_memo = None
        self._role_set_readings_memo = None
        # The point-of-write prenode reads, as this double serves them: the real
        # ones are judgment joins the recording store does not model, and the
        # notes consume only their results. `unjudged` = never judged in a closed
        # round by this critic; `carried_failing` = judged, failing, and untouched
        # by the round being reported.
        self.unapproved_prenodes: list[str] = []
        self.unjudged_prenodes: list[str] = []
        self.unjudged_hashes: dict[str, str] = {}
        self.carried_failing_prenodes: list[str] = []
        # Records the boundary the carried-failing read was asked for, so a test
        # can pin which timestamp the round is bounded by.
        self.carried_failing_since: list[str] = []

    def set_active_brief(self, brief, *, subagent_session_id=None):
        key = subagent_session_id or "__seq__"
        if brief is None:
            self._active_briefs.pop(key, None)
        else:
            self._active_briefs[key] = dict(brief)

    def resolve_active_brief(self, subagent_session_id=None):
        if subagent_session_id is not None:
            brief = self._active_briefs.get(subagent_session_id)
            # No shared-slot fallback when an id is present (DF7-2).
            return (dict(brief), subagent_session_id, "1") if brief is not None else None
        seq = self._active_briefs.get("__seq__")
        # The sequential path resolves the binding's synthesized per-dispatch
        # ``seq:`` id — the artifact-bucket key, never stamped on the row.
        return (dict(seq), "seq:test-idless", "legacy") if seq is not None else None

    def get_active_brief(self, subagent_session_id=None):
        resolved = self.resolve_active_brief(subagent_session_id)
        return None if resolved is None else resolved[0]

    # Reuse the real role-set resolution / critic-classification (#60) so the
    # double exercises the production helper against its fake manifest, not a
    # stub. They depend only on the store's keying-spine reads.
    _role_set_readings = BackendService._role_set_readings
    _role_set_key_spine = BackendService._role_set_key_spine
    # The spine's persistent layer comes along: this store double answers none
    # of the state-value reads, so the borrowed helpers take their scan path.
    _ROLE_SET_SPINE_STATE_KEY = BackendService._ROLE_SET_SPINE_STATE_KEY
    _load_role_set_spine_record = BackendService._load_role_set_spine_record
    _write_role_set_spine_record = BackendService._write_role_set_spine_record
    _roles_for_role_set_key = BackendService._roles_for_role_set_key
    _role_set_is_critic = BackendService._role_set_is_critic

    def review_report_rounds(self, target_id, revision, *, conn, after_brief_id=None):
        return []

    def unapproved_products(
        self, target_id: str, critic_role_set: str
    ) -> list[str]:
        return list(self.unapproved_prenodes)

    def unjudged_products(
        self, target_id: str, critic_role_set: str, *, revision=None,
        pending_round=None,
    ) -> list[str]:
        return list(self.unjudged_prenodes)

    def unjudged_product_rows(
        self, target_id: str, critic_role_set: str, *, revision=None,
        pending_round=None,
    ) -> list[dict]:
        return [
            {"ref": ref, "hash": self.unjudged_hashes.get(ref)}
            for ref in self.unjudged_prenodes
        ]

    def untouched_failing_open_prenodes(
        self, target_id: str, critic_role_set: str, *, since: str
    ) -> list[str]:
        self.carried_failing_since.append(since)
        return list(self.carried_failing_prenodes)

    def _critic_role_set_for_author(self, author_key: str) -> str | None:
        """The fake composition's author→critic pairing: the fixture staffs one
        loop, so the Calculator's critic is the Calculator-Critic."""
        return "calculator-critic" if author_key.lower() == "calculator" else None


def _brief(
    role_set: str = "Calculator",
    target_id: str | None = "target-1",
    round_: int | None = 2,
    brief_id: str = "brief-1",
    revision: int | None = 0,
    created_at: str = "2026-08-22T09:00:00Z",
) -> dict:
    return {
        "id": brief_id,
        "kind": "brief",
        "role_set": role_set,
        "target_id": target_id,
        "revision": revision,
        "round": round_,
        "state": "open",
        # The round's own boundary: the carried-failing note reads it to tell a
        # prenode this round touched from one it carried forward.
        "created_at": created_at,
        "payload": {"objective": "demo"},
    }


def _valid_report_payload() -> dict:
    return {
        "summary": "did the thing",
        "success_criteria": [
            {"text": "produced derivation A", "checked": True},
            {"text": "checked dimensions", "checked": True},
        ],
        "failure_modes": [
            {"text": "I DID NOT abort early", "checked": True},
        ],
    }


def _backend(
    tmp_path: Path,
    *,
    active_brief: dict | None = None,
    active_subagent_session_id: str | None = None,
    artifact_paths: list[str] | None = None,
) -> _FakeBackend:
    """Build a fake backend.

    By default, queues one file artifact at ``artifact.md`` and creates the
    file on disk so the artifact-resolve check passes. Tests that need
    a different shape can override ``artifact_paths`` (empty list → no
    artifacts queued; useful for the "empty list is acceptable" path).
    """

    project_root = tmp_path
    store = _RecordingCommunicationsStore()
    backend = _FakeBackend(store, project_root)
    if active_brief is not None:
        backend.set_active_brief(
            active_brief, subagent_session_id=active_subagent_session_id
        )
    paths = artifact_paths if artifact_paths is not None else ["artifact.md"]
    for relative in paths:
        (project_root / relative).parent.mkdir(parents=True, exist_ok=True)
        (project_root / relative).write_text("body", encoding="utf-8")
    # Only pre-queue when the caller wants a default file fixture. Empty
    # ``artifact_paths`` leaves the pending records empty so tests that
    # inject custom typed artifacts via ``queue_session_artifacts``
    # see their own list on the first ``report.write`` call.
    if paths:
        store.queue_session_artifacts(
            [{"kind": "file", "ref": relative} for relative in paths]
        )
    return backend


# --------------------------------------------------------------------- #
# Envelope-shape gate.                                                  #
# --------------------------------------------------------------------- #


def test_report_write_rejects_missing_required_envelope_fields(tmp_path: Path) -> None:
    backend = _backend(tmp_path, active_brief=_brief())
    for field in ("summary", "success_criteria", "failure_modes"):
        bad_payload = _valid_report_payload()
        del bad_payload[field]
        text = comm_tools.write_report(backend, payload=bad_payload)
        assert "comm.write_report rejected" in text
        assert re.search(field, text)


def test_report_write_rejects_non_string_summary(tmp_path: Path) -> None:
    backend = _backend(tmp_path, active_brief=_brief())
    payload = _valid_report_payload()
    payload["summary"] = 42
    text = comm_tools.write_report(backend, payload=payload)
    assert "comm.write_report rejected" in text
    assert re.search("summary", text)


def test_report_write_rejects_non_list_checklist(tmp_path: Path) -> None:
    backend = _backend(tmp_path, active_brief=_brief())
    payload = _valid_report_payload()
    payload["success_criteria"] = "not a list"
    text = comm_tools.write_report(backend, payload=payload)
    assert "comm.write_report rejected" in text
    assert re.search("success_criteria", text)


# --------------------------------------------------------------------- #
# Completion checks.                                                    #
# --------------------------------------------------------------------- #


def test_report_write_accepts_summary_starting_with_incomplete(tmp_path: Path) -> None:
    # The legacy INCOMPLETE-summary gate is gone: incompleteness is signaled
    # structurally (unchecked items + the derived ``incomplete`` flag), so a
    # summary may plainly begin with the word.
    backend = _backend(tmp_path, active_brief=_brief())
    payload = _valid_report_payload()
    payload["summary"] = "INCOMPLETE: ran out of time"
    comm_tools.write_report(backend, payload=payload)
    written = backend.store.last_upsert_payload()
    assert written["summary"] == "INCOMPLETE: ran out of time"


def test_report_write_rejects_unchecked_success_item_without_reason(
    tmp_path: Path,
) -> None:
    backend = _backend(tmp_path, active_brief=_brief())
    payload = _valid_report_payload()
    payload["success_criteria"][1] = {"text": "checked dimensions", "checked": False}
    text = comm_tools.write_report(backend, payload=payload)
    assert "comm.write_report rejected" in text
    assert re.search("reason", text)


def test_report_write_accepts_unchecked_success_item_with_reason(
    tmp_path: Path,
) -> None:
    # An honest unchecked item carries the reason it could not be checked; the
    # report writes and is flagged incomplete rather than rejected.
    backend = _backend(tmp_path, active_brief=_brief())
    payload = _valid_report_payload()
    payload["success_criteria"][1] = {
        "text": "checked dimensions",
        "checked": False,
        "reason": "blocked on the missing boundary term; see open_questions",
    }
    comm_tools.write_report(backend, payload=payload)
    written = backend.store.last_upsert_payload()
    assert written["incomplete"] is True
    assert written["success_criteria"][1]["reason"].startswith("blocked on")


def test_report_write_persists_proposed_guidance_entries(tmp_path: Path) -> None:
    """#12: a subagent may surface lesson candidates on its report; the field
    is optional, accepted, and stored verbatim for the orchestrator to read.
    A report carrying candidates derives ``has_guidance_candidates=True``."""
    backend = _backend(tmp_path, active_brief=_brief())
    payload = _valid_report_payload()
    payload["proposed_guidance_entries"] = [
        {"content": "Always cite the source paper for a borrowed identity.",
         "tags": ["convention"]},
    ]
    comm_tools.write_report(backend, payload=payload)
    written = backend.store.last_upsert_payload()
    assert written["proposed_guidance_entries"][0]["content"].startswith("Always cite")
    assert written["has_guidance_candidates"] is True


def test_report_write_no_candidates_flags_has_guidance_candidates_false(tmp_path: Path) -> None:
    """A report without lesson candidates derives the flag false, so the
    orchestrator's decision view never points it at an empty full pull."""
    backend = _backend(tmp_path, active_brief=_brief())
    comm_tools.write_report(backend, payload=_valid_report_payload())
    written = backend.store.last_upsert_payload()
    assert written["has_guidance_candidates"] is False


def test_report_write_rejects_malformed_proposed_guidance_entry(tmp_path: Path) -> None:
    backend = _backend(tmp_path, active_brief=_brief())
    payload = _valid_report_payload()
    payload["proposed_guidance_entries"] = [{"tags": ["x"]}]  # missing content
    text = comm_tools.write_report(backend, payload=payload)
    assert "comm.write_report rejected" in text
    assert re.search("proposed_guidance_entries", text)


def test_report_write_flags_complete_report_as_not_incomplete(tmp_path: Path) -> None:
    backend = _backend(tmp_path, active_brief=_brief())
    comm_tools.write_report(backend, payload=_valid_report_payload())
    written = backend.store.last_upsert_payload()
    assert written["incomplete"] is False


def test_report_write_derives_blocked_false_for_clean_report(tmp_path: Path) -> None:
    backend = _backend(tmp_path, active_brief=_brief())
    comm_tools.write_report(backend, payload=_valid_report_payload())
    written = backend.store.last_upsert_payload()
    assert written["blocked"] is False


def test_report_write_rejects_agent_supplied_incomplete(tmp_path: Path) -> None:
    # `incomplete` is purely backend-derived (communication-files.md §Reports
    # "Backend-filled report payload fields"), so supplying it is refused rather
    # than silently overwritten — the agent learns the field is not its to set.
    backend = _backend(tmp_path, active_brief=_brief())
    payload = _valid_report_payload()
    payload["incomplete"] = True
    text = comm_tools.write_report(backend, payload=payload)
    assert "comm.write_report rejected" in text
    assert re.search("'incomplete' is backend-filled", text)


def test_report_write_accepts_caller_supplied_blocked(tmp_path: Path) -> None:
    # `blocked` sits on BOTH sides of §Reports — an optional caller input for a
    # report-level blocked handoff, and the derived flag ORing it with per-item
    # blocked and round-cap exhaustion — so it is NOT in the rejected set.
    backend = _backend(tmp_path, active_brief=_brief())
    payload = _valid_report_payload()
    payload["blocked"] = True
    comm_tools.write_report(backend, payload=payload)
    written = backend.store.last_upsert_payload()
    assert written["blocked"] is True
    assert written["incomplete"] is False


def test_report_write_rejects_mistyped_blocker_fields(tmp_path: Path) -> None:
    # The blocker quartet is caller-supplied and type-checked: a mistyped value
    # is rejected at the write, not stored and rendered raw downstream.
    backend = _backend(tmp_path, active_brief=_brief())
    for field, bad in (
        ("blocked", "yes"),
        ("blocked_on", ""),
        ("what_was_tried", "swapped the kernel"),
        ("proposed_recovery_options", [""]),
    ):
        payload = _valid_report_payload()
        payload[field] = bad
        text = comm_tools.write_report(backend, payload=payload)
        assert "comm.write_report rejected" in text
        assert re.search(field, text)


def test_report_write_blocker_fields_round_trip(tmp_path: Path) -> None:
    backend = _backend(tmp_path, active_brief=_brief())
    payload = _valid_report_payload()
    payload["blocked"] = True
    payload["blocked_on"] = "mathematica kernel unavailable"
    payload["what_was_tried"] = ["restarted the kernel", "fell back to sympy"]
    payload["proposed_recovery_options"] = [
        "install the kernel",
        "accept the sympy result",
    ]
    comm_tools.write_report(backend, payload=payload)
    written = backend.store.last_upsert_payload()
    assert written["blocked_on"] == "mathematica kernel unavailable"
    assert written["what_was_tried"] == ["restarted the kernel", "fell back to sympy"]
    assert written["proposed_recovery_options"] == [
        "install the kernel",
        "accept the sympy result",
    ]


def test_write_report_description_names_the_blocker_fields() -> None:
    # The point-of-use contract: the rendered description names the
    # report-level blocker destination, so a bundle's "write one report-level
    # blocker" instruction has a named home in the surface the agent reads.
    registry = collect_registry([comm_tools])
    metadata, _ = registry["comm.write_report"]
    for field in ("blocked", "blocked_on", "what_was_tried", "proposed_recovery_options"):
        assert f"`{field}`" in metadata.description


def test_report_write_derives_blocked_from_blocking_item(tmp_path: Path) -> None:
    # A per-item blocked:true raises the top-level (derived) blocked, while the
    # report is also incomplete (the item is unchecked).
    backend = _backend(tmp_path, active_brief=_brief())
    payload = _valid_report_payload()
    payload["success_criteria"][1] = {
        "text": "checked dimensions",
        "checked": False,
        "reason": "the integral diverges; needs a regularization scheme",
        "blocked": True,
    }
    comm_tools.write_report(backend, payload=payload)
    written = backend.store.last_upsert_payload()
    assert written["blocked"] is True
    assert written["incomplete"] is True


def test_report_write_preserves_caller_set_blocked(tmp_path: Path) -> None:
    # A report-level blocker (e.g. source-3 out-of-scope) survives the
    # derivation even when no item is individually blocked.
    backend = _backend(tmp_path, active_brief=_brief())
    payload = _valid_report_payload()
    payload["blocked"] = True
    payload["blocked_on"] = "metric convention is inconsistent"
    comm_tools.write_report(backend, payload=payload)
    written = backend.store.last_upsert_payload()
    assert written["blocked"] is True


def test_report_write_non_blocking_incomplete_is_incomplete_not_blocked(
    tmp_path: Path,
) -> None:
    # The case-1 distinction: an unchecked-with-reason item that is NOT blocking
    # makes the report incomplete but leaves blocked false.
    backend = _backend(tmp_path, active_brief=_brief())
    payload = _valid_report_payload()
    payload["success_criteria"][1] = {
        "text": "checked dimensions",
        "checked": False,
        "reason": "deprioritized as lower-value; ran low on budget",
    }
    comm_tools.write_report(backend, payload=payload)
    written = backend.store.last_upsert_payload()
    assert written["incomplete"] is True
    assert written["blocked"] is False


def test_report_write_rejects_failure_item_not_negated(tmp_path: Path) -> None:
    backend = _backend(tmp_path, active_brief=_brief())
    payload = _valid_report_payload()
    payload["failure_modes"] = [{"text": "skipped derivation", "checked": True}]
    text = comm_tools.write_report(backend, payload=payload)
    assert "comm.write_report rejected" in text
    assert re.search("I DID NOT", text)


def test_report_write_accumulates_all_violations_in_one_error(tmp_path: Path) -> None:
    """DF5-3: a payload with several problems reports them together in one
    error, not one-per-round-trip."""
    backend = _backend(tmp_path, active_brief=_brief())
    payload = _valid_report_payload()
    payload["success_criteria"][1] = {"text": "checked dimensions", "checked": False}
    payload["failure_modes"] = [{"text": "skipped the boundary check", "checked": True}]
    text = comm_tools.write_report(backend, payload=payload)
    assert "comm.write_report rejected" in text
    assert "reason" in text  # unchecked item lacks a reason
    assert "I DID NOT" in text  # failure-mode prefix problem
    assert "payload problems" in text  # accumulated, not one-per-rejection


def test_report_write_accepts_empty_artifacts_list(tmp_path: Path) -> None:
    """Check 4 requires every artifact entry to resolve; an empty
    list has no entries to fail. communication-files.md does not require
    artifacts to be non-empty."""

    backend = _backend(tmp_path, active_brief=_brief(), artifact_paths=[])
    text = comm_tools.write_report(backend, payload=_valid_report_payload())
    assert "Report written" in text
    assert backend.store.last_upsert_payload()["artifacts"] == []


DROPPED_MISSING_FILE_NOTE = (
    "artifacts[1] dropped: 'missing.md' was recorded by the file-write hook "
    "but is no longer on disk; the report lists only files present when it "
    "is written."
)


def test_report_write_drops_artifact_path_missing_on_disk(tmp_path: Path) -> None:
    """The list is assembled from observations the caller cannot edit, so a
    path the round deleted is a stale observation rather than a caller error:
    the entry leaves the list, and the response names it."""
    backend = _backend(tmp_path, active_brief=_brief(), artifact_paths=[])
    backend.store.queue_session_artifacts(
        [{"kind": "file", "ref": "missing.md"}]
    )
    text = comm_tools.write_report(backend, payload=_valid_report_payload())
    assert "Report written" in text
    assert backend.store.last_upsert_payload()["artifacts"] == []
    assert DROPPED_MISSING_FILE_NOTE in text


class _RecordingLogger:
    """Captures ``warning`` calls so a test can assert the daemon-log line."""

    def __init__(self) -> None:
        self.warnings: list[tuple[str, str, str, dict]] = []

    def warning(self, component, event, message, context=None, **_kwargs) -> bool:
        self.warnings.append((component, event, message, dict(context or {})))
        return True

    def __getattr__(self, _name):
        return lambda *args, **kwargs: False


def test_report_write_logs_each_dropped_artifact(tmp_path: Path) -> None:
    """The record is the audit trail, so what left it earns a daemon-log line —
    the same treatment the empty-record-dir nudge gets, and the only durable
    trace once the response string is gone."""
    backend = _backend(tmp_path, active_brief=_brief(), artifact_paths=[])
    logger = _RecordingLogger()
    backend.logger = logger
    backend.store.queue_session_artifacts(
        [{"kind": "file", "ref": "missing.md"}]
    )

    comm_tools.write_report(backend, payload=_valid_report_payload())

    dropped = [w for w in logger.warnings if w[1] == "artifact_dropped"]
    assert len(dropped) == 1
    component, _event, message, context = dropped[0]
    assert component == "comm"
    assert message == (
        "Hook-recorded artifact is no longer on disk; dropped from the report."
    )
    assert context["index"] == 1
    assert context["ref"] == "missing.md"
    assert context["path"] == str(tmp_path / "missing.md")


def test_report_write_logs_one_line_per_dropped_artifact(tmp_path: Path) -> None:
    """Two stale observations are two lines; a kept entry earns none."""
    backend = _backend(tmp_path, active_brief=_brief(), artifact_paths=[])
    logger = _RecordingLogger()
    backend.logger = logger
    (tmp_path / "kept.md").write_text("body", encoding="utf-8")
    backend.store.queue_session_artifacts([
        {"kind": "file", "ref": "gone_a.md"},
        {"kind": "file", "ref": "kept.md"},
        {"kind": "file", "ref": "gone_b.md"},
    ])

    comm_tools.write_report(backend, payload=_valid_report_payload())

    dropped = [w for w in logger.warnings if w[1] == "artifact_dropped"]
    assert [(w[3]["index"], w[3]["ref"]) for w in dropped] == [
        (1, "gone_a.md"), (3, "gone_b.md")
    ]
    # A `kind: file` entry carries the file's hash at report time: it is what the
    # completion gate compares a Critic's verdict against.
    (kept,) = backend.store.last_upsert_payload()["artifacts"]
    assert (kept["kind"], kept["ref"]) == ("file", "kept.md")
    assert kept["hash"] == sha256(b"body").hexdigest()


def test_report_write_drops_only_the_vanished_entry(tmp_path: Path) -> None:
    """One stale observation does not cost the round its surviving records."""
    backend = _backend(tmp_path, active_brief=_brief(), artifact_paths=[])
    (tmp_path / "kept.md").write_text("body", encoding="utf-8")
    backend.store.queue_session_artifacts(
        [{"kind": "file", "ref": "missing.md"}, {"kind": "file", "ref": "kept.md"}]
    )
    text = comm_tools.write_report(backend, payload=_valid_report_payload())
    assert "Report written" in text
    # A `kind: file` entry carries the file's hash at report time: it is what the
    # completion gate compares a Critic's verdict against.
    (kept,) = backend.store.last_upsert_payload()["artifacts"]
    assert (kept["kind"], kept["ref"]) == ("file", "kept.md")
    assert kept["hash"] == sha256(b"body").hexdigest()
    assert DROPPED_MISSING_FILE_NOTE in text


def test_report_write_validation_failure_preserves_artifact_records(
    tmp_path: Path,
) -> None:
    """A validation rejection must not lose the artifact records.

    The read is non-destructive; deletion happens only after the report row is
    durable. So a failed write leaves every record intact and the retry (here,
    after the prenode the record names resolves) carries them into the
    report."""
    backend = _backend(tmp_path, active_brief=_brief(), artifact_paths=[])
    backend.store.queue_session_artifacts(
        [{"kind": "prenode", "ref": "draft:kernel_residue"}]
    )
    text = comm_tools.write_report(backend, payload=_valid_report_payload())
    assert "comm.write_report rejected" in text
    assert re.search("does not resolve in the graph", text)

    # The record survives the failed write; nothing was deleted.
    assert backend.store._artifact_rows
    assert not any(
        c[0] == "delete_session_artifact_records" for c in backend.store.calls
    )

    # The retry carries the preserved record into the report, then deletes it.
    backend.store._existing_nodes.add("draft:kernel_residue")
    comm_tools.write_report(backend, payload=_valid_report_payload())
    assert backend.store.last_upsert_payload()["artifacts"] == [
        {"kind": "prenode", "ref": "draft:kernel_residue"}
    ]
    assert backend.store._artifact_rows == []


def test_report_write_deletes_artifact_records_only_after_report_written(
    tmp_path: Path,
) -> None:
    """Delete ordering: the by-id delete runs after the report upsert (and its
    back-links), never before — the records are the retry's only source."""
    backend = _backend(tmp_path, active_brief=_brief())
    comm_tools.write_report(backend, payload=_valid_report_payload())
    names = [c[0] for c in backend.store.calls]
    assert "delete_session_artifact_records" in names
    assert names.index("upsert_communication") < names.index(
        "delete_session_artifact_records"
    )


def test_report_write_rejects_prenode_artifact_when_label_unresolved(
    tmp_path: Path,
) -> None:
    backend = _backend(tmp_path, active_brief=_brief(), artifact_paths=[])
    backend.store.queue_session_artifacts(
        [{"kind": "prenode", "ref": "draft:does_not_exist"}]
    )
    text = comm_tools.write_report(backend, payload=_valid_report_payload())
    assert "comm.write_report rejected" in text
    assert re.search("does not resolve in the graph", text)


def test_report_write_accepts_prenode_artifact_when_label_resolves(
    tmp_path: Path,
) -> None:
    backend = _backend(tmp_path, active_brief=_brief(), artifact_paths=[])
    backend.store._existing_nodes.add("draft:kernel_residue")
    backend.store.queue_session_artifacts(
        [{"kind": "prenode", "ref": "draft:kernel_residue"}]
    )
    text = comm_tools.write_report(backend, payload=_valid_report_payload())
    assert "1 artifact recorded" in text
    assert backend.store.last_upsert_payload()["artifacts"] == [
        {"kind": "prenode", "ref": "draft:kernel_residue"}
    ]


def test_report_write_rejects_judgment_artifact_when_id_unresolved(
    tmp_path: Path,
) -> None:
    backend = _backend(tmp_path, active_brief=_brief(), artifact_paths=[])
    backend.store.queue_session_artifacts(
        [{"kind": "judgment", "ref": "judgment-bogus"}]
    )
    text = comm_tools.write_report(backend, payload=_valid_report_payload())
    assert "comm.write_report rejected" in text
    assert re.search("judgment id does not resolve", text)


def test_report_write_rejects_artifact_with_unsupported_kind(
    tmp_path: Path,
) -> None:
    backend = _backend(tmp_path, active_brief=_brief(), artifact_paths=[])
    backend.store.queue_session_artifacts(
        [{"kind": "cluster", "ref": "anything"}]
    )
    text = comm_tools.write_report(backend, payload=_valid_report_payload())
    assert "comm.write_report rejected" in text
    assert re.search("unsupported kind", text)


def test_report_write_accepts_open_questions_and_suggested_diff_when_shaped_correctly(
    tmp_path: Path,
) -> None:
    backend = _backend(tmp_path, active_brief=_brief())
    payload = _valid_report_payload()
    payload["open_questions"] = ["why does X diverge?", "is Y the right regulator?"]
    payload["suggested_diff"] = "replace the regulator with Y."
    comm_tools.write_report(backend, payload=payload)


def test_report_write_rejects_non_list_open_questions(tmp_path: Path) -> None:
    backend = _backend(tmp_path, active_brief=_brief())
    payload = _valid_report_payload()
    payload["open_questions"] = "not a list"
    text = comm_tools.write_report(backend, payload=payload)
    assert "comm.write_report rejected" in text
    assert re.search("open_questions", text)


def test_report_write_rejects_empty_string_open_question(tmp_path: Path) -> None:
    backend = _backend(tmp_path, active_brief=_brief())
    payload = _valid_report_payload()
    payload["open_questions"] = ["legit", "   "]
    text = comm_tools.write_report(backend, payload=payload)
    assert "comm.write_report rejected" in text
    assert re.search("open_questions", text)


def test_report_write_rejects_non_string_suggested_diff(tmp_path: Path) -> None:
    backend = _backend(tmp_path, active_brief=_brief())
    payload = _valid_report_payload()
    payload["suggested_diff"] = 42
    text = comm_tools.write_report(backend, payload=payload)
    assert "comm.write_report rejected" in text
    assert re.search("suggested_diff", text)


def test_report_write_rejects_empty_suggested_diff(tmp_path: Path) -> None:
    backend = _backend(tmp_path, active_brief=_brief())
    payload = _valid_report_payload()
    payload["suggested_diff"] = "   "
    text = comm_tools.write_report(backend, payload=payload)
    assert "comm.write_report rejected" in text
    assert re.search("suggested_diff", text)


# --------------------------------------------------------------------- #
# Merged-checklist gate (communication-files.md §Briefs).               #
# --------------------------------------------------------------------- #


def _brief_with_criteria(
    success_criteria: list[str], failure_modes: list[str]
) -> dict:
    brief = _brief()
    brief["payload"] = {
        "objective": "demo",
        "success_criteria": list(success_criteria),
        "failure_modes": list(failure_modes),
    }
    return brief


def test_report_write_rejects_missing_brief_success_criterion(tmp_path: Path) -> None:
    backend = _backend(
        tmp_path,
        active_brief=_brief_with_criteria(
            success_criteria=["produced derivation A", "logged residual sign"],
            failure_modes=["DO NOT abort early"],
        ),
    )
    payload = _valid_report_payload()  # success_criteria has only the first item
    text = comm_tools.write_report(backend, payload=payload)
    assert "comm.write_report rejected" in text
    assert re.search("logged residual sign", text)


def test_report_write_rejects_missing_brief_failure_criterion(tmp_path: Path) -> None:
    backend = _backend(
        tmp_path,
        active_brief=_brief_with_criteria(
            success_criteria=["produced derivation A", "checked dimensions"],
            failure_modes=[
                "DO NOT abort early",
                "DO NOT skip the boundary check",
            ],
        ),
    )
    payload = _valid_report_payload()  # failure_modes omits the second item
    text = comm_tools.write_report(backend, payload=payload)
    assert "comm.write_report rejected" in text
    assert re.search("skip the boundary check", text)


def test_report_write_accepts_when_report_checklist_covers_brief_criteria(
    tmp_path: Path,
) -> None:
    backend = _backend(
        tmp_path,
        active_brief=_brief_with_criteria(
            success_criteria=["produced derivation A"],
            failure_modes=["DO NOT abort early"],
        ),
    )
    # Default payload's checklist text matches the brief criteria.
    comm_tools.write_report(backend, payload=_valid_report_payload())


def test_report_write_allows_extra_checklist_items_beyond_brief_criteria(
    tmp_path: Path,
) -> None:
    """Coverage, not equality: the report may extend the brief checklist."""

    backend = _backend(
        tmp_path,
        active_brief=_brief_with_criteria(
            success_criteria=["produced derivation A"],
            failure_modes=["DO NOT abort early"],
        ),
    )
    payload = _valid_report_payload()
    payload["success_criteria"].append(
        {"text": "extra item beyond the brief", "checked": True}
    )
    comm_tools.write_report(backend, payload=payload)


def test_report_failure_mode_matches_brief_do_not_form_on_stem(
    tmp_path: Path,
) -> None:
    """Two-form convention: brief 'DO NOT X' is covered by report 'I DID NOT X'.

    Coverage compares the stem after the prefix, so the differing prefixes do
    not break the match.
    """

    backend = _backend(
        tmp_path,
        active_brief=_brief_with_criteria(
            success_criteria=["produced derivation A"],
            failure_modes=["DO NOT abort early"],
        ),
    )
    payload = _valid_report_payload()  # report uses "I DID NOT abort early"
    comm_tools.write_report(backend, payload=payload)

    # A report whose stem differs is not covered.
    payload_miss = _valid_report_payload()
    payload_miss["failure_modes"] = [
        {"text": "I DID NOT do something unrelated", "checked": True}
    ]
    text = comm_tools.write_report(backend, payload=payload_miss)
    assert "comm.write_report rejected" in text
    assert re.search("abort early", text)


def test_report_checklist_covers_brief_across_dash_variants(tmp_path: Path) -> None:
    """A brief item written with ``--`` is covered by a report item whose ``--``
    was rendered as an em-/en-dash.

    Markdown/terminal rendering routinely rewrites ``--`` to an em-dash (U+2014)
    or en-dash (U+2013), so an agent hand-copying the item drifts on the dash
    alone. Coverage normalization folds those to ``--`` so the drift still
    matches (both success_criteria and failure_modes, on the stem).
    """

    backend = _backend(
        tmp_path,
        active_brief=_brief_with_criteria(
            success_criteria=["derivation -- with a dash"],
            failure_modes=["DO NOT recommend work yourself -- plan only"],
        ),
    )
    payload = _valid_report_payload()
    # Report copies drift the dash: em-dash in success, en-dash in failure stem.
    payload["success_criteria"] = [
        {"text": "derivation — with a dash", "checked": True},
    ]
    payload["failure_modes"] = [
        {"text": "I DID NOT recommend work yourself – plan only", "checked": True},
    ]
    comm_tools.write_report(backend, payload=payload)


# --------------------------------------------------------------------- #
# Prenode-artifact back-link.                                           #
# --------------------------------------------------------------------- #


def test_report_write_back_links_provenance_report_id_on_prenode_artifacts(
    tmp_path: Path,
) -> None:
    backend = _backend(tmp_path, active_brief=_brief(), artifact_paths=[])
    backend.store._existing_nodes.add("draft:residue")
    backend.store.queue_session_artifacts(
        [{"kind": "prenode", "ref": "draft:residue"}]
    )
    comm_tools.write_report(backend, payload=_valid_report_payload())
    backlinks = [
        call for call in backend.store.calls
        if call[0] == "backfill_provenance_report_id"
    ]
    assert len(backlinks) == 1
    assert backlinks[0][1]["label"] == "draft:residue"
    assert backlinks[0][1]["report_id"] == "report-1"


def test_report_write_does_not_back_link_file_artifacts(tmp_path: Path) -> None:
    backend = _backend(tmp_path, active_brief=_brief())
    comm_tools.write_report(backend, payload=_valid_report_payload())
    backlinks = [
        call for call in backend.store.calls
        if call[0] == "backfill_provenance_report_id"
    ]
    assert backlinks == []


def test_report_write_reliably_closes_critic_round_judgments(
    tmp_path: Path,
) -> None:
    """A Critic round report reliably closes the round's judgments via
    close_round_judgments (scoped on the brief's critic_role_set/round/target_id),
    not via the best-effort per-judgment back-link."""
    brief = _brief(role_set="calculator-critic", target_id="target-1", round_=2)
    backend = _backend(tmp_path, active_brief=brief, artifact_paths=[])
    comm_tools.write_report(backend, payload=_valid_report_payload())

    closures = [c for c in backend.store.calls if c[0] == "close_round_judgments"]
    assert len(closures) == 1
    assert closures[0][1] == {
        "critic_role_set": "calculator-critic",
        "round": 2,
        "target_id": "target-1",
        "revision": 0,
        "report_id": "report-1",
    }


def test_critic_closing_report_is_refused_while_a_product_is_unjudged(
    tmp_path: Path,
) -> None:
    """The prose/judgment divergence closed at its source, and ahead of every
    write: a Critic declaring the round clean while a product of the revision
    carries no verdict from it at that product's current content is refused, and
    told *which* ones."""
    brief = _brief(role_set="calculator-critic", target_id="target-1", round_=2)
    backend = _backend(tmp_path, active_brief=brief, artifact_paths=[])
    backend.unjudged_prenodes = ["draft:A", "draft:B"]

    text = comm_tools.write_report(backend, payload=_valid_report_payload())

    assert (
        "this report does not complete the target: 2 products have no verdict "
        "from you at their current content: draft:A, draft:B" in text
    )
    # Ahead of every write: nothing landed.
    assert not [
        call for call in backend.store.calls if call[0] == "upsert_communication"
    ]


def test_the_refusal_takes_the_singular_for_one_product(tmp_path: Path) -> None:
    brief = _brief(role_set="calculator-critic", target_id="target-1", round_=2)
    backend = _backend(tmp_path, active_brief=brief, artifact_paths=[])
    backend.unjudged_prenodes = ["draft:A"]

    text = comm_tools.write_report(backend, payload=_valid_report_payload())

    assert (
        "this report does not complete the target: 1 product has no verdict "
        "from you at its current content: draft:A" in text
    )


def test_the_refusal_bounds_the_label_list(tmp_path: Path) -> None:
    """A target can carry dozens of products; the refusal names the first six
    and counts the rest."""
    brief = _brief(role_set="calculator-critic", target_id="target-1", round_=2)
    backend = _backend(tmp_path, active_brief=brief, artifact_paths=[])
    backend.unjudged_prenodes = [f"draft:P{i}" for i in range(9)]

    text = comm_tools.write_report(backend, payload=_valid_report_payload())

    assert (
        "9 products have no verdict from you at their current "
        "content: draft:P0, draft:P1, draft:P2, draft:P3, draft:P4, draft:P5 "
        "(+3 more)"
    ) in text


def test_the_refusal_stays_off_for_judged_but_failing_products(
    tmp_path: Path,
) -> None:
    """A product this Critic judged and failed holds the gate on a recorded
    verdict standing on its merits. Refusing on it would read as pressure to
    flip that verdict, so the refusal speaks only of the never-judged."""
    brief = _brief(role_set="calculator-critic", target_id="target-1", round_=2)
    backend = _backend(tmp_path, active_brief=brief, artifact_paths=[])
    backend.unapproved_prenodes = ["draft:A", "draft:B"]
    backend.unjudged_prenodes = []

    text = comm_tools.write_report(backend, payload=_valid_report_payload())

    assert "does not complete the target" not in text


def test_critic_closing_report_is_quiet_when_the_gate_would_pass(
    tmp_path: Path,
) -> None:
    brief = _brief(role_set="calculator-critic", target_id="target-1", round_=2)
    backend = _backend(tmp_path, active_brief=brief, artifact_paths=[])

    text = comm_tools.write_report(backend, payload=_valid_report_payload())

    assert "does not complete the target" not in text


def test_an_author_report_is_never_refused_on_products(tmp_path: Path) -> None:
    """The refusal states what the gate does with a *critic's* closing report; an
    author's never completes the target on any product state."""
    brief = _brief(role_set="calculator", target_id="target-1", round_=2)
    backend = _backend(tmp_path, active_brief=brief, artifact_paths=[])
    backend.unapproved_prenodes = ["draft:A"]
    backend.unjudged_prenodes = ["draft:A"]

    text = comm_tools.write_report(backend, payload=_valid_report_payload())

    assert "does not complete the target" not in text


def test_an_incomplete_critic_report_is_exempt_from_the_refusal(
    tmp_path: Path,
) -> None:
    """An incomplete report never completes the target and is the residual's
    path to the Orchestrator, so it lands."""
    brief = _brief(role_set="calculator-critic", target_id="target-1", round_=2)
    backend = _backend(tmp_path, active_brief=brief, artifact_paths=[])
    backend.unjudged_prenodes = ["draft:A"]
    payload = _valid_report_payload()
    payload["success_criteria"] = [
        {"text": "produced derivation A", "checked": False, "reason": "ran out of round"},
        {"text": "checked dimensions", "checked": True},
    ]

    text = comm_tools.write_report(backend, payload=payload)

    assert "INCOMPLETE" in text
    assert "does not complete the target" not in text


def test_a_blocked_critic_report_is_exempt_from_the_refusal(tmp_path: Path) -> None:
    """Same reason as an incomplete one: it never completes the target."""
    brief = _brief(role_set="calculator-critic", target_id="target-1", round_=2)
    backend = _backend(tmp_path, active_brief=brief, artifact_paths=[])
    backend.unjudged_prenodes = ["draft:A"]
    payload = _valid_report_payload()
    payload["blocked"] = True
    payload["blocked_on"] = "the deliverable has no prenode to judge"

    text = comm_tools.write_report(backend, payload=payload)

    assert "does not complete the target" not in text


def test_the_budgets_last_round_is_exempt_so_the_loop_can_exhaust(
    tmp_path: Path,
) -> None:
    """The no-exit trap: were the last round refused its report, exhaustion
    would never run, no report would ever be written, and the target would sit
    ``inflight`` invisibly. Both checks read the same last-round helper."""
    brief = _brief(role_set="calculator-critic", target_id="target-1", round_=2)
    backend = _backend(tmp_path, active_brief=brief, artifact_paths=[])
    backend.store.load_config = lambda: {"workflow": {"max_rounds": 3}}
    backend.unjudged_prenodes = ["draft:A"]
    backend.store.unapproved_products = ["draft:A"]

    text = comm_tools.write_report(backend, payload=_valid_report_payload())

    assert "does not complete the target" not in text
    assert "BLOCKED" in text
    assert "Round cap reached (3/3)" in backend.store.last_upsert_payload()["blocked_on"]


@pytest.mark.parametrize(
    ("budget", "expected"),
    [
        (0, [None, None, None, None, None]),
        (1, [1, 1, 1, 1, 1]),
        (4, [None, None, None, 4, 4]),
    ],
)
def test_the_budgets_last_round_is_read_off_the_project_setting(
    tmp_path: Path, budget: int, expected: list[int | None]
) -> None:
    """The project's ``workflow.max_rounds`` is the budget. At 0 Critic review
    is off and no round is the budget's last; a brief's own ``max_rounds`` is
    read by nothing."""
    backend = _backend(tmp_path, active_brief=None, artifact_paths=[])
    backend.store.load_config = lambda: {"workflow": {"max_rounds": budget}}
    rounds = []
    for round_ in range(5):
        brief = _brief(role_set="calculator-critic", target_id="target-1", round_=round_)
        brief["payload"] = {**brief["payload"], "max_rounds": 1}
        rounds.append(comm_tools._budget_last_round(backend, brief))
    assert rounds == expected


@pytest.mark.parametrize("budget", [False, True, -1, "0", 0.0])
def test_a_budget_that_is_no_integer_of_one_or_more_names_no_last_round(
    tmp_path: Path, budget: object
) -> None:
    """A hand-edited budget the validator would refuse is no count of rounds:
    no round is its last."""
    backend = _backend(tmp_path, active_brief=None, artifact_paths=[])
    backend.store.load_config = lambda: {"workflow": {"max_rounds": budget}}
    rounds = [
        comm_tools._budget_last_round(
            backend,
            _brief(role_set="calculator-critic", target_id="target-1", round_=round_),
        )
        for round_ in range(5)
    ]
    assert rounds == [None] * 5


def test_author_report_names_the_failing_prenodes_it_carried_forward(
    tmp_path: Path,
) -> None:
    """The stale tombstone: an open prenode the Critic failed, which this round
    neither created nor edited, is a failure the author is carrying forward
    silently. The round-closing report names it and states the two exits."""
    brief = _brief(role_set="calculator", target_id="target-1", round_=2)
    backend = _backend(tmp_path, active_brief=brief, artifact_paths=[])
    backend.carried_failing_prenodes = ["draft:stale_a", "draft:stale_b"]

    text = comm_tools.write_report(backend, payload=_valid_report_payload())

    assert (
        "WARNING: 2 open prenodes carry a failing verdict and were neither "
        "created nor edited this round: draft:stale_a, draft:stale_b. Each is "
        "failing and should either be updated to be correct — if it is part of "
        "the final deliverable to be judged — or explicitly marked abandoned."
    ) in text
    # The round is bounded by its own brief's creation, the one boundary the
    # store can answer both "created this round" and "edited this round" against.
    assert backend.carried_failing_since == [brief["created_at"]]


def test_carried_failing_note_takes_the_singular_for_one_prenode(
    tmp_path: Path,
) -> None:
    brief = _brief(role_set="calculator", target_id="target-1", round_=2)
    backend = _backend(tmp_path, active_brief=brief, artifact_paths=[])
    backend.carried_failing_prenodes = ["draft:stale_a"]

    text = comm_tools.write_report(backend, payload=_valid_report_payload())

    assert (
        "WARNING: 1 open prenode carries a failing verdict and was neither "
        "created nor edited this round: draft:stale_a. It is failing and should "
        "either be updated to be correct — if it is part of the final deliverable "
        "to be judged — or explicitly marked abandoned."
    ) in text


def test_carried_failing_note_is_the_authors_alone(tmp_path: Path) -> None:
    """A Critic's report closes the review half of the round; the prenodes it
    failed are its own verdicts, not something it carried forward."""
    brief = _brief(role_set="calculator-critic", target_id="target-1", round_=2)
    backend = _backend(tmp_path, active_brief=brief, artifact_paths=[])
    backend.carried_failing_prenodes = ["draft:stale_a"]

    text = comm_tools.write_report(backend, payload=_valid_report_payload())

    assert "carry a failing verdict" not in text
    assert "carries a failing verdict" not in text
    assert backend.carried_failing_since == []


def test_carried_failing_note_stays_off_with_nothing_carried(tmp_path: Path) -> None:
    """New prenodes and this round's edits are excluded by the read, so an author
    who worked its failing prenodes hears nothing."""
    brief = _brief(role_set="calculator", target_id="target-1", round_=2)
    backend = _backend(tmp_path, active_brief=brief, artifact_paths=[])
    backend.carried_failing_prenodes = []

    text = comm_tools.write_report(backend, payload=_valid_report_payload())

    assert "carry a failing verdict" not in text
    assert "carries a failing verdict" not in text


def test_report_write_author_role_does_not_close_round(tmp_path: Path) -> None:
    """An author report is classified non-critic by ``reviews`` (#60), so it does
    not run the Critic round-close — the migration off the ``-critic`` suffix
    keeps the author/critic split correct."""
    brief = _brief(role_set="calculator", target_id="target-1", round_=2)
    backend = _backend(tmp_path, active_brief=brief, artifact_paths=[])
    comm_tools.write_report(backend, payload=_valid_report_payload())
    assert not any(c[0] == "close_round_judgments" for c in backend.store.calls)


def test_report_write_raises_on_unresolvable_role_set(tmp_path: Path) -> None:
    """The write path fails loudly (#60) when a brief's role-set key matches no
    retained manifest — an invariant breach, since ``comm.write_brief`` validated
    the key against the manifest at write time."""
    from openphysics.errors import UnresolvedRoleSetKey

    brief = _brief(role_set="ghost-role-set", target_id="target-1", round_=2)
    backend = _backend(tmp_path, active_brief=brief, artifact_paths=[])
    with pytest.raises(UnresolvedRoleSetKey):
        comm_tools.write_report(backend, payload=_valid_report_payload())


# --------------------------------------------------------------------- #
# Backend-fill + three-layer attribution resolver.                      #
# --------------------------------------------------------------------- #


def test_report_write_requires_active_brief(tmp_path: Path) -> None:
    backend = _backend(tmp_path)
    text = comm_tools.write_report(backend, payload=_valid_report_payload())
    assert "comm.write_report rejected" in text
    assert re.search("comm.get_brief", text)


def test_report_write_layer1_resolves_brief_from_per_subagent_slot(tmp_path: Path) -> None:
    backend = _backend(
        tmp_path,
        active_brief=_brief(brief_id="brief-9"),
        active_subagent_session_id="agent-A",
    )
    comm_tools.write_report(
        backend,
        payload=_valid_report_payload(),
        subagent_session_id="agent-A",
    )
    enriched = backend.store.last_upsert_payload()
    assert enriched["brief_id"] == "brief-9"
    assert enriched["_attribution_layer"] == "1"
    assert enriched["artifacts"]


def test_report_write_legacy_slot_falls_through_when_no_per_subagent_slot(
    tmp_path: Path,
) -> None:
    backend = _backend(tmp_path, active_brief=_brief(brief_id="brief-legacy"))
    comm_tools.write_report(backend, payload=_valid_report_payload())
    enriched = backend.store.last_upsert_payload()
    assert enriched["brief_id"] == "brief-legacy"
    assert enriched["_attribution_layer"] == "legacy"
    # The sequential path's ``seq:`` binding id keys the artifact bucket
    # but is never stamped on the row — the watcher correlates by brief_id.
    assert "_subagent_session_id" not in enriched
    consumed = next(
        c[1] for c in backend.store.calls if c[0] == "list_session_artifacts"
    )
    assert consumed["subagent_session_id"] == "seq:test-idless"


def test_report_write_backend_fills_role_target_round_brief_id_report_uid(
    tmp_path: Path,
) -> None:
    backend = _backend(
        tmp_path,
        active_brief=_brief(
            role_set="Calculator", target_id="target-1", round_=2, brief_id="brief-9"
        ),
    )
    comm_tools.write_report(backend, payload=_valid_report_payload())
    upsert = next(call for call in backend.store.calls if call[0] == "upsert_communication")
    kwargs = upsert[1]
    assert kwargs["kind"] == "report"
    assert kwargs["role_set"] == "Calculator"
    assert kwargs["target_id"] == "target-1"
    assert kwargs["round"] == 2
    enriched = kwargs["payload"]
    assert enriched["role_set"] == "Calculator"
    assert enriched["brief_id"] == "brief-9"
    assert enriched["target_id"] == "target-1"
    assert enriched["round"] == 2
    assert "report_uid" in enriched and enriched["report_uid"]


# --------------------------------------------------------------------- #
# Signature contract.                                                   #
# --------------------------------------------------------------------- #


def test_report_write_signature_omits_all_agent_facing_backend_fill_args() -> None:
    """``communication-files.md`` §Reports — the agent must not be required
    to supply ``role_set`` / ``round`` / ``target_id`` / ``brief_id`` /
    ``report_uid``. ``subagent_session_id`` is harness-injected and is
    not in this forbidden set."""

    parameters = set(comm_tools.write_report.__mcp_metadata__.signature.parameters)
    forbidden = parameters & {"role_set", "round", "target_id", "brief_id", "report_uid", "report_id"}
    assert not forbidden, (
        f"report.write signature leaked backend-fill fields to the caller: {sorted(forbidden)}"
    )


def test_judge_prenode_signature_is_doc_spec_plus_backend_injected_session() -> None:
    """``communication-files.md`` — ``judge_prenode(label, hash, verdict,
    feedback, suggested_diff)``, plus ``subagent_session_id`` as
    a backend-injected kwarg (PreToolUse hook Layer 1). ``hash`` is the ETag the
    read surface served the prenode with; the backend recomputes it."""

    parameters = set(comm_tools.judge_prenode.__mcp_metadata__.signature.parameters)
    assert parameters == {
        "label",
        "hash",
        "verdict",
        "feedback",
        "suggested_diff",
        "subagent_session_id",
    }


def test_judge_file_signature_is_the_path_shaped_twin() -> None:
    """``comm.judge_file(path, hash, verdict, feedback, suggested_diff)`` — the
    same shape addressed by a project-relative path."""

    parameters = set(comm_tools.judge_file.__mcp_metadata__.signature.parameters)
    assert parameters == {
        "path",
        "hash",
        "verdict",
        "feedback",
        "suggested_diff",
        "subagent_session_id",
    }
    assert comm_tools.judge_file.__mcp_metadata__.classification == "communication"


def test_judge_target_completion_signature_takes_no_ref() -> None:
    """``comm.judge_target_completion(hash, verdict, feedback, suggested_diff)``
    — the brief names the target, so the tool takes no ref of its own."""

    metadata = comm_tools.judge_target_completion.__mcp_metadata__
    assert set(metadata.signature.parameters) == {
        "hash",
        "verdict",
        "feedback",
        "suggested_diff",
        "subagent_session_id",
    }
    assert metadata.classification == "communication"


def test_get_judgments_signature_is_the_read_half() -> None:
    """``comm.get_judgments(target_label, ref)`` — both optional: a bound
    session reads its brief's target, a main names one. Classified
    ``communication``; §3.5 is honoured by scope, not by classification."""

    metadata = comm_tools.get_judgments.__mcp_metadata__
    assert set(metadata.signature.parameters) == {
        "target_label",
        "ref",
        "subagent_session_id",
    }
    assert metadata.classification == "communication"
    assert all(
        parameter.default is not parameter.empty
        for name, parameter in metadata.signature.parameters.items()
        if name != "backend"
    )


def test_judge_prenode_refuses_a_handle_of_another_target(tmp_path: Path) -> None:
    """The write-time ownership check its two siblings already make."""
    backend = _backend(tmp_path, active_brief=_brief(role_set="Calculator-Critic"))
    backend.store.prenode_owner = "target-elsewhere"

    text = comm_tools.judge_prenode(
        backend, label="draft:lorentz_invariance", hash="3f9ac2",
        verdict="NOISSUE", feedback="from the wrong brief",
    )
    assert "belongs to \"Target target-elsewhere\", not this brief's target" in text
    assert not [call for call in backend.store.calls if call[0] == "judge_product"]


def test_judge_prenode_refuses_a_handle_whose_target_was_deleted(
    tmp_path: Path,
) -> None:
    backend = _backend(tmp_path, active_brief=_brief(role_set="Calculator-Critic"))
    backend.store.prenode_owner = None

    text = comm_tools.judge_prenode(
        backend, label="draft:lorentz_invariance", hash="3f9ac2",
        verdict="NOISSUE", feedback="orphaned",
    )
    assert "belongs to no target; this brief's target is" in text


def test_judge_prenode_maps_label_to_draft_handle_and_fills_critic_role_from_active_brief(
    tmp_path: Path,
) -> None:
    backend = _backend(tmp_path, active_brief=_brief(role_set="Calculator-Critic"))
    text = comm_tools.judge_prenode(
        backend,
        label="draft:lorentz_invariance",
        hash="3f9ac2",
        verdict="SERIOUS",
        feedback="needs algebra check",
    )
    # Write confirm names the verdict + the judged prenode.
    assert "SERIOUS" in text
    assert "draft:lorentz_invariance" in text
    judge = next(call for call in backend.store.calls if call[0] == "judge_product")
    kwargs = judge[1]
    assert kwargs["product_kind"] == "prenode"
    assert kwargs["product_ref"] == "draft:lorentz_invariance"
    assert kwargs["hash"] == "3f9ac2"
    assert kwargs["critic_role_set"] == "Calculator-Critic"
    assert kwargs["report_id"] is None
    assert "label" not in kwargs


def test_judge_prenode_requires_active_brief(tmp_path: Path) -> None:
    backend = _backend(tmp_path)
    text = comm_tools.judge_prenode(
        backend, label="draft:foo", hash="abc", verdict="MINOR", feedback="meh"
    )
    assert "comm.judge_prenode rejected" in text
    assert re.search("comm.get_brief", text)


@pytest.mark.parametrize(
    "verdict", ["FATAL", "SERIOUS", "WARNING", "MINOR", "NOISSUE"]
)
def test_judge_prenode_accepts_all_documented_verdicts(
    tmp_path: Path, verdict: str
) -> None:
    backend = _backend(tmp_path, active_brief=_brief(role_set="Calculator-Critic"))
    comm_tools.judge_prenode(
        backend, label="draft:foo", hash="abc", verdict=verdict, feedback="ok"
    )


def test_get_report_decision_view_default_and_full(tmp_path: Path) -> None:
    from openphysics.store import ensure_project

    store = ensure_project(tmp_path)
    target = store.target_create(label="T")
    report = store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=target["id"],
        round=0,
        payload={
            "summary": "did the thing",
            "open_questions": ["sign convention unresolved"],
            "blocked": True,
            "blocked_on": "needs ruling",
            "incomplete": False,
            "suggested_diff": "flip the sign",
            "success_criteria": [{"text": "x", "checked": True}],
            "failure_modes": [{"text": "I DID NOT y", "checked": True}],
            "proposed_recovery_options": ["ask user"],
            "has_guidance_candidates": True,
            "proposed_guidance_entries": [{"content": "a recurring lesson"}],
        },
    )
    backend = SimpleNamespace(store=store, formatting=_formatting)

    # Default: decision view only — the routing fields (summary, open_questions,
    # blocked status, the cheap flags), not the mid-blocker-routing detail or the
    # candidate entries themselves. The prose reflects the upstream trim: the
    # full-only fields are absent from the default read.
    default = comm_tools.get_report(backend, report_id=report["id"])
    assert report["id"] in default
    assert "did the thing" in default
    assert "sign convention unresolved" in default
    # blocked_on IS the routing string for a blocked report — decision view
    # carries it so routing never needs a full=true refetch.
    assert "Blocked on: needs ruling" in default
    # The diff body is full-only; the decision view signals it exists.
    assert "Suggested diff attached — read with full=true." in default
    assert "flip the sign" not in default
    assert "Proposed recovery" not in default
    # The candidate ENTRIES are full-only; the flag is the decision-view signal.
    assert "a recurring lesson" not in default

    # full=true surfaces the mid-blocker-routing detail, the diff body, and the
    # candidate entries.
    full = comm_tools.get_report(backend, report_id=report["id"], full=True)
    assert "Blocked on: needs ruling" in full
    assert "Suggested diff:\nflip the sign" in full
    assert "Proposed recovery" in full
    assert "a recurring lesson" in full


def test_get_report_full_read_renders_the_stored_checklists(tmp_path: Path) -> None:
    """The tool's full read serves both checklists of a stored report, after
    its open questions; the decision view serves neither."""
    from openphysics.store import ensure_project

    store = ensure_project(tmp_path)
    target = store.target_create(label="T")
    report = store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=target["id"],
        round=0,
        payload={
            "summary": "partial pass",
            "open_questions": ["sign convention unresolved"],
            "incomplete": True,
            "blocked": True,
            "success_criteria": [
                {"text": "amplitude derived", "checked": True},
                {"text": "two-loop term", "checked": False, "blocked": True,
                 "reason": "needs a kernel"},
            ],
            "failure_modes": [
                {"text": "I DID NOT drop a sign", "checked": False,
                 "reason": "one sign unverified"},
            ],
        },
    )
    backend = SimpleNamespace(store=store, formatting=_formatting)

    default = comm_tools.get_report(backend, report_id=report["id"])
    assert "Success criteria:" not in default
    assert "Failure modes:" not in default

    full = comm_tools.get_report(backend, report_id=report["id"], full=True)
    assert (
        "Open questions:\n"
        "  - sign convention unresolved\n"
        "Success criteria:\n"
        "  - [x] amplitude derived\n"
        "  - [ ] two-loop term — blocked: needs a kernel\n"
        "Failure modes:\n"
        "  - [ ] I DID NOT drop a sign — one sign unverified"
    ) in full


def test_report_tools_register_with_expected_classifications() -> None:
    registry = collect_registry([comm_tools])
    classifications = {
        tool_id: metadata.classification for tool_id, (metadata, _) in registry.items()
    }
    # Only assert on the report-side tools (comm_tools also exposes brief and
    # search; this test pins the report/judge subset).
    assert classifications.get("comm.write_report") == "communication"
    assert classifications.get("comm.get_report") == "communication"
    assert classifications.get("comm.judge_prenode") == "prenode_specific"


# --------------------------------------------------------------------- #
# Merged report checklist enforcement (brief + role baseline).          #
#                                                                       #
# comm.get_brief resolves the merged set and persists it as             #
# resolved_success_criteria / resolved_failure_modes on the brief; the  #
# report must cover THAT set, not only the brief's own criteria.        #
# --------------------------------------------------------------------- #


def _brief_with_resolved(
    success: list[str], failure: list[str], role_set: str = "Calculator"
) -> dict:
    """A brief carrying a persisted merged checklist (the get_brief output)."""
    brief = _brief(role_set=role_set)
    brief["payload"]["resolved_success_criteria"] = success
    brief["payload"]["resolved_failure_modes"] = failure
    return brief


def test_report_covers_quote_bearing_item(tmp_path: Path) -> None:
    """A criterion whose text contains double-quotes (shipped: the hedging failure
    mode) is enforced on RAW text, which the seeded skeleton shows verbatim (plain
    bullet) — an agent copying it passes coverage."""
    quoted = 'I DID NOT use hedging prose ("it is likely") in place of a derivation.'
    brief = _brief_with_resolved(["Every target is addressed"], [quoted])
    backend = _backend(tmp_path, active_brief=brief)
    payload = {
        "summary": "done",
        "success_criteria": [{"text": "Every target is addressed", "checked": True}],
        "failure_modes": [{"text": quoted, "checked": True}],
    }
    comm_tools.write_report(backend, payload=payload)


def test_report_covers_merged_checklist(tmp_path: Path) -> None:
    brief = _brief_with_resolved(
        ["Every target is addressed"], ["I DID NOT hardcode results"]
    )
    backend = _backend(tmp_path, active_brief=brief)
    payload = {
        "summary": "done",
        "success_criteria": [{"text": "Every target is addressed", "checked": True}],
        "failure_modes": [{"text": "I DID NOT hardcode results", "checked": True}],
    }
    comm_tools.write_report(backend, payload=payload)


def test_report_rejected_when_baseline_item_omitted(tmp_path: Path) -> None:
    # The resolved set carries a baseline failure mode the report omits.
    brief = _brief_with_resolved(
        ["Every target is addressed"],
        ["I DID NOT hardcode results", "I DID NOT skip cross-validation"],
    )
    backend = _backend(tmp_path, active_brief=brief)
    payload = {
        "summary": "done",
        "success_criteria": [{"text": "Every target is addressed", "checked": True}],
        "failure_modes": [{"text": "I DID NOT hardcode results", "checked": True}],
    }
    text = comm_tools.write_report(backend, payload=payload)
    assert "comm.write_report rejected" in text
    assert re.search("skip cross-validation", text)


def test_report_rejected_when_success_baseline_omitted(tmp_path: Path) -> None:
    brief = _brief_with_resolved(
        ["Every target is addressed", "Prenodes backed by the calc directory"],
        ["I DID NOT hardcode results"],
    )
    backend = _backend(tmp_path, active_brief=brief)
    payload = {
        "summary": "done",
        "success_criteria": [{"text": "Every target is addressed", "checked": True}],
        "failure_modes": [{"text": "I DID NOT hardcode results", "checked": True}],
    }
    text = comm_tools.write_report(backend, payload=payload)
    assert "comm.write_report rejected" in text
    assert re.search("calc directory", text)


def test_merged_coverage_tolerates_normalized_drift(tmp_path: Path) -> None:
    # A copied-but-drifted item (case, trailing period, double space) still covers.
    brief = _brief_with_resolved(
        ["Every target is addressed."], ["I DID NOT hardcode results"]
    )
    backend = _backend(tmp_path, active_brief=brief)
    payload = {
        "summary": "done",
        "success_criteria": [{"text": "every target  is addressed", "checked": True}],
        "failure_modes": [{"text": "I DID NOT hardcode  results.", "checked": True}],
    }
    comm_tools.write_report(backend, payload=payload)


def test_merged_coverage_still_rejects_genuine_mismatch(tmp_path: Path) -> None:
    # Normalization is not fuzzy: a genuinely different item is not coverage.
    brief = _brief_with_resolved(["Every target is addressed"], [])
    backend = _backend(tmp_path, active_brief=brief)
    payload = {
        "summary": "done",
        "success_criteria": [{"text": "Something entirely different", "checked": True}],
        "failure_modes": [{"text": "I DID NOT abort early", "checked": True}],
    }
    text = comm_tools.write_report(backend, payload=payload)
    assert "comm.write_report rejected" in text
    assert re.search("success_criteria", text)


def test_report_may_add_items_beyond_merged_set(tmp_path: Path) -> None:
    # Coverage, not equality: extra report items are allowed.
    brief = _brief_with_resolved(["Every target is addressed"], [])
    backend = _backend(tmp_path, active_brief=brief)
    payload = {
        "summary": "done",
        "success_criteria": [
            {"text": "Every target is addressed", "checked": True},
            {"text": "Bonus: extra check I ran", "checked": True},
        ],
        "failure_modes": [{"text": "I DID NOT abort early", "checked": True}],
    }
    comm_tools.write_report(backend, payload=payload)


def test_degraded_brief_falls_back_to_own_criteria(tmp_path: Path) -> None:
    # A brief with no resolved_* block (pre-seed / degraded resolution) enforces
    # its own success_criteria / failure_modes, the legacy behavior.
    brief = _brief(role_set="Calculator")
    brief["payload"]["success_criteria"] = ["Derivation A complete"]
    brief["payload"]["failure_modes"] = ["DO NOT abort early"]
    backend = _backend(tmp_path, active_brief=brief)
    payload = {
        "summary": "done",
        "success_criteria": [{"text": "Derivation A complete", "checked": True}],
        "failure_modes": [{"text": "I DID NOT abort early", "checked": True}],
    }
    comm_tools.write_report(backend, payload=payload)
    # And omitting the brief's own criterion is still rejected.
    bad = {
        "summary": "done",
        "success_criteria": [{"text": "unrelated", "checked": True}],
        "failure_modes": [{"text": "I DID NOT abort early", "checked": True}],
    }
    text = comm_tools.write_report(backend, payload=bad)
    assert "comm.write_report rejected" in text
    assert re.search("success_criteria", text)


# --------------------------------------------------------------------- #
# Arrow / dash normalization in coverage matching (item 6).             #
# --------------------------------------------------------------------- #


def test_normalize_for_match_folds_arrow_variants() -> None:
    # Unicode right arrow and long right arrow both fold to ASCII ``->``.
    key = comm_tools._normalize_for_match("map a -> b")
    assert comm_tools._normalize_for_match("map a → b") == key
    assert comm_tools._normalize_for_match("map a ⟶ b") == key


def test_normalize_for_match_folds_dash_variants() -> None:
    # Plain hyphen, double hyphen, en-dash, em-dash all fold to a single ``-``.
    key = comm_tools._normalize_for_match("verify the sign - no exceptions")
    assert comm_tools._normalize_for_match("verify the sign -- no exceptions") == key
    assert comm_tools._normalize_for_match("verify the sign — no exceptions") == key
    assert comm_tools._normalize_for_match("verify the sign – no exceptions") == key


def test_normalize_for_match_arrow_hyphen_survives_dash_fold() -> None:
    # The ``-`` inside a folded ``->`` token is not collapsed away by the dash
    # fold (arrows fold first), so ``->`` stays ``->`` and never becomes ``>``.
    assert comm_tools._normalize_for_match("a → b") == "a -> b"


def test_report_coverage_matches_ascii_report_against_unicode_brief(
    tmp_path: Path,
) -> None:
    # Brief criterion uses unicode arrow + em-dash; report copies with ASCII
    # ``->`` and ``-``. Coverage still holds — the fold makes them equal.
    backend = _backend(
        tmp_path,
        active_brief=_brief_with_criteria(
            success_criteria=["derive A → B — with the residual sign"],
            failure_modes=["DO NOT skip the a → b step"],
        ),
    )
    payload = {
        "summary": "done",
        "success_criteria": [
            {"text": "derive A -> B - with the residual sign", "checked": True}
        ],
        "failure_modes": [{"text": "I DID NOT skip the a -> b step", "checked": True}],
    }
    comm_tools.write_report(backend, payload=payload)


# --------------------------------------------------------------------- #
# Trailing "(Instead: …)" clause in failure-mode matching.              #
# --------------------------------------------------------------------- #


def test_failure_stem_strips_trailing_instead_clause() -> None:
    # The hint is authoring guidance, not part of the attested negation.
    assert (
        comm_tools._failure_stem(
            "DO NOT emit a prenode without its derivation. (Instead: record the "
            "steps in the calculation directory.)"
        )
        == "emit a prenode without its derivation."
    )


def test_failure_stem_strips_instead_clause_containing_parentheses() -> None:
    # Greedy to the final ``)``: a hint carrying its own parentheses strips whole.
    assert (
        comm_tools._failure_stem(
            "I DID NOT hardcode results (Instead: derive them (symbolically) "
            "and cite the node.)"
        )
        == "hardcode results"
    )


def test_failure_stem_keeps_a_non_final_parenthetical() -> None:
    # The end anchor keeps the strip to one trailing clause; a parenthetical
    # inside the negation is part of the stem.
    assert (
        comm_tools._failure_stem(
            'DO NOT use hedging prose ("it is likely") in place of a derivation.'
        )
        == 'use hedging prose ("it is likely") in place of a derivation.'
    )


def test_report_covers_item_when_the_instead_clause_is_dropped(
    tmp_path: Path,
) -> None:
    # The seeded checklist carries the stem; a report reproducing it — with or
    # without the hint — covers the item.
    brief = _brief_with_resolved(
        ["Every target is addressed"],
        ["I DID NOT hardcode results"],
    )
    backend = _backend(tmp_path, active_brief=brief)
    payload = {
        "summary": "done",
        "success_criteria": [{"text": "Every target is addressed", "checked": True}],
        "failure_modes": [
            {
                "text": "I DID NOT hardcode results (Instead: derive them.)",
                "checked": True,
            }
        ],
    }
    comm_tools.write_report(backend, payload=payload)


def test_report_rejected_when_the_stem_itself_is_reworded(tmp_path: Path) -> None:
    # Only the trailing hint is outside the comparison; the stem is still exact.
    brief = _brief_with_resolved(
        ["Every target is addressed"],
        ["I DID NOT hardcode results"],
    )
    backend = _backend(tmp_path, active_brief=brief)
    payload = {
        "summary": "done",
        "success_criteria": [{"text": "Every target is addressed", "checked": True}],
        "failure_modes": [
            {
                "text": "I DID NOT bake in numbers (Instead: derive them.)",
                "checked": True,
            }
        ],
    }
    text = comm_tools.write_report(backend, payload=payload)
    assert "comm.write_report rejected" in text
    assert re.search("hardcode results", text)


@pytest.mark.parametrize(
    "reported",
    [
        "I DID NOT Hardcode results",
        "I DID NOT hardcode  results (Instead: derive them and cite the node.)",
    ],
)
def test_one_seeded_entry_covers_either_merged_form(
    tmp_path: Path, reported: str
) -> None:
    """The merge seeds one entry for stems coverage cannot tell apart; a report
    copying either source form covers it. This is what makes the single entry
    the honest one — two entries would both be satisfied by one item."""
    brief = _brief_with_resolved(
        ["Every target is addressed"], ["I DID NOT Hardcode results"]
    )
    backend = _backend(tmp_path, active_brief=brief)
    payload = {
        "summary": "done",
        "success_criteria": [{"text": "Every target is addressed", "checked": True}],
        "failure_modes": [{"text": reported, "checked": True}],
    }
    comm_tools.write_report(backend, payload=payload)


# --------------------------------------------------------------------- #
# Record-directory scan + empty-record-dir warning.                    #
# --------------------------------------------------------------------- #


def _brief_with_record_dir(rel: str = "rec") -> dict:
    brief = _brief()
    brief["payload"] = {"objective": "demo", "record_directory": rel}
    return brief


def test_write_report_records_the_record_dir_with_its_file_count(
    tmp_path: Path,
) -> None:
    # The record dir is cited as itself: one entry carrying how many files it
    # holds (counted recursively), not one entry per file.
    backend = _backend(
        tmp_path, active_brief=_brief_with_record_dir(), artifact_paths=[]
    )
    (tmp_path / "rec" / "output").mkdir(parents=True)
    (tmp_path / "rec" / "derivation.md").write_text("steps", encoding="utf-8")
    (tmp_path / "rec" / "output" / "run.txt").write_text("result", encoding="utf-8")
    out = comm_tools.write_report(backend, payload=_valid_report_payload())
    artifacts = backend.store.last_upsert_payload()["artifacts"]
    assert [a for a in artifacts if a["kind"] == "record_dir"] == [
        {"kind": "record_dir", "ref": "rec", "file_count": 2}
    ]
    assert "rec/derivation.md" not in {a["ref"] for a in artifacts}
    assert "WARNING" not in out


def test_record_dir_entry_does_not_grow_with_the_file_count(tmp_path: Path) -> None:
    # The whole point of the directory citation: a report's artifact list is the
    # same size whether the round wrote two files or fifty.
    backend = _backend(
        tmp_path, active_brief=_brief_with_record_dir(), artifact_paths=[]
    )
    (tmp_path / "rec" / "output").mkdir(parents=True)
    for index in range(50):
        (tmp_path / "rec" / "output" / f"run{index:02d}.txt").write_text(
            "result", encoding="utf-8"
        )
    comm_tools.write_report(backend, payload=_valid_report_payload())
    artifacts = backend.store.last_upsert_payload()["artifacts"]
    assert artifacts == [{"kind": "record_dir", "ref": "rec", "file_count": 50}]


def test_write_report_warns_on_empty_record_dir(tmp_path: Path) -> None:
    # A record-bearing dispatch that wrote nothing to its record dir: the report's
    # audit trail is empty. Warn the author at point of use.
    backend = _backend(
        tmp_path, active_brief=_brief_with_record_dir(), artifact_paths=[]
    )
    (tmp_path / "rec").mkdir()
    out = comm_tools.write_report(backend, payload=_valid_report_payload())
    assert "WARNING" in out
    assert "record_directory" in out
    assert "`rec`" in out


def test_write_report_no_warning_when_no_record_dir_key(tmp_path: Path) -> None:
    # A non-record-bearing dispatch (no record_directory in the brief) is untouched.
    backend = _backend(tmp_path, active_brief=_brief())
    out = comm_tools.write_report(backend, payload=_valid_report_payload())
    assert "WARNING" not in out


def test_hook_recorded_file_keeps_its_entry_beside_the_record_dir(
    tmp_path: Path,
) -> None:
    # The primary real-world path: the agent `Write`s a file INTO the record dir,
    # so the PostToolUse hook records it AND the dir holds it. The deliberate
    # record stands on its own; the dir entry counts the file without listing
    # it again.
    backend = _backend(tmp_path, active_brief=_brief_with_record_dir())
    (tmp_path / "rec").mkdir()
    (tmp_path / "rec" / "derivation.md").write_text("steps", encoding="utf-8")
    # Hook already recorded the same file (project-relative), as it would for a Write.
    backend.store.queue_session_artifacts(
        [{"kind": "file", "ref": "rec/derivation.md"}]
    )
    out = comm_tools.write_report(backend, payload=_valid_report_payload())
    artifacts = backend.store.last_upsert_payload()["artifacts"]
    refs = [a["ref"] for a in artifacts if a.get("kind") == "file"]
    assert refs.count("rec/derivation.md") == 1  # not double-listed
    assert {"kind": "record_dir", "ref": "rec", "file_count": 1} in artifacts
    assert "WARNING" not in out  # dir is non-empty


def test_write_report_dual_family_warns_per_empty_record_dir(tmp_path: Path) -> None:
    # A composed calculator--coder author carries calc_ + code_ record dirs. One
    # populated, one empty -> the warning names only the empty one.
    brief = _brief()
    brief["payload"] = {
        "objective": "demo",
        "calc_record_directory": "calc_rec",
        "code_record_directory": "code_rec",
    }
    backend = _backend(tmp_path, active_brief=brief, artifact_paths=[])
    (tmp_path / "calc_rec").mkdir()
    (tmp_path / "calc_rec" / "d.md").write_text("x", encoding="utf-8")
    (tmp_path / "code_rec").mkdir()  # empty
    out = comm_tools.write_report(backend, payload=_valid_report_payload())
    assert "WARNING" in out
    assert "`code_rec`" in out
    assert "`calc_rec`" not in out  # populated dir not named


def test_write_report_warns_when_record_dir_missing_on_disk(tmp_path: Path) -> None:
    # Record-dir key present but the dir does not exist (backend fault / out-of-band
    # deletion): a degenerate "no files" case -- warn, do not silently skip.
    backend = _backend(
        tmp_path, active_brief=_brief_with_record_dir(), artifact_paths=[]
    )
    # Deliberately do NOT create tmp_path/rec.
    out = comm_tools.write_report(backend, payload=_valid_report_payload())
    assert "WARNING" in out
    assert "`rec`" in out


# --------------------------------------------------------------------------- #
# Backend-filled report fields (mcp-F2)                                        #
# --------------------------------------------------------------------------- #

# `communication-files.md` §Reports' "Backend-filled report payload fields
# (caller does not supply)" list, minus `blocked` — which that section also
# names as an optional caller input, so it stays accepted. The set-equality
# assertion against the document itself runs alongside the maintainer docs it
# reads, which are not part of this tree.
_REJECTED_REPORT_FIELDS = {
    "role_set": "calculator-impostor",
    "brief_id": "brief-impostor",
    "round": 99,
    "report_uid": "uid-impostor",
    "incomplete": True,
    "has_guidance_candidates": True,
    "artifacts": [{"kind": "file", "path": "forged.md"}],
    "carries_products": True,
    "git_commit": "deadbeef",
}


@pytest.mark.parametrize("field,value", sorted(_REJECTED_REPORT_FIELDS.items()))
def test_write_report_rejects_backend_filled_field(
    tmp_path: Path, field: str, value: object
) -> None:
    """Each backend-filled field is refused by name, not silently overwritten.

    `git_commit` is the load-bearing one: the daemon reads it off the newest
    current-revision report and tags that SHA at target completion, so a
    caller-supplied value redirects the milestone tag.
    """
    backend = _backend(tmp_path, active_brief=_brief())
    payload = _valid_report_payload()
    payload[field] = value
    text = comm_tools.write_report(backend, payload=payload)
    assert "comm.write_report rejected" in text
    assert re.search(f"'{field}' is backend-filled", text)


def test_write_report_git_commit_rejection_explains_why(tmp_path: Path) -> None:
    """The caller learns the SHA is unknowable to it, not merely refused: the
    backend mints the round's commit itself at round close, after this report."""
    backend = _backend(tmp_path, active_brief=_brief())
    payload = _valid_report_payload()
    payload["git_commit"] = "deadbeef"
    text = comm_tools.write_report(backend, payload=payload)
    assert "comm.write_report rejected" in text
    assert "git_commit_paths" in text


def test_write_report_advertises_the_backend_filled_fields(tmp_path: Path) -> None:
    """The tool description carries the roster, so an agent reading the tool
    list learns which keys to omit instead of discovering it by rejection."""
    registry = collect_registry([comm_tools])
    metadata, _handler = registry["comm.write_report"]
    for field in _REJECTED_REPORT_FIELDS:
        assert f"`{field}`" in metadata.description


# --- a recorded file the process cannot read -----------------------------------

def _unreadable_note(ref: str) -> str:
    return (
        f"artifacts[1] dropped: {ref!r} was recorded by the file-write hook but "
        "cannot be read (Permission denied); the report lists only files that "
        "can be read when it is written."
    )


@pytest.mark.parametrize("ref", ["secret.md", "locked/inner.md"])
def test_report_write_drops_a_recorded_file_it_cannot_read(
    tmp_path: Path, chmod, ref: str
) -> None:
    """A file of mode 000, and one under a directory of mode 000, is dropped
    as a vanished one is, its note giving the system's reason, and the report
    is written; the log line says which reason it was."""
    backend = _backend(tmp_path, active_brief=_brief(), artifact_paths=[ref])
    logger = _RecordingLogger()
    backend.logger = logger
    chmod(tmp_path / ref if "/" not in ref else tmp_path / "locked", 0)
    backend.store.queue_session_artifacts([{"kind": "file", "ref": ref}])

    text = comm_tools.write_report(backend, payload=_valid_report_payload())

    assert "Report written" in text
    assert _unreadable_note(ref) in text
    assert backend.store.last_upsert_payload()["artifacts"] == []
    (dropped,) = [w for w in logger.warnings if w[1] == "artifact_dropped"]
    assert dropped[2] == _unreadable_note(ref)
    assert dropped[3]["reason"] == "unreadable"


def test_report_write_answers_over_directories_it_cannot_search(
    tmp_path: Path, chmod
) -> None:
    """A record directory that can be listed and not searched, and a parent of
    the dispatch's directory that cannot be searched, leave the report written;
    the record directory is not called empty."""
    brief = _brief()
    brief["payload"] = {
        "objective": "demo",
        "shared_directory": "code/x.0",
        "record_directory": ".openphysics/record/code/abc.0_R2",
    }
    backend = _backend(tmp_path, active_brief=brief, artifact_paths=[])
    (tmp_path / "code" / "x.0").mkdir(parents=True)
    (tmp_path / "code" / "x.0" / "run.py").write_text("print(1)\n", encoding="utf-8")
    record = tmp_path / ".openphysics" / "record" / "code" / "abc.0_R2"
    (record / "sub").mkdir(parents=True)
    (record / "sub" / "log.txt").write_text("ok", encoding="utf-8")
    logger = _RecordingLogger()
    backend.logger = logger
    chmod(tmp_path / "code", 0)
    chmod(record, 0o600)

    text = comm_tools.write_report(backend, payload=_valid_report_payload())

    assert "Report written" in text
    note = (
        "The record directory scan could not access "
        "'.openphysics/record/code/abc.0_R2/sub' (Permission denied)."
    )
    assert note in text
    assert [w[2] for w in logger.warnings if w[1] == "record_dir_inaccessible"] == [note]
    assert not [w for w in logger.warnings if w[1] == "empty_record_dir"]


def test_report_write_drops_a_directory_recorded_as_a_file(tmp_path: Path) -> None:
    backend = _backend(tmp_path, active_brief=_brief(), artifact_paths=[])
    (tmp_path / "folder").mkdir()
    backend.store.queue_session_artifacts([{"kind": "file", "ref": "folder"}])

    text = comm_tools.write_report(backend, payload=_valid_report_payload())

    assert "artifacts[1] dropped: 'folder' is not a regular file." in text
    assert backend.store.last_upsert_payload()["artifacts"] == []


def test_report_write_answers_over_a_record_directory_symlink_loop(tmp_path: Path) -> None:
    brief = _brief()
    relative = ".openphysics/record/code/abc.0_R2"
    brief["payload"] = {"objective": "demo", "record_directory": relative}
    backend = _backend(tmp_path, active_brief=brief, artifact_paths=[])
    record = tmp_path / relative
    record.parent.mkdir(parents=True)
    record.symlink_to(record.name)

    text = comm_tools.write_report(backend, payload=_valid_report_payload())

    assert "Report written" in text
    assert record.is_symlink()


def test_the_round_commit_leaves_out_a_family_it_cannot_search(
    tmp_path: Path, chmod, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ``code/`` that can be listed and not searched leaves that family out
    of the round's commit; the rest of the reach is committed."""
    from openphysics.capabilities import git

    calc = tmp_path / "calculations" / "t.0"
    calc.mkdir(parents=True)
    comm_tools._write_target_stamp(calc, "target-1", 0)
    code = tmp_path / "code" / "t.0"
    code.mkdir(parents=True)
    comm_tools._write_target_stamp(code, "target-1", 0)
    chmod(tmp_path / "code", 0o600)
    committed: list[list[str]] = []

    def _commit(_paths, *, message, add_paths, logger):
        committed.append(list(add_paths))
        return {"status": "committed", "commit": "abc"}

    monkeypatch.setattr(git, "git_commit_paths", _commit)
    store = SimpleNamespace(
        target_get=lambda _id: {"label": "T"},
        set_report_git_commit=lambda *_args: None,
        get_communication=lambda _id: None,
    )
    backend = SimpleNamespace(
        paths=SimpleNamespace(root=tmp_path), store=store, logger=None
    )

    comm_tools._auto_commit_round(
        backend, {"target_id": "target-1", "revision": 0, "round": 0, "payload": {}}
    )

    assert committed == [["calculations/t.0"]]


def test_the_closing_refusal_asks_no_completion_verdict_while_a_product_cannot_be_read(
    tmp_path: Path, chmod
) -> None:
    """While a product cannot be read the target's completion takes no verdict,
    so the refusal does not ask for one: with only the completion and the
    unreadable product unjudged, it names the unreadable product alone."""
    brief = _brief(role_set="calculator-critic", target_id="target-1", round_=2)
    backend = _backend(
        tmp_path, active_brief=brief, artifact_paths=["code/solver.0/b.py"]
    )
    chmod(tmp_path / "code" / "solver.0" / "b.py", 0)
    backend.unjudged_hashes["code/solver.0"] = "unreadable"
    backend.unjudged_prenodes = ["code/solver.0", "target-completion"]

    text = comm_tools.write_report(backend, payload=_valid_report_payload())

    assert (
        "this report does not complete the target: code/solver.0 cannot be read, "
        "so no verdict can be recorded there: write the report as blocked and "
        "name it."
    ) in text
    assert "target-completion" not in text
    assert "Judge it" not in text


def test_the_closing_refusal_names_the_readable_products_alone_beside_one_that_cannot_be_read(
    tmp_path: Path, chmod
) -> None:
    brief = _brief(role_set="calculator-critic", target_id="target-1", round_=2)
    backend = _backend(
        tmp_path, active_brief=brief,
        artifact_paths=["code/solver.0/b.py", "write-up/s.md"],
    )
    chmod(tmp_path / "code" / "solver.0" / "b.py", 0)
    backend.unjudged_hashes["code/solver.0"] = "unreadable"
    backend.unjudged_prenodes = ["code/solver.0", "target-completion", "write-up/s.md"]

    text = comm_tools.write_report(backend, payload=_valid_report_payload())

    assert (
        "this report does not complete the target: 1 product has no verdict from "
        "you at its current content: write-up/s.md. Judge it, then write the "
        "report. code/solver.0 cannot be read, so no verdict can be recorded "
        "there: write the report as blocked and name it."
    ) in text


def test_dropped_artifact_logs_distinguish_absent_and_outside_project(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    outside = tmp_path / "outside.md"
    outside.write_text("outside", encoding="utf-8")
    backend = _backend(root, active_brief=_brief(), artifact_paths=[])
    logger = _RecordingLogger()
    backend.logger = logger
    backend.store.queue_session_artifacts([
        {"kind": "file", "ref": "gone.md"},
        {"kind": "file", "ref": str(outside)},
    ])

    comm_tools.write_report(backend, payload=_valid_report_payload())

    assert [(w[3]["ref"], w[3]["reason"]) for w in logger.warnings if w[1] == "artifact_dropped"] == [
        ("gone.md", "absent"),
        (str(outside), "outside_project"),
    ]
