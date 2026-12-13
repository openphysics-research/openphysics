#!/usr/bin/env bash
# OpenPhysics release build.
#
# Produces, under dist/latest/:
#   openphysics-<v>-py3-none-any.whl   backend wheel (skill-source/ + templates/ package data)
#   openphysics-<v>.tar.gz             sdist
#   requirements.lock.txt              hash-pinned deps exported from uv.lock
#   openphysics-<v>-<target>.vsix      one per --package: extension with backend and layout payloads
#
# The previous build's artifacts move to dist/archive/<version>/<hash>/ before
# dist/latest/ is cleared, so the newest build of every version stays on disk.
#
# Contracts: the distribution contract (distribution.md; artifact + install
# model), the release-process contract (release-process.md; gates,
# exclude-list, no system Python). uv pins come from the committed
# tools/release/uv-pins.json (refresh via tools/release/update-uv-pins.py);
# release builds never fetch checksums from the network.
#
# Build prerequisites: uv, git, Node >= 22.18 (packaging tooling, and the
# gate's OpenCode plugin harnesses, which load the shipped .ts files through
# Node's type stripping — the extension runtime uses VS Code's own Node; dev
# compile works on 18). The layout payloads are compiled from layout-engine/:
# GNU Make, a C11 and a C++17 compiler for the engine's test gate, and the
# pinned Zig and Emscripten SDK named by --zig and --emsdk
# (tools/release/layout-builds.md).
#
# Usage: tools/build.sh --zig /absolute/zig --emsdk /absolute/emsdk
#                       --package <target>[=/absolute/layout-native|=wasm-only] [--package ...]
#                       [--wasm-module /absolute/layout.cjs --wasm-binary /absolute/layout.wasm]
#                       [--skip-gates] [--allow-dirty] [--check-arguments]
#   --package       one package to produce: its target (linux/win32/darwin x64/arm64).
#                   A linux-x64, win32-x64, darwin-x64 or darwin-arm64 package carries
#                   the native executable cross-built here from layout-engine/;
#                   `=<path>` supplies a prebuilt executable in its place, and
#                   `=wasm-only` leaves the native payload out. linux-arm64 and
#                   win32-arm64 packages are Wasm-only. Repeatable. The gates, the
#                   wheel and the staged guide are produced once; every package is cut
#                   from that one gated tree, and only its payload staging, bundled
#                   manifest, packaging and VSIX checks run per package.
#   --zig           the pinned Zig executable; cross-builds the native executables
#   --emsdk         the pinned Emscripten SDK directory; builds the Wasm module
#   --wasm-module   a prebuilt Node CommonJS layout module to carry in place of the
#                   one built here; given together with --wasm-binary
#   --wasm-binary   the matching prebuilt WebAssembly binary
#   --skip-gates    skip the test gates (iterating on packaging itself)
#   --allow-dirty   skip the clean-tree check (never for a real release)
#   --check-arguments  check the arguments above and exit, building nothing

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
EXT="$ROOT/openphysics-extension"
DIST="$ROOT/dist/latest"
ARCHIVE="$ROOT/dist/archive"
PY="$ROOT/.venv/bin/python"
PACKAGING="$ROOT/tools/release/packaging"

SKIP_GATES=0
ALLOW_DIRTY=0
CHECK_ARGUMENTS=0
ZIG=""
EMSDK=""
WASM_MODULE=""
WASM_BINARY=""
TARGETS=()   # one entry per --package: the package target
NATIVES=()   # parallel to TARGETS: `build` (cross-built here), `wasm-only`, or a supplied executable's path
while [ $# -gt 0 ]; do
  case "$1" in
    --skip-gates) SKIP_GATES=1; shift ;;
    --allow-dirty) ALLOW_DIRTY=1; shift ;;
    --check-arguments) CHECK_ARGUMENTS=1; shift ;;
    --package)
      [ $# -ge 2 ] || { echo "--package requires <target>[=/absolute/layout-native|=wasm-only]" >&2; exit 2; }
      TARGETS+=("${2%%=*}")
      case "$2" in *=*) NATIVES+=("${2#*=}") ;; *) NATIVES+=("") ;; esac
      shift 2 ;;
    --zig) [ $# -ge 2 ] || { echo "--zig requires an absolute path" >&2; exit 2; }; ZIG="$2"; shift 2 ;;
    --emsdk) [ $# -ge 2 ] || { echo "--emsdk requires an absolute path" >&2; exit 2; }; EMSDK="$2"; shift 2 ;;
    --wasm-module) [ $# -ge 2 ] || { echo "--wasm-module requires an absolute path" >&2; exit 2; }; WASM_MODULE="$2"; shift 2 ;;
    --wasm-binary) [ $# -ge 2 ] || { echo "--wasm-binary requires an absolute path" >&2; exit 2; }; WASM_BINARY="$2"; shift 2 ;;
    -h|--help) sed -n '2,56p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) echo "Unknown argument: $1" >&2; exit 2 ;;
  esac
