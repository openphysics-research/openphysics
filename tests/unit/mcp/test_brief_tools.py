"""Unit tests for :mod:`openphysics.mcp.brief_tools`."""

from __future__ import annotations

from contextlib import nullcontext

import re

from types import SimpleNamespace

import pytest

import openphysics.formatting as _formatting
from openphysics.errors import (
    NotFoundError,
    UnresolvedRoleSetKey,
    ValidationError,
)
from openphysics.mcp import comm_tools
from openphysics.mcp.registry import collect_registry


class _RecordingStore:
    def atomic_write_batch(self, **kwargs):
        return nullcontext()

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.rows: dict[str, dict] = {}
        self._counter = 0
        self.targets: set[str] = {"target-1", "target-2"}
        self.label = "stub"
        self.target_states: dict[str, str] = {}
        self.target_active: dict[str, bool] = {}
        self.target_revisions: dict[str, int] = {}
        self.target_content: dict[str, dict] = {}
        self.nodes: set[str] = {"phi_field", "lagrangian", "draft:vacuum"}
        #: target id -> its open prenode records, and the standing judgments on
        #: them (the worklist comm.get_brief serves at round start).
        self.open_prenodes: dict[str, list] = {}
        self.judgments: dict[str, list[dict]] = {}
        #: target id -> the critic role sets the judgment ledger names for it,
        #: which is where an Author's standing target-completion verdict comes
        #: from.
        self.critic_role_sets: dict[str, list[str]] = {}
        #: label -> (status, flagged) of the stable nodes the Curator repair
        #: warning reads; resolved through the label normalizer, as the real
        #: store resolves another spelling of a label.
        self.stable_nodes: dict[str, tuple[str, bool]] = {}
        #: The project configuration the warning reads its two settings from.
        self.config: dict = {"workflow": {}}

    def flagged_node_labels(self):
        self.calls.append(("flagged_node_labels", {}))
        return sorted(
            label for label, (status, flagged) in self.stable_nodes.items()
            if flagged and status != "prenode"
        )

    def load_config(self):
        return self.config

    def upsert_communication(self, **kwargs):
        self.calls.append(("upsert_communication", kwargs))
        kind = kwargs["kind"]
        target_id = kwargs.get("target_id")
        existing_id = None
        # Mirror the real store's pin-gate: a targeted brief locates its open row on
        # the full (target_id, revision, round, role_set, kind) tuple and overwrites
        # it only while unpinned; a targetless brief always inserts (append-only).
        if kind == "brief" and target_id is not None:
            key = (target_id, kwargs.get("revision"), kwargs.get("round"), kwargs["role_set"], kind)
            reported = {r.get("brief_id") for r in self.rows.values() if r["kind"] == "report"}
            existing_id = next(
                (bid for bid, row in self.rows.items()
                 if (row["target_id"], row.get("revision"), row["round"], row["role_set"], row["kind"]) == key
                 and bid not in reported),
                None,
            )
            if existing_id is not None:
                if self.rows[existing_id]["payload"].get("resolved_success_criteria") is not None:
                    raise ValidationError(f"brief {existing_id!r} is frozen (pinned); reopen the target.")
        if existing_id is not None:
            self.rows[existing_id]["payload"] = dict(kwargs.get("payload") or {})
            return dict(self.rows[existing_id])
        self._counter += 1
        ident = kwargs.get("communication_id") or f"brief-{self._counter}"
        self.rows[ident] = {
            "id": ident,
            "kind": kind,
            "role_set": kwargs["role_set"],
            "target_id": target_id,
            "revision": kwargs.get("revision"),
            "round": kwargs.get("round"),
            "brief_id": kwargs.get("brief_id"),
            "payload": dict(kwargs.get("payload") or {}),
        }
        return dict(self.rows[ident])

    def get_communication(self, communication_id):
        return dict(self.rows[communication_id])

    def set_brief_resolved_checklists(self, communication_id, *, success_criteria, failure_modes):
        self.calls.append(("set_brief_resolved_checklists", {"id": communication_id}))
        row = self.rows.get(communication_id)
        if row is None:
            return
        row["payload"]["resolved_success_criteria"] = list(success_criteria)
        row["payload"]["resolved_failure_modes"] = list(failure_modes)

    def set_brief_working_directories(self, communication_id, directories):
        # Plumbing (post-write shared-dir merge): reflect it onto the row AND the
        # brief's recorded upsert payload, so an assertion reading the "written
        # brief" from `calls[-1]` sees the final merged payload without tracking
        # the extra call. Merge into the latest brief upsert (the one that just ran).
        row = self.rows.get(communication_id)
        if row is None:
            return
        row["payload"].update(directories)
        for name, kwargs in reversed(self.calls):
            if name == "upsert_communication" and kwargs.get("kind") == "brief":
                if isinstance(kwargs.get("payload"), dict):
                    kwargs["payload"].update(directories)
                break

    def add_report(self, *, target_id, role_set, round, ident=None, revision=None):
        """Seed a report row so author_report_id resolution has something to find."""
        self._counter += 1
        ident = ident or f"report-{self._counter}"
        self.rows[ident] = {
            "id": ident,
            "kind": "report",
            "role_set": role_set,
            "target_id": target_id,
            "revision": revision,
            "round": round,
            "state": "open",
            "payload": {},
        }
        return ident

    def superseded_revision_report_id(self, *, brief_id, target_id, revision):
        """Mirrors the store: the prior revision's last report, for the first
        brief of ``revision`` only. Insertion order stands in for the store's
        ``rowid``, which is what the fixture's dict preserves."""
        self.calls.append(
            ("superseded_revision_report_id", {"brief_id": brief_id, "revision": revision})
        )
        briefs = [
            row for row in self.rows.values()
            if row["kind"] == "brief"
            and row["target_id"] == target_id
            and row.get("revision") == revision
        ]
        if not briefs or briefs[0]["id"] != brief_id:
            return None
        reports = [
            row for row in self.rows.values()
            if row["kind"] == "report"
            and row["target_id"] == target_id
            and row.get("revision") == revision - 1
        ]
        return reports[-1]["id"] if reports else None

    def list_communications(self, *, kind=None, target_id=None, role_set=None, limit=100, order="asc", **_):
        rows = [
            dict(row)
            for row in self.rows.values()
            if (kind is None or row["kind"] == kind)
            and (target_id is None or row["target_id"] == target_id)
            and (role_set is None or row["role_set"] == role_set)
        ]
        rows.sort(key=lambda r: r["id"], reverse=(order == "desc"))
        return rows[:limit]

    def target_get(self, target_id, *, conn=None):
        if target_id not in self.targets:
            raise NotFoundError(f"target {target_id!r} not found")
        content = self.target_content.get(target_id, {})
        return {
            "id": target_id,
            "label": self.label,
            "state": self.target_states.get(target_id, "ready"),
            # The dashboard focus flag. Defaults active here because the fixture
            # models the ordinary dispatch case (a target the user accepted, which
            # the `draft → ready` edge activates in the same transaction).
            "active": self.target_active.get(target_id, True),
            "revision": self.target_revisions.get(target_id, 0),
            "deliverables": content.get("deliverables", []),
            "suggested_nodes": content.get("suggested_nodes", []),
            "suggested_stages": content.get("suggested_stages", []),
            "suggested_artifacts": content.get("suggested_artifacts", []),
            "one_off_instructions": content.get("one_off_instructions", []),
        }

    def get_node(self, label):
        if label in self.nodes:
            return {"label": label}
        from openphysics.common import normalize_label

        if not label.lower().startswith("draft:"):
            canonical = normalize_label(label)
            if canonical in self.stable_nodes:
                status, flagged = self.stable_nodes[canonical]
                return SimpleNamespace(
                    node=SimpleNamespace(label=canonical, status=status, flagged=flagged)
                )
        raise NotFoundError(f"node {label!r} not found")

    def list_my_prenodes(self, *, session_key=None, target_id=None):
        self.calls.append(
            ("list_my_prenodes", {"session_key": session_key, "target_id": target_id})
        )
        return list(self.open_prenodes.get(target_id, []))

    def latest_closed_judgments(self, draft_handles, *, verdict_threshold=None, lapse_detail=False):
        handles = list(draft_handles)
        self.calls.append(("latest_closed_judgments", {"draft_handles": handles}))
        return {
            handle: list(rows)
            for handle, rows in self.judgments.items()
            if handle in handles
        }

    def critic_role_sets_for_target(self, *, target_id, revision=None):
        self.calls.append(
            (
                "critic_role_sets_for_target",
                {"target_id": target_id, "revision": revision},
            )
        )
        return list(self.critic_role_sets.get(target_id, []))


