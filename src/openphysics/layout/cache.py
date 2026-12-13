"""Durable generations. The coordinator calls mutations under its project lock.

The execution gate must be held when recovering abandoned work or pruning:
that establishes that even an orphaned native process has released its files.
"""

from __future__ import annotations

import json
import hashlib
import os
import re
import secrets
from pathlib import Path
from typing import Any

from ..oscompat import FileLock, open_owner_only_file
from .execution import JobFiles
from .transport import MAX_FILE_BYTES, can_resume_generation, decode_generation, wrap_generation


_GENERATION_FILE = re.compile(r"\.?(?:request|result|prior|source|stdout|stderr|completion|launch|started)-(\d+)\.")
_RESULT_FILE = re.compile(r"result-(\d+)\.bin(?:\.pending)?$")


def sync_directory(path: Path) -> None:
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.tmp.{secrets.token_hex(8)}")
    try:
        fd = open_owner_only_file(temp)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
        sync_directory(path.parent)
    finally:
        temp.unlink(missing_ok=True)


def write_json(path: Path, data: Any) -> None:
    atomic_write(path, json.dumps(data, ensure_ascii=False, separators=(",", ":"),
                                 allow_nan=False).encode("utf-8"))


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def read_layout_file(path: Path) -> bytes:
    """Bound allocation before reading even a damaged retained generation."""
    if path.stat().st_size > MAX_FILE_BYTES:
        raise ValueError("saved layout exceeds transport file limit")
    with path.open("rb") as stream:
        data = stream.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("saved layout exceeds transport file limit")
    return data


