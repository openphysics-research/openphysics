import { execFile, ExecFileOptionsWithStringEncoding, spawn } from "node:child_process";
import { readFile } from "node:fs/promises";
import { homedir } from "node:os";
import * as path from "node:path";
import { promisify } from "node:util";

interface SystemPdfRunner {
  query(command: string, args: string[], options: ExecFileOptionsWithStringEncoding): Promise<string>;
  launch(command: string, args: string[]): Promise<void>;
}

interface SystemPdfOptions {
  platform?: string;
  runner?: SystemPdfRunner;
  /** Desktop-entry search order; supplied by tests instead of the host's XDG directories. */
  desktopDirectories?: readonly string[];
}

const QUERY_TIMEOUT_MS = 1500;
const execute = promisify(execFile);
const systemRunner: SystemPdfRunner = {
  query: async (command, args, options) => (await execute(command, args, options)).stdout,
  launch: (command, args) => new Promise<void>((resolve, reject) => {
    const child = spawn(command, args, { shell: false, detached: true, stdio: "ignore" });
    child.once("error", reject);
    child.once("spawn", () => {
      child.unref();
      resolve();
    });
  }),
};

function desktopDirectories(): string[] {
  const dataHome = process.env.XDG_DATA_HOME;
  return [
    dataHome && path.isAbsolute(dataHome) ? dataHome : path.join(homedir(), ".local", "share"),
    ...(process.env.XDG_DATA_DIRS || "/usr/local/share:/usr/share").split(":"),
  ].filter((directory) => path.isAbsolute(directory)).map((directory) => path.join(directory, "applications"));
}

async function nativeDesktopCommand(id: string, program: string, directories: readonly string[]): Promise<string | undefined> {
  for (const directory of directories) {
    let contents: string;
    try {
      contents = await readFile(path.join(directory, id), "utf8");
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === "ENOENT") continue;
      return undefined;
    }
    // Interpret only the main group's literal native Exec forms. In particular,
    // never expand desktop field codes, wrappers, Flatpak commands, or a shell.
    const groups = contents.split(/^\[Desktop Entry\][ \t]*\r?$/m);
    if (groups.length !== 2) return undefined;
    const group = groups[1].split(/^\[/m)[0];
    if (!group) return undefined;
    const values = new Map<string, string>();
    for (const line of group.split(/\r?\n/)) {
      const match = /^(Type|Exec|Hidden|Terminal|Path)=(.*)$/.exec(line);
      if (!match) continue;
      if (values.has(match[1])) return undefined;
      values.set(match[1], match[2].trim());
    }
    if (values.get("Type") !== "Application" || values.get("Hidden") === "true"
      || values.get("Terminal") === "true" || values.get("Path")) return undefined;
    // A desktop ID alone is insufficient: a user or Flatpak entry can override
    // that ID. Keep the first entry's identity and reject customized launchers.
    for (const command of [program, `/usr/bin/${program}`]) {
      if (values.get("Exec") === `${command} %U`) return command;
    }
    return undefined;
  }
  return undefined;
}

/** Best-effort physical-page opening for native Linux Okular/Evince defaults.
 * Unknown, customized, and sandboxed desktop entries leave ordinary OS opening
 * to the caller. Success means the documented navigation command was spawned,
 * not that a GUI has finished loading. Never wait for the viewer to close.
 *
 * Okular: https://docs.kde.org/stable_kf6/en/okular/okular/command-line-options.html
 * Evince: https://github.com/GNOME/evince/blob/main/shell/main.c
 * Evince's --page-index is one-based; main.c subtracts one before creating the
 * internal destination. --page-label would instead follow printed PDF labels.
 */
export async function tryOpenSystemPdfPage(pdf: string, page: number, options: SystemPdfOptions = {}): Promise<boolean> {
  if ((options.platform ?? process.platform) !== "linux" || !path.posix.isAbsolute(pdf)
    || path.posix.extname(pdf).toLowerCase() !== ".pdf" || pdf.includes("\0")
    || !Number.isSafeInteger(page) || page < 1 || page > 2147483647) return false;
  const runner = options.runner ?? systemRunner;
  let deadline: ReturnType<typeof setTimeout> | undefined;
  try {
    const id = (await Promise.race([
      runner.query("xdg-mime", ["query", "default", "application/pdf"], {
        encoding: "utf8", shell: false, timeout: QUERY_TIMEOUT_MS,
        killSignal: "SIGKILL", maxBuffer: 4096, windowsHide: true,
      }),
      new Promise<never>((_resolve, reject) => {
        deadline = setTimeout(() => reject(new Error("PDF association lookup timed out")), QUERY_TIMEOUT_MS);
      }),
    ])).trim();
    if (deadline) clearTimeout(deadline);
    let program: string;
    let args: string[];
    switch (id) {
      case "org.kde.okular.desktop":
      case "okularApplication_pdf.desktop":
        program = "okular";
        args = ["--page", String(page), pdf];
        break;
      case "org.gnome.Evince.desktop":
      case "evince.desktop":
        program = "evince";
        args = [`--page-index=${page}`, pdf];
        break;
      default:
        return false;
    }
    const command = await nativeDesktopCommand(id, program, options.desktopDirectories ?? desktopDirectories());
    if (!command) return false;
    await runner.launch(command, args);
    return true;
  } catch {
    return false;
  } finally {
    if (deadline) clearTimeout(deadline);
  }
}