class _FakeBackend(SimpleNamespace):
    def __init__(self, store: _RecordingStore) -> None:
        import tempfile
        from pathlib import Path

        from openphysics.project import ProjectPaths

        super().__init__(store=store, formatting=_formatting)
        self._active_briefs: dict[str, dict] = {}
        self.transitions: list[tuple] = []
        # Baseline returned by resolved_baseline_checklists; None ⇒ degraded
        # (brief-only) path, the default so existing get_brief tests are unchanged.
        self.baseline: dict[str, list[str]] | None = None
        # A real ProjectPaths over a throwaway root so write_brief can compute
        # and create the backend-filled working directories. The fake keeps
        # the directory, which is removed with it.
        self._root = tempfile.TemporaryDirectory()
        self.paths = ProjectPaths(Path(self._root.name))
        #: role-set key -> its composed tool grant, overriding the default in
        #: `role_set_tool_grant`. `None` stands for an unresolvable key.
        self.tool_grants: dict[str, frozenset[str] | None] = {}
        #: Role-set keys no retained manifest resolves.
        self.unresolved_keys: set[str] = set()

    def is_known_role_set_key(self, role_set: str) -> bool:
        # These tests exercise brief uniqueness/round semantics, not role-set
        # validation; accept any non-empty key.
        return bool(str(role_set).strip())

    def resolve_target(self, ref: str) -> str:
        # Mirror the real resolver for these fixtures: raise NotFoundError for an
        # unknown reference (write_brief maps it to a ValidationError), else
        # return the id. Fixture targets use their id as the reference.
        self.store.target_get(ref)
        return ref

    def resolved_baseline_checklists(self, role_set: str) -> dict[str, list[str]] | None:
        return self.baseline

    def advance_target_to_inflight(self, target_id: str, **_: object) -> bool:
        # The dispatch producer (#81) is a best-effort side effect; these tests
        # do not stand up the target lifecycle, so it is a no-op here.
        return False

    def composed_role_set_keys(self) -> list[str]:
        return ["calculator", "calculator-critic"]

    def _roles_for_role_set_key(self, key: str) -> list[str]:
        # The test keys are bare elementary role ids; split a `--` composed key
        # the same way the real resolver would for these fixtures.
        if key in self.unresolved_keys:
            raise UnresolvedRoleSetKey(key)
        return key.split("--")

    def _role_set_is_critic(self, key: str) -> bool:
        return key.endswith("-critic")

    def _role_set_is_review_loop(self, key: str) -> bool:
        # Mirrors BackendService: a Critic, or an adversary-bearing author (the four
        # reviewed authors). The targetless roles return False.
        return self._role_set_is_critic(key) or key in {
            "calculator", "coder", "writer", "digester"
        }

    def role_set_tool_grant(self, key: str) -> frozenset[str] | None:
        # Mirrors BackendService: the role-set's composed tool grant, or None
        # when the key resolves against no manifest. The default gives every
        # review-loop key the prenode read the worklist routes to, which is the
        # real composition for the calculator/coder/digester loops; a test
        # overrides `tool_grants` for the cases that differ.
        if key in self.tool_grants:
            return self.tool_grants[key]
        if self._role_set_is_review_loop(key):
            return frozenset({"graph.get_prenode", "graph.get_my_prenodes"})
        return frozenset()

    def _analyst_role_set_keys(self) -> frozenset[str]:
        # Mirrors BackendService: composed keys carrying `analyst` that are not
        # themselves a review loop, so `calculator--analyst` is excluded. Derived
        # from this fake's own composed keys + predicate rather than hardcoded, so
        # it stays honest if a fixture adds an analyst-bearing key.
        return frozenset(
            key
            for key in self.composed_role_set_keys()
            if "analyst" in self._roles_for_role_set_key(key)
            and not self._role_set_is_review_loop(key)
        )

    def open_brief_role_sets(self, target_id: str, *, conn=None) -> set[str]:
        # Uniqueness/round tests don't exercise the one-loop guard; report no
        # competing open loop so the guard never fires here.
        return set()

    def review_report_rounds(self, target_id, revision, *, conn, after_brief_id=None):
        return [
            (row["role_set"], row["round"])
            for row in self.store.rows.values()
            if row["kind"] == "report" and row["target_id"] == target_id
            and row["revision"] == revision and row["round"] is not None
            and self._role_set_is_review_loop(row["role_set"])
        ]

    def prepare_loop_brief(self, conn, target, key, number):
        reported = self.review_report_rounds(target["id"], target["revision"], conn=conn)
        if any(n > number for _, n in reported if number is not None):
            raise ValidationError(f"write this brief for a round above {max(n for _, n in reported)}")
        links = {
            "author_report_id": self.resolve_author_report_id(key, target["id"]),
            "critic_report_id": self.resolve_critic_report_id(key, target["id"]),
            "prior_report_id": self.resolve_prior_report_id(key, target["id"]),
        }
        from openphysics.workflow.review_loop import BriefWrite

        return BriefWrite(payload={k: v for k, v in links.items() if v is not None})

    def role_sets_same_loop(self, key_a: str, key_b: str) -> bool:
        # The stub's loop pairing: equal keys, or a `<author>-critic` and its
        # `<author>` (mirrors the real exact-pairing test for these fixtures).
        return key_a == key_b or key_a == f"{key_b}-critic" or key_b == f"{key_a}-critic"

    def resolve_author_report_id(self, critic_role_set, target_id):
        # Mirrors BackendService.resolve_author_report_id over the stub store.
        if target_id is None or not self._role_set_is_critic(critic_role_set):
            return None
        for report in self.store.list_communications(
            kind="report", target_id=target_id, limit=200, order="desc"
        ):
            rs = report.get("role_set")
            if not rs or self._role_set_is_critic(rs):
                continue
            if self.role_sets_same_loop(critic_role_set, rs):
                return report.get("id")
        return None

    def resolve_critic_report_id(self, author_role_set, target_id):
        # Mirrors BackendService.resolve_critic_report_id over the stub store.
        if target_id is None or self._role_set_is_critic(author_role_set):
            return None
        for report in self.store.list_communications(
            kind="report", target_id=target_id, limit=200, order="desc"
        ):
            rs = report.get("role_set")
            if not rs or not self._role_set_is_critic(rs):
                continue
            if self.role_sets_same_loop(author_role_set, rs):
                return report.get("id")
        return None

    def resolve_prior_report_id(self, author_role_set, target_id):
        # Mirrors BackendService.resolve_prior_report_id over the stub store: an
        # author no Critic reviews reads its own newest report on the target.
        if (
            target_id is None
            or author_role_set in self._analyst_role_set_keys()
            or self._role_set_is_review_loop(author_role_set)
        ):
            return None
        for report in self.store.list_communications(
            kind="report", target_id=target_id, limit=200, order="desc"
        ):
            if report.get("role_set") == author_role_set:
                return report.get("id")
        return None

    def target_transition(self, target_id, *, to_state, actor="human", reason=None):
        self.transitions.append((target_id, to_state, actor))
        return {"id": target_id, "state": to_state}

    @property
    def logger(self):
        return SimpleNamespace(warning=lambda *a, **k: None)

    def set_active_brief(
        self, brief: dict | None, *, subagent_session_id: str | None = None
    ) -> None:
        key = subagent_session_id or "__legacy__"
        if brief is None:
            self._active_briefs.pop(key, None)
        else:
            self._active_briefs[key] = dict(brief)

    def get_active_brief(
        self, subagent_session_id: str | None = None
    ) -> dict | None:
        if subagent_session_id is not None:
            brief = self._active_briefs.get(subagent_session_id)
            if brief is not None:
                return dict(brief)
        legacy = self._active_briefs.get("__legacy__")
        return None if legacy is None else dict(legacy)

    def get_startup_brief(self, role_set, *, brief_id=None, **_kwargs):
        # comm.get_brief calls this after stashing the brief; return one
        # full-form subscription so the formatter renders the startup bundle
        # (#61) rather than the retired placeholder line.
        return {
            "role_set": role_set,
            "brief_id": brief_id,
            "targets": [],
            "scope": None,
            "subscription_ids": ["project_guidance"],
            "subscriptions": {
                "project_guidance": {
                    "subscription_id": "project_guidance",
                    "status": "available",
                    "summary": "Inlined project guidance.",
                    "data": {"content": "Use natural units."},
                    "warnings": [],
                }
            },
            "warnings": [],
            "generated_at": "1970-01-01T00:00:00+00:00",
        }


def _backend() -> _FakeBackend:
    return _FakeBackend(_RecordingStore())


def _last_written_id(backend: _FakeBackend) -> str:
    """The id the store assigned to the most recent upsert (canonical state).

    The MCP tool now returns authored prose, not JSON, so tests read the id the
    write produced from the recording store rather than parsing the output."""
    _name, kwargs = backend.store.calls[-1]
    key = (kwargs.get("target_id"), kwargs.get("round"), kwargs.get("role_set"), kwargs["kind"])
    for ident, row in backend.store.rows.items():
        if (row["target_id"], row["round"], row["role_set"], row["kind"]) == key:
            return ident
    raise AssertionError("no matching written row")


def _valid_payload(**overrides) -> dict:
    payload = {
        "objective": "compute Higgs cross-section",
        "success_criteria": ["derive scattering amplitude"],
        "failure_modes": ["DO NOT skip the IR divergence check"],
    }
    payload.update(overrides)
    return payload


def _only_brief_id(backend) -> str:
    briefs = [bid for bid, row in backend.store.rows.items() if row["kind"] == "brief"]
    assert len(briefs) == 1, f"expected exactly one brief row, got {briefs}"
    return briefs[0]


def test_brief_make_writes_communication_with_kind_brief() -> None:
    backend = _backend()
    text = comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload=_valid_payload(),
        target_label="target-1",
        round=1,
    )
    # Write confirm names the role on the durable record line.
    assert "Brief written" in text
    assert "calculator" in text
    name, kwargs = backend.store.calls[-1]
    assert name == "upsert_communication"
    assert kwargs["kind"] == "brief"
    assert kwargs["payload"]["objective"] == "compute Higgs cross-section"


def test_brief_for_non_dispatchable_target_carries_warning() -> None:
    """A brief naming a draft (or terminal) target is written, but warns that the
    target was not advanced to inflight (#81 dispatch producer)."""
    backend = _backend()
    backend.store.target_states["target-1"] = "draft"
    text = comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload=_valid_payload(),
        target_label="target-1",
        round=1,
    )
    assert "Brief written" in text
    assert "WARNING" in text
    # Delta only: the confirm line already says the brief was written and
    # names the target; the warning carries the state and the escalation.
    assert "dispatch not started" in text


@pytest.mark.parametrize(
    ("state", "note"),
    [
        (
            "draft",
            "A draft target is readied before it is dispatched. Under the effective "
            "workflow.auto_target you ready it (target.transition, draft → ready); "
            "otherwise the user accepts it: escalate rather than dispatching.",
        ),
        (
            "blocked",
            "or accepts it as blocked. Surface the options; the user commits, or "
            "under the effective workflow.auto_target you do.",
        ),
        (
            "completed",
            "(a bumping edit re-readies it on a fresh revision). Under the effective "
            "workflow.auto_target both are yours.",
        ),
    ],
    ids=["draft", "blocked", "completed"],
)
def test_the_note_for_a_target_not_dispatchable_names_who_commits_the_remedy(
    state: str, note: str
) -> None:
    """The remedies are the user's decisions, and a main's under the effective
    setting; the note says both."""
    backend = _backend()
    backend.store.target_states["target-1"] = state
    text = comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload=_valid_payload(),
        target_label="target-1",
        round=1,
    )
    assert f"target state '{state}' — dispatch not started." in text
    assert note in " ".join(text.split())


def test_brief_for_inactive_target_warns_but_still_dispatches() -> None:
    """The dispatch-point guard (DR-9). `active` is the user's sanction of what
    may be worked, and it is not a dispatch gate (`data-model.md` §Targets): a
    lifecycle-driving brief naming a target outside the active set is written,
    the lifecycle advances, and the caller is told to confirm with the user
    before driving the loop further."""
    backend = _backend()
    backend.store.target_active["target-1"] = False
    text = comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload=_valid_payload(),
        target_label="target-1",
        round=1,
    )
    assert "Brief written" in text
    assert "WARNING" in text
    assert "target is not in the user's active set" in text
    assert "confirm with the user or ask them to activate the target" in text
    # Advise, never refuse: the durable brief write still happened.
    assert any(name == "upsert_communication" for name, _ in backend.store.calls)


def test_brief_for_active_target_carries_no_activity_warning() -> None:
    """The ordinary case stays quiet — a second standing advisory on every
    dispatch is one the caller learns to ignore."""
    backend = _backend()
    text = comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload=_valid_payload(),
        target_label="target-1",
        round=1,
    )
    assert "WARNING" not in text


def test_inactive_and_non_dispatchable_warnings_both_surface() -> None:
    """Two independent facts about one target; neither masks the other."""
    backend = _backend()
    backend.store.target_states["target-1"] = "draft"
    backend.store.target_active["target-1"] = False
    text = comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload=_valid_payload(),
        target_label="target-1",
        round=1,
    )
    assert "dispatch not started" in text
    assert "target is not in the user's active set" in text


def test_brief_make_enforces_uniqueness_by_target_round_role_kind() -> None:
    """A second call with the same (target_id, round, role) updates the same row."""

    backend = _backend()
    comm_tools.write_brief(
        backend, role_set="calculator", payload=_valid_payload(v=1),
        target_label="target-1", round=1,
    )
    first_id = _last_written_id(backend)
    comm_tools.write_brief(
        backend, role_set="calculator", payload=_valid_payload(v=2),
        target_label="target-1", round=1,
    )
    second_id = _last_written_id(backend)
    # Same (target, round, role, kind) upserts the same row in place.
    assert first_id == second_id
    assert backend.store.rows[second_id]["payload"]["v"] == 2


def test_brief_make_distinct_role_writes_distinct_row() -> None:
    backend = _backend()
    comm_tools.write_brief(
        backend, role_set="calculator", payload=_valid_payload(), target_label="target-1", round=1,
    )
    a_id = _last_written_id(backend)
    comm_tools.write_brief(
        backend, role_set="calculator-critic", payload=_valid_payload(), target_label="target-1", round=1,
    )
    b_id = _last_written_id(backend)
    assert a_id != b_id


