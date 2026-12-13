"""Standard user directory helpers."""

from __future__ import annotations

from pathlib import Path

from .profile import PlatformProfile


class StandardDirs:
    """Build application paths from a platform profile."""

    def __init__(self, profile: PlatformProfile) -> None:
        self.profile = profile

    def app_config_dir(self, app_name: str) -> Path:
        return self.profile.config_root / app_name

    def app_data_dir(self, app_name: str) -> Path:
        return self.profile.data_root / app_name

    def app_cache_dir(self, app_name: str) -> Path:
        return self.profile.cache_root / app_name

    def app_runtime_dir(self, app_name: str) -> Path | None:
        if self.profile.runtime_root is None:
            return None
        return self.profile.runtime_root / app_name

