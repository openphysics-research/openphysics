"""Platform profile detection for real OS seams."""

from __future__ import annotations

import os
import platform as platform_module
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Mapping

from .user_paths import absolute_env_path, account_home, expand_user

OSName = Literal["windows", "macos", "linux", "unknown"]


@dataclass(frozen=True, slots=True)
class PlatformProfile:
    """Detected user-level platform roots."""

    os_name: OSName
    home: Path
    config_root: Path
    data_root: Path
    cache_root: Path
    runtime_root: Path | None
    case_sensitive_paths: bool


def detect_platform_profile(
    env: Mapping[str, str] | None = None,
    home: str | Path | None = None,
    *,
    system: str | None = None,
) -> PlatformProfile:
    """Detect platform-specific standard directory roots.

    `env`, `home`, and `system` are injectable so callers can test every supported
    platform without mutating the host process environment.
    """

    environment = os.environ if env is None else env
    os_name = _normalize_system(system or platform_module.system())
    home_path = _home_path(environment, home=home, os_name=os_name)

    def env_path(key: str) -> Path | None:
        return absolute_env_path(environment.get(key), windows=os_name == "windows", home=home_path)

    if os_name == "windows":
        roaming = env_path("APPDATA")
        config_root = roaming or home_path / "AppData" / "Roaming"
        local_app_data = env_path("LOCALAPPDATA")
        data_root = local_app_data or config_root
        cache_root = local_app_data or data_root
        return PlatformProfile(
            os_name=os_name,
            home=home_path,
            config_root=config_root,
            data_root=data_root,
            cache_root=cache_root,
            runtime_root=None,
            case_sensitive_paths=False,
        )

    if os_name == "macos":
        application_support = home_path / "Library" / "Application Support"
        return PlatformProfile(
            os_name=os_name,
            home=home_path,
            config_root=application_support,
            data_root=application_support,
            cache_root=home_path / "Library" / "Caches",
            runtime_root=None,
            case_sensitive_paths=False,
        )

    config_root = env_path("XDG_CONFIG_HOME")
    data_root = env_path("XDG_DATA_HOME")
    cache_root = env_path("XDG_CACHE_HOME")
    return PlatformProfile(
        os_name=os_name,
        home=home_path,
        config_root=config_root or home_path / ".config",
        data_root=data_root or home_path / ".local" / "share",
        cache_root=cache_root or home_path / ".cache",
        runtime_root=env_path("XDG_RUNTIME_DIR"),
        case_sensitive_paths=True,
    )


def _normalize_system(system: str) -> OSName:
    if system == "Windows":
        return "windows"
    if system == "Darwin":
        return "macos"
    if system == "Linux":
        return "linux"
    return "unknown"


def _home_path(
    env: Mapping[str, str],
    *,
    home: str | Path | None,
    os_name: OSName,
) -> Path:
    windows = os_name == "windows"
    if home is not None:
        return absolute_env_path(os.fspath(home), windows=windows) or expand_user(home)
    if windows:
        user_profile = absolute_env_path(env.get("USERPROFILE"), windows=True)
        if user_profile is not None:
            return user_profile
    return absolute_env_path(env.get("HOME"), windows=windows) or account_home()
