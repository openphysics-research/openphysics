/**
 * Capability model + readiness reducer for the Settings panel's master–detail
 * view. Kept free of `vscode` so it is unit-testable (the panels are excluded
 * from the test build because they depend on the editor API).
 */

export type FieldType = "bool" | "enum" | "number" | "text" | "string-list" | "assistant_orchestrator";

export interface FieldSpec {
  path: string;
  label: string;
  type: FieldType;
  options?: readonly string[];
  help?: string;
  /**
   * A `number` field whose empty value is a real setting — `null`, meaning "no
   * bound" — rather than "no entry". An ordinary number field skips the patch
   * when cleared, because `Number('')` is 0 and several knobs read 0 as no
   * limit; a nullable one writes `null` instead, and renders a stored `null` as
   * an empty box.
   */
  nullable?: boolean;
  /**
   * Optional subsection heading a run of consecutive fields renders under.
   * Presentation only: the config stays flat, and the grouping exists so a
   * related family of knobs reads as one thing in its group's row list.
   */
  section?: string;
}

export const OPERATING_MODES = ["auto", "binary", "script"] as const;

/** A capability's executable-source override. */
export interface CapabilityOverrideSpec {
  modePath: string; // operating_mode enum
  binaryPath: string; // *_path (binary mode)
  commandPath: string; // *_command list[str] (script mode)
  binaryLabel: string; // file-select label, e.g. "wolframscript binary"
}

/** The control a child row shows (Install-only): Install button, plain
 * availability badge, or nothing to offer. */
export type InstallControl = "none" | "install" | "absent";

/**
 * A composed child capability (sympy under python, …) shown as a nested row in the
 * parent's detail pane. `enablePath` is `capabilities.<id>.enabled`; `active` is the
 * derived availability (`state.<id>_active`). Populated at runtime from the parent's
 * `children` block in the capabilities report; the manifest does not hardcode children
 * (they are `.md`-authored, not runtime plugins). The two availability axes +
 * `installControl` drive the child-row control.
 */
export interface CapabilityChildSpec {
  id: string;
  label: string;
  enablePath: string;
  active: boolean;
  available: boolean;
  venvAvailable: boolean;
  installControl: InstallControl;
  /** Fire-and-notify Install job state: a running job renders the disabled
   * "Installing…" button (persisting across panel reopens); a failed one renders
   * the error note + a re-enabled Install. Null when idle. */
  installState: "running" | "failed" | null;
  installMessage: string;
  envProbeError: boolean;
  installable: boolean;
}

/**
 * Where a `git config --local` write for this project would land, mirroring
 * `capabilities.git.identity_write_scope`. A closed four-value taxonomy, kept
 * whole: every consumer that has reduced it to a boolean has picked a wrong
 * pair. `unknown` is the fail-closed answer — an unusable git, a root that is
 * not a repo, or a repo git could not classify — never a claim that the project
 * owns its config.
 */
export type IdentityWriteScope = "own" | "enclosing" | "shared" | "unknown";

export const IDENTITY_WRITE_SCOPES: readonly IdentityWriteScope[] =
  ["own", "enclosing", "shared", "unknown"];

/**
 * Git's committer-identity state, from the backend capabilities report. Every
 * field is null when git is unusable (absent, or the macOS developer-tools stub),
 * because the daemon cannot answer without running git — and running the stub
 * raises the install dialog.
 *
 * `inheritablePresent` decides whether "Use global" is offerable: true means the
 * host resolves an identity of its own, so the project can inherit it; false means
 * it cannot, so the toggle is blocked rather than allowed into a state where the
 * repo has no identity at all; null is unknown and blocks the same way.
 */
export interface CapabilityIdentitySpec {
  inheritablePresent: boolean | null;
  effectiveName: string | null;
  effectiveEmail: string | null;
  writeScope: IdentityWriteScope;
}

/**
 * A capability rendered as a master-list card + detail pane.
 * `override` is populated at runtime from the backend capabilities report — the
 * single source of truth for which capabilities are override-able and the config
 * keys backing each mode, so the manifest does not hardcode it.
 * `children` is populated the same way (the composed-capability rows), as is
 * `identity` (git only).
 * `fields` are the capability-specific knobs the detail pane shows, including
 * array-valued ones (`type: "string-list"`, the editable path/token list).
 */
/**
 * The project Python environment's rebuild affordance, carried by the Python
 * capability alone the way `identity` is carried by git alone.
 *
 * `rebuildable` is false where there is no environment to rebuild (or the
 * capability is off), which is also where Install is the right control instead.
 * The state pair is the rebuild's own, never Install's: a package install and
 * an environment rebuild are different operations and render in different
 * controls.
 */
export interface CapabilityEnvironmentSpec {
  rebuildable: boolean;
  rebuildState: "running" | "failed" | "done" | null;
  rebuildMessage: string;
}

