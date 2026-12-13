"""`/health` identifies a daemon without disclosing where the project lives.

`/health` is the one unauthenticated daemon route: a client has to be able to
ask "is this daemon mine?" before it holds the bearer token. Publishing the
absolute project root answered that, but also handed the researcher's
filesystem layout — username and project name included — to any local process,
or to a browser that reached the loopback port through DNS rebinding.

The route now publishes a per-response salt and a digest of the canonical root.
A client that already knows its own root can still verify identity; anything
else learns nothing it can use.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.project import (
    canonical_project_key,
    fingerprint_digest,
    project_fingerprint,
)
from openphysics.service import BackendService

# The extension recomputes this digest in TypeScript. Both sides pin the same
# vector: if they ever diverge the extension silently stops recognizing its own
# daemon, which is a far quieter failure than a test going red.
#
# The vector fixes the digest of an already-canonical key, never a literal path
# routed through canonicalization. Canonicalization is platform-specific — on
# macOS `realpath` resolves `/tmp` to `/private/tmp`, and on Windows the key
# gains a drive letter and folds to lower case — so pinning a path would make
# this vector disagree with itself across the three OSes we ship on.
_VECTOR_KEY = "/tmp/openphysics-fingerprint-vector"
_VECTOR_SALT = "0123456789abcdef0123456789abcdef"
_VECTOR_DIGEST = "ffdaeadf41e773f16fc0a208c2cb93fcc8311f4fa01ef72de4be273a297a69ad"


@pytest.fixture()
def client(tmp_path: Path) -> TestClient:
    service = BackendService(tmp_path)
    service.initialize_project()
    return TestClient(create_app(service=service, auth_token="test-token"))


def test_health_never_reveals_the_project_path(client: TestClient, tmp_path: Path) -> None:
    payload = client.get("/health").json()
    body = repr(payload)
    assert str(tmp_path) not in body, payload
    assert "project_root" not in payload, payload
    assert tmp_path.name not in body, payload


def test_a_client_knowing_its_root_still_verifies_identity(
    client: TestClient, tmp_path: Path
) -> None:
    payload = client.get("/health").json()
    assert payload["project_fingerprint"] == project_fingerprint(
        tmp_path, payload["fingerprint_salt"]
    )


def test_a_different_root_does_not_verify(client: TestClient) -> None:
    payload = client.get("/health").json()
    assert payload["project_fingerprint"] != project_fingerprint(
        "/somewhere/else", payload["fingerprint_salt"]
    )


def test_salt_is_fresh_per_response(client: TestClient) -> None:
    """A fixed salt would let an attacker precompute likely paths once."""

    first = client.get("/health").json()
    second = client.get("/health").json()
    assert first["fingerprint_salt"] != second["fingerprint_salt"]
    assert first["project_fingerprint"] != second["project_fingerprint"]


def test_fingerprint_matches_the_extension_implementation() -> None:
    assert fingerprint_digest(_VECTOR_KEY, _VECTOR_SALT) == _VECTOR_DIGEST


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlink semantics")
def test_canonical_key_resolves_a_symlinked_root(tmp_path: Path) -> None:
    """Two spellings of one project must produce one key.

    This is the half of the fingerprint that cannot be pinned cross-platform:
    macOS reaches most temporary directories through a symlink, so a client
    naming the link and a daemon naming the target have to agree here.
    """

    target = tmp_path / "real-project"
    target.mkdir()
    link = tmp_path / "linked-project"
    link.symlink_to(target)
    assert canonical_project_key(link) == canonical_project_key(target)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows path folding")
def test_canonical_key_folds_windows_case() -> None:
    """Windows compares paths case-insensitively; a digest does not."""

    assert canonical_project_key("C:\\Projects\\Physics") == os.path.normcase(
        "C:\\Projects\\Physics"
    )


def test_health_stays_reachable_without_a_token(client: TestClient) -> None:
    """Identity has to be checkable before the client holds the token."""

    assert client.get("/health").status_code == 200
    assert client.get("/nodes").status_code == 401
