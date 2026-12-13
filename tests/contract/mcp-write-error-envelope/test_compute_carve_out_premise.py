"""The compute carve-out's premise, checked rather than asserted.

`cap.mathematica.*` / `cap.maple.*` evaluate and return: a failed evaluation is
a completed call whose result dict carries the error, which their formatters
render. That only holds while no domain error can escape them — the moment one
can, the carve-out becomes a leak and the tool needs the translator (or, if its
formatter name does not follow the convention, an explicit override).

Two source regions are in scope. `mcp/cap_tools.py` holds the handler bodies
themselves, and the import closure the two capabilities pull in holds
everything those bodies reach: a helper deep in a shared dependency raising
`ValidationError` escapes exactly the same way a raise in the handler does.

What this establishes, precisely: no `raise <DomainError>` statement appears in
the reachable source. It is a textual match, not flow analysis. A re-raise of a
caught variable (`raise exc`), an exception built through an alias or a
factory, or one raised by a module reached only through a runtime lookup would
not be found — the check bounds the ordinary way such a raise gets written, not
every way one could.
"""

from __future__ import annotations

import inspect
import re
import sys
from collections import deque
from types import ModuleType

import openphysics.capabilities.maple as maple
import openphysics.capabilities.mathematica as mathematica
import openphysics.errors as errors
import openphysics.mcp.cap_tools as cap_tools
from openphysics.mcp._error_envelope import PROPAGATING_ERRORS


#: The classes the translator would catch. The propagating classes are outside
#: it: they reach the harness by design, so raising one is not a carve-out leak
#: — and `cap_tools._require_capability` raises `ProjectNotInitializedError` for
#: every tool in the module, compute and latex alike.
_CAUGHT_NAMES = sorted(
    name
    for name, value in vars(errors).items()
    if isinstance(value, type)
    and issubclass(value, errors.OpenPhysicsError)
    and value not in PROPAGATING_ERRORS
)
_RAISE = re.compile(r"\braise\s+(" + "|".join(_CAUGHT_NAMES) + r")\b")


def _import_closure(*roots: ModuleType) -> dict[str, ModuleType]:
    """Every ``openphysics`` module reachable from ``roots``' bound names."""
    seen: dict[str, ModuleType] = {}
    queue = deque(roots)
    while queue:
        module = queue.popleft()
        if module.__name__ in seen:
            continue
        seen[module.__name__] = module
        for value in vars(module).values():
            if inspect.ismodule(value):
                found = value
            else:
                found = sys.modules.get(getattr(value, "__module__", "") or "")
            if found is not None and found.__name__.startswith("openphysics"):
                queue.append(found)
    return seen


def test_compute_tools_raise_no_domain_error() -> None:
    # The handler module is named outright: it is where the six carved-out
    # bodies live, and nothing they import leads back to it, so the closure
    # walk alone would never reach the very file a leak is most likely written
    # into.
    scanned = {cap_tools.__name__: cap_tools, **_import_closure(mathematica, maple)}
    assert len(scanned) > 2, "the closure walk found nothing — it regressed"
    raising = {}
    for name, module in sorted(scanned.items()):
        try:
            source = inspect.getsource(module)
        except (OSError, TypeError):  # pragma: no cover - compiled module
            continue
        hits = sorted(set(_RAISE.findall(source)))
        if hits:
            raising[name] = hits
    assert not raising, (
        "the compute capabilities' call path now raises domain errors, so the "
        "carve-out leaks them to the harness raw — give the tools the shared "
        "translator with an explicit formatter name: "
        + "; ".join(f"{name}: {', '.join(hits)}" for name, hits in raising.items())
    )
