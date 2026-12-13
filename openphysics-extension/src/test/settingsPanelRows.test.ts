// The DOM harness installs the vscode double; import it before anything
// editor-coupled.
import { hostResult, openCapability, openSettingsDom, proposalFrame } from "./settingsPanelDom";
import { mathSources } from "./katexStub";

import assert from "node:assert/strict";
import test from "node:test";

/**
 * Rendered-row behavior of the Settings panel: what the row renderers put in
 * the DOM, and what `bindRows` posts back when a user drives it.
 *
 * The regression this file exists for: git identity controls once rendered
 * outside the field registry, so `bindRows` bound them and `fieldByPath`
 * dropped every edit — three controls that looked live and did nothing, caught
 * by no test. Every "posts a patch" assertion below is that check.
 */

const resolved = {
  effective: {
    provider: "codex",
    workflow: { max_rounds: 3 },
    capabilities: {
      git: {
        enabled: true,
        use_global_identity: false,
        user_name: "Ada",
        user_email: "ada@example.test",
      },
    },
  },
  layers: {
    default: { workflow: { max_rounds: 2 } },
    user: {},
    project: { workflow: { max_rounds: 3 } },
  },
  provenance: { "workflow.max_rounds": "project" },
};

/** A git identity block, defaulting to the ordinary own-config topology. */
function identity(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    git: {
      inheritablePresent: true,
      effectiveName: "Ada",
      effectiveEmail: "ada@example.test",
      writeScope: "own",
      ...overrides,
    },
  };
}

/** `resolved`, with `use_global_identity` forced to a given value. */
function withGlobalIdentity(useGlobal: boolean) {
  return {
    ...resolved,
    effective: {
      ...resolved.effective,
      capabilities: {
        git: { ...resolved.effective.capabilities.git, use_global_identity: useGlobal },
      },
    },
  };
}

async function gitDetail(identityOverrides: Record<string, unknown> = {}, settings = resolved) {
  const view = await openSettingsDom({
    resolved: settings,
    hostFrame: hostResult({ identity: identity(identityOverrides) }),
  });
  openCapability(view, "git");
  return view;
}

test("a generic row renders its control, badge and reset, and an edit posts a project patch", async () => {
  const view = await openSettingsDom({ resolved });
  view.click('[data-group="workflow"]');
  const row = view.need('[data-path="workflow.max_rounds"]');
  assert.ok(row.querySelector('[data-field="workflow.max_rounds"]'));
  assert.match(row.textContent!, /·project/);
  assert.equal(row.querySelector("[data-reset]")!.hasAttribute("hidden"), false);

  view.edit('[data-field="workflow.max_rounds"]', "7");
  assert.deepEqual(view.postedOf("patch").at(-1), {
    type: "patch",
    path: "workflow.max_rounds",
    value: 7,
    scope: "project",
  });
  view.close();
});

test("a typed 0 in the round budget's row posts 0", async () => {
  const view = await openSettingsDom({ resolved });
  view.click('[data-group="workflow"]');

  view.edit('[data-field="workflow.max_rounds"]', "0");
  assert.deepEqual(view.postedOf("patch").at(-1), {
    type: "patch",
    path: "workflow.max_rounds",
    value: 0,
    scope: "project",
  });
  view.close();
});

test("the layer stack expands and each editable layer posts a patch at its own scope", async () => {
  const view = await openSettingsDom({ resolved });
  view.click('[data-group="workflow"]');
  assert.equal(view.query('[data-path="workflow.max_rounds"] .stack'), null);

  view.click('[data-path="workflow.max_rounds"] [data-expand]');
  const stack = view.need('[data-path="workflow.max_rounds"] .stack');
  // default is read-only; user and project are editable.
  assert.equal(stack.querySelectorAll("[data-layer]").length, 2);
  assert.ok(stack.querySelector('[data-layer="user"]'));
  assert.ok(stack.querySelector('[data-layer="project"]'));

  view.edit('[data-layer="user"][data-lpath="workflow.max_rounds"]', "9");
  assert.deepEqual(view.postedOf("patch").at(-1), {
    type: "patch",
    path: "workflow.max_rounds",
    value: 9,
    scope: "user",
  });
  view.close();
});

test("git identity rows are bound to the field registry and each control posts its own patch", async () => {
  // The dead-controls regression: all three controls must reach fieldByPath.
  const view = await gitDetail();
  view.edit('[data-field="capabilities.git.user_name"]', "Grace");
  view.edit('[data-field="capabilities.git.user_email"]', "grace@example.test");
  view.edit('[data-field="capabilities.git.use_global_identity"]', true);

  assert.deepEqual(view.postedOf("patch").map((message) => message.path), [
    "capabilities.git.user_name",
    "capabilities.git.user_email",
    "capabilities.git.use_global_identity",
  ]);
  assert.equal(view.postedOf("patch")[0].value, "Grace");
  assert.equal(view.postedOf("patch")[2].value, true);
  view.close();
});

