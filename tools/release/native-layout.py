#!/usr/bin/env python3
"""Stage explicit native/Wasm release artifacts and inspect finished VSIX bytes.

Cross-target image checks never imply target execution. A matching host runs
native transport smoke checks; every Wasm payload is checked using Node.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import platform
import struct
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile

ROOT = Path(__file__).resolve().parents[2]
LICENSE_DIRECTORY = Path(__file__).parent / "native-licenses"
RUNTIME_LICENSE_DIRECTORY = Path(__file__).parent / "runtime-licenses"
LICENSE_NAMES = ("LEMON-LICENSE.txt", "XXHASH-LICENSE.txt")
TARGET = "linux-x64"  # Kept for existing callers that explicitly select Linux.
RELATIVE_FILE = f"native/{TARGET}/layout-native"
TARGETS = ("linux-x64", "win32-x64", "darwin-x64", "darwin-arm64")
PACKAGE_TARGETS = (*TARGETS, "linux-arm64", "win32-arm64")
COMMON_RUNTIME_LICENSES = ("ZIG-LICENSE.txt", "LLVM-LIBCXX-LICENSE.txt",
                          "LLVM-LIBCXXABI-LICENSE.txt", "LLVM-LIBUNWIND-LICENSE.txt")
WASM_LICENSES = ("EMSCRIPTEN-LICENSE.txt", "MUSL-COPYRIGHT.txt", "WASM-LIBCXX-LICENSE.txt",
                 "WASM-LIBCXXABI-LICENSE.txt", "WASM-COMPILER-RT-LICENSE.txt",
                 "WASM-LLVM-LIBC-LICENSE.txt")
WASM_MODULE = "wasm/layout.cjs"
WASM_BINARY = "wasm/layout.wasm"


def native_file(target: str) -> str:
    if target not in TARGETS:
        raise ValueError(f"unsupported native layout target: {target}")
    return f"native/{target}/layout-native" + (".exe" if target == "win32-x64" else "")


def native_licenses(target: str) -> dict[str, bytes]:
    native_file(target)
    extra = ("ZIG-MUSL-COPYRIGHT.txt",) if target == "linux-x64" else (
        ("MINGW-COPYING.txt", "MINGW-THIRD-PARTY-NOTICES.txt") if target == "win32-x64" else ())
    return {**{name: (LICENSE_DIRECTORY / name).read_bytes() for name in LICENSE_NAMES},
            **{name: (RUNTIME_LICENSE_DIRECTORY / name).read_bytes()
               for name in (*COMMON_RUNTIME_LICENSES, *extra)}}


def wasm_licenses() -> dict[str, bytes]:
    return {**{name: (LICENSE_DIRECTORY / name).read_bytes() for name in LICENSE_NAMES},
            **{name: (RUNTIME_LICENSE_DIRECTORY / name).read_bytes() for name in WASM_LICENSES}}


def validate_image(image: bytes, target: str) -> None:
    native_file(target)
    valid = False
    if target == "linux-x64":
        valid = (len(image) >= 64 and image[:7] == b"\x7fELF\x02\x01\x01" and
                 struct.unpack_from("<HHI", image, 16) in ((2, 62, 1), (3, 62, 1)))
    elif target == "win32-x64" and len(image) >= 64 and image[:2] == b"MZ":
        pe = struct.unpack_from("<I", image, 60)[0]
        valid = (pe <= len(image) - 26 and image[pe:pe+4] == b"PE\0\0" and
                 struct.unpack_from("<H", image, pe+4)[0] == 0x8664 and
                 struct.unpack_from("<H", image, pe+24)[0] == 0x20b and
                 struct.unpack_from("<H", image, pe+22)[0] & 0x2002 == 2)
    elif target.startswith("darwin-"):
        cpu = 0x01000007 if target == "darwin-x64" else 0x0100000c
        valid = (len(image) >= 32 and image[:4] == b"\xcf\xfa\xed\xfe" and
                 struct.unpack_from("<I", image, 4)[0] == cpu and
                 struct.unpack_from("<I", image, 12)[0] == 2)
    if not valid:
        raise ValueError(f"native layout executable does not match {target}")


def read_image(executable: Path, target: str) -> bytes:
    if not executable.is_absolute():
        raise ValueError("native layout executable path must be absolute")
    image = executable.read_bytes()
    validate_image(image, target)
    return image


def can_execute(target: str) -> bool:
    machine = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(platform.machine().lower())
    host = {"linux": "linux", "win32": "win32", "darwin": "darwin"}.get(sys.platform)
    return target == f"{host}-{machine}"


def smoke_transport(invoke, folder: Path) -> None:
    sys.path.insert(0, str(ROOT / "src"))
    from openphysics.layout.transport import (decode_request, default_options,
                                             decode_generation, wrap_generation)
    request = folder / "defaults-Δ-研究.bin"
    invoke(["defaults", str(request)])
    decoded = decode_request(request.read_bytes())
    if (decoded["generation"] != 1 or decoded["options"] != default_options()
            or any(decoded[key] for key in ("nodes", "stages", "goals", "edges"))):
        raise ValueError("layout defaults do not match the product transport")
    # Exercise OPWORK02 too: defaults alone cannot reject the old C checksum boundary.
    output = folder / "output-Δ-研究.work"
    invoke(["run", str(request), str(output)])
    generation = decode_generation(wrap_generation(output.read_bytes()))
    if generation["request"] != decoded:
        raise ValueError("layout work output does not match its request")
    copied = folder / "roundtrip.work"
    invoke(["roundtrip", str(output), str(copied)])
    if copied.read_bytes() != output.read_bytes():
        raise ValueError("layout work roundtrip changed bytes")


def smoke_defaults(executable: Path) -> None:
    def invoke(arguments):
        result = subprocess.run([str(executable), *arguments], capture_output=True, timeout=30)
        if result.returncode:
            raise ValueError(f"native layout {arguments[0]} smoke failed (exit {result.returncode}): "
                             + result.stderr.decode("utf-8", errors="replace")[:600])
    with tempfile.TemporaryDirectory(prefix="openphysics-native-release-") as folder:
        smoke_transport(invoke, Path(folder))


def smoke_wasm(module: Path, node: str) -> None:
    script = ("const create=require(process.argv[1]);"
              "create({noInitialRun:true,print:()=>{},printErr:()=>{}}).then(m=>{"
              "const rc=m.callMain(process.argv.slice(2));if(rc)process.exitCode=rc;"
              "}).catch(e=>{console.error(e);process.exitCode=1;});")
    def invoke(arguments):
        result = subprocess.run([node, "-e", script, str(module), *arguments], capture_output=True, timeout=30)
        if result.returncode:
            raise ValueError(f"Wasm layout {arguments[0]} smoke failed: "
                             + result.stderr.decode("utf-8", errors="replace")[:600])
    with tempfile.TemporaryDirectory(prefix="openphysics-wasm-release-") as folder:
        smoke_transport(invoke, Path(folder))


def stage(executable: Path | None, target: str, bundled: Path) -> dict[str, str] | None:
    if target not in PACKAGE_TARGETS:
        raise ValueError(f"unsupported layout package target: {target}")
    record = None
    if executable is not None:
        image = read_image(executable, target)
        destination = bundled / native_file(target)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(image)
        destination.chmod(0o755)
        if can_execute(target):
            smoke_defaults(destination.resolve())
        else:
            print(f"{target}: image checked; target execution unavailable on this host", flush=True)
        for name, contents in native_licenses(target).items():
            (destination.parent / name).write_bytes(contents)
        record = {"target": target, "file": native_file(target), "sha256": hashlib.sha256(image).hexdigest()}
    bundled.mkdir(parents=True, exist_ok=True)
    (bundled / "native-layout.json").write_text(json.dumps(record) + "\n", encoding="utf-8")
    return record


def stage_wasm(module: Path, binary: Path, bundled: Path, node: str = "node") -> dict:
    if not module.is_absolute() or not binary.is_absolute():
        raise ValueError("Wasm module and binary paths must be absolute")
    module_bytes, wasm_bytes = module.read_bytes(), binary.read_bytes()
    if not module_bytes or wasm_bytes[:8] != b"\0asm\x01\0\0\0":
        raise ValueError("Wasm layout payload has an invalid module or binary header")
    directory = bundled / "wasm"
    directory.mkdir(parents=True, exist_ok=True)
    record = {}
    for key, name, contents in (("module", WASM_MODULE, module_bytes), ("binary", WASM_BINARY, wasm_bytes)):
        (bundled / name).write_bytes(contents)
        record[key] = {"file": name, "sha256": hashlib.sha256(contents).hexdigest()}
    for name, contents in wasm_licenses().items():
        (directory / name).write_bytes(contents)
    smoke_wasm((bundled / WASM_MODULE).resolve(), node)
    (bundled / "wasm-layout.json").write_text(json.dumps(record) + "\n", encoding="utf-8")
    return record


def verify_vsix(vsix: Path, target: str) -> None:
    if target not in PACKAGE_TARGETS:
        raise ValueError(f"unsupported layout package target: {target}")
    with zipfile.ZipFile(vsix) as archive:
        names = archive.namelist()
        identity = ET.fromstring(archive.read("extension.vsixmanifest")).find(".//{*}Identity")
        if identity is None or identity.get("TargetPlatform") != target:
            raise ValueError("VSIX target does not match its native layout payload")
        manifest = json.loads(archive.read("extension/bundled/manifest.json"))
        record = manifest.get("native_layout")
        expected_native = []
        if record is not None:
            executable = "extension/bundled/" + native_file(target)
            image = archive.read(executable)
            validate_image(image, target)
            if record != {"target": target, "file": native_file(target), "sha256": hashlib.sha256(image).hexdigest()}:
                raise ValueError("VSIX native layout manifest or executable hash is invalid")
            expected_native = [executable]
            for name, contents in native_licenses(target).items():
                packaged = f"extension/bundled/native/{target}/{name}"
                if packaged not in names or archive.read(packaged) != contents:
                    raise ValueError("VSIX native layout license is missing or changed")
                expected_native.append(packaged)
            if (archive.getinfo(executable).external_attr >> 16) & 0o777 != 0o755:
                raise ValueError("VSIX native layout executable permissions must be 755")
        if sorted(name for name in names if name.startswith("extension/bundled/native/")) != sorted(expected_native):
            raise ValueError("VSIX carries unexpected or duplicate native layout payload files")
        expected_wasm = []
        wasm_record = {}
        for key, relative in (("module", WASM_MODULE), ("binary", WASM_BINARY)):
            packaged = "extension/bundled/" + relative
            contents = archive.read(packaged)
            if (key == "module" and not contents) or (key == "binary" and contents[:8] != b"\0asm\x01\0\0\0"):
                raise ValueError("VSIX Wasm layout payload header is invalid")
            wasm_record[key] = {"file": relative, "sha256": hashlib.sha256(contents).hexdigest()}
            expected_wasm.append(packaged)
        if manifest.get("wasm_layout") != wasm_record:
            raise ValueError("VSIX Wasm layout manifest or file hash is invalid")
        for name, contents in wasm_licenses().items():
            packaged = f"extension/bundled/wasm/{name}"
            if packaged not in names or archive.read(packaged) != contents:
                raise ValueError("VSIX Wasm layout license is missing or changed")
            expected_wasm.append(packaged)
        if sorted(name for name in names if name.startswith("extension/bundled/wasm/")) != sorted(expected_wasm):
            raise ValueError("VSIX carries unexpected or duplicate Wasm layout payload files")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("validate")
    command.add_argument("--executable", type=Path, required=True)
    command.add_argument("--target", required=True)
    command = commands.add_parser("stage")
    command.add_argument("--executable", type=Path)
    command.add_argument("--target", required=True)
    command.add_argument("--bundled", type=Path, required=True)
    command.add_argument("--wasm-module", type=Path, required=True)
    command.add_argument("--wasm-binary", type=Path, required=True)
    command.add_argument("--node", default="node")
    command = commands.add_parser("verify-vsix")
    command.add_argument("--vsix", type=Path, required=True)
    command.add_argument("--target", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "validate":
            read_image(args.executable, args.target)
        elif args.command == "stage":
            stage(args.executable, args.target, args.bundled)
            stage_wasm(args.wasm_module, args.wasm_binary, args.bundled, args.node)
        else:
            verify_vsix(args.vsix, args.target)
    except (OSError, ValueError, subprocess.TimeoutExpired, zipfile.BadZipFile, ET.ParseError, KeyError) as error:
        print(f"layout packaging failed: {error}", file=sys.stderr)
        return 1
    print(f"layout {args.command} ok ({args.target})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