def test_brief_make_distinct_round_writes_distinct_row() -> None:
    """write_brief must forward the real round into the uniqueness key: two
    briefs differing only by round are distinct rows. Guards against the round
    being dropped or hard-coded on the upsert path (the fake store keys on the
    forwarded round, so a constant round would collapse them)."""

    backend = _backend()
    comm_tools.write_brief(
        backend, role_set="calculator", payload=_valid_payload(), target_label="target-1", round=1,
    )
    a_id = _last_written_id(backend)
    comm_tools.write_brief(
        backend, role_set="calculator", payload=_valid_payload(), target_label="target-1", round=2,
    )
    b_id = _last_written_id(backend)
    assert a_id != b_id
    # And the upsert actually received the distinct rounds, not a constant/None.
    assert [kwargs["round"] for _name, kwargs in backend.store.calls] == [1, 2]


def test_brief_get_returns_stored_communication() -> None:
    backend = _backend()
    comm_tools.write_brief(
        backend, role_set="calculator", payload=_valid_payload(),
        target_label="target-1", round=1,
    )
    brief_id = _last_written_id(backend)
    read_text = comm_tools.get_brief(backend, brief_id=brief_id)
    # Read formatter surfaces the brief body without the row id (the subagent
    # reader never addresses the brief) and renders the attached startup
    # subscriptions in full (#61): the project_guidance content is inlined,
    # not summarized to a placeholder line.
    assert read_text.startswith("Brief:")
    assert brief_id not in read_text
    assert "compute Higgs cross-section" in read_text
    assert "Startup state:" in read_text
    assert "Use natural units." in read_text


def test_brief_get_records_active_brief_on_backend() -> None:
    """The subagent's first call is brief.get(brief_id); this stashes the
    brief on the backend so subsequent report.write / judge_prenode calls
    can backend-fill role_set/target/round/brief_id without exposing them on
    the MCP signature."""

    backend = _backend()
    comm_tools.write_brief(
        backend, role_set="calculator", payload=_valid_payload(),
        target_label="target-1", round=1,
    )
    brief_id = _last_written_id(backend)
    assert backend.get_active_brief() is None
    comm_tools.get_brief(backend, brief_id=brief_id)
    active = backend.get_active_brief()
    assert active is not None
    assert active["id"] == brief_id
    assert active["role_set"] == "calculator"
    assert active["kind"] == "brief"


def test_brief_get_names_target_suggested_nodes_without_reading_them() -> None:
    """get_brief names the bound target's suggested_nodes — deduped, in order,
    with the read pointer — and pulls no node bodies of its own."""
    backend = _backend()
    backend.store.target_content["target-1"] = {
        "suggested_nodes": ["PHI", "GHOST", "PHI"],
    }
    reads: list[str] = []

    def get_node(label):
        reads.append(label)
        raise AssertionError("get_brief must not read node bodies")

    backend.store.get_node = get_node
    comm_tools.write_brief(
        backend, role_set="calculator", payload=_valid_payload(),
        target_label="target-1", round=1,
    )
    brief_id = _last_written_id(backend)

    read_text = comm_tools.get_brief(backend, brief_id=brief_id)

    assert reads == []
    assert "Target nodes (read with `graph.get_nodes`): PHI, GHOST" in read_text


def test_brief_get_render_stays_small_on_a_many_node_target() -> None:
    """A target suggesting many nodes costs one label line, not many bodies —
    the size driver that pushed the render past the response bound."""
    backend = _backend()
    labels = [f"NODE_{index:03d}" for index in range(120)]
    backend.store.target_content["target-1"] = {"suggested_nodes": labels}
    comm_tools.write_brief(
        backend, role_set="calculator", payload=_valid_payload(),
        target_label="target-1", round=1,
    )
    brief_id = _last_written_id(backend)

    read_text = comm_tools.get_brief(backend, brief_id=brief_id)

    node_line = next(ln for ln in read_text.splitlines() if ln.startswith("Target nodes"))
    assert node_line.endswith(", ".join(labels))
    assert len(read_text) < 4096


def test_brief_get_points_the_reopened_loop_at_the_superseded_report() -> None:
    """A bumping edit supersedes the loop's briefs and judgments; the prior
    revision's closing report survives it. The first brief of the bumped
    revision names that report so the round does not have to rediscover the
    findings."""
    backend = _backend()
    backend.store.target_revisions["target-1"] = 0
    backend.store.add_report(
        target_id="target-1", role_set="calculator-critic", round=3,
        revision=0, ident="report-r0-last",
    )
    backend.store.target_revisions["target-1"] = 1
    comm_tools.write_brief(
        backend, role_set="calculator", payload=_valid_payload(),
        target_label="target-1", round=1,
    )
    brief_id = _last_written_id(backend)

    read_text = comm_tools.get_brief(backend, brief_id=brief_id)

    assert (
        "This target was edited onto a fresh revision. The superseded "
        "revision's closing report carries its findings: read "
        'comm.get_report("report-r0-last", full=true).' in read_text
    )


def test_brief_get_names_no_superseded_report_on_the_first_revision() -> None:
    """Revision 0 superseded nothing."""
    backend = _backend()
    comm_tools.write_brief(
        backend, role_set="calculator", payload=_valid_payload(),
        target_label="target-1", round=1,
    )

    read_text = comm_tools.get_brief(backend, brief_id=_last_written_id(backend))

    assert "reopened" not in read_text


def test_brief_get_names_the_superseded_report_on_the_first_brief_only() -> None:
    """Round 2 has the current revision's own reports to work from; the pointer
    is the new loop's entry point, not a standing header."""
    backend = _backend()
    backend.store.target_revisions["target-1"] = 0
    backend.store.add_report(
        target_id="target-1", role_set="calculator-critic", round=3,
        revision=0, ident="report-r0-last",
    )
    backend.store.target_revisions["target-1"] = 1
    comm_tools.write_brief(
        backend, role_set="calculator", payload=_valid_payload(),
        target_label="target-1", round=1,
    )
    backend.store.add_report(
        target_id="target-1", role_set="calculator", round=1, revision=1,
    )
    comm_tools.write_brief(
        backend, role_set="calculator", payload=_valid_payload(),
        target_label="target-1", round=2,
    )

    read_text = comm_tools.get_brief(backend, brief_id=_last_written_id(backend))

    assert "reopened" not in read_text


def test_brief_get_renders_nothing_when_the_prior_revision_reported_nothing() -> None:
    """A revision bumped before its loop produced a report has no artifact to
    point at, and an empty pointer line would be an instruction to nowhere."""
    backend = _backend()
    backend.store.target_revisions["target-1"] = 1
    comm_tools.write_brief(
        backend, role_set="calculator", payload=_valid_payload(),
        target_label="target-1", round=1,
    )

    read_text = comm_tools.get_brief(backend, brief_id=_last_written_id(backend))

    assert "reopened" not in read_text
    assert "comm.get_report" not in read_text


def test_brief_get_without_target_renders_no_node_section() -> None:
    backend = _backend()
    comm_tools.write_brief(
        backend, role_set="analyst", payload=_valid_payload(), round=1,
    )
    brief_id = _only_brief_id(backend)
    read_text = comm_tools.get_brief(backend, brief_id=brief_id)
    assert "Target nodes" not in read_text


def test_brief_get_serves_the_targets_open_prenode_worklist() -> None:
    """The round-start brief carries the target's open prenodes with the
    standing verdict on each, read through the same two store calls
    graph.get_my_prenodes makes — the author's worklist without a tool call."""
    backend = _backend()
    backend.store.open_prenodes["target-1"] = [
        SimpleNamespace(draft_handle="draft:ALPHA", description="Residue at s=0"),
        SimpleNamespace(draft_handle="draft:BETA", description="Vacuum energy"),
    ]
    backend.store.judgments = {
        "draft:ALPHA": [{
            "critic_role_set": "calculator-critic", "round": 0,
            "verdict": "SERIOUS", "feedback": "the contour is wrong",
            "suggested_diff": "close in the lower half-plane",
        }],
    }
    comm_tools.write_brief(
        backend, role_set="calculator", payload=_valid_payload(),
        target_label="target-1", round=1,
    )
    brief_id = _last_written_id(backend)

    read_text = comm_tools.get_brief(
        backend, brief_id=brief_id, subagent_session_id="agent-A"
    )

    (listed,) = [c for c in backend.store.calls if c[0] == "list_my_prenodes"]
    assert listed[1] == {"session_key": "agent-A", "target_id": "target-1"}
    (judged,) = [c for c in backend.store.calls if c[0] == "latest_closed_judgments"]
    assert judged[1]["draft_handles"] == ["draft:ALPHA", "draft:BETA"]
    assert "Open prenodes on this target (2), whichever round emitted them:" in read_text
    assert "  - draft:ALPHA: Residue at s=0" in read_text
    assert "    latest critic verdict (calculator-critic r0): SERIOUS" in read_text
    assert "    feedback: the contour is wrong" in read_text
    assert "  - draft:BETA: Vacuum energy" in read_text


def test_brief_get_without_target_reads_no_prenode_worklist() -> None:
    """Ownership of a prenode across rounds is the target; a targetless dispatch
    has no round-start worklist, and the store is never asked for one."""
    backend = _backend()
    comm_tools.write_brief(
        backend, role_set="analyst", payload=_valid_payload(), round=1,
    )
    brief_id = _only_brief_id(backend)
    read_text = comm_tools.get_brief(backend, brief_id=brief_id)
    assert "Open prenodes" not in read_text
    assert all(name != "list_my_prenodes" for name, _ in backend.store.calls)


def test_brief_get_on_a_target_with_no_open_prenodes_renders_no_block() -> None:
    """An empty set costs a list read and no block: an empty heading would read
    as a truncated worklist."""
    backend = _backend()
    comm_tools.write_brief(
        backend, role_set="calculator", payload=_valid_payload(),
        target_label="target-1", round=1,
    )
    brief_id = _last_written_id(backend)
    read_text = comm_tools.get_brief(backend, brief_id=brief_id)
    assert "Open prenodes" not in read_text
    assert all(name != "latest_closed_judgments" for name, _ in backend.store.calls)


def test_a_context_target_on_an_analyst_brief_reads_no_prenode_worklist() -> None:
    """An Analyst brief may name a target for context without being dispatched
    against it; the worklist belongs to the loop's author and critic, and its
    render routes the reader to prenode tools outside the Analyst's grant — so
    the block is not served and the store is never asked."""
    backend = _backend()
    backend.store.open_prenodes["target-1"] = [
        SimpleNamespace(draft_handle="draft:ALPHA", description="Residue at s=0"),
    ]
    comm_tools.write_brief(
        backend, role_set="analyst", payload=_valid_payload(),
        target_label="target-1", round=1,
    )
    brief_id = _last_written_id(backend)
    read_text = comm_tools.get_brief(backend, brief_id=brief_id)
    assert "Open prenodes" not in read_text
    assert all(name != "list_my_prenodes" for name, _ in backend.store.calls)


def test_brief_get_seeds_and_persists_merged_checklist() -> None:
    """get_brief merges brief criteria with the role baseline, persists the
    resolved set on the brief payload, and renders the fillable skeleton
    (failure modes pre-swapped to I DID NOT). The persisted set is what
    write_report enforces, so the agent copies and ticks."""
    backend = _backend()
    backend.baseline = {
        "success_criteria": ["Every target is addressed"],
        "failure_modes": ["DO NOT hardcode results"],
    }
    payload = _valid_payload()
    payload["success_criteria"] = ["Derivation A complete"]
    payload["failure_modes"] = ["DO NOT abort early"]
    comm_tools.write_brief(
        backend, role_set="calculator", payload=payload, target_label="target-1", round=1
    )
    brief_id = _last_written_id(backend)

    read_text = comm_tools.get_brief(backend, brief_id=brief_id)

    # Persisted onto the brief payload (what write_report reads).
    stored = backend.store.get_communication(brief_id)["payload"]
    assert stored["resolved_success_criteria"] == [
        "Derivation A complete",
        "Every target is addressed",
    ]
    assert stored["resolved_failure_modes"] == [
        "I DID NOT abort early",
        "I DID NOT hardcode results",
    ]
    # Rendered as a plain-text checklist under the field labels: each bullet is
    # the exact `text` to reproduce.
    assert "Report checklist" in read_text
    assert "  success_criteria:" in read_text
    assert "    - Every target is addressed" in read_text
    assert "  failure_modes:" in read_text
    assert "    - I DID NOT hardcode results" in read_text


