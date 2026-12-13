"""``cap.*`` MCP tools — capability-contributed surfaces.

Mathematica ships live (sandbox + trusted-libraries);
Maple mirrors it at its own grain. LaTeX exposes
``cap.latex.compile`` and ``cap.latex.new_document`` — server-side surfaces
that run the multi-pass compile loop (engine + bibtex, the right flags) and
scaffold a ``.tex`` from the project's house-style template, so the agent never
hand-drives the engine through Bash.

The compute tools evaluate and return; they never write graph state. Graph
writes stay on the ``graph.*`` prenode/curation surface, and computational
provenance is the transcript watcher's passive channel.
"""

from __future__ import annotations

from typing import Any, Literal

from ..errors import ProjectNotInitializedError
from ._error_envelope import envelope_domain_errors
from ._signatures import optional_param, required_param, tool_signature
from .registry import mcp_tool


# Shared parameter documentation for the four compute tools: one bound, one
# ceiling, one place the user raises it.
TIMEOUT_DOC = (
    " ``timeout``: seconds for this call; defaults to the capability's Timeout "
    "setting, which is also the ceiling — larger values clamp to it, and an "
    "empty setting means no bound."
)


def _require_capability(backend: Any, name: str) -> Any:
    capability = backend.capabilities.get(name)
    if capability is None:
        raise ProjectNotInitializedError(f"{name} capability not available")
    return capability


# --------------------------------------------------------------------------- #
# cap.mathematica.* — capability_owner="mathematica".                         #
# --------------------------------------------------------------------------- #


@mcp_tool(
    tool_id="cap.mathematica.evaluate",
    namespace="cap",
    classification="capability",
    capability_owner="mathematica",
    capability_tool_name="evaluate_wolfram",
    signature=tool_signature(
        required_param("expression", str),
        optional_param("output_form", Literal["plain", "tex"], "plain"),
        optional_param("libraries", list[str] | None),
        optional_param("timeout", float | None),
    ),
    description=(
        "Evaluate a Wolfram-language expression inside the sandboxed kernel."
        + TIMEOUT_DOC
    ),
)
async def cap_mathematica_evaluate(
    backend: Any,
    *,
    expression: str,
    output_form: Literal["plain", "tex"] = "plain",
    libraries: list[str] | None = None,
    timeout: float | None = None,
) -> str:
    capability = _require_capability(backend, "mathematica")
    result = await capability.evaluate(
        expression, output_form=output_form, libraries=libraries, timeout=timeout
    )
    return backend.formatting.format_evaluate_wolfram(result.to_dict())


@mcp_tool(
    tool_id="cap.mathematica.run_script",
    namespace="cap",
    classification="capability",
    capability_owner="mathematica",
    capability_tool_name="run_wolfram_script",
    signature=tool_signature(
        required_param("script_path", str),
        optional_param("output_form", Literal["plain", "tex"], "plain"),
        optional_param("timeout", float | None),
    ),
    description=(
        "Execute a Wolfram-language script file inside the sandbox." + TIMEOUT_DOC
    ),
)
async def cap_mathematica_run_script(
    backend: Any,
    *,
    script_path: str,
    output_form: Literal["plain", "tex"] = "plain",
    timeout: float | None = None,
) -> str:
    capability = _require_capability(backend, "mathematica")
    result = await capability.run_script(
        script_path, output_form=output_form, timeout=timeout
    )
    return backend.formatting.format_run_wolfram_script(result.to_dict())


@mcp_tool(
    tool_id="cap.mathematica.list_libraries",
    namespace="cap",
    classification="capability",
    capability_owner="mathematica",
    capability_tool_name="list_wolfram_libraries",
    signature=tool_signature(),
    description="List the trusted Wolfram libraries available to the sandbox.",
)
async def cap_mathematica_list_libraries(backend: Any) -> str:
    capability = _require_capability(backend, "mathematica")
    libraries = [library.to_dict() for library in await capability.list_libraries()]
    return backend.formatting.format_list_wolfram_libraries(libraries)


# --------------------------------------------------------------------------- #
# cap.maple.* — capability_owner="maple".                                     #
# --------------------------------------------------------------------------- #


