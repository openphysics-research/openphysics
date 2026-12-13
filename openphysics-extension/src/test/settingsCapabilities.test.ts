import test from "node:test";
import assert from "node:assert/strict";
import {
  capabilityAvailability,
  CAPABILITIES,
  childrenFromReport,
  identityFromReport,
  IDENTITY_WRITE_SCOPES,
  overridesFromReport,
} from "../settingsCapabilities";
import { BackendClient } from "../backendClient";

// The capability model + readiness reducer behind the Settings master–detail
// view: the reducer, the model, and the file-select's client round-trip. The
// rendered rows are driven through the DOM harness in settingsPanelRows.test.ts.

test("capabilityAvailability marks a blocking executable unavailable with its recovery message", () => {
  const map = capabilityAvailability({
    checks: [
      {
        id: "capability_maple_executable",
        status: "blocking",
        message: "Set a binary path or routing command in Settings → Capabilities, or install Maple.",
      },
    ],
  });
  assert.equal(map.maple.available, false);
  assert.match(map.maple.message, /Set a binary path or routing command/);
});

test("capabilityAvailability matches digit-bearing capability ids", () => {
  const map = capabilityAvailability({
    checks: [
      { id: "capability_python3_executable", status: "blocking", message: "no python3" },
    ],
  });
  assert.equal(map.python3.available, false);
});

test("capabilityAvailability prefers the executable check message over other blocking checks", () => {
  const map = capabilityAvailability({
    checks: [
      { id: "capability_maple_libraries", status: "blocking", message: "no libraries" },
      { id: "capability_maple_executable", status: "blocking", message: "set a path" },
    ],
  });
  assert.equal(map.maple.available, false);
  assert.equal(map.maple.message, "set a path");
});

test("capabilityAvailability collects warnings as notes and stays available", () => {
  const map = capabilityAvailability({
    checks: [
      { id: "capability_maple_executable", status: "ready", message: "" },
      {
        id: "capability_maple_sandbox",
        status: "warning",
        message: "Sandbox flags are passed to the custom command, but enforcement is delegated to it.",
      },
    ],
  });
  assert.equal(map.maple.available, true);
  assert.deepEqual(map.maple.notes, [
    "Sandbox flags are passed to the custom command, but enforcement is delegated to it.",
  ]);
});

test("capabilityAvailability skips the _disabled check (config toggle, not host)", () => {
  const map = capabilityAvailability({
    checks: [{ id: "capability_maple_disabled", status: "blocking", message: "off" }],
  });
  assert.equal(map.maple, undefined);
});

test("CAPABILITIES does not hardcode override — it is backend-driven", () => {
  // Which capabilities are override-able (and their config keys) is the backend's
  // to declare; the static manifest must not duplicate it (overridesFromReport
  // builds the specs at runtime), so the two cannot drift.
  for (const cap of CAPABILITIES) {
    assert.equal(cap.override, undefined, `${cap.id} should not hardcode an override`);
  }
});

test("both CAS capabilities declare the kernel-concurrency ceiling as a number field", () => {
  // max_concurrent is a per-capability config knob on Mathematica and Maple alike;
  // the detail pane reaches it through the generic number control, so each must
  // declare it or the knob is only settable by hand-editing config.json.
  for (const id of ["mathematica", "maple"]) {
    const cap = CAPABILITIES.filter((c) => c.id === id)[0];
    const field = cap.fields.filter((f) => f.path === `capabilities.${id}.max_concurrent`)[0];
    assert.ok(field, `${id} should declare a max_concurrent field`);
    assert.equal(field.type, "number");
  }
});

test("overridesFromReport builds override specs from the backend capability report", () => {
  const map = overridesFromReport([
    {
      capability_id: "mathematica",
      definition: {
        override: {
          path_key: "wolframscript_path",
          command_key: "wolframscript_command",
          binary_label: "wolframscript binary",
        },
      },
    },
    {
      capability_id: "maple",
      definition: {
        override: { path_key: "maple_path", command_key: "maple_command", binary_label: "cmaple binary" },
      },
    },
    // A capability that declares no override yields no entry.
    { capability_id: "git", definition: { override: null } },
  ]);
  assert.equal(map.mathematica.modePath, "capabilities.mathematica.operating_mode");
  assert.equal(map.mathematica.binaryPath, "capabilities.mathematica.wolframscript_path");
  assert.equal(map.mathematica.commandPath, "capabilities.mathematica.wolframscript_command");
  assert.equal(map.mathematica.binaryLabel, "wolframscript binary");
  assert.equal(map.maple.commandPath, "capabilities.maple.maple_command");
  assert.equal(map.git, undefined);
});