def test_brief_get_dedupes_failure_modes_differing_only_in_instead_clause() -> None:
    """A brief item and a baseline item that share a negation but carry
    different trailing hints are one checklist entry: the hint is outside the
    stem the report is matched on, so seeding both would demand two report
    entries for one assertion."""
    backend = _backend()
    backend.baseline = {
        "success_criteria": [],
        "failure_modes": [
            "DO NOT hardcode results (Instead: derive them and cite the node.)"
        ],
    }
    payload = _valid_payload()
    payload["success_criteria"] = []
    payload["failure_modes"] = [
        "DO NOT hardcode results (Instead: read the calculation directory.)"
    ]
    comm_tools.write_brief(
        backend, role_set="calculator", payload=payload, target_label="target-1", round=1
    )
    brief_id = _last_written_id(backend)

    comm_tools.get_brief(backend, brief_id=brief_id)

    stored = backend.store.get_communication(brief_id)["payload"]
    assert stored["resolved_failure_modes"] == ["I DID NOT hardcode results"]


def test_brief_get_dedupes_failure_modes_coverage_cannot_tell_apart() -> None:
    """Two stems differing only in case and spacing are one item too: coverage
    compares on the normalized form, so seeding both would put two entries in
    the checklist that a single report item satisfies at once. The first-seen
    text is what the agent is asked to copy."""
    backend = _backend()
    backend.baseline = {
        "success_criteria": [],
        "failure_modes": [
            "DO NOT hardcode  results (Instead: derive them and cite the node.)"
        ],
    }
    payload = _valid_payload()
    payload["success_criteria"] = []
    payload["failure_modes"] = [
        "DO NOT Hardcode results (Instead: read the calculation directory.)"
    ]
    comm_tools.write_brief(
        backend, role_set="calculator", payload=payload, target_label="target-1", round=1
    )
    brief_id = _last_written_id(backend)

    comm_tools.get_brief(backend, brief_id=brief_id)

    stored = backend.store.get_communication(brief_id)["payload"]
    assert stored["resolved_failure_modes"] == ["I DID NOT Hardcode results"]


def test_brief_get_pins_resolved_set_first_writer_wins() -> None:
    """A second get_brief on the same brief reads the pinned block; it does NOT
    re-resolve, so a staffing change between the two calls cannot shift the set
    the agent was seeded (and write_report enforces)."""
    backend = _backend()
    backend.baseline = {"success_criteria": ["Original baseline"], "failure_modes": []}
    payload = _valid_payload()
    payload["success_criteria"] = ["Brief crit"]
    payload["failure_modes"] = []
    comm_tools.write_brief(
        backend, role_set="calculator", payload=payload, target_label="target-1", round=1
    )
    brief_id = _last_written_id(backend)

    comm_tools.get_brief(backend, brief_id=brief_id)
    pinned = backend.store.get_communication(brief_id)["payload"]["resolved_success_criteria"]
    assert pinned == ["Brief crit", "Original baseline"]

    # Staffing changes → baseline would now resolve differently.
    backend.baseline = {"success_criteria": ["DIFFERENT baseline"], "failure_modes": []}
    comm_tools.get_brief(backend, brief_id=brief_id)
    after = backend.store.get_communication(brief_id)["payload"]["resolved_success_criteria"]
    assert after == ["Brief crit", "Original baseline"]  # unchanged — pinned


def test_report_checklist_skeleton_renders_text_verbatim() -> None:
    """A criterion whose text contains double-quotes (shipped: the hedging /
    laundering failure modes) is shown plainly — the bullet is byte-identical to
    the text the agent must reproduce, with no escaping to mis-copy."""
    from openphysics.formatting.comm import _report_checklist_skeleton

    quoted = 'I DID NOT use hedging prose ("it is likely") in place of a derivation.'
    lines = _report_checklist_skeleton([], [quoted])
    line = next(ln for ln in lines if "hedging" in ln)
    # The bullet is exactly `- ` + the verbatim text (real quotes, no backslashes).
    assert line == f"    - {quoted}"
    assert "\\" not in line


def test_brief_get_degraded_baseline_falls_back_to_brief_only() -> None:
    """When baseline resolution is unavailable (None), get_brief persists only
    the brief's own criteria — no crash, no blanking."""
    backend = _backend()
    backend.baseline = None  # degraded
    payload = _valid_payload()
    payload["success_criteria"] = ["Derivation A complete"]
    payload["failure_modes"] = ["DO NOT abort early"]
    comm_tools.write_brief(
        backend, role_set="calculator", payload=payload, target_label="target-1", round=1
    )
    brief_id = _last_written_id(backend)

    comm_tools.get_brief(backend, brief_id=brief_id)

    stored = backend.store.get_communication(brief_id)["payload"]
    assert stored["resolved_success_criteria"] == ["Derivation A complete"]
    assert stored["resolved_failure_modes"] == ["I DID NOT abort early"]


def test_brief_tools_register_with_communication_classification() -> None:
    registry = collect_registry([comm_tools])
    brief_ids = {"comm.get_brief", "comm.write_brief"}
    assert brief_ids.issubset(set(registry))
    for tool_id in brief_ids:
        metadata, _ = registry[tool_id]
        assert metadata.classification == "communication"
        assert metadata.namespace == "comm"
        assert metadata.capability_owner is None


def test_write_brief_description_requires_the_dispatch_skill_second() -> None:
    """The writer meets the tool before the guide; its description's second
    sentence routes it there."""
    description = collect_registry([comm_tools])["comm.write_brief"][0].description
    assert description.startswith(
        "Author a brief row for a target (named by `target_label`) and role_set. "
        "You are required to read the `openphysics-dispatch-workflow` skill "
        "before writing a brief. "
    )


def test_brief_make_rejects_missing_success_criteria() -> None:
    backend = _backend()
    payload = _valid_payload()
    del payload["success_criteria"]
    text = comm_tools.write_brief(
        backend, role_set="calculator", payload=payload, target_label="target-1", round=1
    )
    assert "comm.write_brief rejected" in text
    assert re.search("success_criteria", text)


def test_brief_make_rejects_missing_failure_modes() -> None:
    backend = _backend()
    payload = _valid_payload()
    del payload["failure_modes"]
    text = comm_tools.write_brief(
        backend, role_set="calculator", payload=payload, target_label="target-1", round=1
    )
    assert "comm.write_brief rejected" in text
    assert re.search("failure_modes", text)


def test_brief_make_rejects_non_list_success_criteria() -> None:
    backend = _backend()
    text = comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload=_valid_payload(success_criteria="not a list"),
        target_label="target-1",
        round=1,
    )
    assert "comm.write_brief rejected" in text
    assert re.search("success_criteria", text)


def test_brief_make_rejects_empty_criteria_entries() -> None:
    backend = _backend()
    text = comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload=_valid_payload(failure_modes=["", "DO NOT ok"]),
        target_label="target-1",
        round=1,
    )
    assert "comm.write_brief rejected" in text
    assert re.search("must be a non-empty string", text)


def test_brief_make_rejects_failure_mode_without_do_not_prefix() -> None:
    backend = _backend()
    text = comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload=_valid_payload(
            failure_modes=["I DID NOT skip the IR divergence check"]
        ),
        target_label="target-1",
        round=1,
    )
    assert "comm.write_brief rejected" in text
    assert re.search("must start with 'DO NOT '", text)


def test_brief_make_rejects_unknown_target_id() -> None:
    backend = _backend()
    text = comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload=_valid_payload(),
        target_label="target-missing",
        round=1,
    )
    assert "comm.write_brief rejected" in text
    assert re.search("unknown target", text)


def test_brief_make_rejects_unknown_graph_reference() -> None:
    backend = _backend()
    payload = _valid_payload(graph_references=["phi_field", "unknown_label"])
    text = comm_tools.write_brief(
        backend, role_set="calculator", payload=payload, target_label="target-1", round=1
    )
    assert "comm.write_brief rejected" in text
    assert re.search("unknown graph label", text)


def test_brief_make_accepts_known_graph_label_and_draft_handle() -> None:
    backend = _backend()
    payload = _valid_payload(graph_references=["phi_field", "draft:vacuum"])
    text = comm_tools.write_brief(
        backend, role_set="calculator", payload=payload, target_label="target-1", round=1
    )
    # The write is confirmed (known label + draft handle accepted, no rejection);
    # the stored payload carries the references.
    assert "Brief written" in text
    _name, kwargs = backend.store.calls[-1]
    assert kwargs["payload"]["graph_references"] == ["phi_field", "draft:vacuum"]


def test_brief_make_rejects_caller_supplied_shared_directory() -> None:
    # Working directories are backend-filled; a caller value is rejected.
    backend = _backend()
    payload = _valid_payload(shared_directory="calculations/hax")
    text = comm_tools.write_brief(
        backend, role_set="calculator", payload=payload, target_label="target-1", round=1
    )
    assert "comm.write_brief rejected" in text
    assert re.search("shared_directory", text)


def test_brief_make_rejects_caller_supplied_record_directory() -> None:
    backend = _backend()
    payload = _valid_payload(record_directory=".openphysics/record/calculations/hax")
    text = comm_tools.write_brief(
        backend, role_set="calculator", payload=payload, target_label="target-1", round=1
    )
    assert "comm.write_brief rejected" in text
    assert re.search("record_directory", text)


def test_brief_make_backend_fills_author_working_directories() -> None:
    backend = _backend()
    comm_tools.write_brief(
        backend, role_set="calculator", payload=_valid_payload(), target_label="target-1", round=1
    )
    _name, kwargs = backend.store.calls[-1]
    payload = kwargs["payload"]
    # Mutable latest per-target dir at project root; immutable per-round record
    # under .openphysics/record/.
    assert payload["shared_directory"] == "calculations/stub.0"
    assert payload["record_directory"] == ".openphysics/record/calculations/1.0_R1"
    assert (backend.paths.root / payload["shared_directory"]).is_dir()
    assert (backend.paths.root / payload["record_directory"]).is_dir()


# --- a committed brief never names a directory that was not created (C71) ----
#
# All three families (record, shared, write-up) create the directory and only
# then merge its path onto the durable row. The reverse order commits a brief
# asserting a directory that does not exist, and the mkdir failure — a read-only
# root, or a regular file already holding the name — propagates out of
# `comm.write_brief` with the row already written.


def _plant_file_at(backend, relative: str) -> None:
    """Occupy a directory's path with a regular file, so `mkdir` raises."""
    path = backend.paths.root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not a directory", encoding="utf-8")


@pytest.mark.parametrize(
    ("role_set", "blocked", "key"),
    [
        ("calculator", ".openphysics/record/calculations/1.0_R1", "record_directory"),
        ("writer", "write-up", "write_up_directory"),
    ],
)
def test_brief_row_never_names_an_uncreated_directory(
    role_set: str, blocked: str, key: str
) -> None:
    backend = _backend()
    _plant_file_at(backend, blocked)

    with pytest.raises(OSError):
        comm_tools.write_brief(
            backend, role_set=role_set, payload=_valid_payload(),
            target_label="target-1", round=1,
        )

    # The brief write itself is durable and first (write-first discipline, so a
    # failed write orphans no directory) — but it must not claim the directory
    # the mkdir just failed to create.
    row = backend.store.rows[_only_brief_id(backend)]
    assert key not in row["payload"]


