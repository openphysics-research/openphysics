"""Literature panel daemon surface: the one-read state route, the
build-policy flip, and post-init intake.

The panel renders everything from ``GET /literature/state`` — catalog rows
(with ``local_pdf`` for the "open" affordance) plus the onboarded-files /
imported-transcripts manifests. A disabled capability reports
``enabled: false`` rather than an error so the panel can render its disabled
state while document/chat intake stays available. ``POST /literature/import``
is the one intake path: it appends to the manifests and never clobbers
material an earlier import placed.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi.testclient import TestClient

from openphysics.capabilities.literature import Identifiers, LiteratureCatalog, Paper
from openphysics.chat_import import parse_share_link
from openphysics.daemon import create_app
from openphysics.service import BackendService

STEP1 = {"provider": "claude_code", "assistant_orchestrator": "split"}


def _paper(
    *,
    inspire_texkey: str | None = None,
    arxiv_id: str | None = None,
    title: str = "A useful paper",
) -> Paper:
    return Paper(
        identifiers=Identifiers(inspire_texkey=inspire_texkey, arxiv_id=arxiv_id),
        folder="",
        title=title,
        authors=["Alice Example", "Bob Example"],
        abstract="Abstract",
        publication_year=2024,
        bibtex="",
        relevance="seed paper",
        tier=1,
        tags=["hep-th"],
    )


def _initialized(project_root: Path) -> tuple[BackendService, TestClient]:
    backend = BackendService(project_root, process="daemon")
    client = TestClient(create_app(service=backend))
    response = client.post("/project/initialize", json=STEP1)
    assert response.status_code == 200, response.text
    return backend, client


def test_state_disabled_reports_enabled_false_with_manifests(
    project_root: Path,
) -> None:
    """Literature toggled off is a rendered state, not an error — and the
    manifests still ride along because document/chat intake is not
    literature-gated."""
    backend, client = _initialized(project_root)
    backend.patch_config_setting(
        path="capabilities", value={"literature": {"enabled": False}}
    )
    payload = client.get("/literature/state").json()
    assert payload["enabled"] is False
    assert payload["papers"] == []
    assert payload["count"] == 0
    assert payload["files"] == []
    assert payload["transcripts"] == []


def test_state_lists_papers_with_local_pdf_when_downloaded(
    project_root: Path,
) -> None:
    """Catalog rows carry ``local_pdf`` — the absolute PDF path when
    ``literature/<folder>/paper.pdf`` is on disk, else ``None`` — so the
    panel's "open" affordance shows only where a click can succeed."""
    backend, client = _initialized(project_root)
    backend.patch_config_setting(
        path="capabilities", value={"literature": {"enabled": True}}
    )
    catalog = LiteratureCatalog(backend.store, backend.paths)
    asyncio.run(
        catalog.upsert_metadata(_paper(arxiv_id="2409.02982", title="Quantum widgets"))
    )
    asyncio.run(
        catalog.upsert_metadata(_paper(inspire_texkey="Seiberg:1994rs", title="Monopoles"))
    )
    pdf = backend.paths.literature_dir / "2409.02982" / "paper.pdf"
    pdf.parent.mkdir(parents=True, exist_ok=True)
    pdf.write_bytes(b"%PDF-1.4 stub")

    payload = client.get("/literature/state").json()
    assert payload["enabled"] is True
    assert payload["count"] == 2
    by_key = {row["paper_key"]: row for row in payload["papers"]}
    assert by_key["2409.02982"]["local_pdf"] == str(pdf)
    assert by_key["Seiberg:1994rs"]["local_pdf"] is None


def test_build_policy_route_flips_and_validates(project_root: Path) -> None:
    backend, client = _initialized(project_root)
    backend.patch_config_setting(
        path="capabilities", value={"literature": {"enabled": True}}
    )
    catalog = LiteratureCatalog(backend.store, backend.paths)
    asyncio.run(catalog.upsert_metadata(_paper(arxiv_id="2409.02982")))

    response = client.post(
        "/literature/build-policy",
        json={"identifier": "2409.02982", "build_policy": "do_not_build"},
    )
    assert response.status_code == 200, response.text
    state = client.get("/literature/state").json()
    assert state["papers"][0]["build_policy"] == "do_not_build"

    assert (
        client.post(
            "/literature/build-policy", json={"build_policy": "buildable"}
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/literature/build-policy",
            json={"identifier": "2409.02982", "build_policy": "sometimes"},
        ).status_code
        == 422
    )


