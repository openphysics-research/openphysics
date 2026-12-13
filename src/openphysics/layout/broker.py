"""Authenticated reservations in the warm Node execution owner.

The broker inherits the real execution gate as fd 0 and never reads/closes it.
Its native children inherit fd 0 too; Wasm threads cannot outlive the broker.
Disconnects and timeouts never establish that a solver has ended. A replacement
must acquire that same OS gate before starting another broker or local worker.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import time
from typing import Sequence

from .execution import DEFAULT_LOG_LIMIT, ExecutionLease, JobFiles, prepare_launch, write_immutable

MAX_MESSAGE = 256 * 1024
REPROBE_SECONDS = 7 * 24 * 60 * 60
_WASM_PINS: dict[tuple, tuple[dict, tuple]] = {}


def _read_object(path: Path) -> dict:
    if path.stat().st_size > MAX_MESSAGE:
        raise ValueError("layout runtime metadata exceeds limit")
    value = json.loads(path.read_bytes())
    if not isinstance(value, dict):
        raise ValueError("layout runtime metadata must be an object")
    return value


def runtime_config(directory: Path) -> dict | None:
    try:
        return _read_object(directory / "runtime.json")
    except FileNotFoundError:
        return None


def _pin_host(directory: Path) -> Path:
    source = Path(__file__).with_name("runtime")
    files = {name: (source / name).read_bytes() for name in ("broker.cjs", "worker.cjs")}
    identity = hashlib.sha256(b"".join(hashlib.sha256(data).digest() for data in files.values())).hexdigest()
    pinned = directory / "hosts" / identity
    for name, data in files.items():
        target = pinned / name
        if target.exists():
            if target.read_bytes() != data:
                raise ValueError("pinned layout host code is corrupt")
        else:
            write_immutable(target, data)
    return pinned / "broker.cjs"


class Connection:
    def __init__(self, record: dict, *, timeout: float = 2) -> None:
        port, token = record.get("port"), record.get("token")
        if (record.get("version") != 1 or type(port) is not int or not 1 <= port <= 65535
                or not isinstance(token, str) or len(token) != 64):
            raise ValueError("invalid layout broker rendezvous")
        self.socket = socket.create_connection(("127.0.0.1", port), timeout=timeout)
        self.token = token
        self.buffer = bytearray()

    def request(self, command: str, *, timeout: float = 2, **values: object) -> dict:
        self.socket.settimeout(timeout)
        encoded = json.dumps({"token": self.token, "command": command, **values},
                             allow_nan=False, separators=(",", ":")).encode() + b"\n"
        if len(encoded) > MAX_MESSAGE:
            raise ValueError("layout broker request exceeds limit")
        self.socket.sendall(encoded)
        while b"\n" not in self.buffer:
            chunk = self.socket.recv(8192)
            if not chunk:
                raise ConnectionError("layout broker disconnected")
            self.buffer.extend(chunk)
            if len(self.buffer) > MAX_MESSAGE:
                raise ValueError("layout broker reply exceeds limit")
        line, _, remaining = self.buffer.partition(b"\n")
        self.buffer = bytearray(remaining)
        reply = json.loads(line)
        if not isinstance(reply, dict):
            raise ValueError("layout broker reply must be an object")
        if reply.get("ok") is not True:
            raise RuntimeError(str(reply.get("error", "layout broker rejected request"))[:4096])
        return reply

    def close(self) -> None:
        self.socket.close()


def existing_lease(directory: Path) -> tuple[bool, BrokerLease | None]:
    """Unavailable IPC permits only an OS-lock attempt, never direct execution."""
    connection = None
    try:
        connection = Connection(_read_object(directory / "broker.json"))
        reply = connection.request("reserve")
        if reply.get("reserved"):
            return True, BrokerLease(directory, connection, reply["lease"])
        connection.close()
        return True, None
    except (OSError, ValueError, RuntimeError, KeyError):
        if connection is not None:
            connection.close()
        return False, None


def start_if_configured(directory: Path, lease: ExecutionLease) -> ExecutionLease | BrokerLease:
    process = None
    attempted_reservation = False
    try:
        config = runtime_config(directory)
        if config is None:
            return lease
        node = config["node_executable"]
        if not isinstance(node, str) or not Path(node).is_absolute():
            raise ValueError("layout Node executable must be an absolute path")
        env = os.environ.copy()
        # Do not let inherited Node injection flags modify this trusted host.
        env.pop("NODE_OPTIONS", None)
        env.pop("NODE_PATH", None)
        if config.get("electron"):
            env["ELECTRON_RUN_AS_NODE"] = "1"
        else:
            env.pop("ELECTRON_RUN_AS_NODE", None)
        options = ({"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
                   if os.name == "nt" else {"start_new_session": True})
        token = secrets.token_hex(32)
        bootstrap = secrets.token_hex(32)
        assert lease._fd is not None
        host = _pin_host(directory)
        # Popen duplicates stdin on both Windows and POSIX, preserving the gate's
        # file object/open-file-description. No Node native addon is required.
        try:
            process = subprocess.Popen(
                [node, str(host), str(directory), token, bootstrap], stdin=lease._fd,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
                close_fds=True, **options,
            )
        except FileNotFoundError:
            # A retired VS Code installation must not disable headless native
            # layout. No host was launched; keep the same, already-owned gate.
            # Errors after startup/reservation never take this path.
            return lease
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError(f"layout Node host exited during startup ({process.returncode})")
            try:
                record = _read_object(directory / "broker.json")
                if record.get("token") == token:
                    connection = Connection(record)
                    attempted_reservation = True
                    reply = connection.request("reserve", bootstrap=bootstrap)
                    if reply.get("reserved"):
                        lease.close()
                        return BrokerLease(directory, connection, reply["lease"])
                    connection.close()
            except (OSError, ValueError):
                pass
            time.sleep(.01)
        raise RuntimeError("layout Node host did not become ready")
    except BaseException:
        # Before our bootstrap reservation, the host rejects every other
        # client. Once a reservation request was sent, an ambiguous response
        # could have released that fence; never kill a potentially busy host.
        if process is not None and not attempted_reservation:
            if process.poll() is None:
                process.kill()
            process.wait()
        lease.close()
        raise


def update_runtime(directory: Path, config: dict) -> None:
    """Persist settings and re-evaluate an existing host's idle deadline."""
    from .cache import write_json
    write_json(directory / "runtime.json", config)
    connection = None
    try:
        connection = Connection(_read_object(directory / "broker.json"))
        connection.request("configure", idle_timeout_minutes=config["idle_timeout_minutes"])
    except (OSError, ValueError, RuntimeError):
        # Registration must not start a runtime or disturb an active solve.
        pass
    finally:
        if connection is not None:
            connection.close()