export interface CapabilitySpec {
  id: string;
  label: string;
  blurb: string;
  enablePath: string;
  override?: CapabilityOverrideSpec;
  children?: CapabilityChildSpec[];
  identity?: CapabilityIdentitySpec;
  environment?: CapabilityEnvironmentSpec;
  fields: FieldSpec[];
}

export const CAPABILITIES: CapabilitySpec[] = [
  {
    id: "mathematica",
    label: "Mathematica",
    blurb: "Computer algebra via wolframscript — symbolic evaluation and TeX rendering.",
    enablePath: "capabilities.mathematica.enabled",
    fields: [
      {
        path: "capabilities.mathematica.timeout_seconds",
        label: "Timeout (s)",
        type: "number",
        nullable: true,
        help: "Seconds one call may run for. Empty means no bound.",
      },
      { path: "capabilities.mathematica.ram_limit_mb", label: "RAM limit (MB)", type: "number" },
      {
        path: "capabilities.mathematica.max_concurrent",
        label: "Max concurrent evaluations",
        type: "number",
        help: "Each evaluation runs its own kernel; further evaluations wait for a free slot.",
      },
      {
        path: "capabilities.mathematica.kernel_pool.enabled",
        label: "Warm kernel pool",
        type: "bool",
        help: "Start kernels before they are needed so an evaluation does not wait for one to launch. Each pooled kernel runs one evaluation and is then discarded.",
      },
      {
        path: "capabilities.mathematica.kernel_pool.always_on",
        label: "Keep kernels standing",
        type: "bool",
        help: "Start the kernels when a session opens and hold them however long it stays idle, so the first evaluation is warm too. Off: the pool starts behind the first evaluation and is discarded once the idle timeout passes.",
      },
      {
        path: "capabilities.mathematica.kernel_pool.count",
        label: "Warm kernels",
        type: "number",
        help: "How many kernels are kept waiting. Evaluations beyond this number in quick succession wait for a kernel to launch.",
      },
      {
        path: "capabilities.mathematica.kernel_pool.idle_timeout_seconds",
        label: "Idle timeout (s)",
        type: "number",
        help: "How long the pool is kept after the last evaluation. Once it passes the kernels exit and the next evaluation starts the pool again.",
      },
      {
        path: "capabilities.mathematica.kernel_pool.poll_hz",
        label: "Kernel checks per second",
        type: "number",
        help: "How often a waiting kernel checks for the evaluation handed to it, between 1 and 200. Higher hands work over sooner and costs one file check per kernel per tick.",
      },
      {
        path: "capabilities.mathematica.sandbox_enabled",
        label: "Sandbox",
        type: "bool",
        help: "Rebind process/file/network symbols so agent code cannot reach the host.",
      },
      {
        path: "capabilities.mathematica.trusted_library_dirs",
        label: "Trusted library dirs",
        type: "string-list",
      },
    ],
  },
  {
    id: "maple",
    label: "Maple",
    blurb: "Computer algebra via the Maple kernel (cmaple) — symbolic evaluation and TeX rendering.",
    enablePath: "capabilities.maple.enabled",
    fields: [
      {
        path: "capabilities.maple.timeout_seconds",
        label: "Timeout (s)",
        type: "number",
        nullable: true,
        help: "Seconds one call may run for. Empty means no bound.",
      },
      { path: "capabilities.maple.ram_limit_mb", label: "RAM limit (MB)", type: "number" },
      {
        path: "capabilities.maple.max_concurrent",
        label: "Max concurrent evaluations",
        type: "number",
        help: "Each evaluation runs its own kernel; further evaluations wait for a free slot.",
      },
      {
        path: "capabilities.maple.kernel_pool.enabled",
        label: "Warm kernel pool",
        type: "bool",
        help: "Start kernels before they are needed so an evaluation does not wait for one to launch. Each pooled kernel runs one evaluation and is then discarded. Script runs always start their own kernel.",
      },
      {
        path: "capabilities.maple.kernel_pool.always_on",
        label: "Keep kernels standing",
        type: "bool",
        help: "Start the kernels when a session opens and hold them however long it stays idle, so the first evaluation is warm too. Off: the pool starts behind the first evaluation and is discarded once the idle timeout passes.",
      },
      {
        path: "capabilities.maple.kernel_pool.count",
        label: "Warm kernels",
        type: "number",
        help: "How many kernels are kept waiting. Evaluations beyond this number in quick succession wait for a kernel to launch.",
      },
      {
        path: "capabilities.maple.kernel_pool.idle_timeout_seconds",
        label: "Idle timeout (s)",
        type: "number",
        help: "How long the pool is kept after the last evaluation. Once it passes the kernels exit and the next evaluation starts the pool again.",
      },
      {
        path: "capabilities.maple.sandbox_enabled",
        label: "Sandbox",
        type: "bool",
        help: "Run the kernel in secure mode (-z -s) so agent code cannot reach the host.",
      },
      {
        path: "capabilities.maple.trusted_library_dirs",
        label: "Trusted library dirs",
        type: "string-list",
      },
    ],
  },
  {
    id: "latex",
    label: "LaTeX",
    blurb: "LaTeX compilation for rendering and document export.",
    enablePath: "capabilities.latex.enabled",
    fields: [],
  },
  {
    id: "python",
    label: "Python",
    blurb: "A Python interpreter for agent-run scripts.",
    enablePath: "capabilities.python.enabled",
    fields: [],
  },
  {
    id: "julia",
    label: "Julia",
    blurb: "A Julia interpreter for agent-run scripts.",
    enablePath: "capabilities.julia.enabled",
    fields: [],
  },
  {
    id: "git",
    label: "Git",
    blurb: "Version-control operations on the project repository.",
    enablePath: "capabilities.git.enabled",
    // Declared here — not only rendered by `gitIdentityHtml` — because the panel
    // resolves a control's type through `fieldByPath` over this list before it
    // will post a patch. A row rendered outside it looks editable and writes
    // nothing. `gitIdentityHtml` owns only what is git-specific: which rows are
    // offerable, and which are inert while the flag is in force.
    fields: [
      {
        path: "capabilities.git.use_global_identity",
        label: "Use global git identity",
        type: "bool",
        help: "Commit as the name and email configured on this machine. Off: use the project-specific values below.",
      },
      { path: "capabilities.git.user_name", label: "Committer name", type: "text" },
      { path: "capabilities.git.user_email", label: "Committer email", type: "text" },
    ],
  },
  {
    id: "literature",
    label: "Literature",
    blurb: "Literature search and citation lookup (arXiv, INSPIRE, Scholar).",
    enablePath: "capabilities.literature.enabled",
    fields: [
      {
        path: "capabilities.literature.default_build_policy",
        label: "New registrations",
        type: "enum",
        options: ["buildable", "do_not_build"],
        help: "Whether newly registered papers may be built upon directly ('buildable') or must be independently re-derived before anything rests on them ('do_not_build'). Set per paper afterwards via lit.update_paper.",
      },
    ],
  },
];

