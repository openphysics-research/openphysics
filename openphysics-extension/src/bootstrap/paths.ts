import { execFileSync, type ExecFileSyncOptionsWithStringEncoding } from "node:child_process";
import * as os from "node:os";
import * as path from "node:path";

/**
 * Backend-home layout — the TypeScript twin of the Python
 * `oscompat.apphome` contract (see
 * `tests/integration/install/cross-os-shared-venv/`, which pins the two
 * languages to identical paths).
 *
 * Everything the bootstrap provisions lives under one relocatable home:
 * nothing is written to PATH, shell profiles, or the registry.
 */

export interface PlatformLike {
  /** `process.platform` shape: "win32" | "darwin" | "linux" | ... */
  platform: string;
  /** `process.arch` shape: "x64" | "arm64" | ... — the architecture this
   *  process sees, which under translation is not the machine's. */
  arch: string;
  env: Record<string, string | undefined>;
  homedir: string;
  /** Host measurements the process view cannot supply. Filled by
   *  `hostFromProcess`; injected by tests. */
  probe?: HardwareProbe;
}

/** The one measurement `process.arch` cannot answer. */
export interface HardwareProbe {
  /** `sysctl -n <name>`, trimmed; undefined when it cannot be read. */
  sysctl(name: string): string | undefined;
}

/** The CPU families OpenPhysics provisions for, in uv's spelling. */
export type HardwareArchitecture = "x86_64" | "aarch64";

const ARCHITECTURE_ALIASES: Record<string, HardwareArchitecture> = {
  x64: "x86_64",
  x86_64: "x86_64",
  amd64: "x86_64",
  arm64: "aarch64",
  aarch64: "aarch64",
};

function normalizeArchitecture(value: string | undefined): HardwareArchitecture | undefined {
  return value ? ARCHITECTURE_ALIASES[value.trim().toLowerCase()] : undefined;
}

/**
 * The architecture of the *machine*, not of this process.
 *
 * macOS and Windows both present a complete foreign machine to a translated
 * process, so `process.arch` reports the translation. Each OS keeps one
 * reading that sees through it: `sysctl hw.optional.arm64` answers `1` on
 * Apple Silicon inside a Rosetta process, and `PROCESSOR_ARCHITEW6432` names
 * the native architecture of an emulated Windows process. Linux has no
 * ubiquitous user-mode translation, and inside an amd64 container on an arm64
 * host the whole userland is amd64, so the process view is the right answer
 * there.
 */
export function hardwareArchitecture(
  host: PlatformLike,
  probe: HardwareProbe | undefined = host.probe
): HardwareArchitecture | undefined {
  if (host.platform === "darwin") {
    if (probe?.sysctl("hw.optional.arm64") === "1") {
      return "aarch64";
    }
    return normalizeArchitecture(host.arch);
  }
  if (host.platform === "win32") {
    if (host.env.PROCESSOR_ARCHITEW6432?.trim().toLowerCase() === "arm64") {
      return "aarch64";
    }
    return (
      normalizeArchitecture(host.env.PROCESSOR_ARCHITECTURE)
      ?? normalizeArchitecture(host.arch)
    );
  }
  return normalizeArchitecture(host.arch);
}

export const ENV_BACKEND_HOME = "OPENPHYSICS_BACKEND_HOME";
export const STATE_FILENAME = "state.json";