done

step() { printf '\n== %s\n' "$*"; }
die() { echo "ERROR: $*" >&2; exit 1; }

# The source revision a build came from, as the archive's second key component:
# the short commit hash, suffixed `-dirty` when the tree carried uncommitted
# changes. A checkout with no git (an unpacked sdist) keys as `nogit` rather
# than failing the build.
build_key() {
  local hash
  hash="$(git -C "$ROOT" rev-parse --short HEAD 2>/dev/null)" || { echo "nogit"; return 0; }
  [ -n "$hash" ] || { echo "nogit"; return 0; }
  if ! git -C "$ROOT" diff --quiet 2>/dev/null || ! git -C "$ROOT" diff --cached --quiet 2>/dev/null; then
    hash="$hash-dirty"
  fi
  echo "$hash"
}

# Move whatever `dist/latest/` holds into `dist/archive/<version>/<hash>/`
# before the build clears it. Without this the only copy of a released wheel,
# sdist, or .vsix is the one the next clear destroys, and a released artifact
# cannot be re-derived from the tree afterwards.
#
# Keying on version *and* source revision lets several builds of one version
# coexist, so a release build cannot be displaced by a dev iteration that
# claimed the version directory first. An exact-key collision — the same
# version rebuilt from the same revision — replaces, so a version's archived
# copy is always its newest build. The newest build overall is always
# available: it sits in `latest/` until a later build supersedes it, and is
# archived before it is deleted.
archive_dist() {
  [ -d "$DIST" ] || { echo "  no previous build outputs — nothing to archive"; return 0; }
  # nullglob so an absent artifact class drops out of the list rather than
  # arriving as its own unexpanded pattern. requirements.lock.txt is a literal
  # path, so it needs its own existence test — nullglob cannot drop it.
  shopt -s nullglob
  local artifacts=( "$DIST"/*.whl "$DIST"/*.tar.gz "$DIST"/*.vsix )
  local wheels=( "$DIST"/*.whl )
  shopt -u nullglob
  if [ -f "$DIST/requirements.lock.txt" ]; then
    artifacts+=( "$DIST/requirements.lock.txt" )
  fi
  [ "${#artifacts[@]}" -gt 0 ] || { echo "  previous build holds no artifacts"; return 0; }

  # The wheel filename carries the version. The sdist and .vsix agree with it by
  # the one-version rule, and requirements.lock.txt has no version of its own —
  # it rides along with the release it was exported beside.
  local stamp="unversioned"
  if [ "${#wheels[@]}" -gt 0 ]; then
    stamp="$(basename "${wheels[0]}" | sed -n 's/^openphysics-\(.*\)-py3-none-any\.whl$/\1/p')"
    [ -n "$stamp" ] || stamp="unversioned"
  fi

  local key target name
  key="$(build_key)"
  target="$ARCHIVE/$stamp/$key"
  if [ -d "$target" ]; then
    echo "  replacing $stamp/$key"
    rm -rf "$target"
  fi
  mkdir -p "$target"
  for artifact in "${artifacts[@]}"; do
    name="$(basename "$artifact")"
    mv "$artifact" "$target/$name"
    echo "  archived $stamp/$key/$name"
  done
}

# Check what the build was asked to produce, resolving each package's native
# payload to `build`, `wasm-only` or a supplied executable. Nothing here runs a
# tool or touches the tree, so the wrappers that run long gates before this
# build can ask for the same check first (--check-arguments).
check_arguments() {
  [ "${#TARGETS[@]}" -gt 0 ] || die "--package is required: name at least one target to produce"
  local i native compile_native=0
  for i in "${!TARGETS[@]}"; do
    native="${NATIVES[i]}"
    case "${TARGETS[i]}" in
      linux-x64|win32-x64|darwin-x64|darwin-arm64) [ -n "$native" ] || native="build" ;;
      linux-arm64|win32-arm64)
        case "$native" in
          ""|wasm-only) native="wasm-only" ;;
          *) die "${TARGETS[i]} is Wasm-only: --package ${TARGETS[i]} takes no native executable" ;;
        esac ;;
      *) die "unsupported target in --package: ${TARGETS[i]}" ;;
    esac
    case "$native" in
      build) compile_native=1 ;;
      wasm-only) ;;
      /*) [ -f "$native" ] || die "native layout executable is missing: $native" ;;
      *) die "--package ${TARGETS[i]} requires an absolute path to a prebuilt executable, or wasm-only" ;;
    esac
    NATIVES[i]="$native"
  done
  local duplicate
  duplicate="$(printf '%s\n' "${TARGETS[@]}" | sort | uniq -d | head -n 1)"
  [ -z "$duplicate" ] || die "--package $duplicate given twice"
  if [ -n "$WASM_MODULE" ] || [ -n "$WASM_BINARY" ]; then
    [[ "$WASM_MODULE" = /* ]] && [ -f "$WASM_MODULE" ] || die "--wasm-module requires an absolute path to the prebuilt module, given with --wasm-binary"
    [[ "$WASM_BINARY" = /* ]] && [ -f "$WASM_BINARY" ] || die "--wasm-binary requires an absolute path to the prebuilt binary, given with --wasm-module"
  else
    [ -n "$EMSDK" ] || die "--emsdk is required to build the Wasm layout module (or supply --wasm-module and --wasm-binary)"
    [[ "$EMSDK" = /* ]] && [ -x "$EMSDK/upstream/emscripten/emcc" ] \
      || die "--emsdk requires the absolute path of an Emscripten SDK: no upstream/emscripten/emcc under $EMSDK"
  fi
  if [ "$compile_native" -eq 1 ]; then
    [ -n "$ZIG" ] || die "--zig is required to build the native layout executables (or give each package a prebuilt executable or wasm-only)"
    [[ "$ZIG" = /* ]] && [ -x "$ZIG" ] || die "--zig requires the absolute path of the zig executable: $ZIG"
  fi
}

cd "$ROOT"

if [ "$CHECK_ARGUMENTS" -eq 1 ]; then
  check_arguments
  echo "build arguments ok"
  exit 0
fi

step "Preflight"
check_arguments
COMPILES_LAYOUT=0
[ -n "$WASM_MODULE" ] || COMPILES_LAYOUT=1
for native in "${NATIVES[@]}"; do [ "$native" != build ] || COMPILES_LAYOUT=1; done
if [ "$COMPILES_LAYOUT" -eq 1 ] || [ "$SKIP_GATES" -eq 0 ]; then
  command -v make >/dev/null || die "GNU Make is required to build and test the layout engine"
fi
command -v uv >/dev/null || die "uv is required"
command -v git >/dev/null || die "git is required"
NODE_MAJOR="$(node --version | sed 's/^v\([0-9]*\).*/\1/')"
NODE_MINOR="$(node --version | sed 's/^v[0-9]*\.\([0-9]*\).*/\1/')"
{ [ "$NODE_MAJOR" -gt 22 ] || { [ "$NODE_MAJOR" -eq 22 ] && [ "$NODE_MINOR" -ge 18 ]; }; } \
  || die "Node >= 22.18 required for release packaging and its plugin harnesses (found $(node --version))"
if [ "$ALLOW_DIRTY" -eq 0 ]; then
  git diff --quiet && git diff --cached --quiet || die "tracked tree is dirty — commit or stash first"
fi
uv lock --check || die "uv.lock is out of date — run 'uv lock' and commit"

# Provision the project venv before anything invokes $PY. A fresh clone has no
# .venv, so this must precede the version check below (the first $PY use) — not
# sit after it. uv sync creates .venv/ from the frozen lock.
step "Sync project environment (uv sync --frozen)"
uv sync --frozen
# The layout payloads are built, checked and frozen before any build output is
# cleared: a supplied executable may itself live in dist/latest/ or a previous
# bundled/ payload. Everything is built outside the tree, in scratch space.
LAYOUT_STAGING="$(mktemp -d "${TMPDIR:-/tmp}/openphysics-layout-release.XXXXXX")"
trap 'rm -rf "$LAYOUT_STAGING"' EXIT
LAYOUT_JOBS="$(getconf _NPROCESSORS_ONLN 2>/dev/null || echo 2)"
ENGINE="$ROOT/layout-engine"

if [ "$SKIP_GATES" -eq 0 ]; then
  step "Gate: layout engine tests"
  make -C "$ENGINE" -j "$LAYOUT_JOBS" BUILD="$LAYOUT_STAGING/engine-tests" test
fi

step "Build layout payloads (layout-engine/)"
if [ -z "$WASM_MODULE" ]; then
  "$PY" "$ROOT/tools/release/build-layout.py" --target wasm --emsdk "$EMSDK" \
    --output "$LAYOUT_STAGING/built/wasm" --jobs "$LAYOUT_JOBS"
  WASM_MODULE="$LAYOUT_STAGING/built/wasm/layout.cjs"
  WASM_BINARY="$LAYOUT_STAGING/built/wasm/layout.wasm"
else
  echo "  Wasm module supplied: $WASM_MODULE"
fi
for i in "${!TARGETS[@]}"; do
  case "${NATIVES[i]}" in
    build)
      "$PY" "$ROOT/tools/release/build-layout.py" --target "${TARGETS[i]}" --zig "$ZIG" \
        --output "$LAYOUT_STAGING/built/${TARGETS[i]}" --jobs "$LAYOUT_JOBS"
      NATIVES[i]="$LAYOUT_STAGING/built/${TARGETS[i]}/layout-native"
      [ "${TARGETS[i]}" != win32-x64 ] || NATIVES[i]="${NATIVES[i]}.exe" ;;
    wasm-only) echo "  ${TARGETS[i]}: Wasm-only" ;;
    *) echo "  ${TARGETS[i]}: native executable supplied: ${NATIVES[i]}" ;;
  esac
