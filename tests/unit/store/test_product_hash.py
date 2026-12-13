"""The canonical hasher, pinned against fixed inputs.

Every consumer — serving, judging, gating, staleness, backfill — reads through
``store/product_hash.py``, so what it treats as substantive is the whole
definition of "the product changed". These pin that definition: which fields
move a hash, which orderings matter, what a directory hash sees and what it
skips.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from openphysics.store import ensure_project, product_hash
from openphysics.store.product_judgments import node_judged_hash


def _node(**overrides):
    fields = {
        "content": "I(s) at one loop",
        "description": "the s-channel loop integral",
        "dependency_uids": ["node-7", "node-3"],
        "paper_references": ["Wald1984:wald.pdf:446:D.9"],
    }
    fields.update(overrides)
    return fields


def test_substantive_hash_is_stable_across_calls() -> None:
    assert product_hash.substantive_hash(**_node()) == product_hash.substantive_hash(
        **_node()
    )


@pytest.mark.parametrize(
    "field, value",
    [
        ("content", "I(s) IS DIVERGENT"),
        ("description", "a different claim entirely"),
        ("dependency_uids", ["node-7", "node-3", "node-11"]),
        ("paper_references", ["Wald1984:wald.pdf:447:D.10"]),
    ],
)
def test_each_substantive_field_moves_the_hash(field: str, value) -> None:
    assert product_hash.substantive_hash(
        **_node(**{field: value})
    ) != product_hash.substantive_hash(**_node())


def test_dependency_order_is_irrelevant() -> None:
    """Dependencies are an order-free edge set; resupplying them in another
    order is not an edit."""
    assert product_hash.substantive_hash(
        **_node(dependency_uids=["node-3", "node-7"])
    ) == product_hash.substantive_hash(**_node(dependency_uids=["node-7", "node-3"]))


def test_paper_reference_order_is_significant() -> None:
    """The store keeps paper references in stored order and its own change
    detection compares them in order, so the hash and the ``change_log`` agree on
    what a change is. A reorder-only re-emission lapses the judgment: the safe
    direction."""
    ordered = ["A:a.pdf:1", "B:b.pdf:2"]
    assert product_hash.substantive_hash(
        **_node(paper_references=list(reversed(ordered)))
    ) != product_hash.substantive_hash(**_node(paper_references=ordered))


def test_judged_hash_chains_one_level() -> None:
    """A direct dependency's own content rides the dependent's judged hash, so
    editing it lapses the dependent's approval."""
    base = product_hash.judged_hash(
        **_node(), dependency_hashes={"node-3": "aaa", "node-7": "bbb"}
    )
    moved = product_hash.judged_hash(
        **_node(), dependency_hashes={"node-3": "aaa", "node-7": "ccc"}
    )
    assert base != moved


def test_judged_hash_ignores_dependency_hash_order() -> None:
    """The dependency hashes are a mapping from uid to hash; supplying it in
    another order is not an edit."""
    assert product_hash.judged_hash(
        **_node(), dependency_hashes={"node-3": "aaa", "node-7": "bbb"}
    ) == product_hash.judged_hash(
        **_node(), dependency_hashes={"node-7": "bbb", "node-3": "aaa"}
    )