class LayoutCache:
    def __init__(self, directory: Path, *, retain: int = 2) -> None:
        directory = directory.resolve()
        self.directory = directory
        self.retain = retain
        self.lock = FileLock(directory / "state.lock", timeout_seconds=5.0)
        self.state_path = directory / "state.json"
        self.counter_path = directory / "issued.json"

    def state(self) -> dict:
        try:
            value = read_json(self.state_path)
        except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError):
            return {"owner": None, "accepted": None, "active": None, "failed": None}
        if not isinstance(value, dict):
            raise ValueError("invalid layout state")
        return value

    def save(self, state: dict) -> None:
        write_json(self.state_path, state)

    def source_path(self, generation: int) -> Path:
        return self.directory / f"source-{generation}.json"

    def result_path(self, generation: int) -> Path:
        return self.directory / f"result-{generation}.bin"

    def write_source(self, generation: int, source: dict) -> None:
        encoded = json.dumps(source, sort_keys=True, ensure_ascii=False,
                             separators=(",", ":"), allow_nan=False).encode("utf-8")
        write_json(self.source_path(generation), {
            "sha256": hashlib.sha256(encoded).hexdigest(), "source": source,
        })

    def _issued(self) -> int:
        try:
            issued = read_json(self.counter_path)
        except FileNotFoundError:
            issued = 0
        if type(issued) is not int or not 0 <= issued <= (1 << 64) - 1:
            raise ValueError("invalid or exhausted layout generation counter")
        recorded = issued
        # Preserve IDs found on disk before pruning their only other evidence.
        for path in self.directory.iterdir():
            match = _GENERATION_FILE.match(path.name)
            if match:
                issued = max(issued, int(match[1]))
        if issued != recorded:
            write_json(self.counter_path, issued)
        return issued

    def allocate(self) -> int:
        issued = self._issued()
        if issued >= (1 << 64) - 1:
            raise ValueError("layout generation counter exhausted")
        generation = issued + 1
        write_json(self.counter_path, generation)
        return generation

    def load(self, generation: int, *, path: Path | None = None) -> dict:
        return self._load(generation, path if path is not None else self.result_path(generation))[0]

    def _load(self, generation: int, path: Path) -> tuple[dict, bytes]:
        saved = read_json(self.source_path(generation))
        source = saved["source"]
        encoded = json.dumps(source, sort_keys=True, ensure_ascii=False,
                             separators=(",", ":"), allow_nan=False).encode("utf-8")
        if hashlib.sha256(encoded).hexdigest() != saved["sha256"]:
            raise ValueError("layout source metadata checksum mismatch")
        data = read_layout_file(path)
        if (path == JobFiles.for_generation(self.directory, generation).output
                and data[:8] != b"OPGENR02"):
            # An older in-flight engine may leave an already-checksummed pending
            # generation during an upgrade. Its durable decoder still verifies it.
            data = wrap_generation(data)
        result = decode_generation(data)
        if result["generation"] != generation:
            raise ValueError("layout generation does not match its filename")
        # The generation embeds exactly the input. Match that as well as its ID;
        # metadata from a different input must never accompany valid geometry.
        from .transport import encode_request
        if hashlib.sha256(encode_request(result["request"])).hexdigest() != source["request_sha256"]:
            raise ValueError("layout output does not match its saved source")
        metric = result["request"]["options"]["metric"]
        return {"generation": generation, "source": source, "display": result["display"],
                "resumable": can_resume_generation(result),
                "presentation": {key: str(metric[key]) for key in ("stage_header", "goal_header")}}, data

    def recover(self, state: dict, native_identity: str) -> dict | None:
        """Newest complete, matching result. Caller holds gate and project lock."""
        self._issued()
        generations = sorted({int(match[1]) for path in self.directory.glob("result-*.bin*")
                              if (match := _RESULT_FILE.fullmatch(path.name))}, reverse=True)
        valid = []
        images = {native_identity}
        latest = None
        for generation in generations:
            files = JobFiles.for_generation(self.directory, generation)
            for path in (files.result, files.output):
                try:
                    result, data = self._load(generation, path)
                except (OSError, ValueError, KeyError, TypeError):
                    continue
                break
            else:
                continue
            # The gate proves that even an orphaned engine has finished writing.
            # Validate before publication; incomplete/incorrect output is pruned.
            if path == files.output:
                # Work bundles have no disk checksum. Publish only the validated,
                # caller-checksummed envelope, never rename the raw engine file.
                atomic_write(files.result, data)
            elif latest is None:
                # Windows flushing requires a writable handle.
                with path.open("r+b") as stream:
                    os.fsync(stream.fileno())
                sync_directory(self.directory)
            if latest is None:
                latest = result
            valid.append(generation)
            images.add(result["source"]["native_identity"])
            if len(valid) == self.retain:
                break
        state["accepted"] = latest["generation"] if latest else None
        active = state.get("active")
        if active:
            if latest is not None and latest["generation"] == active["generation"]:
                state["failed"] = None
            else:
                files = JobFiles.for_generation(self.directory, active["generation"])
                try:
                    completion = read_json(files.completion)
                except (OSError, ValueError):
                    completion = None
                try:
                    detail = files.stderr.read_text(encoding="utf-8", errors="replace")[-4096:].strip()
                except OSError:
                    detail = ""
                state["failed"] = {
                    "fingerprint": active["fingerprint"],
                    "native_identity": active.get("native_identity"),
                    "message": detail or "Layout run did not produce a valid generation.",
                    "generation": active["generation"],
                    # A completed solver failure is sticky. Lost/corrupt cache
                    # artifacts following success can be rebuilt on activation.
                    "interrupted": (not isinstance(completion, dict)
                                    or completion.get("returncode") in (None, 0)),
                }
            state["active"] = None
        self.save(state)
        self.prune(set(valid), images)
        return latest

    def prune(self, keep: set[int], native_identities: set[str]) -> None:
        """Delete only our artifacts, after readers/writers have released them."""
        for path in self.directory.iterdir():
            image = re.fullmatch(r"native-([0-9a-f]{64})(?:\.exe)?(?:\.tmp\..*)?", path.name)
            if image:
                if image[1] not in native_identities or ".tmp." in path.name:
                    path.unlink(missing_ok=True)
                continue
            if path.name.startswith(("state.json.tmp.", "issued.json.tmp.")):
                path.unlink(missing_ok=True)
                continue
            match = _GENERATION_FILE.match(path.name)
            if not match:
                continue
            generation = int(match[1])
            # Retained results embed their requests. Only result + matching
            # scene metadata survive; logs and temporary artifacts are bounded
            # to the active attempt, which cannot be active while we hold gate.
            if (generation in keep and
                    path.name in {f"result-{generation}.bin", f"source-{generation}.json"}):
                continue
            path.unlink(missing_ok=True)
        sync_directory(self.directory)
