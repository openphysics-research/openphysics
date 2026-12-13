"""Autonomy gates read the effective value; the one leaf outside the umbrella
reads the bare value.

``workflow.full_auto`` is an umbrella over four delegable leaves, applied as a
derived overlay: a gate is open when its own leaf is on **or** the umbrella is.
That only holds while every gate routes through
``common.effective_workflow_flag``. A gate that reads ``auto_flag_clearing``
straight out of the config mapping silently ignores the umbrella — the failure
is invisible in a default-configured project, because the two agree until
someone turns the umbrella on alone.

So this gate is structural: no bare config lookup of a guarded leaf may live in
``src/openphysics`` outside the sites blessed below. Blessing a new one is a
deliberate edit here, with a reason.

``workflow.flag_repair_mode`` is the mirror-image case and the second test
below owns it. It is a scope, not a delegation, so the umbrella must **not**
reach it — and ``effective_workflow_flag`` applies the umbrella to whatever
leaf it is handed. Its gate therefore reads the bare value on purpose, and what
needs guarding is the opposite direction: that no call anywhere in the tree
passes that leaf to the helper. A rename sweep over the old ``repair_mode``
spelling is exactly how that regression comes back.
"""

from __future__ import annotations

import ast
from pathlib import Path


SRC_ROOT = Path(__file__).resolve().parents[3] / "src" / "openphysics"

#: The leaves whose gates must consult the umbrella. ``auto_target``,
#: ``auto_guidance`` and ``auto_node_edits`` are not listed: they are new with
#: the umbrella, so no pre-umbrella bare read of them exists to guard against,
#: and each would trip the same review if one were added. ``flag_repair_mode``
#: is absent for the same reason from the other direction — the umbrella does
#: not cover it, so a bare read of it is the correct spelling rather than the
#: bug. :data:`UNGUARDED_LEAVES` holds that leaf to its own rule.
GUARDED_LEAVES = frozenset({"auto_flag_clearing"})

#: Leaves the umbrella must not reach. ``effective_workflow_flag`` ORs in
#: ``full_auto`` whatever leaf it is given, so handing it one of these puts the
#: leaf back under the umbrella.
UNGUARDED_LEAVES = frozenset({"flag_repair_mode"})

#: Module path -> why a bare read is correct there. Every other bare read of a
#: guarded leaf is a gate that forgot the umbrella.
#:
#: Deliberately short. The detector matches how a *gate* pulls a leaf out of a
#: config mapping — a subscript or ``.get`` keyed on the leaf name — so the
#: other places the leaf names appear never reach it and need no blessing:
#: ``common.py`` takes the leaf as a parameter, ``project.py``'s DEFAULT_CONFIG
#: is a literal, ``compose_state_builder.py``
#: and ``config_cascade.py`` carry the names in mapping tables, and every gate
#: passes the leaf to ``effective_workflow_flag`` as an argument.
BLESSED: dict[str, str] = {
    "store/project_state.py": (
        "the dedicated setters assign the leaf the user asked for "
        "(update_flag_repair_mode / update_agent_flag_clearing); a write targets "
        "the stored leaf, never the derived overlay"
    ),
}


def _module_key(path: Path) -> str:
    return path.relative_to(SRC_ROOT).as_posix()


def _python_sources() -> list[Path]:
    return sorted(
        p for p in SRC_ROOT.rglob("*.py") if "__pycache__" not in p.parts
    )


def _bare_leaf_reads(tree: ast.AST) -> list[tuple[int, str]]:
    """Every ``<expr>["<leaf>"]`` / ``<expr>.get("<leaf>", ...)`` in ``tree``.

    Both spellings are how a caller pulls a leaf out of the ``workflow`` block.
    A call to ``effective_workflow_flag(config, "auto_flag_clearing")`` passes
    the leaf as a plain argument and so is invisible here — which is the point.
    :func:`_umbrella_reads` is the detector for that shape.
    """
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript):
            key = node.slice
            if isinstance(key, ast.Constant) and key.value in GUARDED_LEAVES:
                found.append((node.lineno, str(key.value)))
        elif isinstance(node, ast.Call):
            func = node.func
            if (
                isinstance(func, ast.Attribute)
                and func.attr == "get"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and node.args[0].value in GUARDED_LEAVES
            ):
                found.append((node.lineno, str(node.args[0].value)))
    return found


def test_src_root_is_present() -> None:
    """Guard the guard: a moved tree must fail loudly, not scan nothing."""
    sources = _python_sources()
    assert sources, f"no Python sources under {SRC_ROOT}; this gate is inert"