done

step "Stage layout payloads"
for i in "${!TARGETS[@]}"; do
  LAYOUT_STAGE_ARGS=(--target "${TARGETS[i]}" --bundled "$LAYOUT_STAGING/${TARGETS[i]}"
    --wasm-module "$WASM_MODULE" --wasm-binary "$WASM_BINARY")
  if [ "${NATIVES[i]}" != wasm-only ]; then LAYOUT_STAGE_ARGS+=(--executable "${NATIVES[i]}"); fi
  "$PY" "$ROOT/tools/release/native-layout.py" stage "${LAYOUT_STAGE_ARGS[@]}"
done

VERSION="$("$PY" - <<'PYEOF'
import tomllib, json, pathlib, sys
py = tomllib.loads(pathlib.Path("pyproject.toml").read_text())["project"]["version"]
ext = json.loads(pathlib.Path("openphysics-extension/package.json").read_text())["version"]
if py != ext:
    sys.exit(f"version mismatch: pyproject {py} != extension {ext}")
print(py)
PYEOF
)" || die "version check failed: $VERSION"
echo "version: $VERSION"

PINS="$ROOT/tools/release/uv-pins.json"
[ -f "$PINS" ] || die "missing $PINS — run tools/release/update-uv-pins.py"
NOTICE="$ROOT/tools/release/update-notice.json"  # optional per-release notice; absent = none

