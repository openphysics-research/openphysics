"""Install boundary: initialization preserves pre-existing project state."""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.mark.parametrize("existing_dir", [".sophia", ".trellis"])
def test_init_allows_and_preserves_existing_state_directory(
    tmp_path: Path, run_openphysics, existing_dir: str
) -> None:
    existing = tmp_path / existing_dir
    existing.mkdir()
    marker = existing / "keep.txt"
    marker.write_text("preserve", encoding="utf-8")

    result = run_openphysics("init", str(tmp_path))

    assert result.returncode == 0, result.stderr
    assert (tmp_path / ".openphysics" / "config.json").is_file()
    assert marker.read_text(encoding="utf-8") == "preserve"
