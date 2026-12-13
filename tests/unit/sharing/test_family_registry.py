"""The family registry: assembly from serializer modules, and the apply order."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from openphysics.errors import NotFoundError, ValidationError
from openphysics.sharing import families
from openphysics.sharing.families import (
    APPLY_ORDER,
    FAMILY_NAMES,
    SETTINGS_FAMILIES,
    SHAPE_BY_FAMILY,
    _discover_families,
    family_for,
)

from fake_families import FakeDirectoryFamily, FakeFileFamily, FakeUnitFamily


def test_the_apply_order_is_every_family_exactly_once() -> None:
    assert sorted(APPLY_ORDER) == sorted(FAMILY_NAMES)
    assert len(set(APPLY_ORDER)) == len(APPLY_ORDER)


def test_the_apply_order_satisfies_the_foreign_keys_it_is_written_for() -> None:
    position = {name: index for index, name in enumerate(APPLY_ORDER)}
    # Each pair is a foreign key in the contract's bulk-helper order: the
    # referenced table's family lands first.
    for earlier, later in (
        ("goal", "node"),
        ("goal", "communication"),
        ("communication", "node"),
        ("node", "node_assessment"),
        ("node", "stage"),
        ("node", "node_annotation"),
        ("node", "node_provenance"),
        ("node_review_judgment", "flag_event"),
        ("attribution_session", "attribution_delegation"),
        ("cluster_graph", "cluster_node"),
        ("literature_entry", "restricted_literature_entry"),
    ):
        assert position[earlier] < position[later], f"{earlier} must precede {later}"


def test_the_bytes_only_families_come_after_every_family_carrying_rows() -> None:
    position = {name: index for index, name in enumerate(APPLY_ORDER)}
    last_row_family = max(
        position[name] for name in APPLY_ORDER if SHAPE_BY_FAMILY[name] == "unit"
    )
    # `imported_material` is the one directory family whose own fields are rows —
    # the wizard manifest keys of `project_state_values` — so it keeps its place
    # among them; every other file and directory family carries bytes only.
    bytes_only = [
        name
        for name in APPLY_ORDER
        if SHAPE_BY_FAMILY[name] != "unit" and name != "imported_material"
    ]
    assert min(position[name] for name in bytes_only) > last_row_family


def test_family_for_reads_the_registry(register_families: Any) -> None:
    registry = register_families(FakeUnitFamily(), FakeFileFamily())
    assert family_for("node") is registry["node"]
    assert family_for("research_file") is registry["research_file"]


def test_family_for_refuses_a_name_outside_the_closed_set() -> None:
    with pytest.raises(NotFoundError):
        family_for("sketchbook")


def test_family_for_refuses_a_family_no_module_declares(register_families: Any) -> None:
    register_families(FakeUnitFamily())
    with pytest.raises(NotFoundError):
        family_for("goal")


def test_the_registry_is_assembled_from_each_modules_family(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    modules = {
        "graph": SimpleNamespace(
            __name__="graph", FAMILY=FakeUnitFamily(APPLY="apply_shared_nodes")
        ),
        "files": SimpleNamespace(__name__="files", FAMILY=FakeFileFamily()),
        "helpers": SimpleNamespace(__name__="helpers"),
    }
    _install_fake_modules(monkeypatch, modules)

    discovered = _discover_families()
    assert list(discovered) == ["node", "research_file"]
    assert discovered["node"].APPLY == "apply_shared_nodes"


def test_the_registry_is_ordered_by_the_family_name_constants(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    modules = {
        "later": SimpleNamespace(
            __name__="later", FAMILY=FakeUnitFamily(name="cluster_node")
        ),
        "earlier": SimpleNamespace(__name__="earlier", FAMILY=FakeUnitFamily()),
    }
    _install_fake_modules(monkeypatch, modules)

    assert list(_discover_families()) == ["node", "cluster_node"]


def test_two_modules_claiming_one_family_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    modules = {
        "one": SimpleNamespace(__name__="one", FAMILY=FakeUnitFamily()),
        "two": SimpleNamespace(__name__="two", FAMILY=FakeUnitFamily()),
    }
    _install_fake_modules(monkeypatch, modules)

    with pytest.raises(ValidationError):
        _discover_families()


@pytest.mark.parametrize(
    "family",
    [
        pytest.param(FakeUnitFamily(name="sketchbook"), id="name-outside-the-set"),
        pytest.param(FakeUnitFamily(shape="file"), id="shape-disagrees"),
        pytest.param(FakeUnitFamily(category="optional"), id="category-disagrees"),
        pytest.param(FakeUnitFamily(APPLY=""), id="apply-is-empty"),
    ],
)
def test_a_serializer_whose_declarations_disagree_is_refused(
    monkeypatch: pytest.MonkeyPatch, family: Any
) -> None:
    _install_fake_modules(
        monkeypatch, {"one": SimpleNamespace(__name__="one", FAMILY=family)}
    )
    with pytest.raises(ValidationError):
        _discover_families()


def test_a_family_that_declares_no_apply_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Undeclared:
        name = "node"
        category = "research_state"
        shape = "unit"

    _install_fake_modules(
        monkeypatch, {"one": SimpleNamespace(__name__="one", FAMILY=Undeclared())}
    )
    with pytest.raises(ValidationError):
        _discover_families()


def test_the_registry_is_assembled_only_when_it_is_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    imported: list[str] = []

    def iter_modules(path: Any) -> Any:
        return iter(())

    def import_module(name: str) -> Any:
        imported.append(name)
        raise AssertionError("no module should be imported")

    monkeypatch.setattr(families, "pkgutil", SimpleNamespace(iter_modules=iter_modules))
    monkeypatch.setattr(
        families, "importlib", SimpleNamespace(import_module=import_module)
    )
    registry = families._FamilyRegistry()

    assert imported == []
    assert len(registry) == 0


def _install_fake_modules(
    monkeypatch: pytest.MonkeyPatch, modules: dict[str, Any]
) -> None:
    """Make package discovery see exactly ``modules``."""

    def iter_modules(path: Any) -> Any:
        return iter(
            SimpleNamespace(name=name, ispkg=False) for name in modules
        )

    def import_module(qualified: str) -> Any:
        return modules[qualified.rsplit(".", 1)[1]]

    monkeypatch.setattr(families, "pkgutil", SimpleNamespace(iter_modules=iter_modules))
    monkeypatch.setattr(
        families, "importlib", SimpleNamespace(import_module=import_module)
    )


def test_every_settings_family_is_a_unit_family_in_the_apply_order() -> None:
    for name in SETTINGS_FAMILIES:
        assert name in FAMILY_NAMES
        assert SHAPE_BY_FAMILY[name] == "unit"
        assert name in APPLY_ORDER


def test_a_settings_family_that_claims_a_store_helper_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    family = FakeUnitFamily(name="research_context", APPLY="apply_shared_contexts")
    _install_fake_modules(
        monkeypatch, {"one": SimpleNamespace(__name__="one", FAMILY=family)}
    )
    with pytest.raises(ValidationError):
        _discover_families()


def test_a_directory_family_may_carry_a_store_helper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    family = FakeDirectoryFamily(name="imported_material", APPLY="apply_shared_imports")
    _install_fake_modules(
        monkeypatch, {"one": SimpleNamespace(__name__="one", FAMILY=family)}
    )
    assert _discover_families()["imported_material"].APPLY == "apply_shared_imports"


def test_a_directory_family_carrying_a_helper_supplies_deserialize(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Rowless:
        name = "imported_material"
        category = "research_state"
        shape = "directory"
        references: dict[str, str] = {}
        APPLY = "apply_shared_imports"

        def plans(self, context: Any) -> tuple[Any, ...]:
            return ()

    _install_fake_modules(
        monkeypatch, {"one": SimpleNamespace(__name__="one", FAMILY=Rowless())}
    )
    with pytest.raises(ValidationError):
        _discover_families()


@pytest.mark.parametrize("hook", ["root_is_file", "file_root_object"])
def test_a_directory_family_answers_its_roots_shape(
    monkeypatch: pytest.MonkeyPatch, hook: str
) -> None:
    """Capture, materialization and install read a root's shape only from its
    family, so a directory family without either hook is refused."""

    class Shapeless(FakeDirectoryFamily):
        pass

    setattr(Shapeless, hook, None)
    _install_fake_modules(
        monkeypatch, {"one": SimpleNamespace(__name__="one", FAMILY=Shapeless())}
    )
    with pytest.raises(ValidationError, match=hook):
        _discover_families()


def test_a_file_family_declares_the_anchor_kinds_it_plans_under(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    family = FakeFileFamily(anchors=("project", "working_dir"))
    _install_fake_modules(
        monkeypatch, {"one": SimpleNamespace(__name__="one", FAMILY=family)}
    )
    assert _discover_families()["research_file"].anchors == ("project", "working_dir")


@pytest.mark.parametrize(
    "family",
    [
        pytest.param(FakeFileFamily(anchors=("sketchbook",)), id="unknown-anchor-kind"),
        pytest.param(
            FakeFileFamily(anchor="project", anchors=("paper_dir",)),
            id="contribution-anchor-outside-them",
        ),
    ],
)
def test_a_file_familys_anchor_declarations_must_agree(
    monkeypatch: pytest.MonkeyPatch, family: Any
) -> None:
    _install_fake_modules(
        monkeypatch, {"one": SimpleNamespace(__name__="one", FAMILY=family)}
    )
    with pytest.raises(ValidationError):
        _discover_families()


def test_a_file_family_that_answers_no_carries_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A checkpoint's file row is held to its family's `carries`, so a file
    family without it is refused where the registry is assembled, not at the
    first row a reader meets."""

    class Unbounded(FakeFileFamily):
        pass

    Unbounded.carries = None  # type: ignore[assignment]
    _install_fake_modules(
        monkeypatch, {"one": SimpleNamespace(__name__="one", FAMILY=Unbounded())}
    )
    with pytest.raises(ValidationError, match="carries"):
        _discover_families()


def test_a_file_family_that_declares_no_anchors_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Anchorless:
        name = "research_file"
        category = "research_state"
        shape = "file"
        anchor = "project"
        APPLY = None

        def plans(self, context: Any) -> tuple[Any, ...]:
            return ()

    _install_fake_modules(
        monkeypatch, {"one": SimpleNamespace(__name__="one", FAMILY=Anchorless())}
    )
    with pytest.raises(ValidationError):
        _discover_families()