@mcp_tool(
    tool_id="cap.maple.evaluate",
    namespace="cap",
    classification="capability",
    capability_owner="maple",
    capability_tool_name="evaluate_maple",
    signature=tool_signature(
        required_param("expression", str),
        optional_param("output_form", Literal["plain", "tex"], "plain"),
        optional_param("libraries", list[str] | None),
        optional_param("timeout", float | None),
    ),
    description=(
        "Evaluate a Maple expression inside the sandboxed kernel." + TIMEOUT_DOC
    ),
)
async def cap_maple_evaluate(
    backend: Any,
    *,
    expression: str,
    output_form: Literal["plain", "tex"] = "plain",
    libraries: list[str] | None = None,
    timeout: float | None = None,
) -> str:
    capability = _require_capability(backend, "maple")
    result = await capability.evaluate(
        expression, output_form=output_form, libraries=libraries, timeout=timeout
    )
    return backend.formatting.format_evaluate_maple(result.to_dict())


@mcp_tool(
    tool_id="cap.maple.run_script",
    namespace="cap",
    classification="capability",
    capability_owner="maple",
    capability_tool_name="run_maple_script",
    signature=tool_signature(
        required_param("script_path", str),
        optional_param("output_form", Literal["plain", "tex"], "plain"),
        optional_param("timeout", float | None),
    ),
    description="Execute a Maple script file inside the sandbox." + TIMEOUT_DOC,
)
async def cap_maple_run_script(
    backend: Any,
    *,
    script_path: str,
    output_form: Literal["plain", "tex"] = "plain",
    timeout: float | None = None,
) -> str:
    capability = _require_capability(backend, "maple")
    result = await capability.run_script(
        script_path, output_form=output_form, timeout=timeout
    )
    return backend.formatting.format_run_maple_script(result.to_dict())


@mcp_tool(
    tool_id="cap.maple.list_libraries",
    namespace="cap",
    classification="capability",
    capability_owner="maple",
    capability_tool_name="list_maple_libraries",
    signature=tool_signature(),
    description="List the trusted Maple libraries available to the sandbox.",
)
async def cap_maple_list_libraries(backend: Any) -> str:
    capability = _require_capability(backend, "maple")
    libraries = [library.to_dict() for library in await capability.list_libraries()]
    return backend.formatting.format_list_maple_libraries(libraries)


# --------------------------------------------------------------------------- #
# cap.latex.* — capability_owner="latex".                                     #
# --------------------------------------------------------------------------- #


@mcp_tool(
    tool_id="cap.latex.compile",
    namespace="cap",
    classification="capability",
    capability_owner="latex",
    capability_tool_name="compile_latex",
    signature=tool_signature(required_param("path", str)),
    description=(
        "Compile the project ``.tex`` at the given project-relative path "
        "through the multi-pass pdflatex/bibtex loop and return the parsed log "
        "(errors, unresolved refs/cites, warnings, bad boxes). "
        "Success keeps the PDF and clears auxiliary files. The run's log is "
        "kept on failure or when it reports warnings or bad boxes."
    ),
)
@envelope_domain_errors
def cap_latex_compile(backend: Any, *, path: str) -> str:
    capability = _require_capability(backend, "latex")
    return backend.formatting.format_cap_latex_compile(capability.compile(path))


@mcp_tool(
    tool_id="cap.latex.new_document",
    namespace="cap",
    classification="capability",
    capability_owner="latex",
    capability_tool_name="new_latex_document",
    signature=tool_signature(
        required_param("path", str),
        optional_param("name", str | None),
    ),
    description=(
        "Scaffold a LaTeX document from the OpenPhysics skeleton, with the "
        "consolidated ``references.bib`` wired in. ``path`` is the "
        "project-relative folder the document lives in, which may already "
        "exist. Without ``name`` the document is ``<path>/main.tex``, with "
        "``sections/`` and ``img/`` beside it. With ``name`` it is "
        "``<path>/<name>/<name>.tex`` with its own ``sections/`` and "
        "``img/``, so one folder holds several documents; ``name`` is "
        "letters, digits and the characters ``_ + - . , =``. Nothing that "
        "exists is overwritten."
    ),
)
@envelope_domain_errors
def cap_latex_new_document(backend: Any, *, path: str, name: str | None = None) -> str:
    capability = _require_capability(backend, "latex")
    return backend.formatting.format_cap_latex_new_document(
        capability.new_document(path, name=name)
    )
