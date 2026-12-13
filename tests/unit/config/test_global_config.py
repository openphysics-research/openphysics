"""User-global config store path resolution + IO (dep #86)."""

from openphysics.global_config import (
    GLOBAL_CONFIG_DIRNAME,
    GLOBAL_CONFIG_FILENAME,
    global_config_path,
    load_global_config,
    save_global_config,
)
from openphysics.oscompat.profile import detect_platform_profile


def test_path_under_injected_profile_config_root(tmp_path):
    profile = detect_platform_profile(
        env={"XDG_CONFIG_HOME": str(tmp_path)}, home=tmp_path, system="Linux"
    )
    assert global_config_path(profile) == (
        tmp_path / GLOBAL_CONFIG_DIRNAME / GLOBAL_CONFIG_FILENAME
    )


def test_path_platform_specific_roots(tmp_path):
    linux = detect_platform_profile(env={}, home=tmp_path, system="Linux")
    assert global_config_path(linux) == tmp_path / ".config" / "openphysics" / "config.json"

    mac = detect_platform_profile(env={}, home=tmp_path, system="Darwin")
    assert global_config_path(mac) == (
        tmp_path / "Library" / "Application Support" / "openphysics" / "config.json"
    )

    appdata = tmp_path / "AppData" / "Roaming"
    win = detect_platform_profile(env={"APPDATA": str(appdata)}, home=tmp_path, system="Windows")
    assert global_config_path(win) == appdata / "openphysics" / "config.json"


def test_load_missing_is_empty(tmp_path):
    assert load_global_config(tmp_path / "nope.json") == {}


def test_save_then_load_round_trip(tmp_path):
    target = tmp_path / "openphysics" / "config.json"
    save_global_config({"workflow": {"max_rounds": 10}}, target)
    assert load_global_config(target) == {"workflow": {"max_rounds": 10}}


def test_load_corrupt_is_empty(tmp_path):
    target = tmp_path / "config.json"
    target.write_text("{not json", encoding="utf-8")
    assert load_global_config(target) == {}


def test_load_non_object_is_empty(tmp_path):
    target = tmp_path / "config.json"
    target.write_text("[1, 2, 3]", encoding="utf-8")
    assert load_global_config(target) == {}


def test_save_dedupes_identical_bytes(tmp_path):
    target = tmp_path / "config.json"
    save_global_config({"a": 1}, target)
    mtime = target.stat().st_mtime_ns
    save_global_config({"a": 1}, target)  # identical bytes -> no rewrite
    assert target.stat().st_mtime_ns == mtime
