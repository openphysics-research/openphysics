"""Unit tests for the ``openphysics.mcp.comm_tools`` relay pair (#71).

A relay carries the writing main agent's role-set key, not a hardcoded
``orchestrator``. ``write_relay`` validates the passed ``role_set`` is a composed
staff-member key (``is_known_role_set_key``) naming a main-agent member
(``_role_set_is_main``), then persists it through ``insert_relay``.
``get_latest_relay`` takes the same key optionally and reads that lineage's most
recent relay. These tests exercise the tools' validation gates and the value
pass-through with a fake backend; the backend method's own semantics are tested
against a real composition in
``tests/unit/service/test_get_status_role_resolution.py``.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import openphysics.formatting as _formatting
from openphysics.errors import ValidationError
from openphysics.mcp import comm_tools


# Composed keys the fake project staffs. Split-AO mains are ``orchestrator``
# and ``assistant``; joint-AO main is ``orchestrator--assistant``;
# ``calculator`` is a subagent.
_MAIN_KEYS = {"orchestrator", "assistant", "orchestrator--assistant"}
_COMPOSED_KEYS = _MAIN_KEYS | {"calculator"}


class _RecordingRelayStore:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.latest_calls: list[str | None] = []

    def insert_relay(self, *, role_set, payload, state="open"):
        self.calls.append({"role_set": role_set, "payload": dict(payload), "state": state})
        return {
            "id": "relay-1",
            "kind": "relay",
            "target_id": None,
            "round": None,
            "role_set": role_set,
            "state": state,
            "payload": dict(payload),
            "provenance_ids": [],
            "created_at": "1970-01-01T00:00:00+00:00",
        }

    def get_latest_relay(self, role_set=None):
        self.latest_calls.append(role_set)
        return None


class _FakeBackend(SimpleNamespace):
    def __init__(self, store: _RecordingRelayStore) -> None:
        super().__init__(store=store, formatting=_formatting)

    def is_known_role_set_key(self, role_set: str) -> bool:
        return str(role_set).strip() in _COMPOSED_KEYS

    def composed_role_set_keys(self) -> list[str]:
        return sorted(_COMPOSED_KEYS)

    def _role_set_is_main(self, role_set: str) -> bool:
        return str(role_set).strip() in _MAIN_KEYS


def _backend() -> _FakeBackend:
    return _FakeBackend(_RecordingRelayStore())


def _payload() -> dict:
    return {"summary": "held T4 pending T2", "next_actions": ["dispatch Critic on T2"]}


def test_write_relay_split_ao_stores_orchestrator_key() -> None:
    backend = _backend()
    text = comm_tools.write_relay(backend, role_set="orchestrator", payload=_payload())
    assert "Relay appended" in text
    assert backend.store.calls[-1]["role_set"] == "orchestrator"


def test_write_relay_joint_ao_stores_merged_key() -> None:
    # The joint-AO main agent relays under its merged key, not 'orchestrator'.
    backend = _backend()
    comm_tools.write_relay(backend, role_set="orchestrator--assistant", payload=_payload())
    assert backend.store.calls[-1]["role_set"] == "orchestrator--assistant"


def test_write_relay_rejects_unknown_key() -> None:
    backend = _backend()
    text = comm_tools.write_relay(
        backend, role_set="not-a-staffed-key", payload=_payload()
    )
    assert "comm.write_relay rejected" in text
    assert "not a composed staff-member key" in text
    assert backend.store.calls == []


def test_write_relay_accepts_a_main_key_without_orchestrator() -> None:
    # Split-AO 'assistant' is a composed main-agent key: the Assistant's
    # successor needs a handoff of its own, so it may write one.
    backend = _backend()
    text = comm_tools.write_relay(backend, role_set="assistant", payload=_payload())
    assert "Relay appended" in text
    assert backend.store.calls[-1]["role_set"] == "assistant"


def test_write_relay_rejects_subagent_key() -> None:
    backend = _backend()
    text = comm_tools.write_relay(backend, role_set="calculator", payload=_payload())
    assert "comm.write_relay rejected" in text
    assert "only a main agent may write one" in text
    assert backend.store.calls == []


def test_write_relay_strips_whitespace_before_validation() -> None:
    backend = _backend()
    comm_tools.write_relay(backend, role_set="  orchestrator  ", payload=_payload())
    assert backend.store.calls[-1]["role_set"] == "orchestrator"


def test_get_latest_relay_passes_the_callers_lineage_key() -> None:
    backend = _backend()
    comm_tools.get_latest_relay(backend, role_set="  assistant  ")
    assert backend.store.latest_calls == ["assistant"]


def test_get_latest_relay_without_a_key_reads_the_newest_overall() -> None:
    backend = _backend()
    text = comm_tools.get_latest_relay(backend)
    assert backend.store.latest_calls == [None]
    assert "No relay recorded." in text


def test_get_latest_relay_rejects_unknown_key() -> None:
    backend = _backend()
    with pytest.raises(ValidationError):
        comm_tools.get_latest_relay(backend, role_set="not-a-staffed-key")
    assert backend.store.latest_calls == []
