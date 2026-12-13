"""Cascade primitives for the 3-layer settings model (dep #86)."""

from openphysics.config_cascade import (
    config_provenance,
    deep_diff,
    deep_merge_layers,
    iter_leaf_paths,
    resolve_with_provenance,
)


def test_deep_merge_layers_later_layers_win_and_nest():
    default = {"a": 1, "nested": {"x": 1, "y": 2}, "list": [1, 2]}
    user = {"nested": {"y": 20}, "list": [9]}
    project = {"a": 3}
    assert deep_merge_layers(default, user, project) == {
        "a": 3,
        "nested": {"x": 1, "y": 20},
        "list": [9],
    }


def test_deep_merge_layers_result_does_not_alias_sources():
    default = {"list": [1, 2], "nested": {"x": 1}}
    merged = deep_merge_layers(default)
    merged["list"].append(3)
    merged["nested"]["x"] = 99
    assert default == {"list": [1, 2], "nested": {"x": 1}}


def test_deep_merge_layers_ignores_empty_layers():
    assert deep_merge_layers({"a": 1}, {}, None) == {"a": 1}


def test_deep_diff_keeps_only_deviations():
    base = {"a": 1, "b": 2, "nested": {"x": 1, "y": 2}}
    full = {"a": 1, "b": 5, "nested": {"x": 1, "y": 9}, "extra": 7}
    assert deep_diff(full, base) == {"b": 5, "nested": {"y": 9}, "extra": 7}


def test_deep_diff_empty_when_identical():
    base = {"a": 1, "nested": {"x": [1, 2]}}
    assert deep_diff(base, base) == {}


def test_merge_is_inverse_of_diff():
    base = {"a": 1, "nested": {"x": 1, "y": 2}, "list": [1]}
    full = {"a": 1, "nested": {"x": 1, "y": 8}, "list": [1, 2]}
    assert deep_merge_layers(base, deep_diff(full, base)) == full


def test_iter_leaf_paths_dotted():
    cfg = {"a": 1, "nested": {"x": 1, "deep": {"z": 2}}, "list": [1]}
    assert set(iter_leaf_paths(cfg)) == {"a", "nested.x", "nested.deep.z", "list"}


def test_provenance_attributes_topmost_scope():
    default = {"a": 1, "b": 2, "nested": {"x": 1, "y": 2}}
    user = {"b": 20, "nested": {"x": 10}}  # sparse
    project = {"nested": {"y": 200}}  # sparse
    assert config_provenance(default, user, project) == {
        "a": "default",
        "b": "user",
        "nested.x": "user",
        "nested.y": "project",
    }


def test_user_global_shows_through_when_project_untouched():
    # the cascade's whole point: a user-global value reaches a project that has
    # not overridden the key (sparse storage is what makes this hold).
    default = {"workflow": {"max_rounds": 4}}
    user = {"workflow": {"max_rounds": 10}}
    project: dict = {}
    assert deep_merge_layers(default, user, project)["workflow"]["max_rounds"] == 10
    assert config_provenance(default, user, project)["workflow.max_rounds"] == "user"


def test_project_overrides_user():
    default = {"workflow": {"max_rounds": 4}}
    user = {"workflow": {"max_rounds": 10}}
    project = {"workflow": {"max_rounds": 7}}
    assert deep_merge_layers(default, user, project)["workflow"]["max_rounds"] == 7
    assert config_provenance(default, user, project)["workflow.max_rounds"] == "project"


def test_resolve_with_provenance_no_overrides_equals_default():
    default = {"a": 1, "nested": {"x": 1}}
    payload = resolve_with_provenance(default, {}, {})
    assert payload["effective"] == default
    assert payload["layers"] == {"default": default, "user": {}, "project": {}}
    assert set(payload["provenance"].values()) == {"default"}


def test_resolve_with_provenance_does_not_alias_inputs():
    default = {"a": 1}
    payload = resolve_with_provenance(default, {"a": 2}, {})
    assert payload["effective"] == {"a": 2}
    assert payload["provenance"] == {"a": "user"}
    payload["layers"]["default"]["a"] = 99
    assert default == {"a": 1}
