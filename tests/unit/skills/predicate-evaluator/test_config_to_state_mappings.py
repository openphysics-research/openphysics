"""§11.3 close-out: the three config-derived predicate state keys.

`digester.notes_enabled`, `digester.emit_prenodes`, and
`capabilities.cartography.enabled` in project config must flow through
``build_compose_state`` into the matching ``state.*`` keys, with predicate
evaluation gating fragment inclusion as documented in ``skill-authoring.md``
§11.3.
"""

from __future__ import annotations

from typing import Any

import pytest

from openphysics.skills.composer import build_compose_state
from openphysics.skills.composer.predicate_evaluator import evaluate


_PARAMS = [
    pytest.param(
        ("digester",), "notes_enabled", "state.digester_notes_enabled",
        id="digester-notes-enabled",
    ),
    pytest.param(
        ("digester",), "emit_prenodes", "state.digester_emit_prenodes",
        id="digester-emit-prenodes",
    ),
    pytest.param(
        ("capabilities", "cartography"), "enabled", "state.cartography_enabled",
        id="cartography-enabled",
    ),
]


def _settings(section_path: tuple[str, ...], source_key: str, value: Any) -> dict:
    node: dict[str, Any] = {source_key: value}
    for part in reversed(section_path):
        node = {part: node}
    return node


@pytest.mark.parametrize("section_path,source_key,state_key", _PARAMS)
def test_config_section_value_flows_into_state_namespace(
    section_path: tuple[str, ...], source_key: str, state_key: str
) -> None:
    for value in (True, False):
        compose_state = build_compose_state(
            _settings(section_path, source_key, value), None
        )
        assert compose_state.state[state_key] is value


@pytest.mark.parametrize("section_path,source_key,state_key", _PARAMS)
def test_project_state_value_overrides_config(
    section_path: tuple[str, ...], source_key: str, state_key: str
) -> None:
    settings = _settings(section_path, source_key, False)
    project_state = {
        state_key: {"value": True, "source": "wizard", "updated_at": "t"},
    }
    compose_state = build_compose_state(settings, project_state)
    assert compose_state.state[state_key] is True


@pytest.mark.parametrize("section_path,source_key,state_key", _PARAMS)
def test_predicate_gates_on_config_to_state_key(
    section_path: tuple[str, ...], source_key: str, state_key: str
) -> None:
    """A real fragment-style predicate matches when the config is True."""
    on_state = build_compose_state(_settings(section_path, source_key, True), None)
    off_state = build_compose_state(_settings(section_path, source_key, False), None)

    predicate = {state_key: True}
    assert evaluate(predicate, on_state) is True
    assert evaluate(predicate, off_state) is False