def test_a_later_import_appends_and_disambiguates(
    project_root: Path, tmp_path: Path
) -> None:
    """Imports accumulate: a second call appends to the manifest and seed
    targets, and a colliding basename lands beside the earlier copy instead
    of clobbering or merging into it."""
    src_first = tmp_path / "notes.md"
    src_first.write_text("from the wizard")
    backend, client = _initialized(project_root)
    response = client.post(
        "/literature/import",
        json={"paths": [{"path": str(src_first), "build_policy": "buildable"}]},
    )
    assert response.status_code == 200, response.text

    other_dir = tmp_path / "other"
    other_dir.mkdir()
    src_later = other_dir / "notes.md"
    src_later.write_text("from the panel")
    response = client.post(
        "/literature/import",
        json={"paths": [{"path": str(src_later), "build_policy": "do_not_build"}]},
    )
    assert response.status_code == 200, response.text
    later = response.json()["files"]
    assert later[0]["import_id"].startswith("imp-")
    assert [
        {key: value for key, value in row.items() if key != "import_id"}
        for row in later
    ] == [{"path": "openphysics-imports/notes-1.md", "build_policy": "do_not_build"}]
    assert response.json()["skipped"] == []

    imports = project_root / "openphysics-imports"
    assert (imports / "notes.md").read_text() == "from the wizard"
    assert (imports / "notes-1.md").read_text() == "from the panel"

    state = client.get("/literature/state").json()
    assert [row["path"] for row in state["files"]] == [
        "openphysics-imports/notes.md",
        "openphysics-imports/notes-1.md",
    ]
    labels = [row["label"] for row in client.get("/targets").json()]
    assert "Integrate onboarded material: notes.md" in labels
    assert "Integrate onboarded material: notes-1.md" in labels


def test_post_init_import_validates_payload(project_root: Path) -> None:
    _, client = _initialized(project_root)
    assert client.post("/literature/import", json={}).status_code == 422
    assert (
        client.post("/literature/import", json={"paths": "nope"}).status_code == 422
    )


def test_register_route_validates_payload(project_root: Path) -> None:
    _, client = _initialized(project_root)
    assert client.post("/literature/register", json={}).status_code == 422
    assert client.post("/literature/register", json={"papers": []}).status_code == 422
    assert (
        client.post("/literature/register", json={"papers": "hep-th/9407087"}).status_code
        == 422
    )