step "Archive previous build outputs"
archive_dist

step "Clear previous build outputs"
rm -rf "$DIST" "$ROOT/build" "$ROOT/src/openphysics.egg-info"

# Both paths below compile the extension, so both need its dependencies.
# `npm ci` runs the lockfile's lifecycle scripts, so their review comes first.
step "Gate: npm install scripts (every lifecycle-script package is reviewed)"
"$PY" "$ROOT/tools/release/check-install-scripts.py"
step "Install extension dependencies (npm ci)"
npm --prefix "$EXT" ci

if [ "$SKIP_GATES" -eq 0 ]; then
  # The internal-language audit and the schema-migration gate are maintainer
  # tools that live outside this tree; a maintainer build reaches them through
  # the sibling directory, and the release procedure runs both ahead of this
  # script regardless.
  if [ -f "$ROOT/../tools/audit-internal-language.py" ]; then
    step "Gate: internal language (banned project names in shipped sources)"
    "$PY" "$ROOT/../tools/audit-internal-language.py" --gate --strict --root "$ROOT"
  fi
  if [ -f "$ROOT/../tools/release/check-schema-migration.py" ]; then
    step "Gate: schema migration (schema drift since last release needs a migrator)"
    "$PY" "$ROOT/../tools/release/check-schema-migration.py"
  fi
  step "Gate: release notes (CHANGELOG.md leads with this version's entry)"
  "$PY" "$ROOT/tools/release/check-release-notes.py" --version "$VERSION"
  step "Gate: Python tests (unit + contract + security + integration)"
  "$PY" -m pytest tests/unit tests/contract tests/security tests/integration -q
  step "Gate: extension compile + tests"
  npm --prefix "$EXT" run compile:release
  npm --prefix "$EXT" run test:compiled
  step "Gate: smoke harness"
  "$PY" tests/smoke/runner.py
else
  step "Gates SKIPPED (--skip-gates)"
  npm --prefix "$EXT" run compile:release
fi

step "Build wheel + sdist"
# setuptools can otherwise reuse build/lib from an earlier package-data set,
# reintroducing files the current declaration no longer names.
rm -rf "$DIST" "$ROOT/build" "$ROOT/src/openphysics.egg-info"
uv build --wheel --sdist --out-dir "$DIST"
WHEEL="$DIST/openphysics-$VERSION-py3-none-any.whl"
SDIST="$DIST/openphysics-$VERSION.tar.gz"
[ -f "$WHEEL" ] || die "expected wheel not built: $WHEEL"
[ -f "$SDIST" ] || die "expected sdist not built: $SDIST"

