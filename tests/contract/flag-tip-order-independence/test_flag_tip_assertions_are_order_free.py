"""No test asserts more than one flag tip in a fixed order.

``list_flag_tips`` orders by ``flagged_at ASC, label ASC``
(``store/flags.py``). ``flagged_at`` comes from ``utc_now``, which is
second-granular, so two flags raised in one test land in the same second or in
adjacent ones depending on where the second boundary falls under load. Where the
flag order and the label order agree the two readings coincide and the assertion
looks stable; where they disagree it is a coin flip that passes in isolation and
in its own file, and fails only in a loaded parallel run. One such assertion
shipped and was caught that way; a second was stable by luck rather than by
construction.

So this gate is structural: an assertion over more than one tip compares a set, a
dict, or a ``sorted()`` list, never a bare list, and never reaches past index 0.
The two shapes below are what an order-dependent assertion looks like:

* ``assert [tip.label for tip in store.list_flag_tips()] == ["A", "B"]`` — a list
  literal of two or more on the right of a comparison whose other side is built
  from the tips.
* ``tips = store.list_flag_tips()`` then ``tips[1]`` — index 0 is the single-tip
  case and is allowed; anything past it is reading an order.

``sorted(...)`` on either side clears both, because it states the order the
assertion wants rather than inheriting the query's.
"""

from __future__ import annotations

import ast
from pathlib import Path


TESTS_ROOT = Path(__file__).resolve().parents[2]

#: The query whose order is not a promise.
TIP_QUERY = "list_flag_tips"


def _test_sources() -> list[Path]:
    return sorted(p for p in TESTS_ROOT.rglob("*.py") if "__pycache__" not in p.parts)


def _mentions_tip_query(node: ast.AST) -> bool:
    """Whether ``node`` contains a call to the tip query."""
    for inner in ast.walk(node):
        if isinstance(inner, ast.Call):
            func = inner.func
            if isinstance(func, ast.Attribute) and func.attr == TIP_QUERY:
                return True
            if isinstance(func, ast.Name) and func.id == TIP_QUERY:
                return True
    return False


def _is_sorted_call(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "sorted"
    )


def _mentions_any_name(node: ast.AST, names: set[str]) -> bool:
    """Whether ``node`` reads one of ``names``."""
    return any(
        isinstance(inner, ast.Name) and inner.id in names for inner in ast.walk(node)
    )


def _tip_bound_names(func: ast.AST) -> set[str]:
    """Names holding something derived from the tip query, inside one function.

    Derived, not just the raw list: ``tips = [t.label for t in list_flag_tips()]``
    binds the order just as ``tips = list_flag_tips()`` does, and the assertion
    that reads it is usually a statement or two further down.
    """
    names: set[str] = set()
    for node in ast.walk(func):
        if isinstance(node, ast.Assign) and _mentions_tip_query(node.value):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    names.add(target.id)
    return names


def _ordered_sequence_comparisons(func: ast.AST, bound: set[str]) -> list[int]:
    """Lines comparing something tip-derived against a multi-element sequence.

    A tuple counts as well as a list: ``== ("A", "B")`` states an order exactly
    as ``== ["A", "B"]`` does. ``sorted()`` on either side clears the check,
    because it states the order the assertion wants rather than inheriting the
    query's.
    """
    found: list[int] = []
    for node in ast.walk(func):
        if not isinstance(node, ast.Compare):
            continue
        sides = [node.left, *node.comparators]
        if any(_is_sorted_call(side) for side in sides):
            continue
        literals = [
            side
            for side in sides
            if isinstance(side, (ast.List, ast.Tuple)) and len(side.elts) > 1
        ]
        if not literals:
            continue
        for side in sides:
            if side in literals:
                continue
            if _mentions_tip_query(side) or _mentions_any_name(side, bound):
                found.append(node.lineno)
                break
    return found


def _reads_past_the_first_tip(func: ast.AST, bound: set[str]) -> list[int]:
    """Lines subscripting a tip list past index 0.

    Both spellings: through a name the function bound, and straight off the call
    (``list_flag_tips()[1]``), which needs no variable at all.
    """
    found: list[int] = []
    for node in ast.walk(func):
        if not isinstance(node, ast.Subscript):
            continue
        value, index = node.value, node.slice
        from_name = isinstance(value, ast.Name) and value.id in bound
        from_call = isinstance(value, ast.Call) and _mentions_tip_query(value)
        if not (from_name or from_call):
            continue
        if isinstance(index, ast.Constant) and isinstance(index.value, int):
            if index.value != 0:
                found.append(node.lineno)
    return found


def _offences(tree: ast.AST) -> list[tuple[int, str]]:
    """Every order-dependent flag-tip assertion in one module, by line.

    Walked per function, because what makes an assertion order-dependent can be
    two statements away from the query that produced it.
    """
    found: list[tuple[int, str]] = []
    for func in ast.walk(tree):
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        bound = _tip_bound_names(func)
        if not (bound or _mentions_tip_query(func)):
            continue
        for lineno in _ordered_sequence_comparisons(func, bound):
            found.append(
                (lineno, "compares more than one flag tip as an ordered sequence; "
                         "use a set, a dict, or sorted()")
            )
        for lineno in _reads_past_the_first_tip(func, bound):
            found.append(
                (lineno, "indexes a flag-tip list past its first element; "
                         "select the tip by label instead")
            )
    return found


def test_the_test_tree_is_present() -> None:
    """Guard the guard: a moved tree must fail loudly, not scan nothing."""
    sources = _test_sources()
    assert sources, f"no Python sources under {TESTS_ROOT}; this gate is inert"
    assert any(
        TIP_QUERY in path.read_text(encoding="utf-8") for path in sources
    ), f"no test calls {TIP_QUERY}; this gate is inert"


def test_no_test_asserts_a_flag_tip_order() -> None:
    offenders: list[str] = []
    for path in _test_sources():
        key = path.relative_to(TESTS_ROOT).as_posix()
        source = path.read_text(encoding="utf-8")
        if TIP_QUERY not in source:
            continue
        for lineno, problem in _offences(ast.parse(source)):
            offenders.append(f"{key}:{lineno} {problem}")
    assert not offenders, (
        "flag-tip assertions that depend on `flagged_at ASC, label ASC`:\n"
        + "\n".join(offenders)
    )
