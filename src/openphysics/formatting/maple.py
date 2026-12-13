"""Agent-facing formatters for the ``cap.maple.*`` compute tools."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from ._style import compact_compute_result, compute_text


def format_evaluate_maple(result: Mapping[str, Any]) -> str:
    return compute_text(compact_compute_result(result))


def format_run_maple_script(result: Mapping[str, Any]) -> str:
    return compute_text(compact_compute_result(result))



def format_list_maple_libraries(result: Sequence[Mapping[str, Any]]) -> str:
    libraries = list(result or [])
    if not libraries:
        return "# Maple Libraries (0 loadable)\n(no trusted libraries discovered)"
    lines = [
        f"# Maple Libraries ({len(libraries)} loadable)",
        'Pass the library name (the .mla file stem, e.g. "mylib") as items in libraries=[...].',
    ]
    # No absolute-path parenthetical: the banner instructs passing the name,
    # and the path is trivia the agent is told not to use.
    for library in libraries:
        lines.append(f'- "{library.get("name", "?")}"')
    return "\n".join(lines)