function namedAccountHome(name: string): string | undefined {
  if (process.platform === "win32") {
    const env = process.env;
    const home = env.USERPROFILE ?? (
      env.HOMEPATH ? path.win32.join(env.HOMEDRIVE ?? "", env.HOMEPATH) : undefined
    );
    if (home === undefined) return undefined;
    if (name === env.USERNAME) return home;
    return env.USERNAME === path.win32.basename(home)
      ? path.win32.join(path.win32.dirname(home), name)
      : undefined;
  }

  const account = os.userInfo();
  if (name === account.username) return account.homedir;
  if (name.startsWith("-") || name.includes("\0")) return undefined;
  const options: ExecFileSyncOptionsWithStringEncoding = {
    encoding: "utf8",
    timeout: 1000,
    maxBuffer: 16384,
    stdio: ["ignore", "pipe", "ignore"],
  };
  try {
    if (process.platform === "darwin") {
      return execFileSync("/usr/bin/dscacheutil", ["-q", "user", "-a", "name", name], options)
        .match(/^dir: (.+)$/m)?.[1];
    }
    const entry = execFileSync("getent", ["passwd", name], options).split(":");
    return entry[0] === name ? entry[5] : undefined;
  } catch {
    return undefined;
  }
}

function absoluteRoot(value: string | undefined, host: PlatformLike, home: string): string | undefined {
  if (!value) return undefined;
  const windows = host.platform === "win32";
  const spelling = windows ? value.replace(/\\/g, "/") : value;
  if (value.startsWith("~")) {
    const slash = spelling.indexOf("/");
    const name = slash < 0 ? spelling.slice(1) : spelling.slice(1, slash);
    const base = name ? namedAccountHome(name) : home;
    if (base === undefined) return undefined;
    value = slash < 0 ? base : base + spelling.slice(slash);
  }
  const windowsAbsolute = path.win32.isAbsolute(value) && path.win32.parse(value).root.length > 1;
  const posixAbsolute = path.posix.isAbsolute(value);
  const nativeAbsolute = process.platform === "win32" ? windowsAbsolute : posixAbsolute;
  return nativeAbsolute || (windows ? windowsAbsolute : posixAbsolute) ? value : undefined;
}

/** Platform-default backend home: `<data_root>/openphysics`. */
export function defaultBackendHome(host: PlatformLike): string {
  const home = (host.platform === "win32" && absoluteRoot(host.env.USERPROFILE, host, host.homedir))
    || absoluteRoot(host.env.HOME, host, host.homedir)
    || host.homedir;
  if (host.platform === "win32") {
    const local = absoluteRoot(host.env.LOCALAPPDATA, host, home);
    const roaming = absoluteRoot(host.env.APPDATA, host, home);
    const base = local ?? roaming ?? path.join(home, "AppData", "Roaming");
    return path.join(base, "openphysics");
  }
  if (host.platform === "darwin") {
    return path.join(home, "Library", "Application Support", "openphysics");
  }
  const xdgData = absoluteRoot(host.env.XDG_DATA_HOME, host, home);
  const base = xdgData ?? path.join(home, ".local", "share");
  return path.join(base, "openphysics");
}

/** Env override → platform default (the extension owns the pointer setting;
 *  interpreter derivation is the Python side's third layer, not needed here). */
export function resolveBackendHome(host: PlatformLike): string {
  const override = host.env[ENV_BACKEND_HOME];
  if (override && override.trim()) {
    return path.resolve(override.trim());
  }
  return defaultBackendHome(host);
}

export interface BackendLayout {
  home: string;
  binDir: string;
  uvExecutable: string;
  pythonInstallDir: string;
  cacheDir: string;
  venvDir: string;
  stagingVenvDir: string;
  previousVenvDir: string;
  stateFile: string;
  lockDir: string;
  logsDir: string;
}

export function backendLayout(home: string, host: PlatformLike): BackendLayout {
  const uvName = host.platform === "win32" ? "uv.exe" : "uv";
  return {
    home,
    binDir: path.join(home, "bin"),
    uvExecutable: path.join(home, "bin", uvName),
    pythonInstallDir: path.join(home, "python"),
    cacheDir: path.join(home, "cache"),
    venvDir: path.join(home, "venv"),
    stagingVenvDir: path.join(home, "venv.staging"),
    previousVenvDir: path.join(home, "venv.prev"),
    stateFile: path.join(home, STATE_FILENAME),
    lockDir: path.join(home, "locks"),
    logsDir: path.join(home, "logs"),
  };
}

