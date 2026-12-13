"""Verify the annotation URL matches the contract doc.

``daemon-api-contract.md`` §"Graph Writes" documents:

    POST /node/{label}/annotation/{annotation_id}/update
    POST /node/{label}/annotation/{annotation_id}/delete

The daemon and the extension client must both route through that label
+ annotation_id form. The /annotation/{id}/... root-level form (used
in an earlier revision) is no longer accepted.
"""

from __future__ import annotations

from openphysics import daemon as daemon_module

from .conftest import EXTENSION_SRC


BACKEND_CLIENT = EXTENSION_SRC / "backendClient.ts"


def _daemon_routes() -> set[tuple[str, str]]:
    app = daemon_module.create_app()
    routes: set[tuple[str, str]] = set()
    for route in app.routes:
        methods = getattr(route, "methods", set()) or set()
        for method in methods:
            routes.add((method, route.path))
    return routes


def test_daemon_serves_contract_annotation_routes() -> None:
    routes = _daemon_routes()
    assert ("POST", "/node/{label}/annotation/{annotation_id}/update") in routes
    assert ("POST", "/node/{label}/annotation/{annotation_id}/delete") in routes


def test_daemon_does_not_serve_legacy_flat_annotation_routes() -> None:
    routes = _daemon_routes()
    assert ("POST", "/annotation/{annotation_id}/update") not in routes, (
        "The retired flat /annotation/{id}/update route must "
        "be removed — daemon-api-contract.md scopes annotation writes "
        "under /node/{label}/annotation/..."
    )
    assert ("POST", "/annotation/{annotation_id}/delete") not in routes


def test_extension_client_uses_contract_annotation_routes() -> None:
    source = BACKEND_CLIENT.read_text(encoding="utf-8")
    assert "/node/${encodeURIComponent(label)}/annotation/" in source, (
        "BackendClient.updateAnnotation / deleteAnnotation must scope "
        "the annotation id under /node/{label}/annotation/... per the "
        "daemon contract."
    )
    import re

    flat_pattern = re.compile(r'`/annotation/\$\{encodeURIComponent')
    assert not flat_pattern.search(source), (
        "Old flat `/annotation/${id}/... template literal must be "
        "removed from backendClient.ts (must be scoped under /node/{label}/)."
    )
