#!/usr/bin/env python3
"""Build pinned native/Wasm layout artifacts without installing or staging them."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ENGINE = HERE.parents[1] / "layout-engine"
LEMON = HERE / "layout-inputs/lemon-1.3.1"
PINS = json.loads((HERE / "layout-toolchains.json").read_text())
TARGETS = {
    "linux-x64": ("x86_64-linux-musl", "Linux 4.14; x86-64 baseline", ["-static"]),
    "win32-x64": ("x86_64-windows-gnu", "Windows 10; x86-64 baseline", ["-municode"]),
    "darwin-x64": ("x86_64-macos.10.15", "macOS 10.15; x86-64 baseline", []),
    "darwin-arm64": ("aarch64-macos.11.0", "macOS 11.0; ARMv8-A baseline", []),
}
WASM_SETTINGS = [
    "-sENVIRONMENT=node", "-sNODERAWFS=1", "-sMODULARIZE=1",
    "-sEXPORT_NAME=createLayout", "-sINVOKE_RUN=0", "-sEXIT_RUNTIME=0",
    '-sEXPORTED_RUNTIME_METHODS=["callMain"]', "-sALLOW_MEMORY_GROWTH=1",
    "-sINITIAL_MEMORY=67108864", "-sMAXIMUM_MEMORY=2147483648", "-sSTACK_SIZE=8388608",
]
QUERY = """include Makefile
.PHONY: _release_sources
_release_sources:
\t@printf 'TRANSPORT_SOURCES %s\\n' '$(TRANSPORT_SOURCES)'
\t@printf 'RETAINED_PIPELINE %s\\n' '$(RETAINED_PIPELINE)'
\t@printf 'METRIC_SOURCES %s\\n' '$(METRIC_SOURCES)'
\t@printf 'METRIC_FLAGS %s\\n' '$(METRIC_FLAGS)'
"""


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(command, **kwargs):
    return subprocess.run(list(map(str, command)), check=True, **kwargs)


def verify_inputs(source: Path) -> None:
    provenance = json.loads((LEMON / "provenance.json").read_text())
    for name, digest in provenance["files"].items():
        if sha(LEMON / name) != digest:
            raise ValueError(f"pinned LEMON input changed: {name}")
    xxhash = PINS["xxhash"]
    if sha(source / xxhash["file"]) != xxhash["sha256"]:
        raise ValueError("vendored xxHash does not match the release pin")


def source_list(source: Path):
    result = run(["make", "-s", "-f", "-", "_release_sources"], cwd=source,
                 input=QUERY, text=True, capture_output=True)
    fields = {line.split(" ", 1)[0]: line.split(" ", 1)[1].split()
              for line in result.stdout.splitlines()}
    if set(fields) != {"TRANSPORT_SOURCES", "RETAINED_PIPELINE", "METRIC_SOURCES", "METRIC_FLAGS"}:
        raise ValueError("unexpected Makefile release source query")
    c = list(dict.fromkeys(fields["TRANSPORT_SOURCES"] + fields["RETAINED_PIPELINE"] + ["transport/main.c"]))
    return [source / name for name in c + fields["METRIC_SOURCES"]], fields


def hashes(source: Path):
    roots = [source / name for name in ("src", "headers", "solver", "transport")]
    paths = [path for root in roots for path in root.rglob("*") if path.is_file()]
    paths += [source / "Makefile", HERE / "build-layout.py", HERE / "layout-toolchains.json"]
    paths += [path for path in LEMON.rglob("*") if path.is_file()]
    return {str(path): sha(path) for path in sorted(paths)}


def build(args):
    source = args.source.resolve()
    output = args.output.resolve()
    # Never let an output tree overwrite a build input or a user's installation.
    if output == source or source in output.parents:
        raise ValueError("output must be outside the source tree")
    verify_inputs(source)
    sources, fields = source_list(source)
    output.mkdir(parents=True, exist_ok=True)
    if args.target == "wasm":
        if not args.emsdk:
            raise ValueError("--emsdk is required for wasm")
        emscripten = args.emsdk.resolve() / "upstream/emscripten"
        cc, cxx = [str(emscripten / "emcc")], [str(emscripten / "em++")]
        version = run(cc + ["--version"], text=True, capture_output=True).stdout
        if not re.search(r"\) " + re.escape(PINS["emscripten"]["version"]) + r" ", version.splitlines()[0]):
            raise ValueError("Emscripten version does not match layout-toolchains.json")
        target_flags = ["-fwasm-exceptions"]
        link_flags = [*target_flags, *WASM_SETTINGS]
        executable = output / "layout.cjs"
        minimum = "VS Code Node extension host; WebAssembly exceptions; 2 GiB maximum memory"
    else:
        if not args.zig:
            raise ValueError("--zig is required for native targets")
        zig = args.zig.resolve()
        version = run([zig, "version"], text=True, capture_output=True).stdout.strip()
        if version != PINS["zig"]["version"]:
            raise ValueError("Zig version does not match layout-toolchains.json")
        triple, minimum, link_flags = TARGETS[args.target]
        cc, cxx = [str(zig), "cc"], [str(zig), "c++"]
        target_flags = ["-target", triple, "-mcpu=baseline"]
        if args.target == "win32-x64":
            target_flags += ["-DWINVER=0x0a00"]
        executable = output / ("layout-native.exe" if args.target == "win32-x64" else "layout-native")
    environment = os.environ.copy()
    environment["ZIG_GLOBAL_CACHE_DIR"] = str(output.parent / ".zig-cache")
    include = ["-I" + str(source / "headers"), "-I" + str(source / "solver/include"),
               "-isystem", str(LEMON / "include")]
    common = ["-O2", "-g0", "-ffp-contract=off", *target_flags, *include]
    before = hashes(source)
    objects = output / "objects"
    objects.mkdir(exist_ok=True)
    commands, object_files = [], []
    # Exact wide intermediates are a requirement for every compiler/target.
    probe = objects / "wide-probe.c"
    probe.write_text('_Static_assert(sizeof(__int128) == 16, "exact 128-bit intermediates required");\n')
    run(cc + [*target_flags, "-c", str(probe), "-o", str(objects / "wide-probe.o")], env=environment)
    for number, path in enumerate(sources):
        cpp = path.suffix == ".cc"
        obj = objects / f"{number:03d}-{path.stem}.o"
        command = (cxx if cpp else cc) + ["-std=c++17" if cpp else "-std=c11", *common]
        if cpp:
            command += fields["METRIC_FLAGS"]
        commands.append(command + ["-c", str(path), "-o", str(obj)])
        object_files.append(str(obj))
    print(f"Compiling {len(commands)} sources for {args.target} ({args.jobs} jobs)", flush=True)
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        list(pool.map(lambda command: run(command, env=environment), commands))
    strip_flags = [] if args.target == "wasm" else ["-s"]
    link = cxx + object_files + ["-O2", *target_flags, *link_flags, *strip_flags, "-o", str(executable)]
    print(f"Linking {executable}", flush=True)
    run(link, env=environment)
    if before != hashes(source):
        raise ValueError("build inputs changed during compilation")
    artifacts = [executable] + ([output / "layout.wasm"] if args.target == "wasm" else [])
    manifest = {"target": args.target, "minimum_runtime": minimum, "toolchain_version": version,
                "sources_sha256": before, "makefile_sources": fields,
                "compile_commands": commands, "link_command": link,
                "artifacts_sha256": {p.name: sha(p) for p in artifacts},
                "target_execution": "not performed by the cross-builder"}
    (output / "build-layout.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"Built {executable}; target execution is a separate check", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=ENGINE,
                        help="engine source tree (default: this checkout's layout-engine/)")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--target", choices=[*TARGETS, "wasm"], required=True)
    parser.add_argument("--zig", type=Path)
    parser.add_argument("--emsdk", type=Path)
    parser.add_argument("--jobs", type=int, default=2)
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    try:
        build(args)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"layout build failed: {error}\n")


if __name__ == "__main__":
    main()