step "Gate: authored package data in wheel and sdist"
# The paper skeleton ships empty sections/ and img/ dirs via .gitkeep markers.
# setuptools' `**/*` glob skips dotfiles, so guard against that regression here.
"$PY" - "$WHEEL" "$SDIST" <<'PYEOF'
import pathlib, sys, tarfile, zipfile


def contains_component(names, component):
    return any(component in pathlib.PurePosixPath(name).parts for name in names)

wheel_names = set(zipfile.ZipFile(sys.argv[1]).namelist())
required_wheel = [
    "openphysics/skill-source/roles/assistant.md",
    "openphysics/skill-source/sections.yaml",
    "openphysics/skill-source/schemas/skill-block-role.schema.json",
    "openphysics/templates/paper-skeleton/main.tex",
    "openphysics/templates/paper-skeleton/sections/.gitkeep",
    "openphysics/templates/paper-skeleton/img/.gitkeep",
    "openphysics/templates/bst/utphys.bst",
    "openphysics/hooks/_shim/opencode/plugin.ts",
    "openphysics/hooks/_shim/opencode/common.ts",
    "openphysics/hooks/_shim/opencode/v2/server.ts",
    "openphysics/hooks/_shim/opencode/v2/types.ts",
    "openphysics/providers/opencode/v2/__init__.py",
    "openphysics/providers/opencode/v2/adapter.py",
    "openphysics/providers/opencode/v2/config.py",
    "openphysics/providers/opencode/v2/hooks_settings.py",
    "openphysics/providers/opencode/v2/readiness.py",
    "openphysics/providers/opencode/v2/render.py",
    "openphysics/providers/opencode/v2/transcripts.py",
]
missing = [name for name in required_wheel if name not in wheel_names]
if missing:
    sys.exit("wheel missing authored package data: " + ", ".join(missing))
if contains_component(wheel_names, "feedback-service"):
    sys.exit("wheel contains maintainer-only feedback-service content")
if contains_component(wheel_names, "node_modules"):
    sys.exit("wheel contains a node_modules tree")
for license_file in ("LICENSE", "NOTICE"):
    if not any(
        name.endswith(f".dist-info/licenses/{license_file}") for name in wheel_names
    ):
        sys.exit(f"wheel is missing its {license_file} metadata file")

with tarfile.open(sys.argv[2], "r:gz") as archive:
    sdist_names = set(archive.getnames())
required_sdist_suffixes = [f"/src/{name}" for name in required_wheel]
missing = [
    suffix
    for suffix in required_sdist_suffixes
    if not any(name.endswith(suffix) for name in sdist_names)
]
if missing:
    sys.exit("sdist missing authored package data: " + ", ".join(missing))
if contains_component(sdist_names, "feedback-service"):
    sys.exit("sdist contains maintainer-only feedback-service content")
if contains_component(sdist_names, "node_modules"):
    sys.exit("sdist contains a node_modules tree")
for license_file in ("LICENSE", "NOTICE"):
    if not any(
        pathlib.PurePosixPath(name).parts[1:] == (license_file,)
        for name in sdist_names
    ):
        sys.exit(f"sdist is missing {license_file}")
print("authored package data ok")
PYEOF

step "Export hash-pinned requirements"
uv export --frozen --no-dev --no-emit-project --no-header --format requirements-txt \
  -o "$DIST/requirements.lock.txt" --quiet

step "Assemble extension payload (docs/, QUICK-START.md)"
# The guide ships inside the extension and opens there in Markdown preview
# (distribution.md §The Artifact). QUICK-START.md rides at the extension root
# so the guide's relative links up to it resolve in the packaged copy.
rm -rf "$EXT/docs"
mkdir -p "$EXT/docs"
cp -R "$ROOT/docs/." "$EXT/docs/"
cp "$ROOT/QUICK-START.md" "$EXT/QUICK-START.md"
# Every image rides at or below the directory of the page that references it,
# and the images no page references stay out of the package: the captures under
# docs/img/ are kept in the repository for the pages that will use them, and
# ship only once a page links them. A page keeps its repository form, where one
# docs/img/ serves every track; the shipped copy gets its own img/ beside it.
"$PY" - "$EXT/docs" <<'PYEOF'
import re, shutil, sys
from pathlib import Path

IMAGE = re.compile(r"(!\[[^\]]*\]\(\s*<?)([^)\s>]+)(>?)")
SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")

