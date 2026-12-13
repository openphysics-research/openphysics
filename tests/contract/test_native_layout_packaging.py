"""Native release payload checks exercise copied bytes and the finished VSIX."""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import zipfile

import pytest

from openphysics.layout.transport import (default_options, encode_request, encode_display,
                                          encode_generation, unwrap_generation)

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / "tools" / "release" / "native-layout.py"


def load_helper():
    spec = importlib.util.spec_from_file_location("native_layout_packaging", HELPER)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def elf_header(machine=62, elf_class=2):
    image = bytearray(64)
    image[:7] = b"\x7fELF" + bytes((elf_class, 1, 1))
    struct.pack_into("<HHI", image, 16, 3, machine, 1)
    return bytes(image)


@pytest.mark.parametrize("image", [b"", b"MZ" + b"\0" * 62,
                                   elf_header(machine=183), elf_header(elf_class=1)])
def test_rejects_wrong_executable_format_or_architecture(image):
    with pytest.raises(ValueError, match="does not match linux-x64"):
        load_helper().validate_image(image, "linux-x64")


def test_rejects_unvalidated_target_and_relative_artifact(tmp_path):
    helper = load_helper()
    with pytest.raises(ValueError, match="unsupported native layout target"):
        helper.validate_image(elf_header(), "linux-arm64")
    with pytest.raises(ValueError, match="must be absolute"):
        helper.read_image(Path("layout-native"), "linux-x64")


@pytest.fixture
def native_defaults_fixture(tmp_path):
    """A real ELF process writes codec-valid files: a stand-in for the engine,
    compiled here so staging is exercised without an engine build."""
    if sys.platform != "linux" or not shutil.which("cc"):
        pytest.skip("requires a Linux C compiler")
    defaults = encode_request({"generation": 1, "options": default_options(),
                               "nodes": [], "stages": [], "goals": [], "edges": []})
    display = encode_display({"generation": 1, "nodeCount": 0, "stageCount": 0,
                              "goalCount": 0, "edgeCount": 0,
                              "objects": [{"present": False, "x": 0, "y": 0,
                                           "width": 0, "height": 0}],
                              "edgeOffsets": [0], "points": []})
    work = unwrap_generation(encode_generation({"request": defaults, "display": display,
                                               "checkpoint": b"opaque", "basis": b"opaque"}))
    source = tmp_path / "defaults.c"
    source.write_text(
        '#include <stdio.h>\n#include <string.h>\n'
        'int main(int argc, char **argv) {\n'
        '  unsigned char defaults[] = {' + ",".join(map(str, defaults)) + '};\n'
        '  unsigned char work[] = {' + ",".join(map(str, work)) + '};\n'
        '  unsigned char *bytes; size_t size; const char *path;\n'
        '  if (argc == 3 && !strcmp(argv[1], "defaults")) {\n'
        '    bytes=defaults; size=sizeof defaults; path=argv[2];\n'
        '  } else if (argc == 4 && !strcmp(argv[1], "run")) {\n'
        '    bytes=work; size=sizeof work; path=argv[3];\n'
        '  } else if (argc == 4 && !strcmp(argv[1], "roundtrip")) {\n'
        '    bytes=work; size=sizeof work; path=argv[3];\n'
        '  } else return 2;\n'
        '  FILE *out = fopen(path, "wb"); if (!out) return 3;\n'
        '  int failed = fwrite(bytes, 1, size, out) != size;\n'
        '  return fclose(out) || failed;\n}\n',
        encoding="utf-8",
    )
    executable = tmp_path / "fixture"
    subprocess.run(["cc", str(source), "-o", str(executable)], check=True,
                   capture_output=True, timeout=30)
    if executable.read_bytes()[18:20] != b"\x3e\x00":
        pytest.skip("requires an x64 compiler target")
    return executable


def test_stage_smokes_copied_executable_records_hash_and_sets_permissions(
        tmp_path, native_defaults_fixture):
    helper = load_helper()
    native_defaults_fixture.chmod(0o600)
    bundled = tmp_path / "bundled"
    record = helper.stage(native_defaults_fixture, "linux-x64", bundled)
    image = (bundled / helper.RELATIVE_FILE).read_bytes()
    assert image == native_defaults_fixture.read_bytes()
    assert (bundled / helper.RELATIVE_FILE).stat().st_mode & 0o777 == 0o755
    assert record == {"target": "linux-x64", "file": "native/linux-x64/layout-native",
                      "sha256": hashlib.sha256(image).hexdigest()}
    assert json.loads((bundled / "native-layout.json").read_text()) == record
    for name, contents in helper.native_licenses("linux-x64").items():
        assert (bundled / "native/linux-x64" / name).read_bytes() == contents