def test_a_taken_shared_dir_name_suffixes_past_it_rather_than_failing() -> None:
    """The third family needs no such test: a taken name is not a failure there.

    The shared dir is identified by its hidden stamp rather than its name, so a
    non-matching occupant is suffixed past and the brief names the dir that was
    actually created — which is why this branch already resolved-then-merged and
    is the pattern the other two now follow."""
    backend = _backend()
    _plant_file_at(backend, "calculations/stub.0")

    comm_tools.write_brief(
        backend, role_set="calculator", payload=_valid_payload(),
        target_label="target-1", round=1,
    )

    shared = backend.store.rows[_only_brief_id(backend)]["payload"]["shared_directory"]
    assert shared == "calculations/stub.0-2"
    assert (backend.paths.root / shared).is_dir()


def test_brief_make_targetless_rebrief_is_a_new_row() -> None:
    """Targetless briefs are append-only: a second analyst dispatch is a new
    row, keyed on the fresh brief id rather than the old tuple."""
    backend = _backend()
    comm_tools.write_brief(backend, role_set="analyst", payload=_valid_payload())
    first_ids = [bid for bid, row in backend.store.rows.items() if row["kind"] == "brief"]
    assert len(first_ids) == 1
    comm_tools.write_brief(backend, role_set="analyst", payload=_valid_payload())
    brief_ids = [bid for bid, row in backend.store.rows.items() if row["kind"] == "brief"]
    assert len(brief_ids) == 2


def test_brief_make_backend_fills_write_up_directory_for_writer() -> None:
    """A write-up role (Writer) gets the project-wide `write-up/` dir,
    backend-filled + created. A constant path — no target/revision/round segment."""
    backend = _backend()
    comm_tools.write_brief(
        backend, role_set="writer", payload=_valid_payload(),
        target_label="target-1", round=1,
    )
    row = backend.store.rows[_only_brief_id(backend)]
    assert row["payload"]["write_up_directory"] == "write-up"
    assert (backend.paths.root / "write-up").is_dir()


def test_brief_make_fills_write_up_directory_for_targetless_editor() -> None:
    """The Editor is a targetless role (it assembles across targets), so its brief
    carries no target and no round. The write-up dir is a constant, so it fills
    anyway — unlike the calc/code dirs, which require both."""
    backend = _backend()
    comm_tools.write_brief(backend, role_set="editor", payload=_valid_payload())
    row = backend.store.rows[_only_brief_id(backend)]
    assert row["payload"]["write_up_directory"] == "write-up"
    assert "shared_directory" not in row["payload"]
    assert (backend.paths.root / "write-up").is_dir()


def test_brief_make_fills_write_up_directory_for_writer_critic() -> None:
    """The Writer-Critic reads the section draft in `write-up/` for review
    (communication-files.md §Working Directories), so it gets the path too."""
    backend = _backend()
    comm_tools.write_brief(
        backend, role_set="writer-critic", payload=_valid_payload(),
        target_label="target-1", round=1,
    )
    row = backend.store.rows[_only_brief_id(backend)]
    assert row["payload"]["write_up_directory"] == "write-up"


def test_brief_make_no_write_up_directory_for_non_write_up_role() -> None:
    backend = _backend()
    comm_tools.write_brief(
        backend, role_set="calculator", payload=_valid_payload(),
        target_label="target-1", round=1,
    )
    row = backend.store.rows[_only_brief_id(backend)]
    assert "write_up_directory" not in row["payload"]


def test_brief_make_write_up_directory_survives_composed_calc_role() -> None:
    """The write-up dir is a distinct physical location, so a composed
    writer--calculator keeps both its calc dirs and `write-up/`."""
    backend = _backend()
    comm_tools.write_brief(
        backend, role_set="calculator--writer", payload=_valid_payload(),
        target_label="target-1", round=1,
    )
    row = backend.store.rows[_only_brief_id(backend)]
    assert row["payload"]["write_up_directory"] == "write-up"
    assert "shared_directory" in row["payload"]


def test_brief_make_rejects_caller_supplied_write_up_directory() -> None:
    backend = _backend()
    payload = _valid_payload(write_up_directory="papers/")
    text = comm_tools.write_brief(
        backend, role_set="writer", payload=payload,
        target_label="target-1", round=1,
    )
    assert "comm.write_brief rejected" in text
    assert re.search("write_up_directory", text)


def test_brief_make_calculator_digester_reuses_calc_dirs() -> None:
    """A `calculator--digester` composed author holds the calc shared/record dirs
    and the Digester side rides those — the case that keeps
    behavior_rule.working_directory_discipline truthful for a composed member: the
    fragment is removed from bare `digester.md` but reaches this role-set through
    `calculator.md`, and the directory it names is the calc one asserted here."""
    backend = _backend()
    comm_tools.write_brief(
        backend, role_set="calculator--digester", payload=_valid_payload(),
        target_label="target-1", round=1,
    )
    row = backend.store.rows[_only_brief_id(backend)]
    payload = row["payload"]
    # Single calc family -> bare keys (digester adds no dir family here).
    assert payload["shared_directory"] == "calculations/stub.0"
    assert payload["record_directory"] == ".openphysics/record/calculations/1.0_R1"


def test_brief_make_injects_target_content_from_row() -> None:
    """The brief carries at most one full target: comm.write_brief injects the
    target's deliverables / suggested_stages / one_off_instructions from the
    canonical row, so the orchestrator passes target_id and never restates
    them."""
    backend = _backend()
    backend.store.target_content["target-1"] = {
        "deliverables": ["the one-loop beta function"],
        "suggested_stages": ["regularize", "renormalize"],
        "one_off_instructions": ["use MS-bar"],
    }
    comm_tools.write_brief(
        backend, role_set="calculator", payload=_valid_payload(), target_label="target-1", round=1
    )
    _name, kwargs = backend.store.calls[-1]
    payload = kwargs["payload"]
    assert payload["deliverables"] == ["the one-loop beta function"]
    assert payload["suggested_stages"] == ["regularize", "renormalize"]
    assert payload["one_off_instructions"] == ["use MS-bar"]


def test_brief_make_injects_empty_target_content_when_row_has_none() -> None:
    backend = _backend()
    comm_tools.write_brief(
        backend, role_set="calculator", payload=_valid_payload(), target_label="target-1", round=1
    )
    payload = backend.store.calls[-1][1]["payload"]
    assert payload["deliverables"] == []
    assert payload["suggested_stages"] == []
    assert payload["one_off_instructions"] == []


def test_brief_make_omits_target_content_when_targetless() -> None:
    """A brief without a target_id (e.g. an Analyst brief) carries no injected
    target content."""
    backend = _backend()
    comm_tools.write_brief(
        backend, role_set="analyst", payload=_valid_payload(), target_label=None
    )
    upsert = next(c for c in backend.store.calls if c[0] == "upsert_communication")
    payload = upsert[1]["payload"]
    assert "deliverables" not in payload
    assert "suggested_stages" not in payload
    assert "one_off_instructions" not in payload


def test_brief_make_rejects_caller_supplied_target_content() -> None:
    # Target content is backend-filled from the target_id row; a caller value is
    # rejected, like the working directories (refer-not-restate enforced).
    backend = _backend()
    for field in ("deliverables", "suggested_stages", "one_off_instructions"):
        payload = _valid_payload(**{field: ["caller-supplied"]})
        text = comm_tools.write_brief(
            backend, role_set="calculator", payload=payload, target_label="target-1", round=1
        )
        assert "comm.write_brief rejected" in text
        assert re.search(field, text)


def test_brief_make_dual_family_author_fills_both_calc_and_code_dirs() -> None:
    """A composed ``calculator--coder`` author spans both work families, so it gets
    a distinct shared/record pair per family under family-prefixed keys — the
    bare keys are absent for the dual case."""
    backend = _backend()
    comm_tools.write_brief(
        backend, role_set="calculator--coder", payload=_valid_payload(),
        target_label="target-1", round=1,
    )
    _name, kwargs = backend.store.calls[-1]
    payload = kwargs["payload"]
    assert "shared_directory" not in payload
    assert "record_directory" not in payload
    assert payload["calc_shared_directory"] == "calculations/stub.0"
    assert payload["calc_record_directory"] == ".openphysics/record/calculations/1.0_R1"
    assert payload["code_shared_directory"] == "code/stub.0"
    assert payload["code_record_directory"] == ".openphysics/record/code/1.0_R1"
    for key in (
        "calc_shared_directory", "calc_record_directory",
        "code_shared_directory", "code_record_directory",
    ):
        assert (backend.paths.root / payload[key]).is_dir()


def test_brief_make_backend_fills_critic_record_with_critic_segment() -> None:
    backend = _backend()
    # The author has already reported on this target; the critic brief backend-fills
    # its id so the critic reads it via comm.get_report without a search (#30).
    report_id = backend.store.add_report(
        target_id="target-1", role_set="calculator", round=2
    )
    comm_tools.write_brief(
        backend, role_set="calculator-critic", payload=_valid_payload(), target_label="target-1", round=2
    )
    _name, kwargs = backend.store.calls[-1]
    written = kwargs["payload"]
    # Critic shares the same latest dir but re-derives in a `-critic` record sibling.
    assert written["shared_directory"] == "calculations/stub.0"
    assert written["record_directory"] == ".openphysics/record/calculations/1.0_R2-critic"
    assert written["author_report_id"] == report_id


def test_brief_rejects_caller_supplied_author_report_id() -> None:
    """author_report_id is backend-filled (#30); a caller value is rejected."""
    backend = _backend()
    text = comm_tools.write_brief(
        backend,
        role_set="calculator-critic",
        payload=_valid_payload(author_report_id="report-001"),
        target_label="target-1",
        round=2,
    )
    assert "comm.write_brief rejected" in text
    assert re.search("author_report_id", text)


def test_brief_rejects_caller_supplied_resolved_checklists() -> None:
    """The pinned ``resolved_*`` checklists are backend-filled (persisted by
    the first ``comm.get_brief``); a caller value — even an empty list, which
    would read as an already-pinned empty checklist and neuter the merged-
    checklist gate — is rejected with the standard backend-filled violation."""
    backend = _backend()
    text = comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload=_valid_payload(resolved_success_criteria=[]),
        target_label="target-1",
        round=1,
    )
    assert "comm.write_brief rejected" in text
    assert re.search("'resolved_success_criteria' is backend-filled", text)
    text = comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload=_valid_payload(resolved_failure_modes=[]),
        target_label="target-1",
        round=1,
    )
    assert "comm.write_brief rejected" in text
    assert re.search("'resolved_failure_modes' is backend-filled", text)


def test_brief_author_report_id_absent_when_no_author_report() -> None:
    """A critic brief with no author report yet omits author_report_id (no error)."""
    backend = _backend()
    comm_tools.write_brief(
        backend, role_set="calculator-critic", payload=_valid_payload(), target_label="target-1", round=2
    )
    _name, kwargs = backend.store.calls[-1]
    assert "author_report_id" not in kwargs["payload"]


def test_brief_author_report_id_absent_for_author_brief() -> None:
    """An author brief never carries author_report_id even if a report exists."""
    backend = _backend()
    backend.store.add_report(target_id="target-1", role_set="calculator", round=1)
    comm_tools.write_brief(
        backend, role_set="calculator", payload=_valid_payload(), target_label="target-1", round=2
    )
    _name, kwargs = backend.store.calls[-1]
    assert "author_report_id" not in kwargs["payload"]