def selection_due(receipt: dict | None, identity: str, retry: str | None,
                  now: float) -> bool:
    if not receipt or receipt.get("artifact_identity") != identity or receipt.get("retry") != retry:
        return True
    attempted = receipt.get("last_probe")
    if type(attempted) not in (int, float) or not math.isfinite(attempted) or attempted > now:
        return True
    return (receipt.get("backend") not in ("native", "wasm")
            or (receipt.get("backend") == "wasm" and now - attempted >= REPROBE_SECONDS))


def _pin_wasm(config: dict) -> dict:
    from .cache import atomic_write
    directory = Path(config["wasm_directory"]).resolve()
    manifest = _read_object(directory / "manifest.json")
    key = (str(directory), json.dumps(manifest, sort_keys=True))
    installed = (directory / "layout.cjs", directory / "layout.wasm")
    def signatures(paths):
        return tuple((str(file), stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns,
                      stat.st_ctime_ns) for file in paths for stat in (file.stat(),))
    cached = _WASM_PINS.get(key)
    if cached is not None:
        result, prior_signatures = cached
        try:
            if signatures((*installed, Path(result["module"]), Path(result["binary"]))) == prior_signatures:
                return result.copy()
        except OSError:
            pass
    assets = {}
    for kind, name in (("module", "layout.cjs"), ("binary", "layout.wasm")):
        asset = manifest.get(kind)
        if (not isinstance(asset, dict) or not isinstance(asset.get("file"), str)
                or not isinstance(asset.get("sha256"), str) or len(asset["sha256"]) != 64):
            raise ValueError("invalid installed Wasm manifest")
        # Receipt names are bundled-relative; installed names are stable.
        if (Path(asset["file"]).is_absolute() or ".." in Path(asset["file"]).parts
                or Path(asset["file"]).name != name):
            raise ValueError("invalid bundled Wasm asset name")
        source = (directory / name).resolve()
        if source.parent != directory:
            raise ValueError("Wasm asset must stay within its installation directory")
        if source.stat().st_size > 128 * 1024 * 1024:
            raise ValueError("Wasm asset exceeds package size limit")
        data = source.read_bytes()
        if hashlib.sha256(data).hexdigest() != asset["sha256"]:
            raise ValueError(f"installed Wasm {kind} checksum mismatch")
        assets[kind] = (asset["sha256"], data)
    identity = hashlib.sha256((assets["module"][0] + assets["binary"][0]).encode()).hexdigest()
    pinned = Path(config["backend_home"]) / "cache" / "layout" / "wasm" / identity
    result = {"identity": identity}
    for kind, name in (("module", "layout.cjs"), ("binary", "layout.wasm")):
        target = pinned / name
        if target.exists():
            if hashlib.sha256(target.read_bytes()).hexdigest() != assets[kind][0]:
                raise ValueError(f"pinned Wasm {kind} checksum mismatch")
        else:
            atomic_write(target, assets[kind][1])
        result[kind] = str(target)
    _WASM_PINS[key] = result.copy(), signatures((*installed, Path(result["module"]), Path(result["binary"])))
    return result


