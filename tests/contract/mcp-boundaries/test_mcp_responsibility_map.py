"""MCP-boundary contract: dispatcher thinness + per-domain ownership.

Mirrors ``tests/contract/store-boundaries/test_responsibility_map.py``.
Asserts that:

- every declared MCP tool module exists under ``src/openphysics/mcp/``,
- every tool registered via ``@mcp_tool`` lives in its declared owner
  module (and not in any other module),
- the dispatcher (``mcp/server.py``) declares no ``@mcp_tool`` calls — the
  gate is decorator-absence per ``architecture.md:680-697``.
"""

from __future__ import annotations

import ast
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[3]
MCP_DIR = REPO_ROOT / "src" / "openphysics" / "mcp"


DECLARED_MCP_MODULES: tuple[str, ...] = (
    "__init__",
    "_serialize",
    "_signatures",
    "cap_tools",
    "cluster_tools",
    "comm_tools",
    "graph_tools",
    "guidance_tools",
    "lit_tools",
    "registry",
    "server",
    "setting_tools",
    "share_tools",
    "target_tools",
    "workflow_tools",
)


TOOL_MODULES: tuple[str, ...] = (
    "graph_tools",
    "cap_tools",
    "lit_tools",
    "target_tools",
    "comm_tools",
    "guidance_tools",
    "workflow_tools",
    "cluster_tools",
    "setting_tools",
    "share_tools",
)


def _module_path(module: str) -> Path:
    return MCP_DIR / f"{module}.py"


def test_every_declared_mcp_module_exists() -> None:
    missing = [m for m in DECLARED_MCP_MODULES if not _module_path(m).exists()]
    assert not missing, f"missing MCP modules: {missing}"


def test_mcp_server_dispatcher_declares_no_mcp_tools() -> None:
    """The dispatcher must not register tools — it only dispatches them.

    AST-walk for ``@mcp_tool(...)`` decorations rather than substring-match
    so the docstring naming the gate doesn't false-fire it.
    """

    source = _module_path("server").read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            func = decorator.func if isinstance(decorator, ast.Call) else decorator
            func_name = (
                func.attr if isinstance(func, ast.Attribute)
                else func.id if isinstance(func, ast.Name)
                else None
            )
            assert func_name != "mcp_tool", (
                f"mcp/server.py declares @mcp_tool on {node.name!r} "
                "— dispatcher thinness gate violated"
            )


def _module_tool_owner_map() -> dict[str, str]:
    """Walk each tool module's AST for ``@mcp_tool(tool_id="...")`` decorations."""

    out: dict[str, str] = {}
    for module in TOOL_MODULES:
        source = _module_path(module).read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for decorator in node.decorator_list:
                if not isinstance(decorator, ast.Call):
                    continue
                target = decorator.func
                func_name = (
                    target.attr
                    if isinstance(target, ast.Attribute)
                    else target.id
                    if isinstance(target, ast.Name)
                    else None
                )
                if func_name != "mcp_tool":
                    continue
                tool_id = next(
                    (
                        kw.value.value
                        for kw in decorator.keywords
                        if kw.arg == "tool_id" and isinstance(kw.value, ast.Constant)
                    ),
                    None,
                )
                assert tool_id is not None, (
                    f"@mcp_tool in {module}.py missing a literal `tool_id=`"
                )
                if tool_id in out:
                    raise AssertionError(
                        f"tool_id {tool_id!r} declared in both {out[tool_id]}.py "
                        f"and {module}.py — every tool has one owner module"
                    )
                out[tool_id] = module
    return out


def test_no_tool_id_duplicated_across_modules() -> None:
    """``_module_tool_owner_map`` raises on duplicate tool ids during scan."""

    owner_map = _module_tool_owner_map()
    assert owner_map, "expected at least one @mcp_tool declaration to be found"


def test_tool_namespaces_match_module_names() -> None:
    """A tool's namespace prefix must match the module that owns it.

    Per-domain modules are named ``<namespace>_tools.py`` for every namespace
    (``graph``, ``cap``, ``lit``, ``target``, ``comm``, ``guidance``,
    ``workflow``, ``cluster``, ``setting``, ``share``).
    """

    owner_map = _module_tool_owner_map()
    for tool_id, module in owner_map.items():
        namespace = tool_id.split(".", 1)[0]
        expected_module = f"{namespace}_tools"
        assert module == expected_module, (
            f"tool {tool_id!r} lives in {module}.py but namespace says "
            f"{expected_module}.py should own it"
        )


# NOTE on thinness: the docs (architecture.md:680-697) explicitly state the
# dispatcher-thinness contract is gated on namespace/decorator ownership —
# **not** a line-count bound. The relevant assertions are
# ``test_mcp_server_dispatcher_declares_no_mcp_tools`` and
# ``test_tool_namespaces_match_module_names``. A growing ``mcp/server.py``
# is a code smell, but not a gate.