def test_brief_author_rebrief_backend_fills_critic_report_id() -> None:
    """A round-n+1 author brief carries the paired critic's latest report id."""
    backend = _backend()
    report_id = backend.store.add_report(
        target_id="target-1", role_set="calculator-critic", round=1
    )
    comm_tools.write_brief(
        backend, role_set="calculator", payload=_valid_payload(), target_label="target-1", round=2
    )
    _name, kwargs = backend.store.calls[-1]
    assert kwargs["payload"]["critic_report_id"] == report_id


def test_brief_rejects_caller_supplied_critic_report_id() -> None:
    """critic_report_id is backend-filled; a caller value is rejected."""
    backend = _backend()
    text = comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload=_valid_payload(critic_report_id="report-001"),
        target_label="target-1",
        round=2,
    )
    assert "comm.write_brief rejected" in text
    assert re.search("critic_report_id", text)


def test_brief_critic_report_id_absent_when_no_critic_report() -> None:
    """A round-1 author brief (no critic report yet) omits critic_report_id."""
    backend = _backend()
    comm_tools.write_brief(
        backend, role_set="calculator", payload=_valid_payload(), target_label="target-1", round=1
    )
    _name, kwargs = backend.store.calls[-1]
    assert "critic_report_id" not in kwargs["payload"]


def test_brief_critic_report_id_absent_for_critic_brief() -> None:
    """A critic brief never carries critic_report_id even if one exists."""
    backend = _backend()
    backend.store.add_report(target_id="target-1", role_set="calculator-critic", round=1)
    backend.store.add_report(target_id="target-1", role_set="calculator", round=2)
    comm_tools.write_brief(
        backend, role_set="calculator-critic", payload=_valid_payload(), target_label="target-1", round=2
    )
    _name, kwargs = backend.store.calls[-1]
    assert "critic_report_id" not in kwargs["payload"]


def test_brief_make_coder_uses_code_root() -> None:
    backend = _backend()
    comm_tools.write_brief(
        backend, role_set="coder", payload=_valid_payload(), target_label="target-1", round=1
    )
    _name, kwargs = backend.store.calls[-1]
    payload = kwargs["payload"]
    assert payload["shared_directory"] == "code/stub.0"
    assert payload["record_directory"] == ".openphysics/record/code/1.0_R1"


def test_brief_make_non_family_role_gets_no_working_dirs() -> None:
    backend = _backend()
    comm_tools.write_brief(
        backend, role_set="writer", payload=_valid_payload(), target_label="target-1", round=1
    )
    _name, kwargs = backend.store.calls[-1]
    payload = kwargs["payload"]
    assert "shared_directory" not in payload
    assert "record_directory" not in payload


def test_brief_make_shared_dir_is_rename_stable_across_rounds() -> None:
    # The shared dir's identity is its hidden stamp, not its name: a target rename
    # between rounds reuses the same directory (found by stamp), even though a
    # fresh name would slug differently. The round-2 dir is the round-1 one.
    backend = _backend()
    comm_tools.write_brief(
        backend, role_set="calculator", payload=_valid_payload(), target_label="target-1", round=1
    )
    round1 = backend.store.calls[-1][1]["payload"]["shared_directory"]
    backend.store.label = "a completely different label"  # user renames the target
    comm_tools.write_brief(
        backend, role_set="calculator", payload=_valid_payload(), target_label="target-1", round=2
    )
    round2 = backend.store.calls[-1][1]["payload"]["shared_directory"]
    # Reused by stamp: the round-1 dir (named for the original label) is kept.
    assert round1 == round2 == "calculations/stub.0"


def test_brief_make_rejects_unsafe_target_id_segment() -> None:
    # Defensive guard: real ids are always `target-<hex>` (safe), but if an
    # unsafe id ever reached the working-dir builder it must be rejected. The
    # fake resolves the reference to this unsafe id to exercise that guard.
    backend = _backend()
    backend.store.targets.add("target-../../etc")  # get past the FK check
    text = comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload=_valid_payload(),
        target_label="target-../../etc",
        round=1,
    )
    assert "comm.write_brief rejected" in text
    assert re.search("not safe", text)


def test_brief_make_requires_round_for_working_dir_brief() -> None:
    # A calc/code brief without a round would collide its per-round record dir.
    backend = _backend()
    text = comm_tools.write_brief(
        backend, role_set="calculator", payload=_valid_payload(), target_label="target-1"
    )
    assert "comm.write_brief rejected" in text
    assert re.search("round", text)
    # A review-loop author outside the working-dir families still needs the round
    # — it orders the author's edits against its critic's verdicts — but is
    # assigned no record directory.
    backend2 = _backend()
    text = comm_tools.write_brief(
        backend2, role_set="writer", payload=_valid_payload(), target_label="target-1"
    )
    assert "comm.write_brief rejected" in text
    assert re.search("review-loop brief.*integer.*round", text)
    backend3 = _backend()
    comm_tools.write_brief(
        backend3, role_set="writer", payload=_valid_payload(), target_label="target-1",
        round=1,
    )
    assert "record_directory" not in backend3.store.calls[-1][1]["payload"]


def test_brief_make_requires_round_for_a_prenode_emitting_author() -> None:
    """The Digester is a review-loop author outside the working-dir families, so
    the old family-scoped round requirement never reached it — while it can emit
    prenodes a Critic judges (``tool_group.prenode_authoring``, gated on
    ``state.digester_emit_prenodes``). A round-less brief left its substantive
    edits unable to say which verdicts they superseded, so a stale APPROVED
    survived a rewrite of the content it certified."""
    backend = _backend()
    text = comm_tools.write_brief(
        backend, role_set="digester", payload=_valid_payload(),
        target_label="target-1",
    )
    assert "comm.write_brief rejected" in text
    assert re.search("review-loop brief.*integer.*round", text)
    # A targetless role is untouched: it runs no loop and emits no round.
    backend2 = _backend()
    comm_tools.write_brief(
        backend2, role_set="scout", payload=_valid_payload()
    )


def test_brief_make_requires_round_for_any_critic_brief() -> None:
    """ANY critic brief needs an integer round — a round=None critic loop
    writes NULL-round judgments that can never close or derive APPROVED. Both a
    non-working-dir-family critic (writer-critic) and a working-dir-family critic
    (calculator-critic) are covered, independent of which family owns the
    round-bearing working dirs. Both cases carry a target: a *targetless* critic is
    rejected earlier by the review-loop target check, so the round check is
    what guards a targeted critic missing its round."""
    # Non-calc/coder critic (no working directory family) with a target.
    backend = _backend()
    text = comm_tools.write_brief(
        backend, role_set="writer-critic", payload=_valid_payload(),
        target_label="target-1",
    )
    assert "comm.write_brief rejected" in text
    assert re.search("review-loop brief.*integer.*round", text)
    # Calc-family critic with a target but no round — the round check fires (the
    # working-dir round requirement is a separate, family-scoped path).
    backend2 = _backend()
    text = comm_tools.write_brief(
        backend2, role_set="calculator-critic", payload=_valid_payload(),
        target_label="target-1",
    )
    assert "comm.write_brief rejected" in text
    assert re.search("review-loop brief.*integer.*round", text)
    # Neither rejection wrote a row.
    assert not any(c[0] == "upsert_communication" for c in backend.store.calls)
    assert not any(c[0] == "upsert_communication" for c in backend2.store.calls)


def test_brief_make_critic_round_is_non_negative() -> None:
    """Rounds are 0-indexed: 0 is the first critic round and must pass; a
    negative round would sit below every exhaustion threshold and loop
    forever, so it is rejected like a missing one."""
    backend = _backend()
    text = comm_tools.write_brief(
        backend, role_set="writer-critic", payload=_valid_payload(),
        target_label="target-1", round=-1,
    )
    assert "comm.write_brief rejected" in text
    assert re.search("non-negative", text)
    assert not any(c[0] == "upsert_communication" for c in backend.store.calls)

    backend2 = _backend()
    comm_tools.write_brief(
        backend2, role_set="writer-critic", payload=_valid_payload(),
        target_label="target-1", round=0,
    )
    assert any(c[0] == "upsert_communication" for c in backend2.store.calls)


def test_brief_make_accepts_no_target_when_none_referenced() -> None:
    """target_id is optional per the MCP signature; no FK check fires when it
    is None (some main-thread kickoff briefs may pre-date a target row)."""

    backend = _backend()
    comm_tools.write_brief(
        backend, role_set="Assistant", payload=_valid_payload(), target_label=None, round=None
    )
    _name, kwargs = backend.store.calls[-1]
    assert kwargs["target_id"] is None


def test_brief_make_does_not_write_row_when_validation_fails() -> None:
    """daemon-api-contract.md:362-364 — invalid brief.make does not write.

    The validator runs before ``upsert_communication`` so the calls list
    stays empty when the envelope check refuses the payload."""

    backend = _backend()
    text = comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload={"objective": "x"},  # missing required criteria
        target_label="target-1",
        round=1,
    )
    assert "comm.write_brief rejected" in text
    assert backend.store.calls == []


# --- the brief's own text against its reader's grant -------------------------
#
# A brief is read by exactly one dispatched role-set, so a tool it names is an
# instruction that role-set must be able to follow. The write always lands; the
# note is for the orchestrator, who alone knows whether the tool or the
# role-set was the mis-pick.


def _grant_warning_backend(**grants) -> object:
    backend = _backend()
    backend.tool_grants.update(grants)
    return backend


def test_write_brief_warns_when_authored_text_names_an_ungranted_tool() -> None:
    backend = _grant_warning_backend(calculator=frozenset({"graph.store_node"}))
    text = comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload=_valid_payload(
            objective="read the queue with graph.get_prenode, then store"
        ),
        target_label="target-1",
        round=1,
    )

    assert (
        "WARNING: this brief names `graph.get_prenode` — not in role_set "
        "'calculator's tool grant. The brief is written unchanged, but "
        "reconsider assigning this task to this role_set." in text
    )
    # Never blocks: the row is written, and the confirm still names it.
    assert "Brief written" in text
    assert backend.store.rows[_only_brief_id(backend)]["role_set"] == "calculator"


def test_write_brief_warning_matches_the_flattened_wire_name_too() -> None:
    """Harnesses surface OpenPhysics tools as `mcp__openphysics__<tool>`, and an
    orchestrator writing a brief often copies that spelling. The warning names
    the canonical dotted id either way — that is the id the grant is keyed on."""
    backend = _grant_warning_backend(calculator=frozenset({"graph.store_node"}))
    text = comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload=_valid_payload(
            success_criteria=["called mcp__openphysics__graph_get_prenode once"]
        ),
        target_label="target-1",
        round=1,
    )
    assert "this brief names `graph.get_prenode`" in text


def test_write_brief_warning_matches_the_opencode_wire_name_too() -> None:
    """OpenCode surfaces the same tools as `openphysics_<tool>` (its own
    catalog naming, not ours); a brief that copies that spelling is warned the
    same way, and the warning still names the canonical dotted id."""
    backend = _grant_warning_backend(calculator=frozenset({"graph.store_node"}))
    text = comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload=_valid_payload(
            success_criteria=["called openphysics_graph_get_prenode once"]
        ),
        target_label="target-1",
        round=1,
    )
    assert "this brief names `graph.get_prenode`" in text


def test_write_brief_stays_silent_for_an_in_grant_opencode_mention() -> None:
    backend = _grant_warning_backend(calculator=frozenset({"graph.get_prenode"}))
    text = comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload=_valid_payload(
            success_criteria=["called openphysics_graph_get_prenode once"]
        ),
        target_label="target-1",
        round=1,
    )
    assert "WARNING: this brief names" not in text


