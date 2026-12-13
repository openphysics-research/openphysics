# Layout release artifacts

`build-layout.py` compiles the engine sources in `layout-engine/` without
installing a backend or replacing an extension; `--source` names another engine
tree. The release build, `tools/build.sh`, runs it once for the Wasm module and
once for each package's native executable, and `native-layout.py` stages the
results. Packaging always includes Wasm; `--package <target>=wasm-only` omits
native bytes for its target. Both engines read/write the same transient
`OPWORK02` format. The Python/Node host verifies and publishes the durable
`OPGENR02` SHA-256 envelope. Build identity never versions incremental history.

## Pinned inputs

`layout-toolchains.json` pins Zig 0.14.1 and Emscripten 6.0.12. It contains the
Linux x64 Zig archive URL/SHA-256 and the Emscripten SDK release identity. Fetch
Zig from that URL into a scratch directory and verify the SHA-256 before
extracting. Other build-host archives are available from the same
[official version index](https://ziglang.org/download/index.json); use exactly
0.14.1. Install/activate exactly `6.0.12` with the
[official Emscripten SDK](https://emscripten.org/docs/getting_started/downloads.html)
in a scratch directory. The builder rejects other compiler versions. The build
host also needs GNU Make as `make` on its `PATH` (unpinned); the builder runs it
for the `Makefile` query described below.

`layout-inputs/lemon-1.3.1/` contains the required upstream header closure,
its original notices, a minimal generated `config.h`, the original
source-archive SHA-256, and per-file hashes in `provenance.json`. No optional LP
solver or host LEMON archive is used. The engine source tree supplies its
reviewed modified network-simplex header and already-vendored xxHash 0.8.3;
the builder checks the xxHash pin. Every dependency is compiled for each target.
No OpenSSL dependency or platform SHA implementation is linked into the engine.

The builder queries the engine's Makefile for production source/metric flags,
checks exact `__int128` availability, uses `-O2 -ffp-contract=off` across targets,
and records all source/header hashes, complete commands and artifact hashes in
`build-layout.json`. The hash guard rejects source changes during a build.
This is a reproducible input recipe; byte-for-byte artifact reproducibility
across arbitrary build-host paths is not asserted. Use the same checkout,
compiler releases, target, flags and dependency pins to reproduce an artifact.

The release build compiles every payload it packages. From the repository
root:

```sh
tools/build.sh --zig /tmp/zig-0.14.1/zig --emsdk /tmp/emsdk-6.0.12 \
  --package linux-x64 --package win32-x64 --package darwin-x64 \
  --package darwin-arm64 --package linux-arm64 --package win32-arm64
```

It first runs the engine's tests (`make -C layout-engine test`, with the host's
C11 and C++17 compilers), then builds the Wasm module and one executable for
each native target named, in scratch space outside the tree. These are local
Zig cross-builds; access to target OS CI or signing certificates is not a build
prerequisite.

One payload can be built on its own, with an output directory outside the
engine tree:

```sh
python3 tools/release/build-layout.py \
  --output /tmp/layout/linux-x64 \
  --target linux-x64 --zig /tmp/zig-0.14.1/zig --jobs 2
python3 tools/release/build-layout.py \
  --output /tmp/layout/wasm \
  --target wasm --emsdk /tmp/emsdk-6.0.12 --jobs 2
```

Windows emits `layout-native.exe`; the others emit `layout-native`. The release
build carries a payload built this way, or elsewhere, in place of the one it
would compile: `--package <target>=<executable>` for a native executable, and
`--wasm-module` with `--wasm-binary` for the Wasm payload. A toolchain is
needed only for what the build compiles.

| Package target | Zig target | Minimum selected OS/CPU | External runtime |
| --- | --- | --- | --- |
| `linux-x64` | `x86_64-linux-musl` | Linux 4.14, x86-64 baseline | None; static musl/C++/unwind/compiler runtime |
| `win32-x64` | `x86_64-windows-gnu` | Windows 10, x86-64 baseline | Windows KERNEL32 and OS UCRT API sets |
| `darwin-x64` | `x86_64-macos.10.15` | macOS 10.15, x86-64 baseline | `/usr/lib/libSystem.B.dylib` |
| `darwin-arm64` | `aarch64-macos.11.0` | macOS 11.0, ARMv8-A baseline | `/usr/lib/libSystem.B.dylib` |

No native target requires AVX, a host-specific CPU, a separately installed C++
runtime or an external crypto library. The Windows PE subsystem header can
carry an older loader version; the supported baseline remains Windows 10
because the imported UCRT API sets are supplied by that OS. Windows CLI paths
are converted from wide arguments to UTF-8 and opened with wide file APIs;
wall timing uses QueryPerformanceCounter. These are only
IO/timing changes. Solver transformations and exact wide arithmetic are shared.

Wasm is Emscripten's modular CommonJS Node host with Wasm exceptions, RAWFS,
an 8 MiB stack, 64 MiB initial heap and memory growth capped at 2 GiB. The
extension supplies the Node runtime; Node is not bundled. The worker runs the
same engine and exchanges work files under the host's existing publication
gate. Supported VS Code Node execution is tested separately from linking.

## Staging and verification

Wasm-only packages also support `linux-arm64` and `win32-arm64`; no native
artifact is built for those hosts. Native ELF/PE/Mach-O
header checks validate the requested OS/architecture.
Staging executes defaults, solve and byte-identical work roundtrips only when
the native target matches the build host, including Unicode filenames. Foreign
images are checked and staged with an explicit execution-unavailable message.
Wasm always runs the same transport smoke using Node. Staging validates the
bytes it copies before existing package outputs are cleared.

The bundled manifest retains `native_layout: {target,file,sha256}` (omitted
for a Wasm-only package) and adds
`wasm_layout: {module:{file,sha256},binary:{file,sha256}}`. Every file path is
relative to `bundled/`; Wasm paths are `wasm/layout.cjs` and `wasm/layout.wasm`.
Staging sidecars `native-layout.json`/`wasm-layout.json` are merged into the
manifest and removed before packaging. The VSIX gate checks target, artifact
hashes, formats, Unix executable permissions, all selected notices, and absence
of extra/duplicate native/Wasm payloads. It supports all six package targets.

## Runtime and license inventory

The linked recipe uses LEMON (Boost Software License 1.0), xxHash (BSD 2-Clause),
Zig compiler-runtime code (MIT), LLVM libc++/libc++abi/libunwind (Apache 2.0 with
LLVM exceptions plus the preserved historical notices), and the target libc.
Linux statically includes musl; Windows includes mingw-w64 runtime support and
uses OS UCRT; macOS includes C++/unwind support and uses system libSystem.
The generated Wasm/JS includes Emscripten (MIT/NCSA, including its Node-derived
path implementation), musl, LLVM libc++/libc++abi, compiler-rt and llvm-libc math.
Emscripten's build-host compiler and SDK Node are not shipped. No browser,
separate Node executable, Zig compiler or platform SDK is shipped.

`native-licenses/` preserves LEMON/xxHash notices. `runtime-licenses/` preserves
notices from the exact pinned toolchains. Native payloads carry common Zig/LLVM
notices plus the relevant musl or mingw notice; Wasm carries its Emscripten and
library notices. The mingw bundle also retains its source-header third-party
notices as a superset, including the separate gdtoa and winpthreads grants;
the top-level mingw COPYING alone does not cover those grants. The
finished-package gate checks their exact contents.
The linked Linux/Windows/macOS dependency sets above were inspected on the
cross-built executables, separately from target execution. A changed toolchain
or link recipe requires repeating that inspection and updating this inventory.

A successful cross-link does not validate target launch, Unicode paths, OS
trust policy, packaged fallback or incremental execution on Windows/macOS.
Track those target-OS checks separately. On Linux, the complete native-only,
Wasm-only and alternating incremental histories must produce byte-identical
persisted generations, including private state and the host SHA envelope.
