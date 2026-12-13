"""A proxy in the environment does not come between a client and its engine.

With ``HTTP_PROXY`` naming a closed port and no ``NO_PROXY``, the hook's post
reaches the running engine, and a command line call answers from it and starts
no engine of its own. Each runs in a process of its own, since ``urllib``
reads the proxy variables once in a process. The engine is a stand-in on a
loopback port; the command's transient engine is replaced by one that says it
was started.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from tests.unit.daemon.engine_stand_ins import closed_port, engine, listening, respond

_CHILD = """
import json, sys
from openphysics import cli, cli_client
from openphysics.hooks import _post

def _no_transient_engine(root):
    print("SPAWNED", flush=True)
    raise cli_client.DaemonUnavailableError("no transient engine in this test")

cli_client._spawn_transient_daemon = _no_transient_engine
cli_client.LOOKUP_TIMEOUT_SECONDS = 0.5
_post._REQUEST_TIMEOUT_SECONDS = 0.5
root = sys.argv[1]
_post.post_to_daemon("/mcp/poke", {"from": "the hook"}, cwd_hint=root)
sys.exit(cli.main(["call", "GET", "/targets", "--project-root", root]))
"""

#: The bound on the child's run.
_CHILD_BOUND_S = 60.0


def test_the_hook_and_a_command_reach_the_engine_through_no_proxy(tmp_path: Path) -> None:
    root = (tmp_path / "project").resolve()
    (root / ".openphysics").mkdir(parents=True)
    (root / ".openphysics" / "graph.db").write_bytes(b"")
    (root / ".openphysics" / "config.json").write_text("{}")
    targets = respond("200 OK", b'{"from": "the engine"}')
    with closed_port() as proxy_port, listening(engine(root, {"/targets": targets})) as listener:
        (root / ".openphysics" / "daemon.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "pid": os.getpid(),
                    "port": listener.port,
                    "host": "127.0.0.1",
                    "project_root": str(root),
                    "started_at": "2026-12-05T00:00:00Z",
                    "token": "the-token",
                }
            )
        )
        env = {
            key: value
            for key, value in os.environ.items()
            if key.lower() not in ("no_proxy", "all_proxy", "https_proxy", "openphysics_project_root")
        }
        env["HTTP_PROXY"] = env["http_proxy"] = f"http://127.0.0.1:{proxy_port}"
        completed = subprocess.run(
            [sys.executable, "-c", _CHILD, str(root)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env=env,
            timeout=_CHILD_BOUND_S,
        )

    assert completed.returncode == 0, completed.stderr
    assert "SPAWNED" not in completed.stdout
    assert json.loads(completed.stdout) == {"from": "the engine"}
    assert [(r.method, r.path, r.headers.get("authorization")) for r in listener.requests] == [
        ("GET", "/health", None),
        ("POST", "/mcp/poke", "Bearer the-token"),
        ("GET", "/health", None),
        ("GET", "/targets", "Bearer the-token"),
    ]
