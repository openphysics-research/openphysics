"""Packaging contract for the authored resource trees.

Per the distribution contract (distribution.md): the authored trees live inside
the package at ``src/openphysics/skill-source/`` (carrying ``schemas/``) and
``src/openphysics/templates/``, directly tracked and declared as wheel package
data. Nothing is staged — what is in the tree is what ships.
"""

from __future__ import annotations

import io
import json
import re
import tarfile
import tomllib
import zipfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_ROOT = REPO_ROOT / "src" / "openphysics"

#: Every top-level tree the wheel is allowed to carry as package data, and the
#: relative path under it that proves the tree actually rode along.
AUTHORED_TREES = {
    "skill-source": "roles/assistant.md",
    "templates": "paper-skeleton/main.tex",
    "vendored_texmf": "tex/latex/jheppub.sty",
}

#: Trees whose contents carry no dotfiles, so only the `**/*` glob is required.
_NO_DOTFILES = {"vendored_texmf"}

#: Package data that is not an authored tree. The OpenCode adapter registers
#: the plugin of the installed major with OpenCode by absolute path out of the
#: installed package — the OpenCode 1 shim file `plugin.ts`
#: (`providers/opencode/hooks_settings.packaged_shim_path`) or the OpenCode 2
#: plugin directory `v2/` (`providers/opencode/v2/hooks_settings.
#: packaged_plugin_dir`); both import `common.ts`. A wheel without any of these
#: files is a harness whose hooks silently never fire.
SHIM_PATTERN = "hooks/_shim/**/*"
SHIM_FILES = (
    "hooks/_shim/opencode/plugin.ts",
    "hooks/_shim/opencode/common.ts",
    "hooks/_shim/opencode/v2/server.ts",
    "hooks/_shim/opencode/v2/types.ts",
)
SHIM_WHEEL_PATHS = tuple(f"openphysics/{relative}" for relative in SHIM_FILES)

#: The OpenCode 2 implementation package beside the plugin files: the
#: registered OpenCode adapter imports it when the installed OpenCode is 2.x, so
#: a wheel without it renders nothing for an OpenCode 2 user.
OPENCODE_V2_MODULES = tuple(
    f"providers/opencode/v2/{name}.py"
    for name in (
        "__init__", "adapter", "config", "hooks_settings", "readiness", "render", "transcripts"
    )
)
OPENCODE_V2_WHEEL_PATHS = tuple(f"openphysics/{relative}" for relative in OPENCODE_V2_MODULES)

# These two files are the pinned Node execution host and its Wasm worker. The
# runtime broker copies both into its private host directory before starting;
# the module and binary it loads are explicitly selected runtime inputs.
LAYOUT_RUNTIME_PATTERN = "layout/runtime/*.cjs"
LAYOUT_RUNTIME_FILES = {"broker.cjs", "worker.cjs"}

#: Every file the vendored TeX tree ships, relative to it. A `**/*` glob is
#: easy to believe and hard to verify, and a file that does not ride along is a
#: paper that does not compile on a thin install — so each is named.
_VENDORED_TEXMF_FILES = (
    "tex/latex/jheppub.sty",
    "tex/latex/JHEP3.cls",
    "tex/latex/JHEP.cls",
    "tex/latex/iopart.cls",
    "tex/latex/iopart10.clo",
    "tex/latex/iopart12.clo",
    "tex/latex/lgrenc.def",
    "tex/latex/greek-fontenc.def",
    "lppl.txt",
    "gpl-2.0.txt",
    "README.md",
)


def _project_version() -> str:
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
    return str(pyproject["project"]["version"])


def _package_data_patterns() -> list[str]:
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
    return (
        pyproject.get("tool", {})
        .get("setuptools", {})
        .get("package-data", {})
        .get("openphysics", [])
    )


def test_authored_trees_are_declared_package_data() -> None:
    """Each authored tree is declared, with the dotfile glob beside it — `**/*`
    skips dotfiles, which would silently drop the template's `.gitkeep`
    markers and with them its empty `sections/` and `img/` dirs."""
    patterns = set(_package_data_patterns())
    for tree in AUTHORED_TREES:
        globs = [f"{tree}/**/*"]
        if tree not in _NO_DOTFILES:
            globs.append(f"{tree}/**/.*")
        for glob in globs:
            assert glob in patterns, (
                f"pyproject must declare {glob!r} as openphysics package data; "
                f"found patterns: {sorted(patterns)}"
            )