docs = Path(sys.argv[1])
referenced: set[Path] = set()
moved = 0

for page in sorted(docs.rglob("*.md")):
    here = page.parent.resolve()
    carried: list[tuple[Path, Path]] = []

    def land(match, page=page, here=here, carried=carried):
        prefix, target, suffix = match.group(1), match.group(2), match.group(3)
        if SCHEME.match(target):
            return match.group(0)
        source = (page.parent / target.split("#")[0]).resolve()
        if source.is_relative_to(here):
            referenced.add(source)
            return match.group(0)
        landing = here / "img" / source.name
        carried.append((source, landing))
        referenced.add(landing)
        return f"{prefix}img/{source.name}{suffix}"

    rewritten = IMAGE.sub(land, page.read_text(encoding="utf-8"))
    for source, landing in carried:
        if not source.is_file():
            sys.exit(f"docs image step failed: {page} references a missing {source}")
        if landing.is_file() and landing.read_bytes() != source.read_bytes():
            sys.exit(f"docs image step failed: two images claim {landing}")
        landing.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, landing)
        moved += 1
    if carried:
        page.write_text(rewritten, encoding="utf-8")

dropped = 0
for folder in sorted(docs.rglob("img")):
    if not folder.is_dir():
        continue
    for image in sorted(folder.iterdir()):
        if image.is_file() and image.resolve() not in referenced:
            image.unlink()
            dropped += 1
    if not any(folder.iterdir()):
        folder.rmdir()
print(f"docs images: {len(referenced)} referenced, {moved} carried beside a page, {dropped} unreferenced left out")
PYEOF

step "Stage release notes into the extension"
# The user-facing notes ship at the extension root: opened in the editor after
# an update, and rendered as the Marketplace changelog tab. Gitignored there —
# the public root's file is the source.
cp "$ROOT/CHANGELOG.md" "$EXT/CHANGELOG.md"
# The copy the extension opens. vsce rewrites the relative links of
# CHANGELOG.md to the hosted repository, which is what the Marketplace's
# changelog tab needs; this copy keeps them, so a link in "What's new" opens
# the shipped guide.
cp "$ROOT/CHANGELOG.md" "$EXT/RELEASE-NOTES.md"

step "Strip authoring comments from the staged guide"
# An HTML comment in a page is an authoring note — a screenshot still to
# capture, the smoke runner's markers — and the reader's copy drops every one
# (documentation-strategy.md; distribution.md §The Artifact). The repository
# copy keeps them: the smoke runner reads its markers from there.
"$PY" - "$EXT/docs" "$EXT/QUICK-START.md" "$EXT/CHANGELOG.md" "$EXT/RELEASE-NOTES.md" <<'PYEOF'
import re, sys
from pathlib import Path

WHOLE_LINE = re.compile(r"^[ \t]*<!--.*?-->[ \t]*\n", re.MULTILINE | re.DOTALL)
INLINE = re.compile(r"[ \t]*<!--.*?-->", re.DOTALL)

stripped = 0

def drop(match):
    global stripped
    stripped += 1
    return ""

pages: list[Path] = []
for arg in sys.argv[1:]:
    root = Path(arg)
    pages += sorted(root.rglob("*.md")) if root.is_dir() else [root]
for page in pages:
    text = page.read_text(encoding="utf-8")
    before = stripped
    text = WHOLE_LINE.sub(drop, text)
    text = INLINE.sub(drop, text)
    if stripped != before:
        page.write_text(text, encoding="utf-8")
print(f"authoring comments stripped: {stripped} across {len(pages)} pages")
PYEOF

step "Packaging toolchain (from the committed lockfile)"
# The packaging toolchain resolves from its committed lockfile only, with
# lifecycle scripts disabled — release builds never execute freshly-resolved
# registry code (vsce package needs no install scripts).
npm --prefix "$PACKAGING" ci --ignore-scripts

# Everything above ran once for the gated tree. Each package takes the same
# wheel, lock, guide and notes, and differs only in its layout payload, its
# bundled manifest and its VSIX target.
for i in "${!TARGETS[@]}"; do
  TARGET="${TARGETS[i]}"

  step "Assemble extension payload (bundled/) for $TARGET"
  rm -rf "$EXT/bundled"
  mkdir -p "$EXT/bundled"
  cp "$WHEEL" "$DIST/requirements.lock.txt" "$EXT/bundled/"
  cp -R "$LAYOUT_STAGING/$TARGET/." "$EXT/bundled/"
  "$PY" - "$PINS" "$VERSION" "$NOTICE" "$EXT/bundled/native-layout.json" "$EXT/bundled/wasm-layout.json" <<'PYEOF'