def test_native_smoke_rejects_process_failure_and_invalid_transport(tmp_path):
    helper = load_helper()
    executable = tmp_path / "failing-native"
    executable.write_text("#!/bin/sh\necho missing-library >&2\nexit 4\n", encoding="utf-8")
    executable.chmod(0o755)
    with pytest.raises(ValueError, match="defaults smoke failed .*missing-library"):
        helper.smoke_defaults(executable)
    executable.write_text('#!/bin/sh\nprintf bad > "$2"\n', encoding="utf-8")
    with pytest.raises(ValueError):
        helper.smoke_defaults(executable)


def test_smoke_rejects_old_request_version(tmp_path):
    defaults = bytearray(encode_request({"generation": 1, "options": default_options(),
                                         "nodes": [], "stages": [], "goals": [], "edges": []}))
    struct.pack_into("<I", defaults, 8, 2)

    def invoke(args):
        assert args[0] == "defaults"
        Path(args[1]).write_bytes(defaults)

    with pytest.raises(ValueError, match="unsupported version"):
        load_helper().smoke_transport(invoke, tmp_path)


def write_vsix(tmp_path, *, target="linux-x64", digest=None, mode=0o755,
               extra_asset=False, changed_license=None, missing_license=None):
    helper = load_helper()
    image = elf_header()
    record = {"target": "linux-x64", "file": helper.RELATIVE_FILE,
              "sha256": digest or hashlib.sha256(image).hexdigest()}
    vsix = tmp_path / "fixture.vsix"
    with zipfile.ZipFile(vsix, "w") as archive:
        archive.writestr("extension.vsixmanifest",
                         '<PackageManifest xmlns="urn:test"><Metadata>'
                         f'<Identity TargetPlatform="{target}"/>'
                         '</Metadata></PackageManifest>')
        wasm_files = {"module": (helper.WASM_MODULE, b"module.exports = createLayout;"),
                      "binary": (helper.WASM_BINARY, b"\0asm\x01\0\0\0")}
        wasm_record = {key: {"file": name, "sha256": hashlib.sha256(contents).hexdigest()}
                       for key, (name, contents) in wasm_files.items()}
        archive.writestr("extension/bundled/manifest.json",
                         json.dumps({"native_layout": record, "wasm_layout": wasm_record}))
        for name, contents in wasm_files.values():
            archive.writestr("extension/bundled/" + name, contents)
        for name, contents in helper.wasm_licenses().items():
            archive.writestr("extension/bundled/wasm/" + name, contents)
        info = zipfile.ZipInfo("extension/bundled/" + helper.RELATIVE_FILE)
        info.external_attr = (0o100000 | mode) << 16
        archive.writestr(info, image)
        for name, contents in helper.native_licenses("linux-x64").items():
            if name != missing_license:
                archive.writestr(f"extension/bundled/native/linux-x64/{name}",
                    b"changed" if name == changed_license else contents)
        if extra_asset:
            archive.writestr("extension/bundled/native/darwin-arm64/layout-native", image)
    return vsix


def test_finished_vsix_payload_passes(tmp_path):
    load_helper().verify_vsix(write_vsix(tmp_path), "linux-x64")


@pytest.mark.parametrize(("change", "message"), [
    ({"target": "darwin-arm64"}, "VSIX target"),
    ({"digest": "0" * 64}, "executable hash"),
    ({"mode": 0o644}, "permissions"),
    ({"extra_asset": True}, "unexpected or duplicate"),
    ({"changed_license": "LEMON-LICENSE.txt"}, "license is missing or changed"),
    ({"changed_license": "XXHASH-LICENSE.txt"}, "license is missing or changed"),
    ({"missing_license": "XXHASH-LICENSE.txt"}, "license is missing or changed"),
])
def test_finished_vsix_rejects_mismatched_payload(tmp_path, change, message):
    with pytest.raises(ValueError, match=message):
        load_helper().verify_vsix(write_vsix(tmp_path, **change), "linux-x64")


def test_build_compiles_the_engine_payloads_before_clearing_outputs():
    """The release build cross-builds the layout payloads from the checkout's
    engine sources, after the engine's own tests, and stages them before any
    previous output is cleared."""
    build = (ROOT / "tools" / "build.sh").read_text(encoding="utf-8")
    assert 'ENGINE="$ROOT/layout-engine"' in build
    gate = build.index('step "Gate: layout engine tests"')
    assert 'make -C "$ENGINE"' in build[gate:build.index("step ", gate + 5)]
    compiled = build.index('tools/release/build-layout.py"')
    staged = build.index('native-layout.py" stage')
    assert gate < compiled < staged < build.index('step "Archive previous build outputs"')
    assert '--target "$TARGET"' in build
    assert 'openphysics-$VERSION-$TARGET.vsix' in build
    assert 'native-layout.py" verify-vsix' in build


