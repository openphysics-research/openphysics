"""Every npm install-script package must be on the reviewed allowlist.

``tools/release/check-install-scripts.py`` is the release gate; running it
here makes the ordinary contract suite enforce the same invariant on every
lockfile change, not only at release staging.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_install_script_packages_match_reviewed_allowlist() -> None:
    result = subprocess.run(
        [sys.executable, str(REPO_ROOT / "tools" / "release" / "check-install-scripts.py")],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
    )
    assert result.returncode == 0, result.stderr or result.stdout