/**
 * Build the per-capability override specs from the backend capabilities report —
 * the single source of truth for which capabilities are override-able and the
 * config keys backing each mode. The Settings panel merges these
 * into the capability list, so the manifest never hardcodes which capabilities can
 * be routed; a capability gains the operating-mode control purely by declaring an
 * override on its backend `CapabilityDefinition`. The `operating_mode` key is
 * implicit (always `capabilities.<id>.operating_mode`).
 */
export function overridesFromReport(report: unknown): { [id: string]: CapabilityOverrideSpec } {
  const out: { [id: string]: CapabilityOverrideSpec } = {};
  const list = Array.isArray(report) ? report : [];
  for (const entry of list) {
    const id = entry && (entry as any).capability_id;
    const desc = entry && (entry as any).definition && (entry as any).definition.override;
    if (typeof id === "string" && desc && typeof desc.path_key === "string" && typeof desc.command_key === "string") {
      out[id] = {
        modePath: `capabilities.${id}.operating_mode`,
        binaryPath: `capabilities.${id}.${desc.path_key}`,
        commandPath: `capabilities.${id}.${desc.command_key}`,
        binaryLabel: String(desc.binary_label || "binary"),
      };
    }
  }
  return out;
}

/**
 * Build the per-parent composed-child specs from the capabilities report — the
 * single source of truth for which children each parent composes and their
 * availability (`.md`-authored children have no manifest entry). The Settings panel
 * merges these into the capability list, rendering per child the control
 * (Install button or availability badge) keyed off the two availability axes.
 */
export function childrenFromReport(report: unknown): { [id: string]: CapabilityChildSpec[] } {
  const out: { [id: string]: CapabilityChildSpec[] } = {};
  const list = Array.isArray(report) ? report : [];
  const controls: InstallControl[] = ["none", "install", "absent"];
  for (const entry of list) {
    const parentId = entry && (entry as any).capability_id;
    const children = entry && (entry as any).children;
    if (typeof parentId !== "string" || !Array.isArray(children) || children.length === 0) {
      continue;
    }
    const specs: CapabilityChildSpec[] = [];
    for (const child of children) {
      const c = child as any;
      const id = c && c.id;
      if (typeof id !== "string") {
        continue;
      }
      const control = controls.indexOf(c.install_control) >= 0
        ? (c.install_control as InstallControl)
        : "absent";
      specs.push({
        id,
        label: String(c.display_name || id),
        enablePath: `capabilities.${id}.enabled`,
        active: Boolean(c.active),
        available: Boolean(c.available),
        venvAvailable: Boolean(c.venv_available),
        installControl: control,
        installState:
          c.install_state === "running" || c.install_state === "failed"
            ? c.install_state
            : null,
        installMessage: typeof c.install_message === "string" ? c.install_message : "",
        envProbeError: Boolean(c.env_probe_error),
        installable: Boolean(c.installable),
      });
    }
    if (specs.length) {
      out[parentId] = specs;
    }
  }
  return out;
}

