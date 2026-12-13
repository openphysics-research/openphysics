"""Unit tests for :mod:`openphysics.mcp.cap_tools`."""

from __future__ import annotations

import inspect
from types import SimpleNamespace
from typing import Any

import pytest

from openphysics.errors import ProjectNotInitializedError
from openphysics.mcp import cap_tools, server
from openphysics.mcp.registry import collect_registry


def _tools_for_capability(registry, capability_id):
    return [
        tool_id
        for tool_id, (metadata, _) in registry.items()
        if metadata.capability_owner == capability_id
    ]


class _FakeResult:
    def __init__(self, *, success: bool = True, backend: str = "mathematica") -> None:
        self.success = success
        self.backend = backend
        self.input = "expr"
        self.output = "x^2"
        self.libraries: list[Any] = []

    def to_dict(self) -> dict:
        return {
            "success": self.success,
            "backend": self.backend,
            "output": self.output,
            "libraries": [],
        }


class _FakeMathematica:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    async def evaluate(self, expression, **kwargs):
        self.calls.append(("evaluate", {"expression": expression, **kwargs}))
        return _FakeResult()

    async def run_script(self, script_path, **kwargs):
        self.calls.append(("run_script", {"script_path": script_path, **kwargs}))
        return _FakeResult()

    async def list_libraries(self):
        self.calls.append(("list_libraries", {}))
        return [SimpleNamespace(to_dict=lambda: {"name": "DemoLib"})]


class _FakeMaple:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    async def evaluate(self, expression, **kwargs):
        self.calls.append(("evaluate", {"expression": expression, **kwargs}))
        return _FakeResult(backend="maple")

    async def run_script(self, script_path, **kwargs):
        self.calls.append(("run_script", {"script_path": script_path, **kwargs}))
        return _FakeResult(backend="maple")

    async def list_libraries(self):
        self.calls.append(("list_libraries", {}))
        return [SimpleNamespace(to_dict=lambda: {"name": "DemoMapleLib"})]


class _FakeStore:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def store_node(self, **kwargs):
        self.calls.append(("store_node", kwargs))
        return SimpleNamespace(node=SimpleNamespace(label=kwargs["label"]))

    def record_provenance(self, **kwargs):
        self.calls.append(("record_provenance", kwargs))


class _FakeLatex:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self._compile_payload: dict = {
            "ok": True,
            "engine": "pdflatex",
            "passes": 2,
            "pdf": "papers/draft.pdf",
            "report": {
                "errors": [],
                "unresolved": [],
                "rerun_advised": False,
                "other_warnings": [],
                "bad_boxes": [],
            },
        }
        self._new_document_payload: dict = {
            "path": "papers/mypaper",
            "main": "papers/mypaper/main.tex",
            "bibliography": "../../literature/references",
        }

    def compile(self, path: str) -> dict:
        self.calls.append(("compile", {"path": path}))
        return self._compile_payload

    def new_document(self, path: str, name: str | None = None) -> dict:
        self.calls.append(("new_document", {"path": path, "name": name}))
        return self._new_document_payload


class _FakeCapabilities:
    def __init__(self, mathematica, latex=None, maple=None) -> None:
        self._mathematica = mathematica
        self._latex = latex
        self._maple = maple

    def get(self, name):
        return {
            "mathematica": self._mathematica,
            "latex": self._latex,
            "maple": self._maple,
        }.get(name)


class _FakeFormatting:
    def __init__(self) -> None:
        self.invocations: list[tuple[str, object]] = []

    def __getattr__(self, item):
        def formatter(payload):
            self.invocations.append((item, payload))
            return f"<{item}:{type(payload).__name__}>"

        return formatter


def _backend(mathematica=None, latex=None, maple=None) -> SimpleNamespace:
    mathematica = mathematica or _FakeMathematica()
    return SimpleNamespace(
        capabilities=_FakeCapabilities(mathematica, latex=latex, maple=maple),
        store=_FakeStore(),
        formatting=_FakeFormatting(),
    )


@pytest.mark.asyncio
async def test_cap_mathematica_evaluate_calls_capability() -> None:
    backend = _backend()
    await cap_tools.cap_mathematica_evaluate(
        backend, expression="x^2", output_form="tex"
    )
    name, kwargs = backend.capabilities._mathematica.calls[-1]
    assert name == "evaluate"
    assert kwargs["expression"] == "x^2"
    assert kwargs["output_form"] == "tex"


@pytest.mark.asyncio
async def test_cap_mathematica_evaluate_raises_when_capability_missing() -> None:
    backend = SimpleNamespace(
        capabilities=SimpleNamespace(get=lambda name: None),
        store=_FakeStore(),
        formatting=_FakeFormatting(),
    )
    with pytest.raises(ProjectNotInitializedError, match="mathematica"):
        await cap_tools.cap_mathematica_evaluate(backend, expression="x^2")


def test_cap_tools_registry_owners_cover_mathematica_maple_and_latex() -> None:
    registry = collect_registry([cap_tools])
    mathematica_tools = set(_tools_for_capability(registry, "mathematica"))
    maple_tools = set(_tools_for_capability(registry, "maple"))
    latex_tools = set(_tools_for_capability(registry, "latex"))
    assert mathematica_tools | maple_tools | latex_tools == set(registry.keys())
    assert mathematica_tools.isdisjoint(latex_tools)
    assert maple_tools.isdisjoint(mathematica_tools)
    assert maple_tools.isdisjoint(latex_tools)
    assert maple_tools, "The maple capability must own at least one cap.* tool."
    assert latex_tools, "The latex capability must own at least one cap.* tool."
    for _, (metadata, _) in registry.items():
        assert metadata.classification == "capability"
        assert metadata.namespace == "cap"
        assert metadata.capability_tool_name is not None