def test_a_declared_dependency_that_resolves_to_no_node_contributes_nothing(
    project_root: Path,
) -> None:
    """A draft written by an older build can still declare a deleted input.
    Reusing the label leaves its judged hash unchanged because the edge is gone."""
    store = ensure_project(project_root)
    upstream = {
        "label": "UPSTREAM",
        "description": "a stable premise",
        "content": "U = 1",
        "variables_introduced": [],
        "variables_used": [],
        "assumptions": [],
        "actor": "human",
    }
    store.store_node(**upstream)
    target = store.target_create(label="Unresolved dependency fixture")
    store.store_prenode(
        label_stem="dependent",
        description="a claim on the premise",
        content="D from U",
        dependencies=["UPSTREAM"],
        target=target["id"],
        revision=target["revision"],
        role_set="calculator",
    )
    def dependent():
        with store._connect() as conn:
            node_id = conn.execute(
                "SELECT node_id FROM nodes WHERE label = 'draft:DEPENDENT'"
            ).fetchone()["node_id"]
            declared = json.loads(
                conn.execute(
                    "SELECT declared_dependencies FROM draft_handles "
                    "WHERE draft_handle = 'draft:DEPENDENT'"
                ).fetchone()["declared_dependencies"]
            )
            return declared, node_judged_hash(conn, node_id)

    store.delete_node(label="UPSTREAM", actor="human", repair=True)
    declared, orphaned = dependent()
    assert declared == []
    with store.atomic_write_batch() as conn:
        conn.execute(
            "UPDATE draft_handles SET declared_dependencies = ? WHERE draft_handle = ?",
            (json.dumps(["UPSTREAM"]), "draft:DEPENDENT"),
        )
    assert dependent() == (["UPSTREAM"], orphaned)

    store.store_node(**upstream)
    assert dependent() == (["UPSTREAM"], orphaned)


def test_judged_hash_differs_from_the_unchained_hash() -> None:
    assert product_hash.judged_hash(
        **_node(), dependency_hashes={}
    ) != product_hash.substantive_hash(**_node())


def test_file_hash_is_over_the_bytes(tmp_path: Path) -> None:
    path = tmp_path / "section-3.md"
    path.write_text("one", encoding="utf-8")
    first = product_hash.file_hash(path)
    path.write_text("one", encoding="utf-8")
    assert product_hash.file_hash(path) == first
    path.write_text("two", encoding="utf-8")
    assert product_hash.file_hash(path) != first


def test_a_missing_path_hashes_to_the_deleted_sentinel(tmp_path: Path) -> None:
    """A verdict on a deletion binds to the absence and lapses when the file
    reappears."""
    path = tmp_path / "gone.md"
    assert product_hash.file_hash(path) == product_hash.DELETED
    assert product_hash.directory_hash(tmp_path / "gone") == product_hash.DELETED


def test_a_re_executed_notebook_keeps_its_hash(tmp_path: Path) -> None:
    """``.ipynb`` outputs and execution counts are stripped before hashing, so a
    re-run whose source did not change is not an edit."""
    path = tmp_path / "run.ipynb"
    source = {
        "cells": [
            {
                "cell_type": "code",
                "source": ["print(1)\n"],
                "outputs": [],
                "execution_count": None,
                "metadata": {},
            }
        ],
        "metadata": {},
        "nbformat": 4,
        "nbformat_minor": 5,
    }
    path.write_text(json.dumps(source), encoding="utf-8")
    before = product_hash.file_hash(path)

    executed = json.loads(json.dumps(source))
    executed["cells"][0]["outputs"] = [{"output_type": "stream", "text": ["1\n"]}]
    executed["cells"][0]["execution_count"] = 1
    path.write_text(json.dumps(executed), encoding="utf-8")
    assert product_hash.file_hash(path) == before

    executed["cells"][0]["source"] = ["print(2)\n"]
    path.write_text(json.dumps(executed), encoding="utf-8")
    assert product_hash.file_hash(path) != before


def test_directory_hash_sees_every_file_under_it(tmp_path: Path) -> None:
    root = tmp_path / "code" / "solver.0"
    (root / "lib").mkdir(parents=True)
    (root / "solver.py").write_text("print(1)", encoding="utf-8")
    (root / "lib" / "helper.py").write_text("x = 1", encoding="utf-8")
    before = product_hash.directory_hash(root)

    (root / "lib" / "helper.py").write_text("x = 2", encoding="utf-8")
    assert product_hash.directory_hash(root) != before