def check_build_arguments(args):
    return subprocess.run(["bash", str(ROOT / "tools" / "build.sh"), "--check-arguments", *args],
                          capture_output=True, text=True, timeout=10)


@pytest.fixture
def layout_inputs(tmp_path):
    """Stand-ins with the shape the argument check looks for: a zig executable,
    an Emscripten SDK directory, and a supplied payload file."""
    zig = tmp_path / "zig"
    zig.write_text("#!/bin/sh\n")
    zig.chmod(0o755)
    emcc = tmp_path / "emsdk" / "upstream" / "emscripten" / "emcc"
    emcc.parent.mkdir(parents=True)
    emcc.write_text("#!/bin/sh\n")
    emcc.chmod(0o755)
    payload = tmp_path / "supplied payload"
    payload.write_bytes(b"supplied")
    return {"ZIG": str(zig), "EMSDK": str(tmp_path / "emsdk"), "PAYLOAD": str(payload)}


def fill(args, layout_inputs):
    for name, value in layout_inputs.items():
        args = [item.replace(name, value) for item in args]
    return args


@pytest.mark.parametrize("args", [
    ["--zig", "ZIG", "--emsdk", "EMSDK", "--package", "linux-x64", "--package", "win32-x64",
     "--package", "darwin-x64", "--package", "darwin-arm64", "--package", "linux-arm64",
     "--package", "win32-arm64"],
    ["--emsdk", "EMSDK", "--package", "linux-x64=wasm-only", "--package", "win32-arm64=wasm-only"],
    ["--emsdk", "EMSDK", "--package", "darwin-arm64=PAYLOAD"],
    ["--zig", "ZIG", "--wasm-module", "PAYLOAD", "--wasm-binary", "PAYLOAD", "--package", "linux-x64"],
    ["--wasm-module", "PAYLOAD", "--wasm-binary", "PAYLOAD", "--package", "linux-x64=PAYLOAD"],
])
def test_build_accepts_toolchains_supplied_payloads_and_wasm_only_packages(layout_inputs, args):
    """A toolchain is needed only for what the build compiles itself."""
    result = check_build_arguments(fill(args, layout_inputs))
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(("args", "message"), [
    (["--package", "linux-x64"], "--emsdk is required"),
    (["--emsdk", "EMSDK", "--package", "linux-x64"], "--zig is required"),
    (["--emsdk", "EMSDK", "--package", "linux-arm64=PAYLOAD"], "is Wasm-only"),
    (["--emsdk", "EMSDK", "--package", "linux-x64=relative/layout-native"], "requires an absolute path"),
    (["--emsdk", "EMSDK", "--package", "linux-x64=/absent/layout-native"], "executable is missing"),
    (["--emsdk", "EMSDK", "--package", "freebsd-x64"], "unsupported target"),
    (["--wasm-module", "PAYLOAD", "--package", "linux-x64=wasm-only"], "--wasm-binary requires"),
    (["--emsdk", "EMSDK", "--zig", "ZIG", "--package", "linux-x64", "--package", "linux-x64=wasm-only"],
     "given twice"),
    (["--emsdk", "/absent/emsdk", "--package", "linux-x64=wasm-only"], "no upstream/emscripten/emcc"),
    (["--emsdk", "EMSDK", "--zig", "zig", "--package", "linux-x64"], "--zig requires the absolute path"),
])
def test_build_rejects_layout_arguments_it_cannot_build_from(layout_inputs, args, message):
    result = check_build_arguments(fill(args, layout_inputs))
    assert result.returncode == 1
    assert message in result.stderr


def test_build_gates_once_and_packages_per_target():
    """The gates, wheel and staged guide are produced once; only the payload,
    manifest, packaging and VSIX checks sit inside the per-package loop."""
    build = (ROOT / "tools" / "build.sh").read_text(encoding="utf-8")
    loop = build.index('TARGET="${TARGETS[i]}"')
    for once in ('step "Gate: smoke harness"', 'uv build --wheel --sdist',
                 'step "Stage release notes into the extension"',
                 'npm --prefix "$PACKAGING" ci --ignore-scripts'):
        assert build.index(once) < loop, once
    for per_package in ('cp -R "$LAYOUT_STAGING/$TARGET/."', 'vsce" package',
                        'native-layout.py" verify-vsix'):
        assert build.index(per_package) > loop, per_package
    assert build.count('vsce" package') == 1