/**
 * Pull the per-capability identity block out of the capabilities report. Only git
 * carries one; every other capability yields nothing, so the Settings panel renders
 * identity rows for git alone without the manifest naming it.
 */
export function identityFromReport(report: unknown): { [id: string]: CapabilityIdentitySpec } {
  const out: { [id: string]: CapabilityIdentitySpec } = {};
  const list = Array.isArray(report) ? report : [];
  for (const entry of list) {
    const id = entry && (entry as any).capability_id;
    const identity = entry && (entry as any).identity;
    if (typeof id !== "string" || !identity || typeof identity !== "object") {
      continue;
    }
    const present = (identity as any).inheritable_present;
    const scope = (identity as any).write_scope;
    out[id] = {
      // Tri-state: only a literal boolean is an answer; anything else is unknown.
      inheritablePresent: typeof present === "boolean" ? present : null,
      // A value outside the taxonomy is not an answer, so it takes the
      // fail-closed member rather than riding through as an unrecognized string.
      writeScope: IDENTITY_WRITE_SCOPES.indexOf(scope) >= 0
        ? (scope as IdentityWriteScope)
        : "unknown",
      effectiveName:
        typeof (identity as any).effective_name === "string"
          ? (identity as any).effective_name
          : null,
      effectiveEmail:
        typeof (identity as any).effective_email === "string"
          ? (identity as any).effective_email
          : null,
    };
  }
  return out;
}

const REBUILD_STATES = ["running", "failed", "done"];

/**
 * Pull the per-capability project-environment block out of the capabilities
 * report. Only Python carries one, so the Settings panel renders the Rebuild
 * environment control for Python alone without the manifest naming it.
 */
export function environmentFromReport(report: unknown): { [id: string]: CapabilityEnvironmentSpec } {
  const out: { [id: string]: CapabilityEnvironmentSpec } = {};
  const list = Array.isArray(report) ? report : [];
  for (const entry of list) {
    const id = entry && (entry as any).capability_id;
    const environment = entry && (entry as any).environment;
    if (typeof id !== "string" || !environment || typeof environment !== "object") {
      continue;
    }
    const state = (environment as any).rebuild_state;
    out[id] = {
      rebuildable: Boolean((environment as any).rebuildable),
      rebuildState: REBUILD_STATES.indexOf(state) >= 0
        ? (state as "running" | "failed" | "done")
        : null,
      rebuildMessage:
        typeof (environment as any).rebuild_message === "string"
          ? (environment as any).rebuild_message
          : "",
    };
  }
  return out;
}

export interface CapabilityAvailability {
  [capabilityId: string]: { available: boolean; message: string; notes: string[] };
}

/**
 * Reduce the readiness envelope to a per-capability host-availability map: a
 * capability is unavailable when one of its non-`disabled` readiness checks is
 * `blocking` (e.g. the executable is not on PATH); the executable check's message
 * is the headline (it names the recovery — set a path or command). `warning`
 * checks (sandbox delegated to a command, operating-mode degraded) collect as
 * `notes` for the detail header. `_disabled` checks reflect the config toggle
 * rather than the host, so they are skipped. Check ids follow the
 * `capability_<id>_<kind>` convention (e.g. `capability_julia_executable`).
 */
export function capabilityAvailability(readiness: any): CapabilityAvailability {
  const map: CapabilityAvailability = {};
  const checks = readiness && Array.isArray(readiness.checks) ? readiness.checks : [];
  const ensure = (id: string) => {
    if (!map[id]) {
      map[id] = { available: true, message: "", notes: [] };
    }
    return map[id];
  };
  for (const check of checks) {
    // The id segment is a bare capability id — lowercase alphanumeric by the
    // `capability_<id>_<kind>` convention (an underscore-bearing id would make the
    // split ambiguous, so the convention forbids it).
    const match = /^capability_([a-z][a-z0-9]*)_(.+)$/.exec(String((check && check.id) || ""));
    if (!match || match[2] === "disabled") {
      continue;
    }
    const entry = ensure(match[1]);
    if (check.status === "blocking") {
      entry.available = false;
      if (match[2] === "executable" || !entry.message) {
        entry.message = String(check.message || `${match[1]} is not available on this host`);
      }
    } else if (check.status === "warning" && check.message) {
      entry.notes.push(String(check.message));
    }
  }
  return map;
}