class BrokerLease:
    def __init__(self, directory: Path, connection: Connection, lease: str) -> None:
        self.directory, self.connection, self.lease = directory, connection, lease
        self.closed = False

    def __enter__(self) -> BrokerLease:
        if self.closed:
            raise RuntimeError("execution lease is closed")
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            self.connection.close()

    def _select(self, argv: list[str], config: dict) -> dict:
        from .cache import atomic_write, write_json
        from .transport import decode_generation, encode_request, default_options, wrap_generation
        executable = Path(argv[0])
        read_failure = None
        try:
            image = executable.read_bytes()
            identity = hashlib.sha256(image).hexdigest()
        except OSError as error:
            read_failure = error
            identity = hashlib.sha256(("unavailable:" + str(executable)).encode()).hexdigest()
        if read_failure is None and executable.parent == Path(config["backend_home"]) / "venv" / "native":
            installed = _read_object(executable.parent / "manifest.json")
            if installed.get("sha256") != identity:
                raise ValueError("Installed native layout checksum does not match its receipt")
            pinned = Path(config["backend_home"]) / "cache" / "layout" / "native" / identity / executable.name
            if not pinned.exists():
                atomic_write(pinned, image)
                pinned.chmod(0o700)
            elif hashlib.sha256(pinned.read_bytes()).hexdigest() != identity:
                raise ValueError("Pinned native layout executable is corrupt")
            argv[0] = str(pinned)
        receipt_path = Path(config["backend_home"]) / "layout-backend.json"
        try:
            receipt = _read_object(receipt_path)
        except (OSError, ValueError):
            receipt = None
        now = time.time()
        if (selection_due(receipt, identity, config.get("retry"), now)
                or (read_failure is not None and receipt and receipt.get("backend") != "wasm")):
            # A deterministic real transport solve tests more than `defaults`.
            # Its child inherits the lifetime gate, including on broker death.
            request = encode_request({"generation": 1, "options": default_options(),
                                      "nodes": [{"id": "probe", "parentStage": 0}],
                                      "stages": [{"id": "stage", "parentGoal": 0}],
                                      "goals": [{"id": "goal"}], "edges": []})
            with tempfile.TemporaryDirectory(prefix="probe-", dir=self.directory) as temporary:
                request_path, output_path = Path(temporary) / "request.bin", Path(temporary) / "result.work"
                atomic_write(request_path, request)
                atomic_write(output_path, b"")
                result = ({"returncode": None, "error": str(read_failure)[:4096],
                           "spawn_error": {"errno": read_failure.errno,
                                           "winerror": getattr(read_failure, "winerror", None),
                                           "code": "ENOENT" if read_failure.errno == 2 else None},
                           "attempted": False} if read_failure is not None else self.connection.request(
                    "probe", timeout=20, lease=self.lease,
                    argv=[os.fspath(part) for part in argv] + ["run", str(request_path), str(output_path)],
                    timeout_ms=10000,
                ))
                reason = result.get("error") or result.get("stderr", "").strip()
                healthy = result.get("returncode") == 0 and not result.get("error")
                if healthy:
                    try:
                        decoded = decode_generation(wrap_generation(output_path.read_bytes()))
                        healthy = encode_request(decoded["request"]) == request
                        if not healthy:
                            reason = "native startup probe returned a different request"
                    except (OSError, ValueError) as error:
                        healthy, reason = False, str(error)
                receipt = {"version": 1, "artifact_identity": identity, "last_probe": now,
                           "retry": config.get("retry"), "backend": "native" if healthy else "wasm",
                           "reason": None if healthy else (reason or "native startup probe failed")[:4096],
                           "probe": {key: result.get(key) for key in
                                     ("returncode", "signal", "spawn_error", "timed_out")}}
                write_json(receipt_path, receipt)
        assert receipt is not None
        return receipt

    def spawn(self, argv: Sequence[str | os.PathLike[str]], *, files: JobFiles,
              cwd: str | Path | None = None, env: dict | None = None,
              max_log_bytes: int = DEFAULT_LOG_LIMIT) -> BrokerProcess:
        if self.closed:
            raise RuntimeError("execution lease is closed")
        if (self.directory / "disabled").exists():
            raise RuntimeError("Graph layout is disabled while the backend is removed.")
        config = runtime_config(self.directory)
        argv = [os.fspath(part) for part in argv]
        # A headless coordinator can use an existing warm host even after its
        # extension registration has been removed; it simply requests native.
        verb = list(argv).index("run") if "run" in argv else 1
        prefix = argv[:verb]
        selection = self._select(prefix, config) if config else {"backend": "native"}
        argv[:verb] = prefix
        wasm = (_pin_wasm(config) if config and (selection["backend"] == "wasm" or
                 (Path(config["wasm_directory"]) / "manifest.json").exists()) else None)
        if (self.directory / "disabled").exists():
            raise RuntimeError("Graph layout is disabled while the backend is removed.")
        prepare_launch(argv, files, max_log_bytes, backend=selection["backend"])
        self.connection.request("run", lease=self.lease, argv=[os.fspath(part) for part in argv],
                                directory=str(files.directory), generation=str(files.generation),
                                max_log_bytes=max_log_bytes, backend=selection["backend"],
                                wasm=wasm, selection=selection,
                                selection_path=str(Path(config["backend_home"]) / "layout-backend.json") if config else None,
                                cwd=os.fspath(cwd) if cwd else None, env=env)
        process = BrokerProcess(self.connection, self.lease, files)
        self.closed = True  # The running attempt now owns this connection.
        return process


class BrokerProcess:
    """The small Popen surface used by the coordinator and its lifecycle tests."""
    stdout = stderr = None

    def __init__(self, connection: Connection, lease: str, files: JobFiles) -> None:
        self.connection, self.lease, self.files = connection, lease, files
        self.returncode: int | None = None

    def poll(self) -> int | None:
        if self.returncode is not None:
            return self.returncode
        try:
            result = self.connection.request("status", lease=self.lease)
            if result.get("running"):
                return None
            self.returncode = result.get("returncode") if type(result.get("returncode")) is int else 1
        except (OSError, ValueError, RuntimeError):
            # This merely causes coordinator recovery to attempt admission.
            # Recovery remains blocked by the OS gate of any surviving child.
            self.returncode = 1
        self.connection.close()
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        begin = time.monotonic()
        while self.poll() is None:
            if timeout is not None and time.monotonic() - begin >= timeout:
                raise subprocess.TimeoutExpired("layout broker", timeout)
            time.sleep(.01)
        assert self.returncode is not None
        return self.returncode
