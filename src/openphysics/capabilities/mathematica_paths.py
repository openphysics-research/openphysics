"""Mathematica executable and candidate user-library locators."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping

from openphysics.oscompat import (
    PlatformProfile,
    detect_platform_profile,
    expand_user,
    find_executable,
)


_VERSION_DIRECTORY = re.compile(r"^\d+(?:\.\d+)*$")
_PRODUCT_NAMES = {
    "mathematica": "Mathematica",
    "wolfram": "Wolfram",
    "wolfram engine": "Wolfram Engine",
    # Linux packages use ``WolframEngine`` while Windows/macOS commonly spell
    # the product with a space.  Both are standard product-root labels.
    "wolframengine": "Wolfram Engine",
}


@dataclass(frozen=True, slots=True)
class WolframKernelCandidate:
    """A Wolfram kernel found in a standard local installation layout.

    ``version_text`` preserves the version directory or app-bundle label exactly
    as it appeared on disk.  ``version`` is its normalized numeric form, used
    only for deterministic ordering.  Both are ``None`` when an otherwise
    recognizable product root carries no reliable version in its path.
    """

    path: Path
    product: str
    version_text: str | None
    version: tuple[int, ...] | None


def discover_wolfram_kernel_candidates(
    *,
    profile: PlatformProfile | None = None,
    env: Mapping[str, str] | None = None,
    roots: Iterable[str | Path] | None = None,
    existing_only: bool = False,
) -> list[WolframKernelCandidate]:
    """Discover WolframKernel binaries in standard local installation layouts.

    The function never consults project configuration, resolves a ``wolframscript``
    launcher, or searches ``PATH``.  It therefore cannot override an explicit
    user route.  It only reads known installation directories and returns paths;
    it does not execute a kernel or alter the environment.

    When omitted, ``roots`` is derived from the supplied platform profile and
    environment: vendor directories below Program Files on Windows, application
    directories on macOS, and the usual ``/usr/local``/``/opt``/user-local roots
    on Linux.  ``WOLFRAM_INSTALLATION_DIRECTORY``, ``MATHEMATICA_HOME``, and
    ``WOLFRAM_HOME`` are treated as install roots too.  ``WOLFRAM_BASE`` is
    deliberately excluded: it selects Wolfram's base-data directory rather than
    a product installation.
    Supplying ``roots`` replaces those defaults, which keeps tests and callers
    deterministic.  Each supplied root may be either a vendor root containing
    product/version directories (for example ``.../Wolfram``) or a product or
    product-version root (for example ``.../Mathematica`` or
    ``.../Mathematica/15.0``).

    On Linux, ``wolframscript -local`` requires the native kernel below
    ``SystemFiles/Kernel/Binaries/<SystemID>/WolframKernel``; the similarly
    named ``Executables/WolframKernel`` is a wrapper and is deliberately never
    returned.  Discovery reads only the immediate conventional ``<SystemID>``
    children of that Binaries directory — no broad filesystem walk.  Other
    platforms retain their normal direct-kernel locations.

    ``existing_only=True`` filters to files currently present on disk, which is
    useful for real availability checks and isolated filesystem tests.  Paths
    are canonicalized and deduplicated, using the profile's case-sensitivity
    semantics, then ordered by newest parseable product version first and
    canonical path as a stable tiebreaker.
    """

    detected = profile or detect_platform_profile(env=env)
    environment = os.environ if env is None else env
    source_roots = (
        _default_wolfram_install_roots(detected, environment)
        if roots is None
        else roots
    )

    candidates: list[WolframKernelCandidate] = []
    seen: set[str] = set()
    for root in source_roots:
        try:
            root_path = expand_user(root)
        except TypeError:
            continue
        for installation_root, product, version_text, version in _installation_roots(
            root_path, detected
        ):
            for kernel in _kernel_paths(installation_root, detected):
                if existing_only and not os.path.isfile(kernel):
                    continue
                canonical = _canonical_path(kernel)
                key = _path_key(canonical, detected)
                if key in seen:
                    continue
                seen.add(key)
                candidates.append(
                    WolframKernelCandidate(
                        path=canonical,
                        product=product,
                        version_text=version_text,
                        version=version,
                    )
                )

    return sorted(
        candidates, key=lambda candidate: _candidate_sort_key(candidate, detected)
    )


def _default_wolfram_install_roots(
    profile: PlatformProfile, env: Mapping[str, str]
) -> list[Path]:
    """Return only well-known vendor roots; no broad filesystem walk is used."""

    roots: list[Path] = []
    if profile.os_name == "windows":
        for key in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
            if value := env.get(key):
                roots.append(expand_user(value) / "Wolfram Research")
        # Per-user Windows installs conventionally live under LocalAppData.
        roots.append(profile.data_root / "Wolfram Research")
    elif profile.os_name == "macos":
        roots.extend((Path("/Applications"), profile.home / "Applications"))
    else:
        roots.extend(
            (
                Path("/usr/local/Wolfram"),
                Path("/opt/Wolfram"),
                profile.home / ".local" / "Wolfram",
            )
        )

    for key in (
        "WOLFRAM_INSTALLATION_DIRECTORY",
        "MATHEMATICA_HOME",
        "WOLFRAM_HOME",
    ):
        if value := env.get(key):
            roots.append(expand_user(value))
    return roots


def _installation_roots(
    root: Path, profile: PlatformProfile
) -> list[tuple[Path, str, str | None, tuple[int, ...] | None]]:
    """Expand one vendor/product root into product-version installation roots."""

    installations: list[tuple[Path, str, str | None, tuple[int, ...] | None]] = []
    direct = _installation_identity(root)
    if direct is not None:
        installations.append((root, *direct))

    # A product root such as ``.../Mathematica`` can itself contain a kernel
    # (with no path-encoded version), or conventional version directories.
    product = _product_name(root.name)
    if product is not None:
        installations.extend(_versioned_children(root, product, profile))

    # A vendor root such as ``.../Wolfram`` contains product roots, each of
    # which can either be a direct install or contain side-by-side versions.
    for child in _children(root, profile):
        child_identity = _installation_identity(child)
        if child_identity is not None:
            installations.append((child, *child_identity))
        child_product = _product_name(child.name)
        if child_product is None:
            continue
        if child_identity is None:
            installations.append((child, child_product, None, None))
        installations.extend(_versioned_children(child, child_product, profile))

    return installations


def _versioned_children(
    product_root: Path, product: str, profile: PlatformProfile
) -> list[tuple[Path, str, str, tuple[int, ...]]]:
    installations: list[tuple[Path, str, str, tuple[int, ...]]] = []
    for child in _children(product_root, profile):
        parsed = _parse_version(
            child.stem if child.suffix.casefold() == ".app" else child.name
        )
        if parsed is None:
            continue
        version_text, version = parsed
        installations.append((child, product, version_text, version))
    return installations


def _installation_identity(
    root: Path,
) -> tuple[str, str | None, tuple[int, ...] | None] | None:
    """Infer product/version solely from a conventional path component."""

    label = root.stem if root.suffix.casefold() == ".app" else root.name
    direct_product, direct_version = _product_and_version(label)
    if direct_product is not None:
        if direct_version is None:
            return direct_product, None, None
        version_text, version = direct_version
        return direct_product, version_text, version

    parsed = _parse_version(label)
    parent_product = _product_name(root.parent.name)
    if parsed is not None and parent_product is not None:
        version_text, version = parsed
        return parent_product, version_text, version
    return None


def _product_and_version(
    label: str,
) -> tuple[str | None, tuple[str, tuple[int, ...]] | None]:
    normalized = label.strip()
    for name, product in _PRODUCT_NAMES.items():
        if normalized.casefold() == name:
            return product, None
        prefix = f"{name} "
        if normalized.casefold().startswith(prefix):
            parsed = _parse_version(normalized[len(prefix) :])
            if parsed is not None:
                return product, parsed
    return None, None


def _product_name(label: str) -> str | None:
    path = Path(label)
    bare = path.stem if path.suffix.casefold() == ".app" else label
    return _PRODUCT_NAMES.get(bare.strip().casefold())


def _parse_version(value: str) -> tuple[str, tuple[int, ...]] | None:
    if not _VERSION_DIRECTORY.fullmatch(value):
        return None
    return value, tuple(int(part) for part in value.split("."))


def _kernel_paths(
    installation_root: Path, profile: PlatformProfile
) -> tuple[Path, ...]:
    if profile.os_name == "windows":
        return (_case_aware_child(installation_root, "WolframKernel.exe", profile),)
    if profile.os_name == "macos":
        return (
            _case_aware_child(
                _case_aware_child(
                    _case_aware_child(installation_root, "Contents", profile),
                    "MacOS",
                    profile,
                ),
                "WolframKernel",
                profile,
            ),
        )
    # ``Executables/WolframKernel`` is a POSIX convenience wrapper.  It cannot
    # serve as the operand of ``wolframscript -local``; use the actual native
    # executable inside the bounded set of conventional SystemID directories.
    binaries = _case_aware_child(
        _case_aware_child(
            _case_aware_child(installation_root, "SystemFiles", profile),
            "Kernel",
            profile,
        ),
        "Binaries",
        profile,
    )
    return tuple(
        _case_aware_child(system_id_dir, "WolframKernel", profile)
        for system_id_dir in _children(binaries, profile)
        if os.path.isdir(system_id_dir)
    )


def _case_aware_child(parent: Path, name: str, profile: PlatformProfile) -> Path:
    """Return a real case-insensitive child when the injected profile permits it."""

    expected = name.casefold()
    if not profile.case_sensitive_paths:
        for child in _children(parent, profile):
            if child.name.casefold() == expected:
                return child
    return parent / name


def _children(path: Path, profile: PlatformProfile) -> list[Path]:
    try:
        children = list(path.iterdir())
    except OSError:
        return []
    if profile.case_sensitive_paths:
        return sorted(children, key=lambda child: child.name)
    return sorted(children, key=lambda child: (child.name.casefold(), child.name))


def _canonical_path(path: Path) -> Path:
    try:
        return Path(os.path.realpath(path))
    except OSError:
        return path.absolute()


def _path_key(path: Path, profile: PlatformProfile) -> str:
    value = str(path)
    return value if profile.case_sensitive_paths else value.casefold()


def _candidate_sort_key(
    candidate: WolframKernelCandidate, profile: PlatformProfile
) -> tuple[int, tuple[int, ...], str]:
    # Padding makes 15, 15.0, and 15.0.0 sort as the same product release;
    # canonical path then decides deterministically between those spellings.
    version = candidate.version or ()
    inverse_version = tuple(-part for part in (*version, *([0] * (8 - len(version)))))
    return (
        0 if candidate.version is not None else 1,
        inverse_version,
        _path_key(candidate.path, profile),
    )


#: The environment overrides the lookup reads, in its order; the first that is
#: set is the only one it reads.
WOLFRAMSCRIPT_ENV_VARS = ("WOLFRAMSCRIPT_PATH", "WOLFRAMSCRIPT")


def resolve_wolframscript_path(
    config_path: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Resolve wolframscript without trusting provider-specific defaults."""

    if config_path:
        return find_executable("wolframscript", explicit_path=config_path)

    environment = os.environ if env is None else env
    for env_var in WOLFRAMSCRIPT_ENV_VARS:
        if environment.get(env_var):
            return find_executable("wolframscript", env_var=env_var, env=environment)
    return find_executable("wolframscript", env=environment)


def candidate_wolfram_user_library_dirs(
    *,
    profile: PlatformProfile | None = None,
    existing_only: bool = False,
) -> list[Path]:
    """Return candidate Wolfram user-library roots.

    These are suggestions only. OpenPhysics does not trust or preload them unless the
    project config explicitly lists them as trusted library roots.
    """

    detected = profile or detect_platform_profile()
    home = detected.home
    if detected.os_name == "windows":
        candidates = [
            detected.data_root / "Wolfram" / "Applications",
            detected.config_root / "Mathematica" / "Applications",
        ]
    elif detected.os_name == "macos":
        candidates = [
            home / "Library" / "Wolfram" / "Applications",
            home / "Library" / "Mathematica" / "Applications",
        ]
    else:
        candidates = [
            home / ".Wolfram" / "Applications",
            home / ".Mathematica" / "Applications",
        ]

    deduped: list[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        candidate = expand_user(candidate)
        key = str(candidate)
        if key in seen:
            continue
        if existing_only and not os.path.isdir(candidate):
            continue
        seen.add(key)
        deduped.append(candidate)
    return deduped
