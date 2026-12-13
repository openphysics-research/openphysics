"""``capabilities.literature.citation_result_limit`` takes ``-1`` for no limit.

The setting's own validator in the store's table: an integer that is ``-1`` or
not negative. Every surface that writes a setting reaches it through
``store.patch_config``. The user-global layer is redirected to a scratch file
by the autouse ``_isolate_global_config`` fixture.
"""

from __future__ import annotations

import pytest

from openphysics.errors import ValidationError
from openphysics.service import BackendService

_PATH = "capabilities.literature.citation_result_limit"


def _store(project_root):
    service = BackendService(project_root)
    service.initialize_project()
    return service.store


def _limit(store) -> object:
    return store.load_config()["capabilities"]["literature"]["citation_result_limit"]


@pytest.mark.parametrize("value", [-1, 0, 5])
def test_minus_one_and_a_limit_are_taken_and_stored_as_written(project_root, value) -> None:
    store = _store(project_root)
    store.patch_config(_PATH, value)
    assert _limit(store) == value


def test_another_negative_is_refused(project_root) -> None:
    store = _store(project_root)
    with pytest.raises(ValidationError) as refusal:
        store.patch_config(_PATH, -2)
    assert str(refusal.value) == f"{_PATH} must be >= 0, or -1 for no limit."
    assert _limit(store) == 100


@pytest.mark.parametrize("value", [True, 1.5, "3", None])
def test_a_value_that_is_no_integer_is_refused(project_root, value) -> None:
    store = _store(project_root)
    with pytest.raises(ValidationError) as refusal:
        store.patch_config(_PATH, value)
    assert str(refusal.value) == f"{_PATH} expects an integer."


def test_a_mapping_for_capabilities_naming_the_setting_takes_minus_one(project_root) -> None:
    store = _store(project_root)
    store.patch_config("capabilities", {"literature": {"citation_result_limit": -1}})
    assert _limit(store) == -1


def test_the_search_limit_still_refuses_minus_one(project_root) -> None:
    store = _store(project_root)
    with pytest.raises(ValidationError) as refusal:
        store.patch_config("capabilities.literature.search_default_limit", -1)
    assert str(refusal.value) == "capabilities.literature.search_default_limit must be >= 0."