test("a capability card opens its detail pane and the breadcrumb returns to the list", async () => {
  const view = await openSettingsDom({
    resolved,
    hostFrame: hostResult({ identity: identity() }),
  });
  view.click('[data-group="capabilities"]');
  assert.ok(view.query('[data-cap="git"]'));
  view.click('[data-cap="git"]');
  assert.match(view.rows().textContent!, /Committer identity/);
  view.click("[data-bc]");
  assert.ok(view.query('[data-cap="git"]'));
  view.close();
});

test("an inert identity row disables every one of its inputs, layer stack included", async () => {
  // `use_global_identity` on with a host identity to inherit: the name/email
  // values are remembered, not applied, so their rows render inert. Disabling
  // only the first input left the expanded layer inputs live, and a value typed
  // there posted a patch from a row presenting as disabled.
  const view = await gitDetail({}, withGlobalIdentity(true));
  const row = view.need('[data-path="capabilities.git.user_name"]');
  assert.match(row.className, /unavailable/);
  view.click('[data-path="capabilities.git.user_name"] [data-expand]');

  const inputs = Array.from(
    view.need('[data-path="capabilities.git.user_name"]').querySelectorAll("input"),
  );
  assert.equal(inputs.length, 3, "control input plus the user and project layer inputs");
  for (const input of inputs) {
    assert.equal((input as HTMLInputElement).disabled, true);
  }

  // The layer input the bug left writable is the one that matters: it is bound
  // by data-layer and posts at its own scope, so a live one writes a patch from
  // a row presenting as disabled.
  assert.equal(view.disabled('[data-layer="user"][data-lpath="capabilities.git.user_name"]'), true);
  assert.equal(view.disabled('[data-layer="project"][data-lpath="capabilities.git.user_name"]'), true);
  // Both clear paths go off with them — they write the same path.
  assert.equal(view.disabled('[data-path="capabilities.git.user_name"] [data-reset]'), true);
  assert.equal(view.disabled('[data-path="capabilities.git.user_name"] [data-clear="user"]'), true);
  assert.equal(view.disabled('[data-field="capabilities.git.user_email"]'), true);
  view.close();
});

test("the global-identity toggle goes inert while the host report is not current, without greying", async () => {
  const view = await openSettingsDom({
    resolved,
    hostFrame: {
      type: "host-loading",
      hostCurrent: false,
      hostLoading: true,
      hostStale: true,
      identity: identity(),
    },
  });
  openCapability(view, "git");
  assert.equal(view.disabled('[data-field="capabilities.git.use_global_identity"]'), true);
  // Inert only while a current host result is pending: transient, so the row
  // keeps its ordinary styling rather than reading as unavailable.
  assert.doesNotMatch(
    view.need('[data-path="capabilities.git.use_global_identity"]').className,
    /unavailable/,
  );
  view.close();
});

test("an editable identity row keeps every input live", async () => {
  // The inert threading must not disable rows that are genuinely editable.
  const view = await gitDetail();
  view.click('[data-path="capabilities.git.user_name"] [data-expand]');
  const inputs = Array.from(
    view.need('[data-path="capabilities.git.user_name"]').querySelectorAll("input"),
  );
  assert.equal(inputs.length, 3);
  for (const input of inputs) {
    assert.equal((input as HTMLInputElement).disabled, false);
  }
  view.edit('[data-layer="user"][data-lpath="capabilities.git.user_name"]', "Grace");
  assert.deepEqual(view.postedOf("patch").at(-1), {
    type: "patch",
    path: "capabilities.git.user_name",
    value: "Grace",
    scope: "user",
  });
  view.close();
});

test("every cascade layer is named on the row it applies to, and the stack shows which one", async () => {
  // Per-leaf provenance: a user must be able to tell an inherited default from a
  // value set here, and see which layer a reset falls back to.
  const cascade = {
    effective: { workflow: { max_rounds: 3, auto_target: true, labels_locked: false } },
    layers: {
      default: { workflow: { max_rounds: 2, auto_target: false, labels_locked: false } },
      user: { workflow: { auto_target: true } },
      project: { workflow: { max_rounds: 3 } },
    },
    provenance: {
      "workflow.max_rounds": "project",
      "workflow.auto_target": "user",
      "workflow.labels_locked": "default",
    },
  };
  const view = await openSettingsDom({ resolved: cascade });
  view.click('[data-group="workflow"]');
  const badge = (path: string) =>
    view.need(`[data-path="${path}"] .badge`).textContent;
  assert.equal(badge("workflow.max_rounds"), "·project");
  assert.equal(badge("workflow.labels_locked"), "·default");

  // Only a project override offers the reset, since that is the only layer this
  // row's ⟲ clears.
  assert.equal(view.need('[data-path="workflow.max_rounds"] [data-reset]').hasAttribute("hidden"), false);
  view.click('[data-group="automation"]');
  assert.equal(badge("workflow.auto_target"), "·user");
  assert.equal(view.need('[data-path="workflow.auto_target"] [data-reset]').hasAttribute("hidden"), true);

  // The stack names the applied layer, so the fallback a reset lands on is visible.
  view.click('[data-path="workflow.auto_target"] [data-expand]');
  const applied = view.need('[data-path="workflow.auto_target"] .layer.applied');
  assert.match(applied.textContent!, /user/);
  assert.match(applied.textContent!, /applied/);
  view.close();
});

