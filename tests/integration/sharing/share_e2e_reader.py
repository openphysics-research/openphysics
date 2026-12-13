"""An agent's MCP server reading a project while a sharing operation runs beside it.

Run as a script: ``share_e2e_reader.py <project root> <origin id> <node label>
<stop file> <result file>``. It builds the MCP process's backend over the
project and calls three read tools in turn — a node, the recent nodes, and the
origin's checkpoints — until the stop file exists, then writes each tool's call
durations, in seconds, and the first errors to the result file as JSON.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path


def main(root: str, origin_id: str, label: str, stop: str, result: str) -> int:
    from openphysics.mcp import graph_tools, share_tools
    from openphysics.mcp.registry import collect_registry
    from openphysics.service import BackendService

    backend = BackendService(Path(root), process="mcp")
    registry = collect_registry([graph_tools, share_tools])
    calls = (
        ("graph.get_node", {"label": label}),
        ("graph.get_recent", {"limit": 10}),
        ("share.list_checkpoints", {"origin_id": origin_id}),
    )
    samples: dict[str, list[float]] = {name: [] for name, _ in calls}
    errors: list[str] = []
    Path(result).with_suffix(".ready").write_text("ready", encoding="utf-8")
    while not Path(stop).exists():
        for name, arguments in calls:
            _metadata, handler = registry[name]
            started = time.perf_counter()
            try:
                handler(backend, **arguments)
            except Exception as exc:  # recorded, not raised: the reader keeps reading
                if len(errors) < 20:
                    errors.append(f"{name}: {type(exc).__name__}: {exc}")
            samples[name].append(time.perf_counter() - started)
    Path(result).write_text(json.dumps({"samples": samples, "errors": errors}), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(*sys.argv[1:6]))