def test_the_opencode_form_is_matched_greedily_never_by_prefix() -> None:
    """`openphysics_graph_get_nodes` is one token resolving to
    `graph.get_nodes` — the embedded `..._get_node` prefix must not also flag
    `graph.get_node` (the same substring-safety the dotted form has)."""
    backend = _grant_warning_backend(
        calculator=frozenset({"graph.get_node"})  # holds get_node, NOT get_nodes
    )
    text = comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload=_valid_payload(
            success_criteria=["run openphysics_graph_get_nodes on the set"]
        ),
        target_label="target-1",
        round=1,
    )
    assert "this brief names `graph.get_nodes`" in text
    assert "`graph.get_node`," not in text and "names `graph.get_node` " not in text


def test_write_brief_warning_reaches_the_targetless_confirm() -> None:
    backend = _grant_warning_backend(analyst=frozenset({"graph.get_node"}))
    text = comm_tools.write_brief(
        backend,
        role_set="analyst",
        payload=_valid_payload(objective="survey with lit.search_inspire"),
    )
    assert "this brief names `lit.search_inspire`" in text


def test_write_brief_warning_reaches_the_analyst_context_target_confirm() -> None:
    """An Analyst brief naming a target for context returns on its own path,
    before the dispatch-producer warnings. The grant note rides that path too."""
    backend = _grant_warning_backend(analyst=frozenset({"graph.get_node"}))
    backend.composed_role_set_keys = lambda: ["analyst"]  # type: ignore[method-assign]
    assert backend._analyst_role_set_keys() == frozenset({"analyst"})
    text = comm_tools.write_brief(
        backend,
        role_set="analyst",
        payload=_valid_payload(objective="survey with lit.search_inspire"),
        target_label="target-1",
    )
    assert "this brief names `lit.search_inspire`" in text
    assert backend.transitions == []  # the context path advances nothing


def test_write_brief_warning_rides_alongside_the_dispatch_warnings() -> None:
    backend = _grant_warning_backend(calculator=frozenset({"graph.store_node"}))
    backend.store.target_active["target-1"] = False
    text = comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload=_valid_payload(objective="read with graph.get_prenode"),
        target_label="target-1",
        round=1,
    )
    assert "not in the user's active set" in text
    assert "this brief names `graph.get_prenode`" in text
    assert text.count("WARNING:") == 1  # one note line, both warnings on it


def test_write_brief_is_silent_for_an_in_grant_mention() -> None:
    backend = _grant_warning_backend(
        calculator=frozenset({"graph.get_prenode", "graph.store_node"})
    )
    text = comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload=_valid_payload(objective="read with graph.get_prenode"),
        target_label="target-1",
        round=1,
    )
    assert "WARNING" not in text


def test_write_brief_warning_matches_whole_tool_tokens_only() -> None:
    """`graph.get_node` is a prefix of `graph.get_nodes`; a substring scan would
    report the shorter id from a brief that named only the longer one."""
    backend = _grant_warning_backend(calculator=frozenset({"graph.get_nodes"}))
    text = comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload=_valid_payload(objective="read them with graph.get_nodes"),
        target_label="target-1",
        round=1,
    )
    assert "WARNING" not in text


def test_write_brief_does_not_scan_the_targets_own_injected_content() -> None:
    """The target's deliverables / stages / instructions are injected from the
    canonical row, not authored here — and a multi-stage plan legitimately names
    the tools of stages belonging to other role-sets."""
    backend = _grant_warning_backend(calculator=frozenset({"graph.store_node"}))
    backend.store.target_content["target-1"] = {
        "deliverables": ["a prenode queue read with graph.get_prenode"],
        "suggested_stages": ["then lit.register_papers the sources"],
        "one_off_instructions": ["cluster.get_cluster for the map"],
    }
    text = comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload=_valid_payload(),
        target_label="target-1",
        round=1,
    )
    assert "WARNING" not in text
    # The content did reach the brief — the scan ran before the merge, not on an
    # empty target.
    payload = backend.store.rows[_only_brief_id(backend)]["payload"]
    assert payload["deliverables"] == ["a prenode queue read with graph.get_prenode"]


def test_write_brief_is_silent_for_an_unresolvable_role_set_key() -> None:
    """No grant knowledge, no noise: a key that resolves against no retained
    manifest cannot be said to lack anything."""
    backend = _grant_warning_backend(calculator=None)
    text = comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload=_valid_payload(objective="read with graph.get_prenode"),
        target_label="target-1",
        round=1,
    )
    assert "WARNING" not in text


# --- the worklist gate's second half ----------------------------------------


def test_worklist_is_withheld_from_a_review_loop_without_the_prenode_read() -> None:
    """The Writer family is a review loop (a critic reviews the writer) and
    holds no prenode tool at all, so the block named handles it could not read
    and routed its bodies to a tool it could not call."""
    backend = _backend()
    backend.tool_grants["writer"] = frozenset({"comm.write_report"})
    backend.store.open_prenodes["target-1"] = [
        SimpleNamespace(draft_handle="draft:ALPHA", description="Residue at s=0"),
    ]
    comm_tools.write_brief(
        backend, role_set="writer", payload=_valid_payload(),
        target_label="target-1", round=1,
    )
    read_text = comm_tools.get_brief(backend, brief_id=_last_written_id(backend))

    assert "Open prenodes" not in read_text
    assert all(name != "list_my_prenodes" for name, _ in backend.store.calls)


def test_worklist_is_served_to_a_review_loop_holding_the_prenode_read() -> None:
    """The other half of the conjunction: narrowing the gate must not have
    switched the block off for the loops it exists for."""
    backend = _backend()
    backend.tool_grants["calculator"] = frozenset({"graph.get_prenode"})
    backend.store.open_prenodes["target-1"] = [
        SimpleNamespace(draft_handle="draft:ALPHA", description="Residue at s=0"),
    ]
    comm_tools.write_brief(
        backend, role_set="calculator", payload=_valid_payload(),
        target_label="target-1", round=1,
    )
    read_text = comm_tools.get_brief(backend, brief_id=_last_written_id(backend))

    assert "  - draft:ALPHA: Residue at s=0" in read_text


def test_worklist_is_withheld_from_a_digester_loop_with_prenodes_off() -> None:
    """`digester_emit_prenodes` gates the digester family's prenode tool groups,
    so with the toggle off its composed grant holds no prenode tool — the same
    shape as the writer family, reached through project configuration rather
    than through the role library. (The composition half is pinned in
    `tests/contract/role-instruction-tool-grant`.)"""
    backend = _backend()
    backend.tool_grants["digester"] = frozenset({"comm.write_report"})
    backend.store.open_prenodes["target-1"] = [
        SimpleNamespace(draft_handle="draft:ALPHA", description="Residue at s=0"),
    ]
    comm_tools.write_brief(
        backend, role_set="digester", payload=_valid_payload(),
        target_label="target-1", round=1,
    )
    read_text = comm_tools.get_brief(backend, brief_id=_last_written_id(backend))

    assert "Open prenodes" not in read_text


def test_worklist_still_serves_an_unresolvable_retained_key() -> None:
    """Fail-open, unchanged by the second condition: an in-flight loop whose
    staffing key no longer resolves may still be the loop's, and withholding its
    own worklist mid-round is the worse error."""
    backend = _backend()
    backend.tool_grants["calculator"] = None
    backend.store.open_prenodes["target-1"] = [
        SimpleNamespace(draft_handle="draft:ALPHA", description="Residue at s=0"),
    ]
    comm_tools.write_brief(
        backend, role_set="calculator", payload=_valid_payload(),
        target_label="target-1", round=1,
    )
    read_text = comm_tools.get_brief(backend, brief_id=_last_written_id(backend))

    assert "  - draft:ALPHA: Residue at s=0" in read_text


def test_worklist_fails_open_when_the_review_loop_check_cannot_resolve() -> None:
    """The gate's first condition has its own fail-open, independent of the
    grant's: `_role_set_is_review_loop` raises `UnresolvedRoleSetKey` for a key
    no retained manifest resolves, and an in-flight loop's degraded row may
    still be the loop's — so the worklist is served rather than withheld
    mid-round.

    Driven through the raise rather than through a key the fixture happens to
    resolve, so the branch is exercised and not merely reachable.
    """
    backend = _backend()
    raised: list[str] = []

    def _raises(key: str) -> bool:
        raised.append(key)
        raise UnresolvedRoleSetKey(key)

    # Pinned so the grant lookup answers from the fixture rather than from this
    # fake's default, which derives the grant through the very method being made
    # to raise. The real `role_set_tool_grant` reads the keying spine and never
    # consults the review-loop check, so pinning here isolates the branch under
    # test: the except is then the only thing keeping the worklist alive.
    backend.tool_grants["calculator"] = frozenset({"graph.get_prenode"})
    backend.store.open_prenodes["target-1"] = [
        SimpleNamespace(draft_handle="draft:ALPHA", description="Residue at s=0"),
    ]
    comm_tools.write_brief(
        backend, role_set="calculator", payload=_valid_payload(),
        target_label="target-1", round=1,
    )
    brief_id = _last_written_id(backend)
    # Swapped in after the write, which has its own review-loop checks: the gate
    # under test runs on the read.
    backend._role_set_is_review_loop = _raises  # type: ignore[method-assign]
    read_text = comm_tools.get_brief(backend, brief_id=brief_id)

    # Both readers of the brief's worklist consult it — the prenode block and
    # the Author's target-completion block — so the count is not the contract;
    # that the prenode block survives the raise is.
    assert raised, "the raising check was never consulted"
    assert set(raised) == {"calculator"}
    assert "  - draft:ALPHA: Residue at s=0" in read_text


def test_brief_get_names_target_source_references_without_reading_them() -> None:
    """A target-bound brief lists the target's `suggested_artifacts` as source
    references — deduped, in order, each as the target records it — and reads
    no file of its own. Derived at read time off the target row."""
    backend = _backend()
    backend.store.target_content["target-1"] = {
        "suggested_nodes": ["PHI"],
        "suggested_artifacts": [
            "notes/exploration-outline.md",
            "arXiv:1901.00001",
            "notes/exploration-outline.md",
        ],
    }
    comm_tools.write_brief(
        backend, role_set="calculator", payload=_valid_payload(),
        target_label="target-1", round=1,
    )
    brief_id = _last_written_id(backend)

    read_text = comm_tools.get_brief(backend, brief_id=brief_id)

    lines = read_text.splitlines()
    head = next(i for i, line in enumerate(lines) if line.startswith("Source references"))
    assert lines[head + 1] == "  - notes/exploration-outline.md"
    assert lines[head + 2] == "  - arXiv:1901.00001"
    assert read_text.count("notes/exploration-outline.md") == 1


def test_brief_get_omits_the_source_references_block_when_the_target_cites_nothing() -> None:
    backend = _backend()
    backend.store.target_content["target-1"] = {"suggested_nodes": ["PHI"]}
    comm_tools.write_brief(
        backend, role_set="calculator", payload=_valid_payload(),
        target_label="target-1", round=1,
    )
    read_text = comm_tools.get_brief(backend, brief_id=_last_written_id(backend))
    assert "Source references" not in read_text


# --- the Curator repair warning ----------------------------------------------
#
# With both `workflow.flag_repair_mode` and `workflow.auto_node_edits` off, the
# store refuses an agent's edit of a verified node, so a Curator dispatched to
# repair flagged verified nodes meets the refusal at its first write. The brief
# write says so where the brief names such a node — and never refuses it, since
# the brief may be read-only analysis.

_REPAIR_WARNING = (
    "WARNING: the brief names flagged verified nodes ({labels}) and neither "
    "`workflow.flag_repair_mode` nor `workflow.auto_node_edits` is on — the "
    "Curator's edits to them will be refused at its first write. For a repair, "
    "ask the user to switch on `flag_repair_mode` first; a read-only analysis "
    "needs neither."
)