test("a linked worktree explains the refusal and still leaves the fields editable", async () => {
  const view = await gitDetail({ writeScope: "shared" }, withGlobalIdentity(false));
  assert.match(view.rows().textContent!, /linked worktree; its git identity is shared with the main worktree/);
  // Durable config that takes effect if the project later moves out of the
  // worktree, so the refusal is explained rather than enforced by disabling.
  assert.equal(view.disabled('[data-field="capabilities.git.user_name"]'), false);
  assert.equal(view.disabled('[data-field="capabilities.git.user_email"]'), false);
  view.close();
});

test("an enclosing checkout names whose config a typed value would reach", async () => {
  const view = await gitDetail({ writeScope: "enclosing" }, withGlobalIdentity(false));
  assert.match(view.rows().textContent!, /sits inside another git repository/);
  view.close();
});

test("the enclosing note is withheld while the global identity is in force", async () => {
  // With the effective mode inheriting, nothing is written here at all — the
  // note would claim a write that is not happening.
  const view = await gitDetail({ writeScope: "enclosing" }, withGlobalIdentity(true));
  assert.doesNotMatch(view.rows().textContent!, /sits inside another git repository/);
  view.close();
});

test("the enclosing note follows the effective mode, not the raw flag", async () => {
  // The flag stands true on a host with nothing to inherit; the panel withholds
  // the toggle there, and the project values are what actually get written — so
  // the note is owed.
  const view = await gitDetail(
    { writeScope: "enclosing", inheritablePresent: false },
    withGlobalIdentity(true),
  );
  assert.match(view.rows().textContent!, /sits inside another git repository/);
  view.close();
});

test("an own-config project gets no scope note", async () => {
  const view = await gitDetail({ writeScope: "own" }, withGlobalIdentity(false));
  assert.doesNotMatch(view.rows().textContent!, /linked worktree|sits inside another git repository|could not determine where/);
  view.close();
});

test("an unclassifiable repository is named, but an unusable git is left to the infobox", async () => {
  // git ran and could not classify the repo: nothing else in the UI says
  // anything, and that silence is the bug C106 closes.
  const unclassified = await gitDetail(
    { writeScope: "unknown", inheritablePresent: false },
    withGlobalIdentity(false),
  );
  assert.match(unclassified.rows().textContent!, /could not determine where this project.s git identity would be written/);
  unclassified.close();

  // git could not run at all: the capability infobox already says so, and a
  // second notice would only repeat it.
  const noGit = await gitDetail(
    { writeScope: "unknown", inheritablePresent: null },
    withGlobalIdentity(false),
  );
  assert.doesNotMatch(noGit.rows().textContent!, /could not determine where/);
  noGit.close();
});

test("a write scope outside the taxonomy is reported and falls closed, not absorbed", async () => {
  // A frame that never came through identityFromReport — a fifth value added
  // upstream would look like this at the consumer. The panel must keep
  // rendering (blanking Settings over an unrecognized string is the worse
  // failure) while saying so, rather than treating it as one of the four.
  const view = await gitDetail(
    { writeScope: "submodule", inheritablePresent: false },
    withGlobalIdentity(false),
  );
  assert.ok(view.query('[data-field="capabilities.git.user_name"]'), "the panel still renders");
  assert.equal(view.postedOf("client-defect").length, 1);
  assert.match(String(view.postedOf("client-defect")[0].detail), /unhandled identity write scope: submodule/);
  // Fail-closed: it takes the unknown treatment, never own's silence.
  assert.match(view.rows().textContent!, /could not determine where this project.s git identity would be written/);
  view.close();
});

test("capability sub-config rows toggle per package and dim an undetected one", async () => {
  const view = await openSettingsDom({
    resolved: {
      effective: { capabilities: { python: { enabled: true }, sympy: { enabled: true }, numpy: { enabled: false } } },
      layers: {},
      provenance: {},
    },
    hostFrame: hostResult({
      children: {
        python: [
          {
            id: "sympy", label: "SymPy", enablePath: "capabilities.sympy.enabled",
            active: true, available: true, venvAvailable: true, installControl: "none",
            installState: null, installMessage: "", envProbeError: false, installable: true,
          },
          {
            id: "numpy", label: "NumPy", enablePath: "capabilities.numpy.enabled",
            active: false, available: false, venvAvailable: false, installControl: "install",
            installState: null, installMessage: "", envProbeError: false, installable: true,
          },
        ],
      },
    }),
  });
  openCapability(view, "python");
  assert.ok(view.query(".subsection"), "the Packages subsection renders");

  const present = view.need('[data-path="capabilities.sympy.enabled"]');
  assert.doesNotMatch(present.className, /dim/);
  assert.match(present.textContent!, /available/);

  const missing = view.need('[data-path="capabilities.numpy.enabled"]');
  assert.match(missing.className, /dim/);
  assert.match(missing.textContent!, /not detected/);

  // The toggle stays editable when the package is absent, so it can be
  // pre-enabled before installing, and writes through the ordinary patch path.
  assert.equal(view.disabled('[data-field="capabilities.numpy.enabled"]'), false);
  view.edit('[data-field="capabilities.numpy.enabled"]', true);
  assert.deepEqual(view.postedOf("patch").at(-1), {
    type: "patch",
    path: "capabilities.numpy.enabled",
    value: true,
    scope: "project",
  });
  view.close();
});

