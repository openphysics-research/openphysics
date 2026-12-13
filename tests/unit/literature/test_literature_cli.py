from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from openphysics.capabilities.literature import Identifiers, LiteratureCatalog, Paper
from openphysics.capabilities.literature.arxiv import ArxivClient, ArxivError
from openphysics.capabilities.literature.capability import LiteratureCapability
from openphysics.cli import main
from openphysics.store import ensure_project


def _seed_cli_paper(project_root: Path) -> None:
    store = ensure_project(project_root)
    catalog = LiteratureCatalog(store, store.paths)
    asyncio.run(
        catalog.upsert_metadata(
            Paper(
                identifiers=Identifiers(inspire_texkey="Cli:2026abc", arxiv_id="2601.00001"),
                folder="Cli_2026abc",
                title="CLI literature paper",
                authors=["Alice CLI"],
                abstract="Used by CLI tests.",
                relevance="debugging",
                tier=1,
                tags=["cli"],
            )
        )
    )


@pytest.fixture
def offline_literature(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    requests: list[str] = []

    async def unavailable_metadata(self, identifier):
        raise ArxivError("metadata unavailable")

    async def unavailable_download(self, method, url):
        requests.append(url)
        raise ArxivError("download unavailable")

    monkeypatch.setattr(LiteratureCapability, "_resolve_with_fallback", unavailable_metadata)
    monkeypatch.setattr(ArxivClient, "_request", unavailable_download)
    return requests


@pytest.mark.parametrize("only", [[], ["--only", "source"], ["--only", "pdf"]])
def test_offline_literature_fetch_reuses_cached_artifacts(
    project_root: Path, capsys, offline_literature: list[str], only: list[str]
) -> None:
    _seed_cli_paper(project_root)
    folder = project_root / "literature" / "Cli_2026abc"
    source = folder / "source"
    source.mkdir(parents=True)
    (source / "readme.txt").write_text("With the paper")
    (folder / "paper.pdf").write_bytes(b"%PDF-1.4 fixture")

    assert main(["--project-root", str(project_root), "literature", "fetch", "2601.00001", *only]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["paper"]["paper_key"] == "Cli:2026abc"
    assert result["paper"]["tier"] == 2
    assert ("source_dir" in result) == (only != ["--only", "pdf"])
    assert ("pdf_path" in result) == (only != ["--only", "source"])
    assert offline_literature == []


def test_offline_literature_fetch_reports_the_artifact_that_cannot_be_fetched(
    project_root: Path, capsys, offline_literature: list[str]
) -> None:
    _seed_cli_paper(project_root)
    folder = project_root / "literature" / "Cli_2026abc"
    folder.mkdir(exist_ok=True)
    (folder / "paper.pdf").write_bytes(b"%PDF-1.4 fixture")
    args = ["--project-root", str(project_root), "literature", "fetch", "2601.00001"]

    assert main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["pdf_path"] == "literature/Cli_2026abc/paper.pdf"
    assert "source_dir" not in result
    assert result["warnings"] == ["source fetch failed: download unavailable"]
    assert main([*args, "--only", "source"]) == 1
    assert capsys.readouterr().err == "download unavailable\n"


def test_offline_literature_fetch_without_metadata_refuses_in_one_sentence(
    project_root: Path, capsys, offline_literature: list[str]
) -> None:
    ensure_project(project_root)
    assert main(["--project-root", str(project_root), "literature", "fetch", "2601.00001"]) == 1
    result = capsys.readouterr()
    assert result.out == ""
    assert result.err == "Could not resolve metadata for '2601.00001' from the literature services.\n"
    assert offline_literature == []


def test_literature_cli_list_show_and_check(project_root: Path, capsys) -> None:
    _seed_cli_paper(project_root)

    assert main(["--project-root", str(project_root), "literature", "list", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed["count"] == 1
    assert listed["papers"][0]["paper_key"] == "Cli:2026abc"

    assert main(["--project-root", str(project_root), "literature", "list"]) == 0
    human_list = capsys.readouterr()
    assert "Cli:2026abc" in human_list.out
    assert "CLI literature paper" in human_list.out

    assert main(["--project-root", str(project_root), "literature", "show", "Cli:2026abc", "--json"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["title"] == "CLI literature paper"

    assert main(["--project-root", str(project_root), "literature", "check", "--json"]) == 0
    checked = json.loads(capsys.readouterr().out)
    assert checked["ok"] is True


def test_literature_cli_list_author_takes_a_family_name(
    project_root: Path, capsys
) -> None:
    _seed_cli_paper(project_root)

    assert main(
        ["--project-root", str(project_root), "literature", "list", "--author", "cli", "--json"]
    ) == 0
    listed = json.loads(capsys.readouterr().out)
    assert [paper["paper_key"] for paper in listed["papers"]] == ["Cli:2026abc"]

    assert main(
        ["--project-root", str(project_root), "literature", "list", "--author", "Al", "--json"]
    ) == 0
    assert json.loads(capsys.readouterr().out)["count"] == 0


def test_literature_cli_live_commands_require_enabled_capability(
    project_root: Path,
    capsys,
) -> None:
    ensure_project(project_root)
    # Literature ships enabled by default, so disable it explicitly to exercise
    # the disabled-capability rejection path this test guards.
    from openphysics.project import ProjectPaths

    def _disable_literature(config: dict) -> dict:
        config.setdefault("capabilities", {}).setdefault("literature", {})["enabled"] = False
        return config

    ProjectPaths(project_root).update_config(_disable_literature)

    assert (
        main(
            [
                "--project-root",
                str(project_root),
                "literature",
                "register",
                "2601.00001",
                "--relevance",
                "debugging",
            ]
        )
        == 1
    )
    register_result = capsys.readouterr()
    assert "Literature capability is disabled" in register_result.err

    assert main(["--project-root", str(project_root), "literature", "fetch", "2601.00001"]) == 1
    fetch_result = capsys.readouterr()
    assert "Literature capability is disabled" in fetch_result.err


@pytest.mark.parametrize(
    ("argv_tail", "expected"),
    [
        ([], "fetch_both"),
        (["--only", "source"], "fetch_source"),
        (["--only", "pdf"], "fetch_pdf"),
    ],
)
def test_literature_cli_fetch_dispatch(
    project_root: Path,
    capsys,
    monkeypatch: pytest.MonkeyPatch,
    argv_tail: list[str],
    expected: str,
) -> None:
    """`literature fetch` fetches both artifacts unless `--only` narrows it."""
    from openphysics.service import BackendService

    ensure_project(project_root)
    calls: list[str] = []
    for name in ("fetch_source", "fetch_pdf", "fetch_both"):
        monkeypatch.setattr(
            BackendService,
            name,
            lambda self, identifier, _name=name: (calls.append(_name), {"ok": True})[1],
        )

    assert (
        main(
            ["--project-root", str(project_root), "literature", "fetch", "2601.00001"]
            + argv_tail
        )
        == 0
    )
    assert calls == [expected]
    assert json.loads(capsys.readouterr().out) == {"ok": True}


def test_literature_cli_fetch_rejects_unknown_only_value(
    project_root: Path, capsys
) -> None:
    ensure_project(project_root)
    with pytest.raises(SystemExit) as exit_info:
        main(
            [
                "--project-root",
                str(project_root),
                "literature",
                "fetch",
                "2601.00001",
                "--only",
                "tarball",
            ]
        )
    assert exit_info.value.code == 2
    assert "invalid choice" in capsys.readouterr().err


def test_literature_cli_rejects_migration_commands(project_root: Path, capsys) -> None:
    ensure_project(project_root)

    with pytest.raises(SystemExit) as import_exit:
        main(["--project-root", str(project_root), "literature", "import", "catalog.yaml"])
    assert import_exit.value.code == 2
    assert "invalid choice" in capsys.readouterr().err

    with pytest.raises(SystemExit) as export_exit:
        main(["--project-root", str(project_root), "literature", "export", "out"])
    assert export_exit.value.code == 2
    assert "invalid choice" in capsys.readouterr().err


def test_literature_package_exports_no_migration_helpers() -> None:
    import openphysics.capabilities.literature as literature

    assert not hasattr(literature, "import_sophia_catalog")
    assert not hasattr(literature, "export_sophia_catalog")
    assert not hasattr(literature, "paper_from_sophia_entry")