test("overridesFromReport tolerates a missing or malformed report", () => {
  assert.deepEqual(overridesFromReport(null), {});
  assert.deepEqual(overridesFromReport(undefined), {});
  assert.deepEqual(overridesFromReport("nope"), {});
  // An override entry missing its keys is skipped, not half-built.
  assert.deepEqual(overridesFromReport([{ capability_id: "x", definition: { override: { path_key: "p" } } }]), {});
});

test("CAPABILITIES does not hardcode children — they are backend-driven (P4)", () => {
  // Composed children are `.md`-authored (no runtime plugin), so the static manifest
  // must not list them; childrenFromReport builds the specs from the report.
  for (const cap of CAPABILITIES) {
    assert.equal(cap.children, undefined, `${cap.id} should not hardcode children`);
  }
});

test("childrenFromReport builds child specs from the parent's children block", () => {
  const map = childrenFromReport([
    {
      capability_id: "python",
      children: [
        {
          id: "sympy", display_name: "SymPy", enabled: true, active: true,
          available: false, venv_available: true,
          install_control: "none", env_probe_error: false, installable: true,
        },
        {
          id: "mpmath", display_name: "mpmath", enabled: true, active: false,
          available: false, venv_available: false,
          install_control: "install", install_state: "failed",
          install_message: "Install failed (exit 1): boom",
          env_probe_error: false, installable: true,
        },
      ],
    },
    {
      capability_id: "julia",
      children: [{
        id: "symbolics", display_name: "Symbolics.jl", enabled: true, active: false,
        available: false, venv_available: false,
        install_control: "install", env_probe_error: false, installable: true,
      }],
    },
    // A parent with no children yields no entry.
    { capability_id: "git", children: [] },
    { capability_id: "latex" },
  ]);
  assert.equal(map.python.length, 2);
  assert.equal(map.python[0].id, "sympy");
  assert.equal(map.python[0].label, "SymPy");
  assert.equal(map.python[0].enablePath, "capabilities.sympy.enabled");
  // The two availability axes + installControl drive the child-row control.
  assert.equal(map.python[0].active, true);
  assert.equal(map.python[0].venvAvailable, true);
  assert.equal(map.python[0].installControl, "none");
  // Idle rows carry no job state; a failed job carries state + message.
  assert.equal(map.python[0].installState, null);
  assert.equal(map.python[1].installControl, "install");
  assert.equal(map.python[1].installable, true);
  assert.equal(map.python[1].installState, "failed");
  assert.equal(map.python[1].installMessage, "Install failed (exit 1): boom");
  assert.equal(map.julia[0].id, "symbolics");
  assert.equal(map.julia[0].installControl, "install");
  assert.equal(map.git, undefined);
  assert.equal(map.latex, undefined);
});

test("childrenFromReport falls back to 'absent' for an unknown control", () => {
  const map = childrenFromReport([
    { capability_id: "python", children: [{ id: "sympy", install_control: "bogus" }] },
  ]);
  assert.equal(map.python[0].installControl, "absent");
});

test("childrenFromReport tolerates a missing or malformed report", () => {
  assert.deepEqual(childrenFromReport(null), {});
  assert.deepEqual(childrenFromReport(undefined), {});
  assert.deepEqual(childrenFromReport("nope"), {});
  // A child entry missing its id is skipped, not half-built.
  assert.deepEqual(childrenFromReport([{ capability_id: "p", children: [{ display_name: "X" }] }]), {});
});

test("BackendClient.validateExecutable posts the picked path to the daemon", async () => {
  const calls: Array<{ url: string; body: any }> = [];
  const client = new BackendClient("http://openphysics.test", {
    fetchImpl: async (url, init) => {
      calls.push({ url: String(url), body: init?.body ? JSON.parse(String(init.body)) : null });
      return new Response(
        JSON.stringify({ ok: true, path: "/usr/local/bin/route", reason: null }),
        { status: 200 }
      );
    },
  });

  const verdict = await client.validateExecutable("/usr/local/bin/route");

  assert.equal(new URL(calls[0].url).pathname, "/capabilities/validate-executable");
  assert.deepEqual(calls[0].body, { path: "/usr/local/bin/route" });
  assert.equal(verdict.ok, true);
  assert.equal(verdict.path, "/usr/local/bin/route");
});

