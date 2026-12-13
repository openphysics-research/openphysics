# Layout engine

The graph viewer's layout is computed here: a C pipeline with a C++ numerical
solver, built into one executable, `layout-native`. The daemon runs it as a
child process; the same sources compiled to WebAssembly run in a Node worker
where the native executable is unavailable. Both read and write the same
binary files, and a layout started by one continues under the other.

## Contents

| Path | Contents |
| --- | --- |
| `headers/`, `src/` | The pipeline, in C11: graph analysis and hierarchy, level assignment, horizontal ordering, passage routing and coordinates, and the retained state an incremental layout resumes from. |
| `solver/` | The metric solver and identity adapter, in C++17. `solver/include/` vendors the modified LEMON network-simplex header and xxHash; `solver/README.md` describes the solver. |
| `transport/` | The binary request, display, checkpoint and generation codecs, and `main.c`, the executable. |
| `tests/` | One test program per module, the solver and transport tests, and the graph fixtures they share. |
| `Makefile` | The host build and the tests, and the source lists the release build reads. |

The remaining LEMON headers are the pinned closure in
`../tools/release/layout-inputs/lemon-1.3.1/`.

## Building and testing

A C11 compiler and a C++17 compiler with `__int128` (GCC or Clang) and GNU
Make. From this directory:

```sh
make            # build/layout-native, for the host
make test       # module, solver and transport tests, then an executable smoke
make sanitize   # the module tests under AddressSanitizer and UBSan
```

Build output goes to `build/`.

The release build, `../tools/build.sh`, runs these tests and then cross-builds
the packaged executables and the WebAssembly module from these sources with
pinned toolchains, through `../tools/release/build-layout.py`;
`../tools/release/layout-builds.md` is that recipe.

## The executable

```
layout-native defaults REQUEST
layout-native run REQUEST OUTPUT_WORK [PREVIOUS_WORK]
layout-native roundtrip WORK OUTPUT_WORK
```

`defaults` writes an empty request carrying the engine's default options.
`run` solves a request into a work bundle; given the previous bundle, it
resumes from that layout's retained state. `roundtrip` decodes a work bundle
and encodes it again, byte for byte. A successful command prints one line of
JSON statistics.

The engine reads and writes exactly the files it is given. The host encodes
requests, verifies and seals work bundles into durable generations, and
publishes them: `src/openphysics/layout/transport.py` is that codec, and the
rest of `src/openphysics/layout/` schedules and supervises the runs.

To run a checkout's daemon against a local build, set
`OPENPHYSICS_LAYOUT_EXECUTABLE` to the absolute path of `build/layout-native`
before starting the daemon.
