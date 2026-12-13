// Install the vscode runtime double before loading the panels.
import { makeWebviewPanel, resetVscodeMock } from "./vscodeMock";

import { strict as assert } from "node:assert";
import { before, describe, it } from "node:test";
import * as vscode from "vscode";

import { AuditPanel } from "../panels/auditPanel";
import { ClusterGraphPanel } from "../panels/clusterGraphPanel";
import { CommsBrowserPanel } from "../panels/commsBrowserPanel";
import { DashboardPanel } from "../panels/dashboardPanel";
import { LiteraturePanel } from "../panels/literaturePanel";
import { ProposalPanel } from "../panels/proposalPanel";
import { NodeInspectorPanel } from "../panels/nodeInspectorPanel";
import { ProjectGuidancePanel } from "../panels/projectGuidancePanel";
import { ProjectPanel } from "../panels/projectPanel";
import { SettingsPanel } from "../panels/settingsPanel";
import { WizardPanel } from "../panels/wizardPanel";
import { TypedEventRegistry } from "../api/typedEvents";

/**
 * Every smart-field host loads one runtime, by URI.
 *
 * The runtime is an esbuild entry (`dist/webview/smartfield.js`), so a panel
 * carries a `<script nonce src>` for it rather than a script body. Two things
 * have to hold together or the panel silently ships a webview whose fields
 * never mount: the tag has to carry the panel's own nonce (the CSP admits
 * nothing else), and `dist/` has to be among the panel's `localResourceRoots`
 * (the webview refuses to serve a file from outside them).
 */

const context = { extensionUri: vscode.Uri.file("/ext") } as unknown as vscode.ExtensionContext;
const deps = {
  context,
  clientProvider: async () => undefined,
  workspaceRoot: undefined,
  appendLine: () => undefined,
  refresh: async () => undefined,
} as never;

interface PanelInternals {
  options: { localResourceRoots?: vscode.Uri[] };
  renderHtml(webview: vscode.Webview): string;
}

function host(name: string, panel: unknown): { name: string; panel: PanelInternals } {
  return { name, panel: panel as PanelInternals };
}

describe("smart-field script transport", () => {
  let hosts: Array<{ name: string; panel: PanelInternals }>;

  before(() => {
    resetVscodeMock();
    hosts = [
      host("dashboard", new DashboardPanel(deps, {} as never)),
      host(
        "node inspector",
        new NodeInspectorPanel(
          context,
          async () => undefined,
          () => undefined,
          () => undefined,
          () => undefined
        )
      ),
      host("project guidance", new ProjectGuidancePanel(deps)),
      host("project", new ProjectPanel(context, async () => undefined, () => undefined)),
      host("settings", new SettingsPanel(context, async () => undefined, () => undefined)),
      host("wizard", new WizardPanel(deps)),
      host(
        "audit",
        new AuditPanel(context, async () => undefined, async () => undefined, () => undefined),
      ),
      host("cluster graph", new ClusterGraphPanel(deps, new TypedEventRegistry())),
      host(
        "communications",
        new CommsBrowserPanel({
          context,
          clientProvider: async () => undefined,
          appendLine: () => undefined,
          openNodeInspector: () => undefined,
          openDashboardAtTarget: () => undefined,
        })
      ),
      host(
        "literature",
        new LiteraturePanel({
          context,
          client: undefined as never,
          workspaceRoot: undefined,
          appendLine: () => undefined,
        })
      ),
      host("proposals", new ProposalPanel(context, async () => undefined, () => undefined)),
    ];
    assert.equal(hosts.length, 11, "every smart-field host belongs in this sweep");
  });

  function html(panel: PanelInternals): string {
    return panel.renderHtml(makeWebviewPanel().webview);
  }

  it("loads the runtime bundle with the panel's own nonce", () => {
    for (const { name, panel } of hosts) {
      const rendered = html(panel);
      const nonce = /script-src 'nonce-([^']+)'/.exec(rendered)?.[1];
      assert.ok(nonce, `${name}: CSP should pin a script nonce`);
      const tag = new RegExp(
        `<script nonce="${nonce.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}" src="[^"]*webview/smartfield\\.js"></script>`
      );
      assert.match(rendered, tag, `${name}: smartfield.js should load as a nonced <script src>`);
    }
  });

  it("carries no inline copy of the runtime", () => {
    for (const { name, panel } of hosts) {
      const rendered = html(panel);
      assert.ok(
        !rendered.includes("window.OPSmartField ="),
        `${name}: the runtime body should not be inlined`
      );
      assert.ok(
        rendered.includes("OPSmartField.init("),
        `${name}: the panel script should still initialise the runtime`
      );
    }
  });

  it("serves dist/ so the webview will fetch the bundle", () => {
    for (const { name, panel } of hosts) {
      const roots = (panel.options.localResourceRoots ?? []).map(String);
      assert.ok(
        roots.some((root) => root.endsWith("/dist")),
        `${name}: localResourceRoots should include dist/ (got ${JSON.stringify(roots)})`
      );
    }
  });
});