def test_cap_tool_names_map_to_capability_flat_names() -> None:
    """The dispatcher's fine-grained gating depends on ``capability_tool_name``
    matching the names each capability's ``mcp_tools()`` exposes."""

    registry = collect_registry([cap_tools])
    flat = {metadata.capability_tool_name for _, (metadata, _) in registry.items()}
    assert flat == {
        "evaluate_wolfram",
        "run_wolfram_script",
        "list_wolfram_libraries",
        "evaluate_maple",
        "run_maple_script",
        "list_maple_libraries",
        "compile_latex",
        "new_latex_document",
    }


def test_cap_compute_and_latex_handlers_all_wrap_async() -> None:
    """Every cap.* handler presents to FastMCP as ``async def`` so it is awaited
    off the single loop: the Mathematica/Maple compute handlers are async (a long
    eval must not drive the blocking bridge that froze the whole server), and the
    sync LaTeX helpers — which shell out to a blocking ``pdflatex`` — now run via
    ``asyncio.to_thread`` too (mirrors ``test_async_boundary``)."""

    reg = server.build_registry()
    backend = SimpleNamespace(
        initialized=lambda: True, log_tool_call=lambda *a, **k: None
    )
    for tool_id in (
        "cap.mathematica.evaluate",
        "cap.mathematica.run_script",
        "cap.mathematica.list_libraries",
        "cap.maple.evaluate",
        "cap.maple.run_script",
        "cap.maple.list_libraries",
        "cap.latex.compile",
        "cap.latex.new_document",
    ):
        meta, handler = reg[tool_id]
        assert inspect.iscoroutinefunction(
            server._wrap_for_fastmcp(meta, handler, backend)
        )


def test_cap_latex_compile_dispatches_to_capability() -> None:
    latex = _FakeLatex()
    backend = _backend(latex=latex)
    cap_tools.cap_latex_compile(backend, path="papers/draft.tex")
    assert ("compile", {"path": "papers/draft.tex"}) in latex.calls
    name, payload = backend.formatting.invocations[-1]
    assert name == "format_cap_latex_compile"
    assert payload["ok"] is True
    assert payload["pdf"] == "papers/draft.pdf"


def test_cap_latex_new_document_dispatches_to_capability() -> None:
    latex = _FakeLatex()
    backend = _backend(latex=latex)
    cap_tools.cap_latex_new_document(backend, path="papers/mypaper")
    assert latex.calls == [("new_document", {"path": "papers/mypaper", "name": None})]
    name, payload = backend.formatting.invocations[-1]
    assert name == "format_cap_latex_new_document"
    assert payload["path"] == "papers/mypaper"
    assert payload["main"] == "papers/mypaper/main.tex"


def test_cap_latex_new_document_passes_the_name() -> None:
    latex = _FakeLatex()
    backend = _backend(latex=latex)
    cap_tools.cap_latex_new_document(backend, path="write-up", name="draft")
    assert latex.calls == [("new_document", {"path": "write-up", "name": "draft"})]


def test_cap_latex_new_document_signature_takes_an_optional_name() -> None:
    metadata, _ = collect_registry([cap_tools])["cap.latex.new_document"]
    parameters = metadata.signature.parameters
    assert list(parameters) == ["path", "name"]
    assert parameters["path"].default is inspect.Parameter.empty
    assert parameters["path"].annotation is str
    assert parameters["name"].default is None
    assert parameters["name"].annotation == (str | None)
    assert all(
        parameter.kind is inspect.Parameter.KEYWORD_ONLY for parameter in parameters.values()
    )


def test_cap_latex_raises_when_capability_missing() -> None:
    backend = SimpleNamespace(
        capabilities=SimpleNamespace(get=lambda name: None),
        store=_FakeStore(),
        formatting=_FakeFormatting(),
    )
    with pytest.raises(ProjectNotInitializedError, match="latex"):
        cap_tools.cap_latex_compile(backend, path="papers/draft.tex")


# --------------------------------------------------------------------------- #
# cap.maple.*                                                                 #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_cap_maple_evaluate_calls_capability() -> None:
    maple = _FakeMaple()
    backend = _backend(maple=maple)
    await cap_tools.cap_maple_evaluate(
        backend, expression="int(x^2, x)", output_form="tex"
    )
    name, kwargs = maple.calls[-1]
    assert name == "evaluate"
    assert kwargs["expression"] == "int(x^2, x)"
    assert kwargs["output_form"] == "tex"


@pytest.mark.asyncio
async def test_cap_maple_evaluate_raises_when_capability_missing() -> None:
    backend = SimpleNamespace(
        capabilities=SimpleNamespace(get=lambda name: None),
        store=_FakeStore(),
        formatting=_FakeFormatting(),
    )
    with pytest.raises(ProjectNotInitializedError, match="maple"):
        await cap_tools.cap_maple_evaluate(backend, expression="x")


@pytest.mark.asyncio
async def test_cap_maple_list_libraries_dispatches_to_capability() -> None:
    maple = _FakeMaple()
    backend = _backend(maple=maple)
    await cap_tools.cap_maple_list_libraries(backend)
    assert ("list_libraries", {}) in maple.calls
    name, _ = backend.formatting.invocations[-1]
    assert name == "format_list_maple_libraries"