test("BackendClient.installCapability posts the capability id to the daemon", async () => {
  const calls: Array<{ url: string; body: any }> = [];
  const client = new BackendClient("http://openphysics.test", {
    fetchImpl: async (url, init) => {
      calls.push({ url: String(url), body: init?.body ? JSON.parse(String(init.body)) : null });
      // Fire-and-notify: ok means the install *started*.
      return new Response(
        JSON.stringify({ ok: true, started: true, message: "Installing sympy…" }),
        { status: 200 }
      );
    },
  });

  const result = await client.installCapability("sympy");

  assert.equal(new URL(calls[0].url).pathname, "/capabilities/install");
  assert.deepEqual(calls[0].body, { capability_id: "sympy" });
  assert.equal(result.ok, true);
  assert.equal(result.started, true);
});

test("identityFromReport reads git's identity block and leaves other capabilities alone", () => {
  const map = identityFromReport([
    {
      capability_id: "git",
      identity: {
        inheritable_present: true,
        effective_name: "Jane Physicist",
        effective_email: "jane@example.com",
        write_scope: "own",
      },
    },
    { capability_id: "latex" },
  ]);
  assert.deepEqual(map.git, {
    inheritablePresent: true,
    effectiveName: "Jane Physicist",
    effectiveEmail: "jane@example.com",
    writeScope: "own",
  });
  assert.equal(map.latex, undefined);
});

test("identityFromReport carries every write scope through and fails closed on anything else", () => {
  // The four values warrant different treatment in the panel, so none of them may
  // collapse into another on the way in.
  for (const scope of IDENTITY_WRITE_SCOPES) {
    const map = identityFromReport([
      { capability_id: "git", identity: { inheritable_present: true, write_scope: scope } },
    ]);
    assert.equal(map.git.writeScope, scope);
  }
  // A missing or unrecognized scope is not an answer. It takes the fail-closed
  // member rather than riding through as a string no consumer handles — the
  // panel matches the four explicitly and treats a fifth as a bug.
  for (const bogus of [undefined, null, "", "worktree", 3]) {
    const map = identityFromReport([
      { capability_id: "git", identity: { inheritable_present: true, write_scope: bogus } },
    ]);
    assert.equal(map.git.writeScope, "unknown");
  }
});

test("identityFromReport keeps the unknown host answer distinct from a confident no", () => {
  // Null means "we could not ask" (git absent, or the macOS developer-tools stub,
  // which raises the install dialog if run). The panel blocks the toggle for both
  // null and false, but they are different facts and must not collapse: false is a
  // host with no identity, null is a host we did not probe.
  const unknown = identityFromReport([
    { capability_id: "git", identity: { inheritable_present: null, effective_name: null, effective_email: null } },
  ]);
  assert.equal(unknown.git.inheritablePresent, null);

  const absent = identityFromReport([
    { capability_id: "git", identity: { inheritable_present: false, effective_name: "OpenPhysics", effective_email: "openphysics@localhost" } },
  ]);
  assert.equal(absent.git.inheritablePresent, false);
  assert.equal(absent.git.effectiveName, "OpenPhysics");
});

test("CAPABILITIES does not hardcode a git identity block", () => {
  // Same discipline as override/children: the backend report is the source of
  // truth, so the manifest carries no identity state.
  for (const cap of CAPABILITIES) {
    assert.equal(cap.identity, undefined, `${cap.id} should not hardcode identity`);
  }
});

test("git identity fields are resolvable by the panel's field lookup", () => {
  // The panel resolves a control's type through fieldByPath — GROUPS, then
  // capSearchFields(cap) = enablePath + override.modePath + cap.fields — before it
  // will post a patch, and silently drops the change when that lookup misses. A row
  // rendered outside the manifest therefore looks editable and writes nothing, so
  // these three must be declared even though gitIdentityHtml renders them.
  const git = CAPABILITIES.filter((c) => c.id === "git")[0];
  const capSearchPaths = (cap: typeof git) =>
    [cap.enablePath]
      .concat(cap.override ? [cap.override.modePath] : [])
      .concat((cap.fields || []).map((f) => f.path));

  for (const path of [
    "capabilities.git.use_global_identity",
    "capabilities.git.user_name",
    "capabilities.git.user_email",
  ]) {
    const resolvable = CAPABILITIES.some((c) => capSearchPaths(c).indexOf(path) >= 0);
    assert.ok(resolvable, `${path} must be resolvable by fieldByPath or its control is dead`);
  }
  // readValue branches on type: 'bool' reads .checked, anything else reads .value.
  const byPath = (p: string) => (git.fields || []).filter((f) => f.path === p)[0];
  assert.equal(byPath("capabilities.git.use_global_identity").type, "bool");
  assert.equal(byPath("capabilities.git.user_name").type, "text");
  assert.equal(byPath("capabilities.git.user_email").type, "text");
});