test("the control cluster holds its column when a row has no live reset", async () => {
  // Row alignment: ·default/·user/·project differ in width and ⟲ is live only on
  // project-overridden rows, so both get a fixed footprint — otherwise the
  // right-aligned cluster ragged-shifts from row to row.
  const view = await openSettingsDom({ resolved });
  const style = view.need("style").textContent!;
  assert.match(style, /\.badge \{[^}]*min-width: 4em/);
  assert.match(style, /\.iconbtn\[hidden\] \{ display: inline-block; visibility: hidden; \}/);

  view.click('[data-group="automation"]');
  // The hidden reset keeps its slot rather than collapsing out of the flow.
  const quiet = view.need('[data-path="workflow.auto_target"] [data-reset]');
  assert.equal(quiet.hasAttribute("hidden"), true);
  view.close();
});

test("reset and layer-clear buttons post reset frames at their own scope", async () => {
  const view = await openSettingsDom({ resolved });
  view.click('[data-group="workflow"]');
  view.click('[data-path="workflow.max_rounds"] [data-reset]');
  assert.deepEqual(view.postedOf("reset").at(-1), {
    type: "reset",
    path: "workflow.max_rounds",
    scope: "project",
  });

  view.click('[data-path="workflow.max_rounds"] [data-expand]');
  view.click('[data-clear="project"]');
  assert.deepEqual(view.postedOf("reset").at(-1), {
    type: "reset",
    path: "workflow.max_rounds",
    scope: "project",
  });
  view.close();
});

/**
 * The CAS Timeout fields are `nullable`: empty is a setting — no bound — not
 * "no entry". An ordinary number field skips the patch when cleared, because
 * `Number('')` is 0 and several knobs read 0 as no limit; clearing a nullable
 * one has to write `null` instead, or the user has no way to remove the bound
 * from the panel at all.
 */
const casResolved = {
  effective: {
    provider: "codex",
    capabilities: {
      mathematica: { enabled: true, timeout_seconds: 60, ram_limit_mb: 4096 },
      maple: { enabled: true, timeout_seconds: null, ram_limit_mb: 4096 },
    },
  },
  layers: { default: { capabilities: { mathematica: { timeout_seconds: 60 } } }, user: {}, project: {} },
  provenance: {},
};

test("clearing a CAS Timeout writes null rather than skipping the patch", async () => {
  const view = await openSettingsDom({ resolved: casResolved });
  openCapability(view, "mathematica");

  view.edit('[data-field="capabilities.mathematica.timeout_seconds"]', "");

  assert.deepEqual(view.postedOf("patch").at(-1), {
    type: "patch",
    path: "capabilities.mathematica.timeout_seconds",
    value: null,
    scope: "project",
  });
  view.close();
});

test("a numeric CAS Timeout still posts its number", async () => {
  const view = await openSettingsDom({ resolved: casResolved });
  openCapability(view, "mathematica");

  view.edit('[data-field="capabilities.mathematica.timeout_seconds"]', "300");

  assert.deepEqual(view.postedOf("patch").at(-1), {
    type: "patch",
    path: "capabilities.mathematica.timeout_seconds",
    value: 300,
    scope: "project",
  });
  view.close();
});

test("a null Timeout renders as an empty box, not the word null", async () => {
  const view = await openSettingsDom({ resolved: casResolved });
  openCapability(view, "maple");

  const control = view.need<HTMLInputElement>(
    '[data-field="capabilities.maple.timeout_seconds"]',
  );

  assert.equal(control.getAttribute("value"), "");
  view.close();
});

test("clearing a non-nullable number field still skips the patch", async () => {
  const view = await openSettingsDom({ resolved: casResolved });
  openCapability(view, "mathematica");
  const before = view.postedOf("patch").length;

  view.edit('[data-field="capabilities.mathematica.ram_limit_mb"]', "");

  assert.equal(view.postedOf("patch").length, before);
  view.close();
});

// --- Capability pill: the warn state has to read as a third state ---------

/** `resolved` with the workflow autonomy family set to given values. */
function withWorkflow(workflow: Record<string, unknown>) {
  return {
    ...resolved,
    effective: { ...resolved.effective, workflow: { ...resolved.effective.workflow, ...workflow } },
  };
}

