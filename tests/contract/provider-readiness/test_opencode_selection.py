"""One registered OpenCode provider, two implementations, chosen by the
installed major.

``OpenCodeAdapter()`` reads the version memo at construction (no spawn) and
builds the OpenCode 2 class when the installed major is 2; an instance keeps
its class for life, so the service's provider accessor rebuilds an OpenCode
instance — with the transcript watcher and the search index — when the memo's
major moves, and leaves every other provider and any injected stub alone. A
compose pass binds the provider once. The OpenCode 2 package is never imported
for listing the providers or for the OpenCode 1 writer.
"""

from __future__ import annotations

import copy
import importlib.abc
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from openphysics.adapters import regenerate
from openphysics.logging import NullProjectLogger
from openphysics.project import DEFAULT_CONFIG
from openphysics.providers.claude_code import ClaudeCodeAdapter
from openphysics.providers.codex import CodexAdapter
from openphysics.providers.opencode import OpenCodeAdapter, probe
from openphysics.providers.opencode.render import opencode_skill_stem
from openphysics.providers.opencode_paths import resolve_opencode_paths
from openphysics.service import BackendService


V2_PACKAGE = "openphysics.providers.opencode.v2"


def _v2_class():
    from openphysics.providers.opencode.v2.adapter import OpenCode2Adapter

    return OpenCode2Adapter


# --- construction -----------------------------------------------------------


def test_the_1x_seed_constructs_the_opencode_1_class() -> None:
    adapter = OpenCodeAdapter()
    assert type(adapter) is OpenCodeAdapter
    assert adapter.harness_major == 1
    assert adapter.skill_command_prefix == "/"


@pytest.mark.opencode_major(2)
def test_the_2x_seed_constructs_the_opencode_2_class() -> None:
    adapter = OpenCodeAdapter()
    assert type(adapter) is _v2_class()
    assert isinstance(adapter, OpenCodeAdapter)
    assert adapter.harness_major == 2
    assert adapter.skill_command_prefix == "@"
    assert adapter.provider_name == "opencode"


@pytest.mark.parametrize("major", [1, 2])
def test_the_constructor_arguments_reach_the_instance(major: int) -> None:
    probe.seed_version_memo(None, {1: (1, 18, 26), 2: (2, 1, 2)}[major])
    paths = resolve_opencode_paths(env={"HOME": "/home/r"}, database=":memory:")
    logger = NullProjectLogger()
    adapter = OpenCodeAdapter(paths, logger, probe_database=False)
    assert adapter.harness_major == major
    assert adapter.opencode_paths is paths
    assert adapter.logger is logger
    assert adapter._probe_database is False


def test_constructing_the_opencode_2_class_directly_ignores_the_memo() -> None:
    logger = NullProjectLogger()
    adapter = _v2_class()(logger=logger, probe_database=False)
    assert type(adapter) is _v2_class()
    assert adapter.logger is logger
    assert adapter._probe_database is False


@pytest.mark.parametrize("major", [1, 2])
def test_the_capabilities_carry_the_class_major_and_the_memo_version(major: int) -> None:
    version = {1: (1, 18, 26), 2: (2, 1, 2)}[major]
    probe.seed_version_memo(None, version)
    capabilities = OpenCodeAdapter().capabilities()
    assert capabilities.harness_major == major
    assert capabilities.harness_version == ".".join(map(str, version))
    assert capabilities.harness_version_verified is True
    assert capabilities.skill_command_prefix == {1: "/", 2: "@"}[major]


@pytest.mark.parametrize("major", [1, 2])
def test_a_bare_configure_makes_no_probe_call(
    tmp_path: Path, monkeypatch, major: int
) -> None:
    probe.seed_version_memo(None, {1: (1, 18, 26), 2: (2, 1, 2)}[major])
    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(
        probe, "find_opencode_executable", lambda env=None: "/nowhere/opencode"
    )
    calls: list[tuple[str, ...]] = []

    def counting_runner(args, *, executable, timeout=0.0):
        calls.append(tuple(args))
        return probe.ProbeResult(
            args=tuple(args), returncode=1, stdout="", stderr="", timed_out=False
        )

    adapter = OpenCodeAdapter(probe_runner=counting_runner)
    adapter.run_setup_action("configure", root)
    assert calls == []
    written = json.loads((root / ".opencode" / "opencode.json").read_text())
    assert ("plugins" in written) is (major == 2)
    assert ("plugin" in written) is (major == 1)