def test_a_rename_inside_the_directory_moves_the_hash(tmp_path: Path) -> None:
    """The path is hashed beside the bytes, so moving a file is an edit to the
    code even when no byte of it changed."""
    root = tmp_path / "code" / "solver.0"
    root.mkdir(parents=True)
    (root / "a.py").write_text("x = 1", encoding="utf-8")
    before = product_hash.directory_hash(root)
    (root / "a.py").rename(root / "b.py")
    assert product_hash.directory_hash(root) != before


def test_execution_by_products_and_caches_are_excluded(tmp_path: Path) -> None:
    """The code is what is verified; a re-run rewrites ``output/`` and
    ``figures/`` without changing anything a Critic judged."""
    root = tmp_path / "code" / "solver.0"
    root.mkdir(parents=True)
    (root / "solver.py").write_text("print(1)", encoding="utf-8")
    before = product_hash.directory_hash(root)

    for relative in (
        "output/run.log",
        "figures/plot.png",
        "__pycache__/solver.cpython-312.pyc",
        ".pytest_cache/CACHEDIR.TAG",
        "lib/__pycache__/helper.pyc",
        ".ipynb_checkpoints/run-checkpoint.ipynb",
        ".DS_Store",
        "solver.py.swp",
    ):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("by-product", encoding="utf-8")
    assert product_hash.directory_hash(root) == before


def test_output_written_outside_the_named_directories_is_hashed(tmp_path: Path) -> None:
    """The exclusion is by name: a script that writes its results beside the code
    churns the hash on every run — the safe direction, and a convention rather
    than a mechanism."""
    root = tmp_path / "code" / "solver.0"
    root.mkdir(parents=True)
    (root / "solver.py").write_text("print(1)", encoding="utf-8")
    before = product_hash.directory_hash(root)
    (root / "results.csv").write_text("1,2,3", encoding="utf-8")
    assert product_hash.directory_hash(root) != before


def test_the_target_stamp_is_not_part_of_the_code(tmp_path: Path) -> None:
    root = tmp_path / "code" / "solver.0"
    root.mkdir(parents=True)
    (root / "solver.py").write_text("print(1)", encoding="utf-8")
    before = product_hash.directory_hash(root)
    (root / ".openphysics-target").write_text(
        json.dumps({"target_id": "target-1", "revision": 0}), encoding="utf-8"
    )
    assert product_hash.directory_hash(root) == before


def test_symlinks_are_skipped(tmp_path: Path) -> None:
    """A link cannot smuggle content into a judged unit."""
    root = tmp_path / "code" / "solver.0"
    root.mkdir(parents=True)
    (root / "solver.py").write_text("print(1)", encoding="utf-8")
    before = product_hash.directory_hash(root)

    outside = tmp_path / "outside.py"
    outside.write_text("secret", encoding="utf-8")
    (root / "linked.py").symlink_to(outside)
    assert product_hash.directory_hash(root) == before
    assert product_hash.file_hash(root / "linked.py") == product_hash.DELETED


# ---- the target completion ------------------------------------------------


_DELIVERABLES = '["an analytic expression for the wall contribution"]'
_PRODUCTS = [
    ("prenode", "draft:WALL_RADIUS", "3f9ac2"),
    ("file", "write-up/section-3.md", "8b10e7"),
]


def _completion(**overrides):
    fields = {"deliverables_json": _DELIVERABLES, "products": list(_PRODUCTS)}
    fields.update(overrides)
    return fields


def test_the_target_completion_hash_is_stable_across_calls() -> None:
    assert product_hash.target_completion_hash(
        **_completion()
    ) == product_hash.target_completion_hash(**_completion())


def test_the_target_completion_hash_ignores_product_order() -> None:
    assert product_hash.target_completion_hash(
        **_completion(products=list(reversed(_PRODUCTS)))
    ) == product_hash.target_completion_hash(**_completion())


