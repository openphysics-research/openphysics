"""Agent-facing formatters for the ``cap.mathematica.*`` compute tools."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from ._style import compact_compute_result, compute_text


def format_evaluate_wolfram(result: Mapping[str, Any]) -> str:
    return compute_text(compact_compute_result(result))


def format_run_wolfram_script(result: Mapping[str, Any]) -> str:
    return compute_text(compact_compute_result(result))



def format_list_wolfram_libraries(result: Sequence[Mapping[str, Any]]) -> str:
    libraries = list(result or [])
    if not libraries:
        return "# Wolfram Libraries (0 loadable)\n(no trusted libraries discovered)"
    # The header counts what an agent can actually pass — loadable entries
    # across the whole tree, matching the Maple sibling; a collection is a
    # grouping, not a library.
    flat = [
        item
        for library in libraries
        for item in (library, *(library.get("children") or []))
    ]
    loadable = sum(
        1 for item in flat if item.get("kind") != "collection" and item.get("context")
    )
    lines = [
        f"# Wolfram Libraries ({loadable} loadable)",
        'Pass the loadable context (with trailing backtick, e.g. "FeynCalc`") as items in libraries=[...].',
    ]

    def _entry(library: Mapping[str, Any], indent: str) -> None:
        name = str(library.get("name", "?"))
        kind = library.get("kind", "library")
        context = library.get("context")
        if kind == "collection":
            lines.append(f'{indent}- {name} [collection — not loadable; pick a child]')
        elif context:
            # No name parenthetical when the context already contains it.
            suffix = f"  ({name})" if name not in str(context) else ""
            lines.append(f'{indent}- "{context}"{suffix}')
        else:
            lines.append(f"{indent}- {name} (no entrypoint detected)")

    for library in libraries:
        _entry(library, "")
        for child in library.get("children") or []:
            _entry(child, "    ")
    return "\n".join(lines)