def test_import_reports_skipped_paths(project_root: Path, tmp_path: Path) -> None:
    """A path that cannot be copied lands in ``skipped`` with its reason —
    a user-gesture import must not report success by omission."""
    good = tmp_path / "good.md"
    good.write_text("fine")
    _, client = _initialized(project_root)
    response = client.post(
        "/literature/import",
        json={
            "paths": [
                {"path": str(good), "build_policy": "buildable"},
                {"path": str(tmp_path / "missing.md"), "build_policy": "buildable"},
            ]
        },
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert [row["path"] for row in payload["files"]] == [
        "openphysics-imports/good.md"
    ]
    assert payload["skipped"] == [
        {"path": str(tmp_path / "missing.md"), "error": "path does not exist"}
    ]
    state = client.get("/literature/state").json()
    assert [row["path"] for row in state["files"]] == ["openphysics-imports/good.md"]


def test_import_folder_symlink_name_is_not_written_through(
    project_root: Path, tmp_path: Path
) -> None:
    """A dangling symlink in the import folder counts as a taken name: the
    copy lands beside it instead of following the link's target."""
    _, client = _initialized(project_root)
    victim = tmp_path / "outside-target.md"
    imports = project_root / "openphysics-imports"
    imports.mkdir(parents=True, exist_ok=True)
    (imports / "notes.md").symlink_to(victim)

    src = tmp_path / "notes.md"
    src.write_text("panel content")
    response = client.post(
        "/literature/import",
        json={"paths": [{"path": str(src), "build_policy": "buildable"}]},
    )
    assert response.status_code == 200, response.text
    assert [row["path"] for row in response.json()["files"]] == [
        "openphysics-imports/notes-1.md"
    ]
    assert not victim.exists()
    assert (imports / "notes-1.md").read_text() == "panel content"


def test_user_folder_named_transcripts_is_renamed(
    project_root: Path, tmp_path: Path
) -> None:
    """``transcripts/`` is the share-import root; a user folder of that name
    must land under a different one."""
    source_dir = tmp_path / "transcripts"
    source_dir.mkdir()
    (source_dir / "mine.md").write_text("user notes")
    _, client = _initialized(project_root)
    response = client.post(
        "/literature/import",
        json={"paths": [{"path": str(source_dir), "build_policy": "buildable"}]},
    )
    assert response.status_code == 200, response.text
    assert [row["path"] for row in response.json()["files"]] == [
        "openphysics-imports/transcripts-1"
    ]
    assert (
        project_root / "openphysics-imports" / "transcripts-1" / "mine.md"
    ).is_file()


def test_material_policy_flips_documents_and_transcripts(
    project_root: Path, tmp_path: Path
) -> None:
    """The post-intake stance flip: documents by manifest path, transcripts by
    canonical share_url; the rewrite touches nothing else on the row."""
    src = tmp_path / "notes.md"
    src.write_text("panel content")
    backend, client = _initialized(project_root)
    response = client.post(
        "/literature/import",
        json={"paths": [{"path": str(src), "build_policy": "do_not_build"}]},
    )
    assert response.status_code == 200, response.text

    response = client.post(
        "/literature/material-policy",
        json={
            "kind": "document",
            "key": "openphysics-imports/notes.md",
            "build_policy": "buildable",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["build_policy"] == "buildable"

    known = "https://chatgpt.com/share/11111111-2222-3333-4444-555555555555"
    canonical = parse_share_link(known).canonical_url
    backend.store.set_onboarded_transcripts(
        [
            {
                "share_url": canonical,
                "status": "imported",
                "title": "Prior import",
                "build_policy": "do_not_build",
            }
        ]
    )
    response = client.post(
        "/literature/material-policy",
        json={"kind": "transcript", "key": canonical, "build_policy": "buildable"},
    )
    assert response.status_code == 200, response.text

    state = client.get("/literature/state").json()
    assert state["files"][0]["build_policy"] == "buildable"
    assert state["transcripts"][0]["build_policy"] == "buildable"
    assert state["transcripts"][0]["title"] == "Prior import"

    assert (
        client.post(
            "/literature/material-policy",
            json={"kind": "paper", "key": "x", "build_policy": "buildable"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/literature/material-policy",
            json={"kind": "document", "key": "", "build_policy": "buildable"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/literature/material-policy",
            json={"kind": "document", "key": "x", "build_policy": "maybe"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/literature/material-policy",
            json={
                "kind": "document",
                "key": "openphysics-imports/absent.md",
                "build_policy": "buildable",
            },
        ).status_code
        == 400
    )


def test_import_route_reports_duplicate_share_link(project_root: Path) -> None:
    """A share link whose conversation is already in the manifest comes back
    ``duplicate`` — matched by canonical URL across spellings, echoing the
    as-typed ``input_url`` and the stance the standing import holds, and
    appending nothing to the manifest."""
    backend, client = _initialized(project_root)
    known = "https://chatgpt.com/share/11111111-2222-3333-4444-555555555555"
    canonical = parse_share_link(known).canonical_url
    backend.store.set_onboarded_transcripts(
        [
            {
                "share_url": canonical,
                "status": "imported",
                "title": "Prior import",
                "build_policy": "buildable",
            }
        ]
    )

    variant = "https://chat.openai.com/share/11111111-2222-3333-4444-555555555555"
    response = client.post(
        "/literature/import",
        json={"share_links": [{"url": variant, "build_policy": "do_not_build"}]},
    )
    assert response.status_code == 200, response.text
    rows = response.json()["transcripts"]
    assert len(rows) == 1
    assert rows[0]["status"] == "duplicate"
    assert rows[0]["share_url"] == canonical
    assert rows[0]["input_url"] == variant
    assert rows[0]["build_policy"] == "buildable"
    assert len(backend.store.get_onboarded_transcripts()) == 1


def test_split_known_share_links_reports_duplicates(project_root: Path) -> None:
    """A share link whose canonical URL is already in the imported-transcripts
    manifest splits off as a ``duplicate`` outcome instead of re-importing;
    unknown links pass through as fresh."""
    backend, _ = _initialized(project_root)
    known_url = "https://chatgpt.com/share/11111111-2222-3333-4444-555555555555"
    canonical = parse_share_link(known_url).canonical_url
    backend.store.set_onboarded_transcripts(
        [{"share_url": canonical, "status": "imported", "title": "Prior import"}]
    )

    fresh, duplicates = backend._split_known_share_links(
        [
            (known_url, "do_not_build"),
            ("https://chatgpt.com/share/99999999-8888-7777-6666-555555555555", "buildable"),
        ]
    )
    assert [url for url, _ in fresh] == [
        "https://chatgpt.com/share/99999999-8888-7777-6666-555555555555"
    ]
    assert len(duplicates) == 1
    assert duplicates[0]["status"] == "duplicate"
    assert duplicates[0]["share_url"] == canonical
    assert duplicates[0]["title"] == "Prior import"
