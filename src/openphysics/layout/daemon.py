"""HTTP binding for the daemon's native layout owner.

The native executable is provisioned inside the managed backend environment so
updates and rollbacks keep it paired with Python. An explicit environment path
supports development builds.
No request falls back to searching a private repository or compiling code.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import secrets
import threading
from pathlib import Path
from typing import Any

from ..oscompat import FileLock, expand_user, resolve_backend_home
from .cache import LayoutCache, atomic_write
from .coordinator import LayoutCoordinator
from .broker import runtime_config, update_runtime, _read_object


class LayoutService:
    def __init__(self, backend: Any, runtime: Any = None) -> None:
        self.backend = backend
        self.runtime = runtime
        self.coordinator: LayoutCoordinator | None = None
        self._lock = threading.Lock()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.home = resolve_backend_home()
        self.execution_directory = self.home / "cache" / "layout" / "execution"
        explicit = os.environ.get("OPENPHYSICS_LAYOUT_EXECUTABLE")
        self._explicit_executable = bool(explicit)
        self.executable = (expand_user(explicit) if explicit else
                           self.home / "venv" / "native" / ("layout-native.exe" if os.name == "nt" else "layout-native"))

    def activate(self, client_id: str, *, retry: bool = False,
                 fresh: bool = False) -> None:
        if not self.backend.initialized() or self.backend.paths.authoring_mode:
            raise ValueError("Native graph layout requires an initialized research project")
        with self._lock:
            if self.coordinator is None:
                executable = self.executable.resolve()
                try:
                    image = executable.read_bytes()
                except OSError:
                    if runtime_config(self.execution_directory) is None:
                        raise
                    image = None
                native_identity = hashlib.sha256(image if image is not None else
                                                ("unavailable:" + str(executable)).encode()).hexdigest()
                if image is not None and not self._explicit_executable:
                    receipt = _read_object(executable.parent / "manifest.json")
                    if (not isinstance(receipt.get("target"), str)
                            or receipt.get("sha256") != native_identity):
                        raise ValueError("Installed native layout checksum does not match its receipt")
                project_key = hashlib.sha256(str(self.backend.paths.root.resolve()).encode()).hexdigest()
                cache_directory = self.home / "cache" / "layout" / project_key / "v2"
                # Pin the bytes we identified. A development rebuild or install
                # replacement must not silently change later solves' identity.
                pinned = cache_directory / f"native-{native_identity}{executable.suffix if os.name == 'nt' else ''}"
                if image is not None:
                    with LayoutCache(cache_directory).lock.acquire():
                        if not pinned.exists():
                            atomic_write(pinned, image)
                        elif hashlib.sha256(pinned.read_bytes()).hexdigest() != native_identity:
                            raise ValueError("Pinned native layout executable is corrupt")
                        pinned.chmod(0o700)
                else:
                    pinned = executable
                kwargs = {}
                if self.runtime is not None:
                    kwargs["ownership"] = self.runtime.layout_ownership
                self.coordinator = LayoutCoordinator(
                    cache_directory=cache_directory,
                    execution_directory=self.execution_directory,
                    command=(str(pinned),), native_identity=native_identity,
                    snapshot=self.backend.store.get_graph_view_snapshot,
                    revisions=self.backend.store.get_revision_snapshot,
                    notify=self._notify, **kwargs,
                )
            self.coordinator.activate(client_id, retry=retry, fresh=fresh)

    def recompute(self, client_id: str) -> None:
        self.activate(client_id, fresh=True)

    def configure_runtime(self, payload: dict) -> None:
        node, electron = payload.get("node_executable"), payload.get("electron", False)
        minutes = payload.get("idle_timeout_minutes", 180)
        retry = payload.get("retry_native", False)
        if not isinstance(node, str) or not node or not Path(node).is_absolute():
            raise ValueError("node_executable must be an absolute path")
        if type(electron) is not bool or type(retry) is not bool:
            raise ValueError("electron and retry_native must be booleans")
        if type(minutes) is not int or not 1 <= minutes <= (1 << 53) - 1:
            raise ValueError("idle_timeout_minutes must be a positive safe integer")
        # Different project daemons share this registration and retry nonce.
        # Serialize the complete update, including the live host notification.
        with self._lock, FileLock(self.execution_directory / "runtime.lock",
                                  timeout_seconds=5).acquire():
            previous = runtime_config(self.execution_directory) or {}
            config = {"version": 1, "node_executable": node, "electron": electron,
                      "idle_timeout_minutes": minutes, "backend_home": str(self.home),
                      "wasm_directory": str(self.home / "venv" / "wasm"),
                      "retry": secrets.token_hex(16) if retry else previous.get("retry")}
            update_runtime(self.execution_directory, config)

    def _notify(self) -> None:
        if self.loop is not None and not self.loop.is_closed() and self.runtime is not None:
            self.loop.call_soon_threadsafe(self.runtime.poke)

    def read(self) -> dict:
        try:
            receipt = _read_object(self.home / "layout-backend.json")
            diagnostics = {key: receipt.get(key) for key in
                           ("backend", "reason", "last_probe", "artifact_identity", "probe")}
        except (OSError, ValueError):
            diagnostics = {"backend": None, "reason": None, "last_probe": None}
        if self.coordinator is None:
            return {"status": "idle" if self.executable.is_file() or runtime_config(self.execution_directory) else "unavailable",
                    "revision": 0, "generation": None, "scene": None, "geometry": None,
                    "updating": False, "error": None, "runtime": diagnostics}
        result = self.coordinator.read()
        result["runtime"] = diagnostics
        geometry = result["geometry"]
        if geometry is not None:
            # JavaScript cannot represent arbitrary signed 64-bit coordinates
            # as Number. Preserve integers across HTTP as decimal strings too.
            result["geometry"] = {
                **geometry, "generation": str(geometry["generation"]),
                "objects": [{**box, **{key: str(box[key]) for key in ("x", "y", "width", "height")}}
                            for box in geometry["objects"]],
                "points": [{"x": str(point["x"]), "y": str(point["y"])} for point in geometry["points"]],
            }
        return result

    def revision(self) -> int:
        if self.coordinator is None:
            return 0
        # Avoid rebuilding the geometry JSON for SSE's lightweight notification.
        return self.coordinator.revision()

    def close(self) -> None:
        with self._lock:
            if self.coordinator is not None:
                self.coordinator.close()


def install_routes(app: Any, service: LayoutService) -> None:
    from fastapi import HTTPException

    def client(payload: dict) -> str:
        value = payload.get("client_id")
        if not isinstance(value, str) or not value or len(value) > 200:
            raise HTTPException(400, "client_id must be a nonempty string of at most 200 characters")
        return value

    @app.get("/graph/layout")
    def read_layout() -> dict:
        return service.read()

    @app.post("/graph/layout/runtime")
    def configure_layout_runtime(payload: dict) -> dict:
        try:
            service.configure_runtime(payload)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(503, str(exc)) from exc
        return {"ok": True}

    @app.post("/graph/layout/activate")
    def activate_layout(payload: dict) -> dict:
        try:
            service.activate(client(payload))
        except (OSError, ValueError) as exc:
            raise HTTPException(503, str(exc)) from exc
        return service.read()

    @app.post("/graph/layout/deactivate")
    def deactivate_layout(payload: dict) -> dict:
        client_id = client(payload)
        if service.coordinator is not None:
            service.coordinator.deactivate(client_id)
        return {"ok": True}

    @app.post("/graph/layout/retry")
    def retry_layout(payload: dict) -> dict:
        try:
            service.activate(client(payload), retry=True)
        except (OSError, ValueError) as exc:
            raise HTTPException(503, str(exc)) from exc
        return service.read()

    @app.post("/graph/layout/recompute")
    def recompute_layout(payload: dict) -> dict:
        try:
            service.recompute(client(payload))
        except (OSError, ValueError) as exc:
            raise HTTPException(503, str(exc)) from exc
        return service.read()
