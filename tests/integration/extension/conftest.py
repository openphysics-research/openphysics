"""Shared fixtures for extension integration tests.

The TypeScript extension code lives in ``openphysics-extension/src/``;
its node-runtime unit tests live next to it under ``src/test/`` and are
executed by ``npm run test``. The tests under this package verify the
daemon-side surface the extension consumes — endpoint coverage, SSE
event emission, and webview-facing payload shapes — without launching
the extension itself.
"""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
EXTENSION_SRC = REPO_ROOT / "openphysics-extension" / "src"
BACKEND_CLIENT = EXTENSION_SRC / "backendClient.ts"
EXTENSION_TS = EXTENSION_SRC / "extension.ts"