# --- the OpenCode 2 package stays unimported ---------------------------------


class _BlockV2(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if fullname == V2_PACKAGE or fullname.startswith(V2_PACKAGE + "."):
            raise ImportError(f"{fullname} is made unimportable by the test")
        return None


@pytest.fixture
def v2_unimportable(monkeypatch):
    for name in list(sys.modules):
        if name == V2_PACKAGE or name.startswith(V2_PACKAGE + "."):
            monkeypatch.delitem(sys.modules, name)
    monkeypatch.setattr(sys, "meta_path", [_BlockV2(), *sys.meta_path])
    yield
    assert not any(
        name == V2_PACKAGE or name.startswith(V2_PACKAGE + ".") for name in sys.modules
    )


def test_listing_the_providers_never_imports_the_opencode_2_package(
    v2_unimportable,
) -> None:
    from openphysics.providers.registry import provider_adapter_classes, provider_names

    assert provider_names() == ("claude_code", "codex", "opencode")
    assert set(provider_adapter_classes()) == {"claude_code", "codex", "opencode"}


def test_the_1x_writer_works_with_the_opencode_2_package_unimportable(
    tmp_path: Path, v2_unimportable
) -> None:
    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    adapter = OpenCodeAdapter(probe_database=False)
    result = adapter.run_setup_action("configure", root)
    written = json.loads((root / ".opencode" / "opencode.json").read_text())
    assert "plugin" in written and "plugins" not in written
    assert result.changed_files


# --- the notes follow the major ----------------------------------------------

#: The OpenCode 1-only wording that must not reach an OpenCode 2 render.
#: The slash form of a stem is matched separately, as a regex.
LEAK_TOKENS = (
    "task tool",
    "slash command",
    "CLAUDE.md",
    "read at session start",
    "mcp.openphysics",
    "MCP SDK",
    "shim",
)


def _slash_form(stem: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![\w/])/{re.escape(stem)}\b")


def _staff() -> tuple[list[dict], dict]:
    config = copy.deepcopy(DEFAULT_CONFIG)
    return config["staff"], config["capabilities"]


@pytest.mark.opencode_major(2)
def test_no_opencode_1_token_reaches_an_opencode_2_render(tmp_path: Path) -> None:
    staff, capabilities = _staff()
    result = regenerate(
        tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",)
    )
    targets = result.per_harness["opencode"].targets
    notes = [
        *OpenCodeAdapter().capabilities().notes,
        *(note for target in targets for note in target.compatibility_notes),
    ]
    stems = {
        Path(target.destination).parent.name
        for target in targets
        if target.destination.endswith("SKILL.md")
    }
    assert stems, "the composition rendered no skill to check the slash form against"
    assert any("mcp.servers.openphysics" in note for note in notes)
    for note in notes:
        for token in LEAK_TOKENS:
            assert token not in note, (token, note)
        for stem in stems:
            assert not _slash_form(stem).search(note), (stem, note)


def test_the_leak_check_would_see_the_opencode_1_notes(tmp_path: Path) -> None:
    """The same sweep over an OpenCode 1 render finds the tokens, so the 2.x
    check above is not vacuous."""
    staff, capabilities = _staff()
    result = regenerate(
        tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",)
    )
    notes = [
        note
        for target in result.per_harness["opencode"].targets
        for note in target.compatibility_notes
    ]
    found = {token for token in LEAK_TOKENS for note in notes if token in note}
    assert {"task tool", "slash command", "CLAUDE.md", "mcp.openphysics", "shim"} <= found


# --- the service's provider accessor -----------------------------------------


def _service(project_root: Path, provider: str) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    if provider != "claude_code":
        service.update_provider_setting(provider)
    return service


def test_a_major_flip_rebuilds_the_provider_the_watcher_and_the_search_index(
    project_root: Path,
) -> None:
    service = _service(project_root, "opencode")
    before = service.provider
    watcher = service.transcripts
    search = service.search
    assert type(before) is OpenCodeAdapter
    assert service.provider is before

    probe.seed_version_memo(None, (2, 1, 2))
    after = service.provider

    assert type(after) is _v2_class()
    assert service.provider is after
    assert service.transcripts is not watcher
    assert service.transcripts.adapter is service.provider
    assert service.search is not search


def test_a_major_flip_makes_the_composition_stale(project_root: Path) -> None:
    """The rebuild is also when the bundle recomposes: the stale-check hash the
    staleness seam compares moves with the major."""
    service = _service(project_root, "opencode")
    before = service._compose_inputs().compose().manifest.stale_check_hash

    probe.seed_version_memo(None, (2, 1, 2))
    after = service._compose_inputs().compose().manifest.stale_check_hash

    assert after != before


@pytest.mark.parametrize(
    ("provider", "adapter_class"),
    [("claude_code", ClaudeCodeAdapter), ("codex", CodexAdapter)],
)
def test_other_providers_survive_repeated_reads_and_a_flip(
    project_root: Path, provider: str, adapter_class: type
) -> None:
    service = _service(project_root, provider)
    first = service.provider
    assert isinstance(first, adapter_class)
    probe.seed_version_memo(None, (2, 1, 2))
    assert service.provider is first
    probe.seed_version_memo(None, (1, 18, 26))
    assert service.provider is first


@pytest.mark.parametrize(
    "stub",
    [object(), SimpleNamespace(provider_name="test"), ClaudeCodeAdapter()],
)
def test_an_injected_provider_is_never_touched(project_root: Path, stub) -> None:
    service = _service(project_root, "opencode")
    service._provider = stub
    for version in ((2, 1, 2), (1, 18, 26), (2, 1, 2)):
        probe.seed_version_memo(None, version)
        assert service.provider is stub


def test_an_injected_opencode_adapter_of_the_seed_major_is_kept(
    project_root: Path,
) -> None:
    service = _service(project_root, "opencode")
    injected = OpenCodeAdapter()
    service._provider = injected
    assert service.provider is injected
    assert service.provider is injected


def test_a_compose_pass_renders_the_one_class_it_bound(
    project_root: Path, monkeypatch
) -> None:
    """A version recorded on another thread between the capabilities snapshot
    and the render must not hash one implementation and write the other's
    files: the pass reads the provider once."""
    service = _service(project_root, "opencode")
    bound = service.provider
    assert type(bound) is OpenCodeAdapter
    original = OpenCodeAdapter.capabilities

    def capabilities_then_flip(self):
        snapshot = original(self)
        probe.seed_version_memo(None, (2, 1, 2))
        return snapshot

    monkeypatch.setattr(OpenCodeAdapter, "capabilities", capabilities_then_flip)
    response = service.compose_skills()

    assert response["ok"] is True
    manifest = response["manifest"]
    assert manifest["composition"]["provider_snapshot"]["harness_major"] == 1
    written = json.loads((project_root / ".opencode" / "opencode.json").read_text())
    assert "plugin" in written and "plugins" not in written
    # The next read of the accessor sees the flip.
    assert type(service.provider) is _v2_class()


def test_opencode_skill_stems_are_shared_between_the_majors() -> None:
    """The stem is the same function on both majors, so a major change never
    renames a skill directory."""
    from openphysics.providers.opencode.v2 import render as v2_render

    assert v2_render.opencode_skill_stem is opencode_skill_stem


def test_two_threads_reading_a_stale_instance_converge_on_one_rebuild(
    project_root: Path,
) -> None:
    import threading

    service = _service(project_root, "opencode")
    stale = service.provider
    assert type(stale) is OpenCodeAdapter
    probe.seed_version_memo(None, (2, 1, 2))

    barrier = threading.Barrier(2)
    results: list[object] = []
    errors: list[BaseException] = []
    generation = service._runtime_components_generation

    def read() -> None:
        try:
            barrier.wait(5)
            results.append(service.provider)
        except BaseException as exc:  # pragma: no cover - the assertion reports it
            errors.append(exc)

    threads = [threading.Thread(target=read) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    assert errors == []
    assert len(results) == 2
    assert results[0] is results[1] is service.provider
    assert type(results[0]) is _v2_class()
    # One reader dropped the stale instance; the other found the slot moved on.
    # (Both may construct a candidate — construction runs outside the lock —
    # but the first installed is the one both return.)
    assert service._runtime_components_generation == generation + 1