def test_package_data_ships_only_the_authored_trees() -> None:
    """Package data is limited to authored trees and the reviewed runtime code."""
    allowed = {tree for tree in AUTHORED_TREES}
    patterns = set(_package_data_patterns())
    assert LAYOUT_RUNTIME_PATTERN in patterns, (
        f"pyproject must declare {LAYOUT_RUNTIME_PATTERN!r} as openphysics package data"
    )
    runtime_files = {
        path.name
        for path in (PACKAGE_ROOT / "layout" / "runtime").glob("*.cjs")
        if path.is_file()
    }
    assert runtime_files == LAYOUT_RUNTIME_FILES, (
        f"reviewed layout runtime files changed: {sorted(runtime_files)}"
    )
    for pattern in patterns:
        if pattern in {SHIM_PATTERN, LAYOUT_RUNTIME_PATTERN}:
            continue
        head = pattern.split("/", 1)[0]
        assert head in allowed, (
            f"package-data pattern outside the authored trees {sorted(allowed)}: {pattern}"
        )


def test_opencode_hook_shim_is_declared_package_data() -> None:
    """The plugins are code the wheel must carry even though they are not
    Python: the OpenCode adapter hands OpenCode their absolute path inside the
    install."""
    assert SHIM_PATTERN in set(_package_data_patterns()), (
        f"pyproject must declare {SHIM_PATTERN!r} as openphysics package data"
    )
    for relative in SHIM_FILES:
        path = PACKAGE_ROOT / relative
        assert path.is_file(), f"missing the packaged OpenCode plugin file at {path}"


def test_the_opencode_2_implementation_package_is_in_the_package() -> None:
    for relative in OPENCODE_V2_MODULES:
        assert (PACKAGE_ROOT / relative).is_file(), f"missing {relative}"


def test_installed_shim_path_resolves() -> None:
    """The path the adapter registers is the file that is actually there — the
    one fact the config writer cannot check for itself, since it writes the
    entry long before OpenCode reads it."""
    from openphysics.providers.opencode.hooks_settings import packaged_shim_path

    assert packaged_shim_path().is_file()


def test_authored_trees_live_inside_the_package() -> None:
    """D8: the trees are directly-tracked package data, not repo-root siblings
    copied in at build time. `schemas/` sits nested beside what it validates."""
    for tree, witness in AUTHORED_TREES.items():
        assert (PACKAGE_ROOT / tree).is_dir(), f"missing package tree: {tree}"
        assert (PACKAGE_ROOT / tree / witness).is_file(), f"missing {tree}/{witness}"
    assert (PACKAGE_ROOT / "skill-source" / "schemas").is_dir()
    for tree in AUTHORED_TREES:
        assert not (REPO_ROOT / tree).exists(), (
            f"{tree}/ must not also exist at the repo root"
        )
    assert not (REPO_ROOT / "schemas").exists()


def test_the_named_vendored_files_are_exactly_what_the_tree_holds() -> None:
    """The wheel check names files one by one, so a file added to the tree
    without being named there would ship unverified."""
    root = PACKAGE_ROOT / "vendored_texmf"
    on_disk = sorted(
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file()
    )
    assert on_disk == sorted(_VENDORED_TEXMF_FILES)


def test_version_parity_pyproject_and_extension() -> None:
    """One version across pyproject and the extension manifest (distribution.md
    §Versioning). The release build asserts this too; pin it always-run so a
    single-file bump cannot slip through local testing."""
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
    py_version = pyproject["project"]["version"]
    ext = json.loads(
        (REPO_ROOT / "openphysics-extension" / "package.json").read_text(encoding="utf-8")
    )
    assert py_version == ext["version"], (
        f"version mismatch: pyproject {py_version} != extension {ext['version']}"
    )