test("an enabled capability with readiness notes says so in the pill and its tooltip", async () => {
  const view = await openSettingsDom({
    resolved,
    hostFrame: hostResult({
      availability: {
        literature: {
          available: true,
          message: "",
          notes: ["No pdftex resolves.", "Common paper-source TeX files are absent."],
        },
      },
    }),
  });
  view.click('[data-group="capabilities"]');

  const pill = view.need('[data-cap="literature"] .pill');
  assert.equal(pill.className, "pill state-warn");
  assert.equal(pill.textContent, "enabled · 2 notes");
  assert.equal(
    pill.getAttribute("title"),
    "No pdftex resolves. · Common paper-source TeX files are absent.",
  );
  view.close();
});

test("a single readiness note reads as one note", async () => {
  const view = await openSettingsDom({
    resolved,
    hostFrame: hostResult({
      availability: {
        literature: { available: true, message: "", notes: ["No pdftex resolves."] },
      },
    }),
  });
  view.click('[data-group="capabilities"]');

  assert.equal(view.need('[data-cap="literature"] .pill').textContent, "enabled · 1 note");
  view.close();
});

test("an enabled capability with no notes keeps the bare enabled pill", async () => {
  const view = await openSettingsDom({
    resolved,
    hostFrame: hostResult({
      availability: { literature: { available: true, message: "", notes: [] } },
    }),
  });
  view.click('[data-group="capabilities"]');

  const pill = view.need('[data-cap="literature"] .pill');
  assert.equal(pill.className, "pill state-ok");
  assert.equal(pill.textContent, "enabled");
  assert.equal(pill.getAttribute("title"), null);
  view.close();
});

// --- Full auto: the leaves it covers show what is in force ----------------

const UMBRELLA_LEAVES = [
  "workflow.auto_target",
  "workflow.auto_guidance",
  "workflow.auto_node_edits",
  "workflow.auto_flag_clearing",
];

// Not one of them, and asserted separately below: `flag_repair_mode` is a
// scope, not a delegation, so full auto must leave its row live and writable.
const LEAF_OUTSIDE_THE_UMBRELLA = "workflow.flag_repair_mode";

test("full auto renders every leaf it covers checked and inert, naming the umbrella", async () => {
  const view = await openSettingsDom({
    resolved: withWorkflow({
      full_auto: true,
      auto_target: false,
      auto_guidance: false,
      auto_node_edits: false,
      flag_repair_mode: false,
      auto_flag_clearing: false,
    }),
  });
  view.click('[data-group="automation"]');

  for (const path of UMBRELLA_LEAVES) {
    const control = view.need<HTMLInputElement>(`[data-field="${path}"]`);
    assert.equal(control.checked, true, `${path} shows what is in force`);
    assert.equal(control.disabled, true, `${path} takes no write while the umbrella is up`);
    assert.equal(
      control.getAttribute("title"),
      "Set by Full auto — the stored value returns when Full auto is switched off.",
      `${path} says why`,
    );
  }
  // The umbrella itself stays live — it is how the user gets back.
  const umbrella = view.need<HTMLInputElement>('[data-field="workflow.full_auto"]');
  assert.equal(umbrella.checked, true);
  assert.equal(umbrella.disabled, false);

  // …and so does the leaf the umbrella does not cover. Renaming this row's
  // path inside UMBRELLA_LEAVES rather than moving it out would have disabled
  // it exactly when Full auto is on — the opposite of what leaving the
  // umbrella is for. It sits with the workflow settings, in its own group.
  view.click('[data-group="workflow"]');
  const outside = view.need<HTMLInputElement>(`[data-field="${LEAF_OUTSIDE_THE_UMBRELLA}"]`);
  assert.equal(outside.checked, false, "full auto does not raise it");
  assert.equal(outside.disabled, false, "and does not take its write away");
  assert.equal(outside.getAttribute("title"), null);
  view.close();
});

test("the covered leaves keep their stored values in the layer stack", async () => {
  const settings = withWorkflow({ full_auto: true, auto_target: false });
  const view = await openSettingsDom({
    resolved: {
      ...settings,
      layers: { default: { workflow: { auto_target: false } }, user: {}, project: {} },
      provenance: { ...resolved.provenance },
    },
  });
  view.click('[data-group="automation"]');
  view.click('[data-path="workflow.auto_target"] [data-expand]');

  const layers = [
    ...view.need('[data-path="workflow.auto_target"] .stack').querySelectorAll("input"),
  ] as unknown as HTMLInputElement[];
  assert.ok(layers.length > 0, "the stack renders its editable layers");
  for (const input of layers) {
    assert.equal(input.checked, false, "the stored value is what returns");
    assert.equal(input.disabled, true, "an inert row is non-writable throughout");
  }
  view.close();
});

test("a leaf found by search reads the same as it does in its group", async () => {
  // Search renders its own rows: a live checkbox here would show the stored
  // value while the Workflow group shows what is in force, two answers to one
  // question — and an edit made from it would be inert until the umbrella drops.
  const view = await openSettingsDom({
    resolved: withWorkflow({ full_auto: true, auto_target: false }),
  });
  const search = view.need<HTMLInputElement>("#search");
  search.value = "auto-target";
  search.dispatchEvent(new view.dom.window.Event("input"));

  const control = view.need<HTMLInputElement>('[data-field="workflow.auto_target"]');
  assert.equal(control.checked, true);
  assert.equal(control.disabled, true);
  assert.equal(
    control.getAttribute("title"),
    "Set by Full auto — the stored value returns when Full auto is switched off.",
  );
  view.close();
});

