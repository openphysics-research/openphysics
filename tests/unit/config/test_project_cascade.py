"""ProjectPaths resolves the 3-layer config cascade and stores project overrides
sparse (dep #86 wiring). The user-global layer is redirected to a scratch file by
the autouse ``_isolate_global_config`` fixture in tests/conftest.py."""

import json
import os

import pytest

import openphysics.project as project_module
from openphysics.global_config import save_global_config
from openphysics.project import (
    DEFAULT_CONFIG,
    ProjectPaths,
    invalidate_config_layer_cache,
)


def _set_max_rounds(value):
    def _update(config):
        config["workflow"]["max_rounds"] = value
        return config

    return _update


def _set_curator_threshold(value):
    def _update(config):
        config["curator"]["poke_when_approved_prenodes_exceeds"] = value
        return config

    return _update


def test_project_override_stored_sparse(project_paths):
    project_paths.ensure_dirs()
    project_paths.update_config(_set_max_rounds(9))
    raw = json.loads(project_paths.config_path.read_text(encoding="utf-8"))
    # only the deviation is persisted, not the whole expanded config
    assert raw == {"workflow": {"max_rounds": 9}}


def test_fresh_project_writes_empty_overrides(project_paths):
    project_paths.ensure_dirs()
    # saving the full effective config (no real change) yields an empty override set
    project_paths.save_config(project_paths.load_config())
    raw = json.loads(project_paths.config_path.read_text(encoding="utf-8"))
    assert raw == {}


def test_user_global_shows_through_untouched_project(project_paths):
    save_global_config({"workflow": {"max_rounds": 12}})
    cfg = project_paths.load_config()
    # a project that overrode nothing inherits the user-global value
    assert cfg["workflow"]["max_rounds"] == 12
    # an unrelated key still resolves to the install default
    assert cfg["workflow"]["verdict_threshold"] == DEFAULT_CONFIG["workflow"]["verdict_threshold"]


def test_project_overrides_user_global(project_paths):
    project_paths.ensure_dirs()
    save_global_config({"workflow": {"max_rounds": 12}})
    project_paths.update_config(_set_max_rounds(3))
    assert project_paths.load_config()["workflow"]["max_rounds"] == 3
    # stored sparse as a deviation from (install-default + user-global)
    raw = json.loads(project_paths.config_path.read_text(encoding="utf-8"))
    assert raw == {"workflow": {"max_rounds": 3}}


def test_no_global_resolution_is_unchanged(project_paths):
    project_paths.ensure_dirs()
    project_paths.update_config(_set_curator_threshold(99))
    cfg = project_paths.load_config()
    assert cfg["curator"]["poke_when_approved_prenodes_exceeds"] == 99
    # with no user-global layer, everything else equals the install defaults
    assert cfg["workflow"] == DEFAULT_CONFIG["workflow"]
    assert cfg["capabilities"] == DEFAULT_CONFIG["capabilities"]


def test_settings_with_provenance(project_paths):
    project_paths.ensure_dirs()
    save_global_config({"workflow": {"max_rounds": 12}})
    project_paths.update_config(_set_curator_threshold(99))
    payload = project_paths.settings_with_provenance()

    assert payload["effective"]["workflow"]["max_rounds"] == 12
    assert payload["effective"]["curator"]["poke_when_approved_prenodes_exceeds"] == 99

    assert payload["provenance"]["workflow.max_rounds"] == "user"
    assert payload["provenance"]["curator.poke_when_approved_prenodes_exceeds"] == "project"
    assert payload["provenance"]["workflow.verdict_threshold"] == "default"

    assert payload["layers"]["user"] == {"workflow": {"max_rounds": 12}}
    assert payload["layers"]["project"] == {"curator": {"poke_when_approved_prenodes_exceeds": 99}}


# The parsed project override layer is cached against the config file's
# (mtime_ns, size). The merge on top still runs per call, so a caller keeps
# getting a structure it owns and may edit.


def test_repeated_reads_parse_the_override_file_once(project_paths, monkeypatch):
    project_paths.ensure_dirs()
    project_paths.update_config(_set_max_rounds(9))
    invalidate_config_layer_cache()

    reads = []
    original = ProjectPaths._read_project_overrides

    def _counting(self, path=None):
        reads.append(1)
        return original(self, path)

    monkeypatch.setattr(ProjectPaths, "_read_project_overrides", _counting)

    for _ in range(5):
        assert project_paths.load_config()["workflow"]["max_rounds"] == 9
    assert len(reads) == 1


def test_each_read_returns_a_structure_the_caller_owns(project_paths):
    project_paths.ensure_dirs()
    project_paths.update_config(_set_max_rounds(9))

    first = project_paths.load_config()
    first["workflow"]["max_rounds"] = 1
    first["workflow"]["injected"] = True

    second = project_paths.load_config()
    assert second["workflow"]["max_rounds"] == 9
    assert "injected" not in second["workflow"]


def test_an_external_edit_is_picked_up(project_paths):
    project_paths.ensure_dirs()
    project_paths.update_config(_set_max_rounds(9))
    assert project_paths.load_config()["workflow"]["max_rounds"] == 9

    project_paths.config_path.write_text(
        json.dumps({"workflow": {"max_rounds": 5}}), encoding="utf-8"
    )
    stamp = project_paths.config_path.stat().st_mtime + 5.0
    os.utime(project_paths.config_path, (stamp, stamp))

    assert project_paths.load_config()["workflow"]["max_rounds"] == 5


def test_a_write_invalidates_even_when_the_stamp_cannot_move(
    project_paths, monkeypatch
):
    """Two writes can land inside one filesystem timestamp granule at the same
    size, so the writer drops the cache instead of trusting the stamp."""
    project_paths.ensure_dirs()
    project_paths.update_config(_set_max_rounds(9))
    assert project_paths.load_config()["workflow"]["max_rounds"] == 9

    monkeypatch.setattr(project_module, "_file_stamp", lambda path: ("frozen",))

    project_paths.update_config(_set_max_rounds(4))
    assert project_paths.load_config()["workflow"]["max_rounds"] == 4


def test_a_replaced_config_invalidates_its_cache_even_when_parent_sync_fails(
    project_paths, monkeypatch,
):
    import errno
    from openphysics import project

    project.invalidate_config_layer_cache()
    monkeypatch.setattr(project, "_file_stamp", lambda path: ("frozen", 7))
    config = project_paths.load_config()

    def failed_sync(paths):
        raise OSError(errno.EIO, "transient parent sync")

    monkeypatch.setattr(project.ProjectPaths, "_fsync_config_parent", failed_sync)
    with pytest.raises(OSError, match="transient parent sync"):
        project_paths.save_config({**config, "research_question": "replaced bytes"})
    assert project_paths.load_config()["research_question"] == "replaced bytes"


def test_an_identical_config_write_syncs_a_writable_handle(project_paths, monkeypatch):
    import stat

    config = project_paths.load_config()
    project_paths.save_config(config)
    synced = []
    real_sync = os.fsync

    def sync(descriptor):
        if stat.S_ISREG(os.fstat(descriptor).st_mode):
            # Windows FlushFileBuffers requires a writable handle. This also
            # rejects a read-only descriptor on Unix without changing bytes.
            assert os.write(descriptor, b"") == 0
            synced.append(descriptor)
        real_sync(descriptor)

    monkeypatch.setattr(os, "fsync", sync)
    project_paths.save_config(config)
    assert len(synced) == 1