import json, pathlib, sys
pins = json.loads(pathlib.Path(sys.argv[1]).read_text())
version = sys.argv[2]
manifest = {
    "version": version,
    "wheel": f"openphysics-{version}-py3-none-any.whl",
    "requirements_lock": "requirements.lock.txt",
    "python_version": pins["python_version"],
    "uv": {
        "version": pins["uv_version"],
        "min_version": pins["uv_min_version"],
        "sha256": pins["sha256"],
    },
    "wasm_layout": json.loads(pathlib.Path(sys.argv[5]).read_text()),
}
native_layout = json.loads(pathlib.Path(sys.argv[4]).read_text())
if native_layout is not None:
    manifest["native_layout"] = native_layout
notice_path = pathlib.Path(sys.argv[3])
if notice_path.is_file():
    manifest["update_notice"] = json.loads(notice_path.read_text())
out = pathlib.Path("openphysics-extension/bundled/manifest.json")
out.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
print(f"wrote {out}")
PYEOF
  rm "$EXT/bundled/native-layout.json" "$EXT/bundled/wasm-layout.json"

  step "Package .vsix ($TARGET)"
  ( cd "$EXT" && "$PACKAGING/node_modules/.bin/vsce" package --no-dependencies \
      --target "$TARGET" \
      --out "$DIST/openphysics-$VERSION-$TARGET.vsix" )
  VSIX="$DIST/openphysics-$VERSION-$TARGET.vsix"
  [ -f "$VSIX" ] || die "vsce did not produce $VSIX"

  step "Content gates on the .vsix ($TARGET)"
  "$PY" "$ROOT/tools/release/native-layout.py" verify-vsix \
    --vsix "$VSIX" --target "$TARGET"
  "$PY" - "$VSIX" "$VERSION" <<'PYEOF'
import json, posixpath, re, sys, zipfile
vsix, version = sys.argv[1], sys.argv[2]
archive = zipfile.ZipFile(vsix)
names = archive.namelist()
inside = [n for n in names if n.startswith("extension/")]

def require(predicate, message):
    if not predicate:
        sys.exit(f"vsix content gate failed: {message}")

require(f"extension/bundled/openphysics-{version}-py3-none-any.whl" in names,
        "bundled wheel missing")
require("extension/bundled/requirements.lock.txt" in names, "requirements lock missing")
require("extension/bundled/manifest.json" in names, "manifest missing")
require("extension/dist/extension.js" in names, "compiled extension missing")
require("extension/dist/webview-vendor/katex/katex.min.css" in names, "katex css missing")
require("extension/dist/webview/graph.js" in names, "graph webview bundle missing")
with zipfile.ZipFile(vsix).open("extension/dist/webview/graph.js") as fh:
    graph_js = fh.read()
require(b"cytoscape" in graph_js, "cytoscape not bundled into graph.js")
require(any(n.startswith("extension/dist/webview-vendor/katex/fonts/") for n in names),
        "katex fonts missing")
for notice in ("katex/LICENSE.txt", "graph-licenses/cytoscape.txt"):
    require(f"extension/dist/webview-vendor/{notice}" in names, f"vendor notice missing: {notice}")
require("extension/media/logo.png" in names, "icon missing")
# vsce lowercases the README on the way in and uses it as the Marketplace
# listing page; without it the store page is empty.
require(any(n.lower() == "extension/readme.md" for n in names),
        "store-page README missing")
# vsce lowercases the CHANGELOG the same way; it is the Marketplace changelog
# tab.
require(any(n.lower() == "extension/changelog.md" for n in names),
        "release notes missing")
# The copy the extension opens as release notes. Its relative links are as
# written, and each lands on a packaged file.
require("extension/RELEASE-NOTES.md" in names, "in-product release notes missing")
for target in re.findall(r"(?<!!)\[[^\]]*\]\(\s*<?([^)\s>]+)>?",
                         archive.read("extension/RELEASE-NOTES.md").decode("utf-8")):
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", target) or target.startswith("#"):
        continue
    landing = posixpath.normpath(posixpath.join("extension", target.split("#")[0]))
    require(landing in names, f"RELEASE-NOTES.md links to {target}, which is not packaged")
# vsce normalizes an extensionless LICENSE to LICENSE.txt inside the VSIX.
require("extension/LICENSE" in names or "extension/LICENSE.txt" in names,
        "license file missing")
