// Install the vscode runtime double before loading the panels.
import { makeWebviewPanel, resetVscodeMock } from "./vscodeMock";

import { strict as assert } from "node:assert";
import * as fs from "node:fs";
import * as path from "node:path";
import { before, describe, it } from "node:test";
import * as vscode from "vscode";

import { AuditPanel } from "../panels/auditPanel";
import { ClusterGraphPanel } from "../panels/clusterGraphPanel";
import { CommsBrowserPanel } from "../panels/commsBrowserPanel";
import { DashboardPanel } from "../panels/dashboardPanel";
import { LiteraturePanel } from "../panels/literaturePanel";
import { ProposalPanel } from "../panels/proposalPanel";
import { GraphPanel } from "../panels/graphPanel";
import { NodeInspectorPanel } from "../panels/nodeInspectorPanel";
import { ProjectGuidancePanel } from "../panels/projectGuidancePanel";
import { ProjectPanel } from "../panels/projectPanel";
import { SettingsPanel } from "../panels/settingsPanel";
import { SharingPanel } from "../panels/sharingPanel";
import { WizardPanel } from "../panels/wizardPanel";
import { TypedEventRegistry } from "../api/typedEvents";

/**
 * Font policy of every panel that loads one.
 *
 * The webview host injects its own faces as `data:` URIs (the find widget's
 * codicons), so a panel granting `font-src` only its `cspSource` blocks them
 * and logs a CSP violation on every load. The grant is per panel, written into
 * each builder's own `<meta>` tag, so the invariant is checked twice: against
 * the rendered output of each builder, and against the source of every panel
 * so a newly written one cannot reintroduce the narrow grant.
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
  renderHtml(webview: vscode.Webview): string;
}

function host(name: string, panel: unknown): { name: string; panel: PanelInternals } {
  return { name, panel: panel as PanelInternals };
}

/** The `font-src` directive of a rendered panel's CSP, without its trailing `;`. */
function fontSrc(rendered: string): string {
  const csp = /<meta http-equiv="Content-Security-Policy" content="([^"]*)"/.exec(rendered)?.[1];
  assert.ok(csp, "the panel should render a CSP meta tag");
  const directive = csp
    .split(";")
    .map(part => part.trim())
    .find(part => part.startsWith("font-src"));
  assert.ok(directive, `the panel's CSP should carry a font-src directive (got ${csp})`);
  return directive;
}

describe("panel CSP font policy", () => {
  let hosts: Array<{ name: string; panel: PanelInternals }>;

  before(() => {
    resetVscodeMock();
    hosts = [
      host("dashboard", new DashboardPanel(deps, {} as never)),
      host(
        "graph",
        new GraphPanel(
          context,
          async () => undefined as never,
          () => ({}) as never,
          async () => undefined,
          async () => undefined,
          () => undefined,
          new TypedEventRegistry(),
        )
      ),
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
      host(
        "sharing",
        new SharingPanel(
          { context, clientProvider: async () => undefined, appendLine: () => undefined },
          new TypedEventRegistry()
        )
      ),
    ];
  });

  it("grants every font-loading panel the webview source and data: faces", () => {
    for (const { name, panel } of hosts) {
      const directive = fontSrc(panel.renderHtml(makeWebviewPanel().webview));
      assert.match(directive, /vscode-webview:\/\/mock/, `${name}: bundled fonts stay served`);
      assert.match(directive, /\bdata:/, `${name}: injected data: faces are permitted`);
    }
  });

  it("leaves no panel source granting font-src without data:", () => {
    const sources = [path.join("src", "footerView.ts")];
    const panelsDir = path.join(process.cwd(), "src", "panels");
    for (const entry of fs.readdirSync(panelsDir)) {
      if (entry.endsWith(".ts")) {
        sources.push(path.join("src", "panels", entry));
      }
    }
    const narrow: string[] = [];
    for (const relative of sources) {
      const text = fs.readFileSync(path.join(process.cwd(), relative), "utf8");
      for (const line of text.split("\n")) {
        if (!line.includes("Content-Security-Policy")) {
          continue;
        }
        const directive = line
          .split(";")
          .map(part => part.trim())
          .find(part => part.startsWith("font-src"));
        if (directive && !directive.includes("data:")) {
          narrow.push(`${relative}: ${directive}`);
        }
      }
    }
    assert.deepEqual(narrow, []);
  });
});