def test_strip_step_drops_every_authoring_comment(tmp_path):
    """The strip step's own code, run from the script: a trailing comment, a
    whole-line comment and an inline one all leave the page."""
    build = (ROOT / "tools" / "build.sh").read_text(encoding="utf-8")
    head = ('"$PY" - "$EXT/docs" "$EXT/QUICK-START.md" "$EXT/CHANGELOG.md" '
            '"$EXT/RELEASE-NOTES.md" <<\'PYEOF\'\n')
    start = build.index(head) + len(head)
    script = build[start:build.index("\nPYEOF\n", start)]
    docs = tmp_path / "docs"
    docs.mkdir()
    page = docs / "page.md"
    page.write_text(
        "See the [guide](https://example.org) <!-- check: the link -->\n"
        "<!-- screenshot: the panel -->\n"
        "Text <!-- note --> here\n",
        encoding="utf-8",
    )
    subprocess.run([sys.executable, "-", str(docs)], input=script,
                   text=True, check=True, capture_output=True, timeout=30)
    assert page.read_text(encoding="utf-8") == "See the [guide](https://example.org)\nText here\n"


def test_build_rejects_missing_package_arguments_before_running_toolchains(tmp_path):
    result = subprocess.run(
        ["bash", str(ROOT / "tools" / "build.sh"), "--skip-gates", "--allow-dirty"],
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 1
    assert "--package is required" in result.stderr


def test_built_native_payload_passes_finished_vsix_gates():
    import tomllib

    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    vsix = ROOT / "dist" / "latest" / f"openphysics-{version}-linux-x64.vsix"
    if not vsix.is_file():
        pytest.skip("no current-version Linux x64 VSIX (run tools/build.sh)")
    with zipfile.ZipFile(vsix) as archive:
        if "wasm_layout" not in json.loads(archive.read("extension/bundled/manifest.json")):
            pytest.skip("existing VSIX predates Wasm distribution; run tools/build.sh")
    load_helper().verify_vsix(vsix, "linux-x64")


def target_image(target):
    if target == "linux-x64":
        return elf_header()
    image = bytearray(128)
    if target == "win32-x64":
        image[:2] = b"MZ"
        struct.pack_into("<I", image, 60, 64)
        image[64:68] = b"PE\0\0"
        struct.pack_into("<H", image, 68, 0x8664)
        struct.pack_into("<H", image, 86, 2)
        struct.pack_into("<H", image, 88, 0x20b)
    else:
        struct.pack_into("<IIII", image, 0, 0xfeedfacf,
                         0x01000007 if target == "darwin-x64" else 0x0100000c, 0, 2)
    return bytes(image)


@pytest.mark.parametrize("target", ["win32-x64", "darwin-x64", "darwin-arm64"])
def test_foreign_native_stage_validates_image_without_executing(tmp_path, monkeypatch, target):
    helper = load_helper()
    binary = tmp_path / "engine"
    binary.write_bytes(target_image(target))
    monkeypatch.setattr(helper, "can_execute", lambda _: False)
    def reject_execution(_):
        pytest.fail("cross-target staging must not try to execute foreign bytes")
    monkeypatch.setattr(helper, "smoke_defaults", reject_execution)
    record = helper.stage(binary, target, tmp_path / "bundled")
    assert record["target"] == target
    assert (tmp_path / "bundled" / record["file"]).read_bytes() == binary.read_bytes()
    for other in helper.TARGETS:
        if other != target:
            with pytest.raises(ValueError, match="does not match"):
                helper.validate_image(binary.read_bytes(), other)


def rewrite_vsix(path, change):
    with zipfile.ZipFile(path) as archive:
        entries = [(entry, archive.read(entry)) for entry in archive.infolist()]
    with zipfile.ZipFile(path, "w") as archive:
        for entry, contents in entries:
            updated = change(entry.filename, contents)
            if updated is not None:
                archive.writestr(entry, updated)
    return path


@pytest.mark.parametrize("target", ["linux-x64", "linux-arm64", "win32-arm64"])
def test_wasm_only_vsix_has_no_native_payload(tmp_path, target):
    helper = load_helper()
    def omit_native(name, contents):
        if name.startswith("extension/bundled/native/"):
            return None
        if name == "extension/bundled/manifest.json":
            manifest = json.loads(contents)
            del manifest["native_layout"]
            return json.dumps(manifest).encode()
        return contents
    helper.verify_vsix(rewrite_vsix(write_vsix(tmp_path, target=target), omit_native), target)
    helper.stage(None, target, tmp_path / "bundled")
    assert not (tmp_path / "bundled/native").exists()


@pytest.mark.parametrize("relative", ["wasm/layout.cjs", "wasm/layout.wasm", "wasm/EMSCRIPTEN-LICENSE.txt"])
def test_vsix_rejects_wasm_byte_or_notice_changes(tmp_path, relative):
    helper = load_helper()
    path = write_vsix(tmp_path)
    def mutate(name, contents):
        return contents + b"changed" if name == "extension/bundled/" + relative else contents
    with pytest.raises(ValueError, match="Wasm layout"):
        helper.verify_vsix(rewrite_vsix(path, mutate), "linux-x64")