test("with full auto off the leaves render their own stored values, live", async () => {
  const view = await openSettingsDom({
    resolved: withWorkflow({ full_auto: false, auto_target: true, auto_guidance: false }),
  });
  view.click('[data-group="automation"]');

  const target = view.need<HTMLInputElement>('[data-field="workflow.auto_target"]');
  assert.equal(target.checked, true);
  assert.equal(target.disabled, false);
  assert.equal(target.getAttribute("title"), null);
  const guidance = view.need<HTMLInputElement>('[data-field="workflow.auto_guidance"]');
  assert.equal(guidance.checked, false);
  assert.equal(guidance.disabled, false);
  view.close();
});

const mapleOverride = {
  modePath: "capabilities.maple.operating_mode",
  binaryPath: "capabilities.maple.maple_path",
  binaryLabel: "Maple binary",
  commandPath: "capabilities.maple.maple_command",
};

test("Staffing opens with live Provider and Agent-orchestration mode rows above the preset", async () => {
  const staff = [
    { uid: "main", slot: "main", roles: ["assistant", "orchestrator"], enabled: true },
    { uid: "sub-calc", slot: "subagent", roles: ["calculator"], enabled: true },
  ];
  const view = await openSettingsDom({ resolved });
  view.dispatch({
    type: "settings-fast",
    resolved: { ...resolved, effective: { ...resolved.effective, staff } },
    staffingPresets: [{ id: "balanced" }],
    activeProvider: "codex",
  });
  assert.equal(view.need("#group-help").textContent,
    "Your provider and your agent team. Tune each subagent's model and effort; the main Assistant/Orchestrator follow your provider's settings. The team composition itself is set at onboarding.");
  const [provider, mode, preset] = Array.from(view.rows().children);
  assert.equal(provider.getAttribute("data-path"), "provider");
  assert.equal(mode.getAttribute("data-path"), "assistant_orchestrator");
  assert.ok(preset.querySelector("[data-staff-preset]"));
  assert.doesNotMatch(view.rows().textContent!, /change under Project/);
  view.edit('[data-field="provider"]', "opencode");
  view.edit("[data-assistant-orchestrator]", "split");
  const [{ requestId, ...patch }] = view.postedOf("patch");
  assert.equal(typeof requestId, "string");
  assert.deepEqual(patch, { type: "patch", path: "provider", value: "opencode", scope: "project" });
  assert.deepEqual(view.postedOf("assistant-orchestrator"), [
    { type: "assistant-orchestrator", value: "split", confirmDemote: [] },
  ]);
  view.close();
});

test("a staged staffing patch renders above the roster as current → proposed and settles as one", async () => {
  const staff = [
    { uid: "sub-calc", slot: "subagent", enabled: true, roles: ["calculator"], model: "sonnet", effort: "medium" },
    { uid: "sub-coder", slot: "subagent", enabled: true, roles: ["coder"], model: "opus", effort: null },
  ];
  const staffed = { ...resolved, effective: { ...resolved.effective, staff } };
  const view = await openSettingsDom({ resolved: staffed });
  view.dispatch(proposalFrame({
    staff: { calculator: { model: "haiku", effort: "low" }, coder: { model: null } },
    "workflow.max_rounds": 7,
  }));
  const block = view.need('[data-staged-key="staff"]');
  assert.equal(view.rows().children[2], block);
  assert.equal(block.nextElementSibling?.getAttribute("data-uid"), "sub-calc");
  assert.equal(block.querySelector(".pending-edit-head")?.textContent,
    "An agent proposes these staffing changes. They are not in effect until you accept.");
  assert.match(block.textContent!, /subagent · calculator: effort medium → low, model sonnet → haiku/);
  assert.match(block.textContent!, /subagent · coder: model opus → inherit/);
  assert.equal(view.rows().querySelectorAll("[data-staged-key]").length, 1);
  view.click('[data-pending="accept"]');
  assert.deepEqual(view.postedOf("resolve-pending-edit")[0].paths, ["staff"]);
  view.click('[data-group="workflow"]');
  assert.equal(view.need('[data-path="workflow.max_rounds"] > [data-staged-key]').getAttribute("data-staged-key"),
    "workflow.max_rounds");
  view.close();
});

test("Staffing shows both setting rows and a proposal when the roster is empty", async () => {
  const view = await openSettingsDom({ resolved });
  view.dispatch(proposalFrame({ staff: { calculator: { model: "haiku" } } }));
  assert.deepEqual(Array.from(view.rows().children).slice(0, 3).map(el =>
    el.getAttribute("data-path") ?? el.getAttribute("data-staged-name")), ["provider", "assistant_orchestrator", "staff"]);
  assert.match(view.need('[data-staged-name="staff"]').textContent!, /calculator: model inherit → haiku/);
  assert.equal(view.rows().lastElementChild?.textContent, "No staff configured.");
  view.close();
});

