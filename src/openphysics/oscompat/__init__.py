"""Cross-platform OS compatibility helpers for OpenPhysics."""

from .apphome import (
    backend_home_from_interpreter,
    containment_env,
    default_backend_home,
    resolve_backend_home,
)
from .arch import (
    hardware_architecture,
    normalize_architecture,
    process_architecture,
    python_request,
)
from .dirs import StandardDirs
from .executables import (
    find_executable,
    is_executable,
    is_macos_developer_tool_shim,
    probe_executable_version,
    project_executable_path,
)
from .locks import FileLock, FileLockTimeout
from .process import MemoryWatchResult, MemoryWatchState, ProcessTreeController
from .profile import PlatformProfile, detect_platform_profile
from .security import enforce_owner_only_file, open_owner_only_file
from .user_paths import expand_user
from .venv import (
    project_venv_dir,
    project_venv_interpreter_path,
    resolve_project_venv_interpreter,
    resolve_uv,
)

__all__ = [
    "FileLock",
    "FileLockTimeout",
    "MemoryWatchResult",
    "MemoryWatchState",
    "PlatformProfile",
    "ProcessTreeController",
    "StandardDirs",
    "backend_home_from_interpreter",
    "containment_env",
    "default_backend_home",
    "detect_platform_profile",
    "expand_user",
    "find_executable",
    "enforce_owner_only_file",
    "hardware_architecture",
    "is_executable",
    "is_macos_developer_tool_shim",
    "normalize_architecture",
    "open_owner_only_file",
    "probe_executable_version",
    "project_executable_path",
    "process_architecture",
    "project_venv_dir",
    "project_venv_interpreter_path",
    "python_request",
    "resolve_backend_home",
    "resolve_project_venv_interpreter",
    "resolve_uv",
]