/** The interpreter inside a given venv dir (POSIX `bin/python`, Windows
 *  `Scripts/python.exe`) — mirrors Python `oscompat.venv` layout handling. */
export function venvPython(venvDir: string, host: PlatformLike): string {
  if (host.platform === "win32") {
    return path.join(venvDir, "Scripts", "python.exe");
  }
  return path.join(venvDir, "bin", "python");
}

/** Native layout belongs to the environment so a venv swap or rollback keeps
 *  the executable paired with the Python package that invokes it. */
export function venvNativeLayout(venvDir: string, host: PlatformLike): string {
  return path.join(venvDir, "native", host.platform === "win32" ? "layout-native.exe" : "layout-native");
}

/** Shared Wasm layout files use stable names regardless of the release
 *  manifest's bundled-relative source paths. */
export function venvWasmLayoutModule(venvDir: string): string {
  return path.join(venvDir, "wasm", "layout.cjs");
}

export function venvWasmLayoutBinary(venvDir: string): string {
  return path.join(venvDir, "wasm", "layout.wasm");
}

/** Native layout asset target, selected from hardware even on translated hosts. */
export function nativeLayoutTarget(host: PlatformLike): string | undefined {
  const architecture = hardwareArchitecture(host);
  if (!architecture || !["linux", "darwin", "win32"].includes(host.platform)) {
    return undefined;
  }
  return `${host.platform}-${architecture === "x86_64" ? "x64" : "arm64"}`;
}

/** uv release target triple for this host's hardware, or undefined when
 *  unsupported. Keyed on the machine, so a translated extension host still
 *  downloads the native uv. */
export function uvTriple(host: PlatformLike): string | undefined {
  const arch = hardwareArchitecture(host);
  if (!arch) {
    return undefined;
  }
  if (host.platform === "linux") {
    return `${arch}-unknown-linux-gnu`;
  }
  if (host.platform === "darwin") {
    return `${arch}-apple-darwin`;
  }
  if (host.platform === "win32") {
    return `${arch}-pc-windows-msvc`;
  }
  return undefined;
}

/** Asset filename for a triple (zip on Windows, tar.gz elsewhere). */
export function uvAssetName(triple: string): string {
  return triple.includes("windows") ? `uv-${triple}.zip` : `uv-${triple}.tar.gz`;
}

export function uvDownloadUrl(uvVersion: string, triple: string): string {
  return `https://github.com/astral-sh/uv/releases/download/${uvVersion}/${uvAssetName(triple)}`;
}

/**
 * The uv interpreter key naming exactly one CPython build:
 * `cpython-<minor>-<os>-<arch>-<libc>`. Naming the architecture is what keeps
 * a translated uv from installing a translated interpreter — uv otherwise
 * installs the build matching its own binary. The twin is Python
 * `oscompat.arch.python_request`.
 */
export function pythonRequest(minor: string, host: PlatformLike): string | undefined {
  const arch = hardwareArchitecture(host);
  if (!arch) {
    return undefined;
  }
  if (host.platform === "linux") {
    return `cpython-${minor}-linux-${arch}-gnu`;
  }
  if (host.platform === "darwin") {
    return `cpython-${minor}-macos-${arch}-none`;
  }
  if (host.platform === "win32") {
    return `cpython-${minor}-windows-${arch}-none`;
  }
  return undefined;
}

export function hostFromProcess(): PlatformLike {
  return {
    platform: process.platform,
    arch: process.arch,
    env: process.env,
    homedir: os.userInfo().homedir,
    probe: {
      sysctl(name: string): string | undefined {
        try {
          return execFileSync("sysctl", ["-n", name], {
            encoding: "utf8",
            timeout: 5000,
            stdio: ["ignore", "pipe", "ignore"],
          }).trim();
        } catch {
          // No sysctl, no such key, or not a Mac at all: not evidence either way.
          return undefined;
        }
      },
    },
  };
}