test("a staged list reads as its items, a string as it is and any other item as JSON", async () => {
  const view = await openSettingsDom({ resolved });
  view.dispatch(proposalFrame({
    "capabilities.mathematica.trusted_library_dirs": ["a", "", 1, true, null, ["a", "b"], { k: "v" }],
    "capabilities.maple.trusted_library_dirs": [],
  }));
  openCapability(view, "mathematica");
  assert.equal(view.need('[data-path="capabilities.mathematica.trusted_library_dirs"] > .pending-edit .pending-edit-value').textContent,
    'a · "" · 1 · true · null · ["a","b"] · {"k":"v"}');
  openCapability(view, "maple");
  assert.equal(view.need('[data-path="capabilities.maple.trusted_library_dirs"] > .pending-edit .pending-edit-value').textContent,
    "(not set)");
  view.close();
});

test("a staged list of one item reads as that item", async () => {
  const view = await openSettingsDom({ resolved });
  view.dispatch(proposalFrame({ "capabilities.maple.trusted_library_dirs": ["/usr/local/maple"] }));
  openCapability(view, "maple");
  assert.equal(view.need(".pending-edit-value").textContent, "/usr/local/maple");
  view.close();
});

test("a row draws one inline proposal with on, off, and empty values", async () => {
  const view = await openSettingsDom({ resolved });
  view.dispatch(proposalFrame({ "digester.notes_enabled": true, "digester.emit_prenodes": false, "workflow.max_rounds": null }));
  view.click('[data-group="workflow"]');
  for (const [path, value] of [["digester.notes_enabled", "on"], ["digester.emit_prenodes", "off"], ["workflow.max_rounds", "(not set)"]]) {
    const row = view.need(`[data-path="${path}"]`);
    assert.equal(row.querySelectorAll(".pending-edit").length, 1);
    assert.equal(row.querySelector(".pending-edit > b")?.textContent, value);
    assert.match(row.querySelector(".pending-edit")!.textContent!,
      /^An agent proposes .*\. Not in effect until you accept\./);
  }
  view.close();
});

test("proposals render math except in literal settings, and markup stays literal in both", async () => {
  const settings = { ...resolved, effective: { ...resolved.effective, capabilities: {
    ...resolved.effective.capabilities, maple: { operating_mode: "binary" },
  } } };
  const view = await openSettingsDom({
    resolved: settings, smartField: "real",
    hostFrame: hostResult({ overrides: { maple: mapleOverride } }),
  });
  const path = "/opt/*tools*/$x/bin";
  const markup = "<img src=x>";
  view.dispatch(proposalFrame({
    "capabilities.maple.maple_path": path,
    "capabilities.maple.trusted_library_dirs": [`/opt/${markup}/$x$`],
    "logging.profile": "signature $(-,+,+,+)$ <b>literal</b>",
  }));
  openCapability(view, "maple");
  const values = view.rows().querySelectorAll(".pending-edit-value");
  assert.equal(values[0].textContent, path);
  assert.equal(values[1].textContent, `/opt/${markup}/$x$`);
  assert.equal(values[1].querySelector("img"), null);
  assert.deepEqual(mathSources(view.rows()), []);
  view.click('[data-group="diagnostics"]');
  const value = view.need(".pending-edit-value");
  assert.deepEqual(mathSources(value), ["(-,+,+,+)"]);
  assert.equal(value.querySelector("b"), null);
  assert.match(value.textContent!, /<b>literal<\/b>/);
  view.close();
});

test("listed proposals go first in their section or capability detail", async () => {
  const view = await openSettingsDom({ resolved });
  view.dispatch(proposalFrame({
    "integration.uv_path": "/usr/bin/uv",
    "capabilities.maple.maple_path": "/opt/maple",
    "capabilities.cartography.budget": 10,
  }));
  view.click('[data-group="integration"]');
  const listed = view.rows().firstElementChild!;
  assert.match(listed.textContent!, /^An agent proposes changes to settings this page does not list\. Not in effect until you accept\./);
  assert.equal(listed.querySelector("[data-staged-name] code")?.textContent, "integration.uv_path");
  const search = view.need<HTMLInputElement>("#search");
  search.value = "transcripts";
  search.dispatchEvent(new view.dom.window.Event("input"));
  assert.equal(view.query(".pending-edit"), null);

  openCapability(view, "maple");
  assert.equal(view.rows().firstElementChild?.querySelector("[data-staged-name] code")?.textContent,
    "capabilities.maple.maple_path");
  view.click('[data-group="capabilities"]');
  assert.equal(view.rows().firstElementChild?.querySelector("[data-staged-name] code")?.textContent,
    "capabilities.cartography.budget");
  view.close();
});