def test_no_unblessed_bare_leaf_reads() -> None:
    offenders: list[str] = []
    for path in _python_sources():
        key = _module_key(path)
        if key in BLESSED:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError as exc:  # pragma: no cover - a broken tree fails elsewhere
            raise AssertionError(f"could not parse {key}: {exc}") from exc
        for lineno, leaf in _bare_leaf_reads(tree):
            offenders.append(f"{key}:{lineno} reads workflow.{leaf} directly")
    assert not offenders, (
        "autonomy gates must read through common.effective_workflow_flag so "
        "workflow.full_auto applies; a bare leaf read ignores the umbrella:\n  "
        + "\n  ".join(offenders)
        + "\n\nIf a site legitimately wants the stored leaf (a setter, a schema "
        "declaration, a verbatim config report), add it to BLESSED with the reason."
    )


def test_every_blessed_module_exists_and_still_reads_a_leaf() -> None:
    """A blessing that no longer applies is a stale exemption hiding future
    offenders in that module, so it has to be removed when its read goes."""
    stale: list[str] = []
    for key, reason in BLESSED.items():
        path = SRC_ROOT / key
        if not path.exists():
            stale.append(f"{key} (blessed for: {reason}) no longer exists")
            continue
        if not _bare_leaf_reads(ast.parse(path.read_text(encoding="utf-8"))):
            stale.append(f"{key} (blessed for: {reason}) no longer reads a guarded leaf")
    assert not stale, "stale entries in BLESSED:\n  " + "\n  ".join(stale)


def _umbrella_reads(tree: ast.AST) -> list[tuple[int, str]]:
    """Every ``effective_workflow_flag(..., "<leaf>")`` naming an unguarded leaf.

    The helper is called positionally everywhere in the tree, and the leaf is
    always a literal, so a literal second argument is the whole surface.
    """
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = (
            func.attr if isinstance(func, ast.Attribute)
            else func.id if isinstance(func, ast.Name)
            else None
        )
        if name != "effective_workflow_flag":
            continue
        literals = [
            arg.value for arg in node.args
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str)
        ] + [
            kw.value.value for kw in node.keywords
            if isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str)
        ]
        for value in literals:
            if value in UNGUARDED_LEAVES:
                found.append((node.lineno, value))
    return found


def test_no_leaf_outside_the_umbrella_is_read_through_it() -> None:
    """``flag_repair_mode`` is a scope, not a delegation, so ``full_auto`` must
    not grant it. The helper applies the umbrella to whatever leaf it is handed,
    so the only way to keep the leaf out is never to hand it over.

    Tree-wide on purpose: the regression this catches arrives as a rename sweep
    over the old ``repair_mode`` spelling, which lands wherever that spelling
    was, not in the one function a local spy would exercise.
    """
    offenders: list[str] = []
    for path in _python_sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for lineno, leaf in _umbrella_reads(tree):
            offenders.append(f"{_module_key(path)}:{lineno} reads workflow.{leaf} through the umbrella helper")
    assert not offenders, (
        "workflow.flag_repair_mode is not an autonomy leaf and workflow.full_auto "
        "does not cover it; effective_workflow_flag ORs the umbrella into every "
        "leaf it is given, so this read puts it back under full_auto:\n  "
        + "\n  ".join(offenders)
        + "\n\nRead the leaf straight off the resolved workflow mapping instead."
    )


def test_the_unguarded_leaf_still_has_a_gate_reading_it_bare() -> None:
    """Guard the guard from the other side: if the bare read disappears the
    test above passes vacuously, which is how a regressed gate would look."""
    bare = frozenset(UNGUARDED_LEAVES)
    sites: list[str] = []
    for path in _python_sources():
        # The setters in BLESSED assign the stored leaf, so their subscript is a
        # write rather than a gate and would satisfy this check without one.
        if _module_key(path) in BLESSED:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Subscript):
                key = node.slice
                if isinstance(key, ast.Constant) and key.value in bare:
                    sites.append(f"{_module_key(path)}:{node.lineno}")
            elif isinstance(node, ast.Call):
                func = node.func
                if (
                    isinstance(func, ast.Attribute)
                    and func.attr == "get"
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and node.args[0].value in bare
                ):
                    sites.append(f"{_module_key(path)}:{node.lineno}")
    assert sites, (
        "no bare read of workflow.flag_repair_mode survives in src/openphysics, "
        "so test_no_leaf_outside_the_umbrella_is_read_through_it now asserts "
        "nothing; the gate in store/node_lifecycle.py is supposed to be one."
    )
