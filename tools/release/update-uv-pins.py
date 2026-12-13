"""Refresh the committed uv pin set (tools/release/uv-pins.json).

The release build bakes these pins into the .vsix's bundled/manifest.json;
the extension bootstrap verifies its uv download against the sha256 map, so
the network is never trusted for integrity. Pins update only via this helper
(then a code-reviewed commit), never at build time — release builds stay
network-independent.

Usage: .venv/bin/python tools/release/update-uv-pins.py [TAG]
       (defaults to the latest astral-sh/uv release)
"""

from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

TARGETS = {
    "x86_64-unknown-linux-gnu": "uv-x86_64-unknown-linux-gnu.tar.gz",
    "aarch64-unknown-linux-gnu": "uv-aarch64-unknown-linux-gnu.tar.gz",
    "x86_64-apple-darwin": "uv-x86_64-apple-darwin.tar.gz",
    "aarch64-apple-darwin": "uv-aarch64-apple-darwin.tar.gz",
    "x86_64-pc-windows-msvc": "uv-x86_64-pc-windows-msvc.zip",
    "aarch64-pc-windows-msvc": "uv-aarch64-pc-windows-msvc.zip",
}

# Floor for accepting a system uv instead of downloading the pinned one
# (needs: uv python install, uv venv --python, uv pip, uv export).
UV_MIN_VERSION = "0.5.0"

# CPython minor the bootstrap provisions (uv resolves the latest patch at
# install time; the resolved patch is recorded in the backend's state.json).
PYTHON_VERSION = "3.12"

PINS_PATH = Path(__file__).parent / "uv-pins.json"


def _fetch(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "openphysics-release"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read()


def main(argv: list[str]) -> int:
    if len(argv) > 1:
        tag = argv[1]
    else:
        latest = json.loads(
            _fetch("https://api.github.com/repos/astral-sh/uv/releases/latest")
        )
        tag = latest["tag_name"]

    base = f"https://github.com/astral-sh/uv/releases/download/{tag}"
    sha256: dict[str, str] = {}
    for triple, asset in TARGETS.items():
        text = _fetch(f"{base}/{asset}.sha256").decode("utf-8")
        digest = text.split()[0].strip()
        if len(digest) != 64:
            raise SystemExit(f"malformed sha256 for {asset}: {text!r}")
        sha256[triple] = digest
        print(f"  {triple}: {digest[:16]}…")

    pins = {
        "uv_version": tag,
        "uv_min_version": UV_MIN_VERSION,
        "python_version": PYTHON_VERSION,
        "sha256": sha256,
    }
    PINS_PATH.write_text(json.dumps(pins, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {PINS_PATH} (uv {tag})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