def _curator_backend(**nodes: tuple[str, bool]) -> _FakeBackend:
    backend = _backend()
    backend.store.stable_nodes.update(
        nodes or {"METRIC_ANSATZ": ("verified", True)}
    )
    return backend


def _curator_brief(backend, *, role_set="curator", target_label=None, **payload):
    # A brief that names a target carries a round, an Analyst's apart.
    text = comm_tools.write_brief(
        backend,
        role_set=role_set,
        payload=_valid_payload(**payload),
        target_label=target_label,
        round=0 if target_label is not None else None,
    )
    assert "Brief written" in text
    assert any(
        row["kind"] == "brief" and row["role_set"] == role_set
        for row in backend.store.rows.values()
    )
    return text


def test_curator_brief_naming_a_flagged_verified_reference_warns() -> None:
    backend = _curator_backend()
    text = _curator_brief(backend, graph_references=["METRIC_ANSATZ"])
    assert _REPAIR_WARNING.format(labels="METRIC_ANSATZ") in text


def test_curator_warning_counts_a_reference_in_another_spelling() -> None:
    """A reference resolves as the write resolves it, so `metric ansatz` names
    the node `METRIC_ANSATZ`; the warning names the canonical label."""
    backend = _curator_backend()
    text = _curator_brief(backend, graph_references=["metric ansatz"])
    assert _REPAIR_WARNING.format(labels="METRIC_ANSATZ") in text


def test_curator_warning_counts_a_label_named_in_the_objective() -> None:
    backend = _curator_backend()
    text = _curator_brief(
        backend, objective="Repair `METRIC_ANSATZ`, then clear its flag."
    )
    assert _REPAIR_WARNING.format(labels="METRIC_ANSATZ") in text


def test_curator_warning_counts_a_label_that_ends_a_sentence() -> None:
    """A full stop after a label is punctuation, not a path: only a `.` that
    joins the label to a further token makes it part of a file name."""
    backend = _curator_backend()
    text = _curator_brief(backend, objective="Repair METRIC_ANSATZ.")
    assert _REPAIR_WARNING.format(labels="METRIC_ANSATZ") in text


def test_curator_warning_skips_a_draft_handle_as_reference_and_in_prose() -> None:
    backend = _curator_backend()
    backend.store.nodes.add("draft:METRIC_ANSATZ")
    text = _curator_brief(
        backend,
        graph_references=["draft:METRIC_ANSATZ"],
        objective="Promote draft:METRIC_ANSATZ.",
    )
    assert "WARNING" not in text


def test_curator_warning_skips_a_label_inside_a_path() -> None:
    backend = _curator_backend()
    text = _curator_brief(
        backend,
        objective=(
            "Read calculations/METRIC_ANSATZ/calculation.md and "
            "notes/METRIC_ANSATZ.md first."
        ),
    )
    assert "WARNING" not in text


def test_curator_warning_skips_a_label_inside_a_longer_token_or_another_case() -> None:
    backend = _curator_backend()
    text = _curator_brief(
        backend,
        objective="Repair METRIC_ANSATZ_V2 and xMETRIC_ANSATZ; metric_ansatz is fine.",
    )
    assert "WARNING" not in text


@pytest.mark.parametrize(
    "workflow",
    (
        {"flag_repair_mode": True},
        {"auto_node_edits": True},
        {"full_auto": True},
    ),
    ids=("flag_repair_mode", "auto_node_edits", "full_auto"),
)
def test_curator_warning_is_silent_when_a_setting_opens_the_repair(workflow) -> None:
    backend = _curator_backend()
    backend.store.config = {"workflow": dict(workflow)}
    text = _curator_brief(backend, graph_references=["METRIC_ANSATZ"])
    assert "WARNING" not in text


def test_curator_warning_is_for_a_curator_role_set_only() -> None:
    backend = _curator_backend()
    text = _curator_brief(
        backend, role_set="scout", objective="Survey around METRIC_ANSATZ."
    )
    assert "WARNING" not in text
    assert all(name != "flagged_node_labels" for name, _ in backend.store.calls)


@pytest.mark.parametrize("status", ("provisional", "locked"))
def test_curator_warning_skips_a_flagged_node_that_is_not_verified(status) -> None:
    backend = _curator_backend(METRIC_ANSATZ=(status, True))
    text = _curator_brief(backend, graph_references=["METRIC_ANSATZ"])
    assert "WARNING" not in text


def test_curator_warning_skips_an_unflagged_verified_node() -> None:
    """Another node stands flagged, so the project's flagged set is not empty;
    the one the brief names is not in it."""
    backend = _curator_backend(
        METRIC_ANSATZ=("verified", False), HORIZON=("verified", True)
    )
    text = _curator_brief(backend, graph_references=["METRIC_ANSATZ"])
    assert "WARNING" not in text


def test_curator_warning_names_the_labels_in_order_under_the_cap() -> None:
    labels = [f"NODE_{letter}" for letter in "HGFEDCBA"]
    backend = _curator_backend(**{label: ("verified", True) for label in labels})
    text = _curator_brief(backend, objective="Repair " + ", ".join(labels) + ".")
    assert _REPAIR_WARNING.format(
        labels="NODE_A, NODE_B, NODE_C, NODE_D, NODE_E, NODE_F (+2 more)"
    ) in text


def test_curator_warning_reaches_the_targeted_return() -> None:
    backend = _curator_backend()
    text = _curator_brief(
        backend, target_label="target-1", graph_references=["METRIC_ANSATZ"]
    )
    assert _REPAIR_WARNING.format(labels="METRIC_ANSATZ") in text


def test_curator_warning_reaches_the_analyst_context_return() -> None:
    backend = _curator_backend()
    backend.composed_role_set_keys = lambda: ["analyst--curator"]  # type: ignore[method-assign]
    assert backend._analyst_role_set_keys() == frozenset({"analyst--curator"})
    text = _curator_brief(
        backend,
        role_set="analyst--curator",
        target_label="target-1",
        graph_references=["METRIC_ANSATZ"],
    )
    assert _REPAIR_WARNING.format(labels="METRIC_ANSATZ") in text
    assert backend.transitions == []


def _assert_one_warning_line_ending_in_the_repair_note(text: str) -> None:
    """The confirm is two lines, the second the one warning line, and the
    repair note ends it after at least one other warning."""
    repair = _REPAIR_WARNING.format(labels="METRIC_ANSATZ").removeprefix("WARNING: ")
    lines = text.splitlines()
    assert len(lines) == 2, text
    assert lines[1].startswith("WARNING: ")
    assert lines[1].endswith(" " + repair)
    assert lines[1] != f"WARNING: {repair}"


def test_curator_warning_joins_the_other_warnings_on_one_line() -> None:
    backend = _curator_backend()
    backend.store.target_active["target-1"] = False
    backend.tool_grants["curator"] = frozenset({"graph.get_node"})
    text = _curator_brief(
        backend,
        target_label="target-1",
        objective="Repair METRIC_ANSATZ; survey with lit.search_inspire first.",
    )
    _assert_one_warning_line_ending_in_the_repair_note(text)


def test_curator_warning_joins_another_warning_on_the_targetless_return() -> None:
    backend = _curator_backend()
    backend.tool_grants["curator"] = frozenset({"graph.get_node"})
    text = _curator_brief(
        backend,
        objective="Repair METRIC_ANSATZ; survey with lit.search_inspire first.",
    )
    _assert_one_warning_line_ending_in_the_repair_note(text)


def test_curator_warning_joins_another_warning_on_the_analyst_context_return() -> None:
    backend = _curator_backend()
    backend.composed_role_set_keys = lambda: ["analyst--curator"]  # type: ignore[method-assign]
    backend.tool_grants["analyst--curator"] = frozenset({"graph.get_node"})
    text = _curator_brief(
        backend,
        role_set="analyst--curator",
        target_label="target-1",
        objective="Repair METRIC_ANSATZ; survey with lit.search_inspire first.",
    )
    _assert_one_warning_line_ending_in_the_repair_note(text)
    assert backend.transitions == []


@pytest.mark.parametrize(
    "objective",
    (
        "Read x/METRIC_ANSATZ first.",
        "Read METRIC_ANSATZ/x first.",
        "Read file.METRIC_ANSATZ first.",
        "Read METRIC_ANSATZ.md first.",
        "Promote DRAFT:METRIC_ANSATZ first.",
    ),
    ids=(
        "after-a-slash",
        "before-a-slash",
        "after-a-dot",
        "before-a-dot-and-a-further-token",
        "after-draft-in-another-case",
    ),
)
def test_curator_warning_skips_a_label_by_each_condition_of_the_rule_alone(
    objective,
) -> None:
    """Each string meets one condition of the rule for a token that is part of
    a handle or a path, and no other."""
    backend = _curator_backend()
    text = _curator_brief(backend, objective=objective)
    assert "WARNING" not in text


def test_curator_warning_counts_a_label_that_ends_a_sentence_mid_text() -> None:
    backend = _curator_backend()
    text = _curator_brief(
        backend, objective="Repair METRIC_ANSATZ. Then clear its flag."
    )
    assert _REPAIR_WARNING.format(labels="METRIC_ANSATZ") in text


@pytest.mark.parametrize("status", ("provisional", "locked"))
def test_curator_warning_skips_a_flagged_node_named_in_prose_that_is_not_verified(
    status,
) -> None:
    backend = _curator_backend(METRIC_ANSATZ=(status, True))
    text = _curator_brief(backend, objective="Repair METRIC_ANSATZ.")
    assert "WARNING" not in text


@pytest.mark.parametrize(
    "where",
    (
        {"success_criteria": ["METRIC_ANSATZ is repaired"]},
        {"failure_modes": ["DO NOT leave METRIC_ANSATZ flagged"]},
    ),
    ids=("success-criterion", "failure-mode"),
)
def test_curator_warning_counts_a_label_named_only_in_a_checklist_item(where) -> None:
    backend = _curator_backend()
    text = _curator_brief(backend, **where)
    assert _REPAIR_WARNING.format(labels="METRIC_ANSATZ") in text


def test_curator_warning_is_silent_for_a_role_set_key_that_does_not_resolve() -> None:
    backend = _curator_backend()
    backend.unresolved_keys.add("curator")
    backend.tool_grants["curator"] = None
    text = _curator_brief(backend, objective="Repair METRIC_ANSATZ.")
    assert "WARNING" not in text


def test_curator_warning_is_silent_when_its_read_fails() -> None:
    """A read that fails gives no warning, and the brief is written: the
    warning is advice, and nothing about it may stand between the caller and
    its brief."""
    backend = _curator_backend()

    def _fails():
        raise RuntimeError("database is locked")

    backend.store.flagged_node_labels = _fails  # type: ignore[method-assign]
    text = _curator_brief(backend, objective="Repair METRIC_ANSATZ.")
    assert "WARNING" not in text


@pytest.mark.parametrize(
    ("kind", "tool", "id_argument", "redirect"),
    [
        ("brief", comm_tools.get_report, "report_id", "comm.get_brief"),
        ("report", comm_tools.get_brief, "brief_id", "comm.get_report"),
    ],
)
def test_a_communication_read_refuses_the_other_kind(kind, tool, id_argument, redirect):
    backend = _backend()
    row = backend.store.upsert_communication(
        kind=kind, role_set="calculator", payload={"objective": "Never render this body."},
    )

    with pytest.raises(ValidationError, match=rf"names a {kind}.*{redirect}"):
        tool(backend, **{id_argument: row["id"]})
    assert backend.get_active_brief() is None