test("a child proposal moves from the capability list to its parent's card when the report names it", async () => {
  const view = await openSettingsDom({ resolved });
  view.dispatch(proposalFrame({ "capabilities.sympy.enabled": true }));
  view.click('[data-group="capabilities"]');
  assert.ok(view.query('[data-staged-name="capabilities.sympy.enabled"]'));
  view.dispatch(hostResult({ children: { python: [
    { id: "sympy", label: "SymPy", enablePath: "capabilities.sympy.enabled", active: true },
  ] } }));
  assert.equal(view.query("[data-staged-name]"), null);
  assert.match(view.need('[data-cap="python"] .cap-right').textContent!, /1 proposed change/);
  view.click('[data-cap="python"]');
  assert.ok(view.query('[data-path="capabilities.sympy.enabled"] > .pending-edit'));
  view.close();
});

test("proposals render beneath disabled Enable and global git identity rows", async () => {
  const view = await openSettingsDom({
    resolved,
    hostFrame: hostResult({
      overrides: { maple: mapleOverride },
      availability: { maple: { available: false, message: "missing", notes: [] } },
      identity: identity({ inheritablePresent: false }),
    }),
  });
  view.dispatch(proposalFrame({ "capabilities.maple.enabled": true, "capabilities.git.use_global_identity": true }));
  openCapability(view, "maple");
  assert.equal(view.disabled('[data-path="capabilities.maple.enabled"] input'), true);
  assert.ok(view.query('[data-path="capabilities.maple.enabled"] > .pending-edit'));
  openCapability(view, "git");
  assert.equal(view.disabled('[data-path="capabilities.git.use_global_identity"] input'), true);
  assert.ok(view.query('[data-path="capabilities.git.use_global_identity"] > .pending-edit'));
  view.close();
});

test("a page still loading draws no proposals, then skips a defective staffing entry", async () => {
  const view = await openSettingsDom({ resolved, frames: "none" });
  const frame = proposalFrame({ staff: null });
  // A malformed frame can still contain another drawable proposal.
  frame.stagedSettings.push(...proposalFrame({ provider: "opencode" }).stagedSettings.map(entry =>
    ({ ...entry, group: "staffing" })));
  view.dispatch(frame);
  assert.equal(view.rows().textContent, "Loading…");
  assert.equal(view.query("[data-staged-name]"), null);
  assert.equal(view.postedOf("client-defect").length, 0);
  view.dispatch({ type: "settings-fast", resolved });
  assert.equal(view.postedOf("client-defect").length, 1);
  assert.equal(view.query('[data-staged-name="staff"]'), null);
  assert.ok(view.query('[data-path="provider"] > .pending-edit'));
  view.close();
});

test("prototype property names and keys containing markup keep their exact text and settle individually", async () => {
  const view = await openSettingsDom({ resolved });
  const keyWithMarkup = 'key["<em>tag</em>"]';
  const keys = ["__proto__", "constructor", keyWithMarkup];
  view.dispatch(proposalFrame(Object.fromEntries(keys.map(key => [key, "value"]))));
  view.click('[data-group="advanced"]');
  assert.equal(view.need('[data-group="advanced"] .pill').textContent, "3");
  const lines = [...view.rows().querySelectorAll("[data-staged-key]")];
  assert.deepEqual(lines.map(line => line.querySelector("code")?.textContent), keys);
  assert.equal(view.query(".pending-edit em"), null);
  for (const [index, line] of lines.entries()) {
    line.querySelector<HTMLButtonElement>('[data-pending="reject"]')!.click();
    const message = view.postedOf("resolve-pending-edit").at(-1)!;
    assert.deepEqual(message.paths, [keys[index]]);
    view.dispatch({ type: "resolve-ended", requestId: message.requestId });
  }
  view.close();
});

test("rail and capability proposal pills count one and several, and disappear at zero", async () => {
  const view = await openSettingsDom({ resolved });
  const fields = { "workflow.max_rounds": 7, "capabilities.maple.enabled": true };
  const railPill = (group: string) => view.query(`[data-group="${group}"] .pill`);
  const cardPills = () => [...view.need('[data-cap="maple"]').querySelectorAll(".pill")].map(el => el.textContent);
  view.dispatch(proposalFrame(fields));
  view.click('[data-group="capabilities"]');
  assert.equal(railPill("workflow")?.getAttribute("title"), "1 proposed change is waiting for you");
  assert.equal(cardPills().at(-1), "1 proposed change");
  view.dispatch(proposalFrame({
    ...fields, "workflow.verdict_threshold": "NOISSUE", "capabilities.maple.maple_path": "/opt/maple",
  }));
  assert.equal(railPill("workflow")?.textContent, "2");
  assert.equal(railPill("workflow")?.getAttribute("title"), "2 proposed changes are waiting for you");
  assert.equal(railPill("capabilities")?.textContent, "2");
  assert.equal(cardPills().at(-1), "2 proposed changes");
  view.dispatch(proposalFrame({}, null));
  assert.equal(railPill("workflow"), null);
  assert.equal(railPill("capabilities"), null);
  assert.equal(cardPills().length, 1);
  view.close();
});
