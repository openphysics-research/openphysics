"""Published-unit-family contract: the family name constants are a closed set.

The sharing contract fixes the families, and the data-model contract carries one
field list per family. The registry's constants are what code reads, so they must
be internally exact: one entry per family in every table, no duplicate, no name
outside the naming rule, and every optional family gated on a real scope key.

The set-equality between these constants and the data-model contract's family
headings is asserted by the private doc-consistency suite, which can read that
contract.
"""

from __future__ import annotations

import re
import typing

from openphysics.sharing import (
    SHARING_FORMAT_VERSION,
)
from openphysics.sharing.families import (
    CONTRIBUTION_UNIT_FAMILIES,
    FAMILY_NAMES,
    OPTIONAL_FAMILIES,
    RESEARCH_STATE_FAMILIES,
    SCOPE_KEY_BY_FAMILY,
    SHAPE_BY_FAMILY,
)
from openphysics.sharing.types import FamilyShape, ScopeKey


FAMILY_NAME = re.compile(r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$")


def test_family_names_are_the_two_categories_concatenated() -> None:
    assert FAMILY_NAMES == RESEARCH_STATE_FAMILIES + OPTIONAL_FAMILIES


def test_no_family_name_repeats() -> None:
    assert len(set(FAMILY_NAMES)) == len(FAMILY_NAMES)
    assert not set(RESEARCH_STATE_FAMILIES) & set(OPTIONAL_FAMILIES)


def test_every_family_name_follows_the_naming_rule() -> None:
    offenders = [name for name in FAMILY_NAMES if not FAMILY_NAME.match(name)]
    assert offenders == [], f"family names must be lower_snake_case: {offenders}"


def test_every_family_declares_exactly_one_shape() -> None:
    assert set(SHAPE_BY_FAMILY) == set(FAMILY_NAMES)
    allowed = set(typing.get_args(FamilyShape))
    unknown = {
        name: shape for name, shape in SHAPE_BY_FAMILY.items() if shape not in allowed
    }
    assert unknown == {}, f"shapes outside FamilyShape: {unknown}"


def test_scope_keys_cover_exactly_the_optional_families() -> None:
    assert set(SCOPE_KEY_BY_FAMILY) == set(OPTIONAL_FAMILIES)
    allowed = set(typing.get_args(ScopeKey))
    unknown = {
        name: key for name, key in SCOPE_KEY_BY_FAMILY.items() if key not in allowed
    }
    assert unknown == {}, f"scope keys outside ScopeKey: {unknown}"


def test_every_scope_key_is_claimed_by_a_family() -> None:
    claimed = set(SCOPE_KEY_BY_FAMILY.values())
    assert claimed == set(typing.get_args(ScopeKey))


def test_contribution_unit_families_are_families() -> None:
    unknown = sorted(set(CONTRIBUTION_UNIT_FAMILIES) - set(FAMILY_NAMES))
    assert unknown == [], f"contribution units outside the family set: {unknown}"
    assert len(set(CONTRIBUTION_UNIT_FAMILIES)) == len(CONTRIBUTION_UNIT_FAMILIES)


def test_the_format_version_is_the_first() -> None:
    """The format is at version 1."""
    assert SHARING_FORMAT_VERSION == 1
