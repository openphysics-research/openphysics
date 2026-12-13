"""The MCP write surface's one domain-error translation.

A write tool never surfaces a raw exception for a domain failure. Every guard
refusal in the ``OpenPhysicsError`` hierarchy becomes
``{"ok": False, "errors": [{"message": str(exc)}]}``, rendered through the
tool's own formatter, so the failure text stays in the
:mod:`openphysics.formatting` corpus alongside the success text.

Three classes propagate instead of being enveloped:

- :class:`~openphysics.errors.ProjectNotInitializedError` — a harness-level
  signal about the project, not a refusal of this call.
- :class:`~openphysics.errors.SchemaVersionMismatchError` — the same kind of
  signal: the project's database is stamped at another schema version than
  this server's, and every tool is refused until the stamp matches.
- :class:`~openphysics.errors.UnresolvedRoleSetKey` — an invariant breach. A
  stored role-set key matching no retained manifest means corrupt state; a
  refusal envelope would read as an ordinary rejection the caller can act on.

The formatter is looked up on ``backend.formatting`` by the
``format_<handler-name>`` convention. Handlers whose formatter carries a
different name pass ``formatter`` explicitly.
"""

from __future__ import annotations

import functools
import inspect
from typing import Any, Callable

from ..errors import (
    OpenPhysicsError,
    ProjectNotInitializedError,
    SchemaVersionMismatchError,
    UnresolvedRoleSetKey,
)


#: Domain errors that propagate past the envelope, each for its own reason
#: (see the module docstring).
PROPAGATING_ERRORS: tuple[type[OpenPhysicsError], ...] = (
    ProjectNotInitializedError,
    SchemaVersionMismatchError,
    UnresolvedRoleSetKey,
)


#: Attribute stamped on a wrapped handler, carrying the formatter name the
#: envelope renders through. The registry-walking contract test reads it to
#: prove every write tool is translated.
ENVELOPE_ATTRIBUTE = "__mcp_error_envelope__"


def error_envelope(exc: OpenPhysicsError) -> dict[str, Any]:
    """The rejection payload a write tool's formatter renders."""

    return {"ok": False, "errors": [{"message": str(exc)}]}


def _render(backend: Any, formatter_name: str, exc: OpenPhysicsError) -> str:
    formatter = getattr(backend.formatting, formatter_name)
    return formatter(error_envelope(exc))


def envelope_domain_errors(
    handler: Callable[..., Any] | None = None,
    *,
    formatter: str | None = None,
) -> Callable[..., Any]:
    """Translate this write tool's domain refusals into its error envelope.

    Usable bare (``@envelope_domain_errors``) or with an explicit formatter
    name (``@envelope_domain_errors(formatter="format_store_node")``) when the
    tool's formatter does not follow the ``format_<handler-name>`` convention.
    Wraps sync and coroutine handlers alike, since the write surface carries
    both.
    """

    def _decorate(target: Callable[..., Any]) -> Callable[..., Any]:
        formatter_name = formatter or f"format_{target.__name__}"

        if inspect.iscoroutinefunction(target):

            @functools.wraps(target)
            async def _async_wrapped(*args: Any, **kwargs: Any) -> Any:
                try:
                    return await target(*args, **kwargs)
                except PROPAGATING_ERRORS:
                    raise
                except OpenPhysicsError as exc:
                    backend = args[0] if args else kwargs["backend"]
                    return _render(backend, formatter_name, exc)

            setattr(_async_wrapped, ENVELOPE_ATTRIBUTE, formatter_name)
            return _async_wrapped

        @functools.wraps(target)
        def _wrapped(*args: Any, **kwargs: Any) -> Any:
            try:
                return target(*args, **kwargs)
            except PROPAGATING_ERRORS:
                raise
            except OpenPhysicsError as exc:
                backend = args[0] if args else kwargs["backend"]
                return _render(backend, formatter_name, exc)

        setattr(_wrapped, ENVELOPE_ATTRIBUTE, formatter_name)
        return _wrapped

    if handler is not None:
        return _decorate(handler)
    return _decorate