require("extension/NOTICE" in names, "notice file missing")
# The guide and the quick start are build copies, not tracked extension files;
# this is the check that the copy step ran and that vsce carried it in.
require("extension/docs/README.md" in names, "user guide front page missing")
require("extension/docs/troubleshooting.md" in names, "user guide troubleshooting page missing")
require("extension/QUICK-START.md" in names, "quick start missing")
# The guide opens in VS Code's Markdown preview from outside the user's
# workspace, where the preview serves a page only the resources at or below
# that page's own directory. An image above it is fetched and refused, and the
# page renders with a hole where the icon or the capture belongs.
guide_pages = [n for n in inside if n.startswith("extension/docs/") and n.endswith(".md")]
require(guide_pages, "no user-guide pages packaged")
image_reference = re.compile(r"!\[[^\]]*\]\(\s*<?([^)\s>]+)>?")
scheme = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
for page in guide_pages:
    folder = posixpath.dirname(page)
    for target in image_reference.findall(archive.read(page).decode("utf-8")):
        if scheme.match(target):
            continue
        landing = posixpath.normpath(posixpath.join(folder, target.split("#")[0]))
        require(landing.startswith(f"{folder}/"),
                f"{page} reaches above its own directory for {target}")
        require(landing in names, f"{page} references {target}, which is not packaged")
with archive.open("extension/bundled/requirements.lock.txt") as fh:
    requirements_lock = fh.read().decode("utf-8")
require("file://" not in requirements_lock,
        "requirements lock contains a local file dependency")
require(not re.search(r"(?:^|\s)(?:/home/|/Users/|[A-Za-z]:[\\\\/]Users[\\\\/])",
                      requirements_lock),
        "requirements lock contains a builder-local absolute path")

# Exclude-list (release-process.md): no node_modules, tests, the Skill Workshop
# sandbox, caches, runtime state, or path escapes ride along.
# NOT listed: templates/ (bundled scaffold source — a runtime surface, ships
# deliberately) and docs/ (the user guide, required above). Maintainer-only
# trees live outside this repository root entirely; check-public-ready.sh's
# structural sweep is what keeps them there.
for banned in ("node_modules/", "tests/", "authoring-target/",
               "__pycache__/", ".tmp/", ".openphysics/", "../"):
    offenders = [n for n in inside if banned in n]
    require(not offenders, f"banned content {banned!r}: {offenders[:3]}")

# The reader's copy of the guide carries no authoring comment (stripped at
# staging), and the compiled extension ships without source maps
# (release-process.md; distribution.md §The Artifact).
for name in inside:
    if name.lower().endswith(".md"):
        require(b"<!--" not in archive.read(name), f"{name} carries an HTML comment")
require(not any(n.endswith(".map") for n in names), "source maps packaged")

with zipfile.ZipFile(vsix).open("extension/bundled/manifest.json") as fh:
    manifest = json.load(fh)
require(manifest["version"] == version, "manifest/version mismatch")
require(len(manifest["uv"]["sha256"]) == 6, "uv sha256 map incomplete")
print(f"vsix content ok ({len(inside)} files)")
PYEOF
done

step "Wheel-install smoke (fresh venv + --selfcheck)"
SMOKE_VENV="$DIST/.wheel-smoke-venv"
rm -rf "$SMOKE_VENV"
uv venv --quiet "$SMOKE_VENV"
uv pip install --quiet --python "$SMOKE_VENV/bin/python" "$WHEEL"
SELFCHECK="$(cd "$DIST" && "$SMOKE_VENV/bin/python" -P -m openphysics.daemon --selfcheck)" \
  || die "wheel selfcheck failed: $SELFCHECK"
echo "$SELFCHECK"
"$PY" - "$SELFCHECK" <<'PYEOF'
import json, sys
report = json.loads(sys.argv[1])
assert report["ok"] is True, report
assert report["skill_source_provenance"] == "package", report
assert report["skill_blocks"] > 0, report
print("wheel selfcheck ok")
PYEOF
rm -rf "$SMOKE_VENV"

step "PyPI name watch"
# OpenPhysics is not published to PyPI (distribution.md). 404 = the name is
# unclaimed; 200 = someone has claimed it. Informational only — never fails
# the build.
PYPI_STATUS="$(curl -s -o /dev/null -w '%{http_code}' https://pypi.org/pypi/openphysics/json || echo unreachable)"
case "$PYPI_STATUS" in
  404) echo "pypi.org/project/openphysics: unclaimed (404)" ;;
  200) echo "WARNING: 'openphysics' EXISTS on PyPI — OpenPhysics does not publish there" ;;
  *)   echo "note: PyPI check inconclusive ($PYPI_STATUS)" ;;
esac

step "Done"
ls -lh "$DIST" | sed 1d
echo
for TARGET in "${TARGETS[@]}"; do
  echo "Sideload ($TARGET): code --install-extension $DIST/openphysics-$VERSION-$TARGET.vsix"
done
