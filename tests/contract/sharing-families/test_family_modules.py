"""Every landed serializer module agrees with the family registry's constants.

The contract's family-registry section says each serializer module exposes one
module-level `FAMILY` declaring `name`, `category` and `shape`, and the phase-2
dispatch decision adds `APPLY`: the name of the store method that takes the
family's rows, or `None`. This test discovers the modules rather than listing
them, so a family lands with its declarations checked against the constants the
rest of the library reads — and against the store surface `APPLY` names.
"""

from __future__ import annotations

import importlib
import pkgutil
import typing

import pytest

from openphysics.sharing import families as families_package
from openphysics.sharing.families import (
    DirectoryFamily,
    FAMILY_NAMES,
    FileFamily,
    OPTIONAL_FAMILIES,
    RESEARCH_STATE_FAMILIES,
    SHAPE_BY_FAMILY,
    UnitFamily,
)
from openphysics.sharing.types import AnchorKind, ReferenceKind
from openphysics.store import OpenPhysicsStore


PROTOCOL_BY_SHAPE = {
    "unit": UnitFamily,
    "file": FileFamily,
    "directory": DirectoryFamily,
}


def _serializer_modules() -> list[tuple[str, object]]:
    """Every module under `sharing/families/` that declares a `FAMILY`."""
    found: list[tuple[str, object]] = []
    for info in pkgutil.iter_modules(families_package.__path__):
        module = importlib.import_module(
            f"{families_package.__name__}.{info.name}"
        )
        if getattr(module, "FAMILY", None) is not None:
            found.append((info.name, module))
    return sorted(found)


MODULES = _serializer_modules()


def test_at_least_one_serializer_module_has_landed() -> None:
    assert MODULES, "no module under sharing/families/ declares a FAMILY"


@pytest.mark.parametrize("module_name,module", MODULES, ids=[name for name, _ in MODULES])
def test_the_module_declares_its_own_family(module_name: str, module) -> None:
    family = module.FAMILY
    assert family.name == module_name, (
        "a serializer module is named for the family it carries"
    )
    assert family.name in FAMILY_NAMES


@pytest.mark.parametrize("module_name,module", MODULES, ids=[name for name, _ in MODULES])
def test_the_declared_shape_and_category_match_the_constants(
    module_name: str, module
) -> None:
    family = module.FAMILY
    assert family.shape == SHAPE_BY_FAMILY[module_name]
    expected = (
        "research_state" if module_name in RESEARCH_STATE_FAMILIES else "optional"
    )
    assert module_name in (
        RESEARCH_STATE_FAMILIES if expected == "research_state" else OPTIONAL_FAMILIES
    )
    assert family.category == expected


@pytest.mark.parametrize("module_name,module", MODULES, ids=[name for name, _ in MODULES])
def test_the_family_satisfies_its_shape_protocol(module_name: str, module) -> None:
    family = module.FAMILY
    assert isinstance(family, PROTOCOL_BY_SHAPE[family.shape])


@pytest.mark.parametrize("module_name,module", MODULES, ids=[name for name, _ in MODULES])
def test_the_apply_name_resolves_on_the_store(module_name: str, module) -> None:
    """`materialize` and `install` dispatch with `getattr(store, family.APPLY)`."""
    assert hasattr(module, "APPLY"), "every serializer module declares APPLY"
    apply = module.APPLY
    if apply is None:
        return
    assert apply.startswith("apply_shared_"), (
        f"{module_name}: a bulk helper is named apply_shared_<plural>"
    )
    assert hasattr(OpenPhysicsStore, apply), (
        f"{module_name}: APPLY names {apply!r}, which no store module defines"
    )


@pytest.mark.parametrize("module_name,module", MODULES, ids=[name for name, _ in MODULES])
def test_reference_classifications_are_the_three_kinds(
    module_name: str, module
) -> None:
    family = module.FAMILY
    if family.shape == "file":
        # A file family's path is its identity within its anchor, so it is live
        # by construction and carries no per-field table.
        return
    allowed = set(typing.get_args(ReferenceKind))
    unknown = {
        field: kind
        for field, kind in family.references.items()
        if kind not in allowed
    }
    assert unknown == {}, f"{module_name}: classifications outside ReferenceKind: {unknown}"


@pytest.mark.parametrize("module_name,module", MODULES, ids=[name for name, _ in MODULES])
def test_a_file_family_declares_a_real_anchor_kind(module_name: str, module) -> None:
    family = module.FAMILY
    if family.shape != "file":
        return
    allowed = set(typing.get_args(AnchorKind))
    # `anchor` is the contribution anchor and `anchors` every kind the family's
    # plans carry, which for `research_file` is three (program ruling R12).
    assert family.anchor in allowed
    assert family.anchors, f"{module_name}: a file family declares its anchors"
    for anchor in family.anchors:
        assert anchor in allowed
    assert family.anchor in family.anchors