@pytest.mark.parametrize(
    "label, products",
    [
        # A product's content moved.
        ("edited", [("prenode", "draft:WALL_RADIUS", "0000ff"), _PRODUCTS[1]]),
        # A product was added.
        ("added", [*_PRODUCTS, ("file", "write-up/section-4.md", "aa11bb")]),
        # A product was removed.
        ("removed", [_PRODUCTS[0]]),
        # A prenode re-emitted under a new handle: same content, new ref.
        ("re-emitted", [("prenode", "draft:WALL_RADIUS_2", "3f9ac2"), _PRODUCTS[1]]),
        # A file renamed: same bytes, new path.
        ("renamed", [_PRODUCTS[0], ("file", "write-up/intro.md", "8b10e7")]),
    ],
)
def test_any_change_to_the_work_moves_the_target_completion_hash(
    label: str, products: list[tuple[str, str, str]]
) -> None:
    assert product_hash.target_completion_hash(
        **_completion(products=products)
    ) != product_hash.target_completion_hash(**_completion())


def test_editing_the_deliverables_moves_the_target_completion_hash() -> None:
    assert product_hash.target_completion_hash(
        **_completion(deliverables_json='["and a numerical cross-check"]')
    ) != product_hash.target_completion_hash(**_completion())


# --- the canonical form, pinned --------------------------------------------
#
# Stored and shared hashes are snapshot values compared across builds and
# workspaces (sharing.md §"Product hashes"), so each hasher's output is pinned
# to a digest. A change to the canonical form — key names, separators, the
# ASCII escaping of non-ASCII text, the sort, the notebook stripping or the
# directory line format — fails here, and updating a digest is the decision to
# lapse every stored hash of that kind.

_GOLDEN_NODE = {
    "content": "Ω(E) = e^{S/k} — entropy",
    "description": "Boltzmann's relation, Übersicht",
    "dependency_uids": ["node-b", "node-a"],
    "paper_references": ["Wald1984:wald.pdf:446:D.9", "Carroll:c.pdf:1:1.1"],
}


def test_the_unchained_hash_is_pinned() -> None:
    assert product_hash.substantive_hash(**_GOLDEN_NODE) == (
        "119a87b6ad1f30d97beafc369a00574e149ea5b84875deb2f7fee1b2a1d92e16"
    )


def test_the_judged_hash_is_pinned() -> None:
    assert product_hash.judged_hash(
        **_GOLDEN_NODE,
        dependency_hashes={"node-b": "b" * 64, "node-a": "a" * 64},
    ) == "a1136d9fd270b7c1a591ce390be09677bbab1f333ed23e5dfd92852dac494499"


def test_the_target_completion_hash_is_pinned() -> None:
    assert product_hash.target_completion_hash(
        deliverables_json='["the derivation"]',
        products=[
            ("prenode", "draft:B", "1" * 64),
            ("file", "write-up/a.md", product_hash.DELETED),
        ],
    ) == "ceafed84b84635a774df15750249e3ab28c912b171817842534d48fef484efc5"


def test_the_file_hash_is_pinned(tmp_path: Path) -> None:
    path = tmp_path / "section.md"
    path.write_bytes("Ω entropy\n".encode("utf-8"))
    assert product_hash.file_hash(path) == (
        "6d0358a21b8b4a41e83d4af7cf1202fc5b6a716769d1bc1d9a5b415fe3ce6151"
    )


def test_the_notebook_hash_is_pinned(tmp_path: Path) -> None:
    path = tmp_path / "calc.ipynb"
    path.write_text(
        json.dumps(
            {
                "cells": [
                    {
                        "cell_type": "code",
                        "execution_count": 7,
                        "metadata": {},
                        "outputs": [{"output_type": "stream", "text": "42"}],
                        "source": ["print(42)"],
                    }
                ],
                "metadata": {},
                "nbformat": 4,
                "nbformat_minor": 5,
            },
            indent=1,
        ),
        encoding="utf-8",
    )
    assert product_hash.file_hash(path) == (
        "60f68ea4e23b06be7fc8ceca875b1f24a17116a09a200ff747a79fe7557bfb7a"
    )