def test_built_wheel_carries_runtime_resources_only() -> None:
    """When a wheel has been built (dist/latest/), assert the authored trees actually
    rode along — the package-data config tests above are necessary but not
    sufficient. Skipped on a fresh checkout; the release build always produces
    a wheel and tools/build.sh's install-smoke is the hard gate."""
    wheel = (
        REPO_ROOT / "dist" / "latest" / f"openphysics-{_project_version()}-py3-none-any.whl"
    )
    if not wheel.is_file():
        pytest.skip("no current-version wheel in dist/latest/ (run tools/build.sh)")
    names = zipfile.ZipFile(wheel).namelist()
    assert any(
        n.startswith("openphysics/skill-source/roles/") and n.endswith(".md")
        for n in names
    ), "built wheel is missing the skill-source roles"
    assert any(
        n.startswith("openphysics/skill-source/schemas/") and n.endswith(".json")
        for n in names
    ), "built wheel is missing the nested schemas/*.json"
    assert "openphysics/templates/paper-skeleton/main.tex" in names, (
        "built wheel is missing the paper skeleton"
    )
    for shim_path in SHIM_WHEEL_PATHS:
        assert shim_path in names, (
            f"built wheel is missing the OpenCode plugin file {shim_path}"
        )
    for module_path in OPENCODE_V2_WHEEL_PATHS:
        assert module_path in names, (
            f"built wheel is missing the OpenCode 2 module {module_path}"
        )
    assert "openphysics/templates/paper-skeleton/sections/.gitkeep" in names, (
        "built wheel dropped a .gitkeep marker — the dotfile package-data glob"
    )
    for relative in _VENDORED_TEXMF_FILES:
        assert f"openphysics/vendored_texmf/{relative}" in names, (
            f"built wheel is missing the vendored TeX file {relative}"
        )
    assert not any(
        "feedback-service" in Path(name).parts for name in names
    ), "built wheel contains maintainer-only feedback-service content"
    assert not any(
        "node_modules" in Path(name).parts for name in names
    ), "built wheel contains a node_modules tree"


def test_built_sdist_carries_runtime_resources_only() -> None:
    sdist = REPO_ROOT / "dist" / "latest" / f"openphysics-{_project_version()}.tar.gz"
    if not sdist.is_file():
        pytest.skip("no current-version sdist in dist/latest/ (run tools/build.sh)")
    with tarfile.open(sdist, "r:gz") as archive:
        names = archive.getnames()
    assert any(
        name.endswith("/src/openphysics/skill-source/roles/assistant.md")
        for name in names
    ), "built sdist is missing the skill-source roles"
    assert not any(
        "feedback-service" in Path(name).parts for name in names
    ), "built sdist contains maintainer-only feedback-service content"
    assert not any(
        "node_modules" in Path(name).parts for name in names
    ), "built sdist contains a node_modules tree"


def test_built_requirements_lock_has_no_builder_local_paths() -> None:
    lock = REPO_ROOT / "dist" / "latest" / "requirements.lock.txt"
    if not lock.is_file():
        pytest.skip("no requirements lock in dist/latest/ (run tools/build.sh)")
    text = lock.read_text(encoding="utf-8")
    assert "file://" not in text, "requirements lock contains a local file dependency"
    assert not re.search(
        r"(?:^|\s)(?:/home/|/Users/|[A-Za-z]:[\\/]Users[\\/])", text
    ), "requirements lock contains a builder-local absolute path"


def test_built_vsix_nested_wheel_carries_runtime_resources_only() -> None:
    version = _project_version()
    vsix = REPO_ROOT / "dist" / "latest" / f"openphysics-{version}-linux-x64.vsix"
    if not vsix.is_file():
        pytest.skip("no current-version VSIX in dist/latest/ (run tools/build.sh)")
    with zipfile.ZipFile(vsix) as archive:
        archive_names = archive.namelist()
        assert not any(
            "feedback-service" in Path(name).parts for name in archive_names
        ), "built VSIX contains maintainer-only feedback-service content"
        wheel_bytes = archive.read(
            f"extension/bundled/openphysics-{version}-py3-none-any.whl"
        )
    with zipfile.ZipFile(io.BytesIO(wheel_bytes)) as wheel:
        names = wheel.namelist()
    assert any(
        name.startswith("openphysics/skill-source/roles/")
        for name in names
    ), "VSIX nested wheel is missing the skill-source roles"
    assert not any(
        "feedback-service" in Path(name).parts for name in names
    ), "VSIX nested wheel contains maintainer-only feedback-service content"
