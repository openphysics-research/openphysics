"""The layout release recipe builds this checkout's engine tree, all of it."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import shutil

import pytest

ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "layout-engine"
BUILDER = ROOT / "tools" / "release" / "build-layout.py"


def load_builder():
    spec = importlib.util.spec_from_file_location("layout_release_builder", BUILDER)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_recipe_defaults_to_the_checkout_engine_tree():
    assert load_builder().ENGINE == ENGINE
    assert (ENGINE / "Makefile").is_file()


def test_pinned_dependency_inputs_match_the_engine_tree():
    """The LEMON closure matches its provenance and the vendored xxHash its pin."""
    load_builder().verify_inputs(ENGINE)


def test_every_engine_source_is_a_release_source():
    """The Makefile's release lists name existing files, and no source file in
    the engine tree sits outside them."""
    if not shutil.which("make"):
        pytest.skip("requires make")
    sources, fields = load_builder().source_list(ENGINE)
    assert all(path.is_file() for path in sources), [str(p) for p in sources if not p.is_file()]
    assert fields["METRIC_FLAGS"]
    listed = {path.relative_to(ENGINE).as_posix() for path in sources if ENGINE in path.parents}
    present = {path.relative_to(ENGINE).as_posix()
               for directory, pattern in (("src", "*.c"), ("transport", "*.c"), ("solver", "*.cc"))
               for path in (ENGINE / directory).glob(pattern)}
    assert listed == present