def test_the_directory_hash_is_pinned(tmp_path: Path) -> None:
    root = tmp_path / "code"
    for relative, body in (
        ("solver.py", b"print(1)\n"),
        ("src/helper.py", b"x = 2\n"),
        ("output/result.txt", b"42\n"),
        ("__pycache__/solver.pyc", b"junk"),
        (".openphysics-target", b"stamp"),
    ):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    assert product_hash.directory_hash(root) == (
        "cefd79d54c5082ca29f95c9fa3fe892c96f4f760c7ac1bc6cc5da72de0dbeb5b"
    )


def test_a_name_that_is_not_utf8_hashes_as_its_bytes(tmp_path: Path) -> None:
    """A path enters the directory hash as the bytes the file system names it
    by, so a file whose name is not valid UTF-8 is hashed rather than raising,
    and a UTF-8 name reads as its UTF-8 — the form the golden above pins."""
    root = tmp_path / "code"
    root.mkdir()
    (root / "a.py").write_bytes(b"print(1)\n")
    try:
        descriptor = os.open(os.fsencode(root) + b"/bad\xff.py", os.O_CREAT | os.O_WRONLY)
    except OSError:
        pytest.skip("this file system refuses a name that is not valid UTF-8")
    os.write(descriptor, b"print(2)\n")
    os.close(descriptor)

    lines = sorted(
        [
            b"a.py\t" + hashlib.sha256(b"print(1)\n").hexdigest().encode("ascii"),
            b"bad\xff.py\t" + hashlib.sha256(b"print(2)\n").hexdigest().encode("ascii"),
        ]
    )
    assert product_hash.directory_hash(root) == hashlib.sha256(b"\n".join(lines)).hexdigest()


# --- the derivation's memo -------------------------------------------------


def test_the_memo_serves_an_unchanged_product_without_rehashing(tmp_path) -> None:
    """A second pass over an unchanged product reads the memo, not the bytes."""
    path = tmp_path / "section.md"
    path.write_text("the argument", encoding="utf-8")
    memo: dict = {}

    with product_hash.memoized_by_stat(memo):
        first = product_hash.product_hash("file", path)
    assert list(memo.values()) == [first]

    # Rewrite the bytes but keep the stat signature: the memo answers, which is
    # the disclosed miss the signature carries everywhere it is used.
    stat = path.stat()
    path.write_text("something else", encoding="utf-8")
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    with product_hash.memoized_by_stat(memo):
        assert product_hash.product_hash("file", path) == first

    # Outside the memo the hasher always reads the bytes.
    assert product_hash.product_hash("file", path) != first


def test_the_memo_keeps_one_entry_per_product_across_derivations(tmp_path) -> None:
    """An edit mints a fresh key; the pass that did not ask for the old one
    drops it, so the dict tracks the products rather than their history."""
    first = tmp_path / "a.md"
    second = tmp_path / "b.md"
    first.write_text("one", encoding="utf-8")
    second.write_text("two", encoding="utf-8")
    memo: dict = {}

    with product_hash.memoized_by_stat(memo):
        product_hash.product_hash("file", first)
        product_hash.product_hash("file", second)
    assert len(memo) == 2

    first.write_text("one, rewritten", encoding="utf-8")
    with product_hash.memoized_by_stat(memo):
        after = product_hash.product_hash("file", first)
        product_hash.product_hash("file", second)

    assert len(memo) == 2
    assert after in memo.values()


def test_a_product_the_pass_did_not_ask_for_leaves_the_memo(tmp_path) -> None:
    path = tmp_path / "gone.md"
    path.write_text("body", encoding="utf-8")
    memo: dict = {}

    with product_hash.memoized_by_stat(memo):
        product_hash.product_hash("file", path)
    assert len(memo) == 1

    with product_hash.memoized_by_stat(memo):
        pass
    assert memo == {}
