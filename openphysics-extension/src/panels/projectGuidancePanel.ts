import * as vscode from "vscode";
import { BackendClient } from "../backendClient";
import { AUDIENCE_TAG_PREFIX, GuidanceRole, readAudienceNames, readGuidanceTags } from "../guidanceAudience";
import {
  GUIDANCE_ACTION_FAILED,
  GUIDANCE_SAVE_TEXT,
  GuidanceEntryNotHeld,
  GuidanceNotSaved,
  GuidanceSaves,
} from "../guidanceSaves";
import { ProjectGuidanceEntry, ProjectGuidanceResponse, ProjectGuidanceSave } from "../types";
import { baseStyles, nonce, webviewDistRoot, webviewVendorRoot } from "./shared";
import {
  isSmartFieldSaveRequest,
  smartFieldError,
  smartFieldKatexAssets,
  smartFieldSaved,
  smartFieldScriptUri,
  smartFieldStyles,
} from "./smartField";
import { GUIDANCE_FIELDS, guidanceEditorStyles } from "./guidanceEditor";
import { OpenPhysicsWebviewPanel, WebviewPanelOptions } from "./webviewPanelBase";
import { WorkflowPanelDeps } from "./_workflowShared";

/** Project Guidance editor.
 *
 * Entries edit in place as smart-fields (autosave, no Save button). Inbox
 * **lessons** deep-link here: an agent-proposed lesson is a disabled,
 * `author_kind=agent` entry; the human integrates it by editing + enabling, or
 * dismisses it from the inbox. `author_kind` is write-once server-side.
 *
 * Each save names what the person did (`guidanceSaves.ts`): one field of one
 * entry, a delete, a move.
 *
 * Each entry shows its audience in a fold: a box for the main agents and one
 * for each role of the catalogue, a tick saving the entry's `audience` at
 * once; its other tags stand as labels on a line of their own. */

/** The panel's words for an entry's audience and labels, and for its empty
 *  list. `{names}`, `{tag}` and `{labels}` are filled in on the page. */
export const GUIDANCE_PANEL_TEXT = {
  // The fold's summary line on an entry with no audience tag, under the entry's head in the Project Guidance panel
  everyAgent: "Audience: every agent",
  // The fold's summary line on an entry with audiences, named in the picker's order and joined by ", ", under the entry's head in the Project Guidance panel
  audience: "Audience: {names}",
  // The main agents as the fold's summary line names them, in the Project Guidance panel
  mainAgents: "main agents",
  // An audience tag naming no role, with its mark, in the fold's summary line and on its box, in the Project Guidance panel
  noSuchRole: "{tag} (no such role)",
  // The label of the fold's first box, the main agents, in the Project Guidance panel
  mainAgentsBox: "Main agents",
  // The line beneath the fold's boxes, in the Project Guidance panel
  noneTicked: "With none ticked, the entry is for every agent.",
  // The line of an entry's other tags, joined by ", ", directly under the entry's head in the Project Guidance panel
  labels: "Tags: {labels}",
  // The empty list, in the Project Guidance panel
  empty: "No guidance yet — entries here are standing instructions the agents follow.",
};

/** What the panel says when no engine answers an action. */
const NOT_CONNECTED = "OpenPhysics engine is not connected — the guidance action was not applied.";

/** The styles of an entry's audience fold and its labels' line. */
export function guidanceAudienceStyles(): string {
  return `
    .guidance-labels { font-size: 12px; color: var(--vscode-descriptionForeground); margin: 4px 0 2px; }
    .guidance-audience { margin: 4px 0; font-size: 12px; }
    .guidance-audience > summary { cursor: pointer; color: var(--vscode-descriptionForeground); }
    .guidance-audience-boxes { display: flex; flex-wrap: wrap; gap: 4px 12px; margin: 6px 0 4px 14px; }
    .guidance-audience-note { margin: 0 0 4px 14px; font-size: 11px; color: var(--vscode-descriptionForeground); }`;
}

/** An audience the user ticked for an entry and no save has yet stored.
 *  `tick` orders the ticks, so that a save clears only the one it carried. */
interface PendingAudience {
  names: string[];
  tick: number;
}

/** A field's edit, kept with its error where its save is refused. */
interface TypedField {
  id: string;
  field: string;
  value: string;
  /** The number of the edit (`GuidanceSaves.askOf`); unset where the save
   *  failed before it was sent. */
  ask?: number;
}

/** What the page is given of an entry: its fields, with its labels and its
 *  audience read in place of its tags. `noRole` holds the audience names that
 *  are neither the main agents nor a role of the catalogue. */
interface GuidanceEntryView extends Omit<ProjectGuidanceEntry, "tags"> {
  labels: string[];
  audience: string[];
  noRole: string[];
}

export class ProjectGuidancePanel extends OpenPhysicsWebviewPanel {
  /** Editor view type. The revival registry in `extension.ts` keys on it,
   *  so it is the class's own published name rather than a literal. */
  static readonly viewType = "openphysicsProjectGuidance";

  private renderedPath = "";
  private focusEntryId?: string;
  /** One warning per disconnected episode; reset when a client is obtained. */
  private warnedNoClient = false;

  /** The last role catalogue read that held a role; undefined until one has. */
  private roles?: GuidanceRole[];
  private roleReadsBegun = 0;
  private roleReadApplied = 0;
  /** Whether the open page has been given the entries, so that a role list
   *  arriving first waits for them. */
  private entriesPosted = false;

  private readonly pendingAudiences = new Map<string, PendingAudience>();
  private ticks = 0;
  /** The latest tick of each entry's audience a save has stored: a pending
   *  audience goes when a list applied after that save holds it. */
  private readonly storedTicks = new Map<string, number>();

  /** The list, the saves and their queue, shared with the wizard's step. A
   *  new entry is saved with its pending audience. */
  private readonly saves = new GuidanceSaves((id) => this.pendingAudiences.get(id)?.names);

  protected readonly options: WebviewPanelOptions;

  constructor(private readonly deps: WorkflowPanelDeps) {
    super();
    this.options = {
      viewType: ProjectGuidancePanel.viewType,
      title: "OpenPhysics Project Guidance",
      viewColumn: vscode.ViewColumn.Active,
      // KaTeX for the content smart-fields' TeX render-on-blur, plus dist/ for
      // the smart-field runtime bundle.
      localResourceRoots: [webviewVendorRoot(deps.context), webviewDistRoot(deps.context)],
    };
  }

  async open(entryId?: string): Promise<void> {
    if (entryId) {
      this.focusEntryId = entryId;
    }
    this.ensurePanel();
    await this.refresh();
  }

  /** Read the entries again and post them; and the role catalogue beside
   *  them while none is held, which never holds up their post. A read
   *  answering while a save is unanswered gives its marker and is not
   *  applied: that save's answer is the list. */
  async refresh(): Promise<void> {
    if (!this.hasPanel) {
      return;
    }
    const client = await this.deps.clientProvider();
    if (!client) {
      return;
    }
    if (this.roles === undefined) {
      void this.readRoles(client);
    }
    const read = this.saves.beginRead();
    const guidance = await client.projectGuidance();
    if (this.saves.takeRead(read, guidance)) {
      this.listTaken(guidance);
    }
  }

  /** Read the role catalogue again: the skill library was reloaded. */
  async reloadRoles(): Promise<void> {
    const client = await this.deps.clientProvider();
    if (client) {
      await this.readRoles(client);
    }
  }

  /** Keep the last role list read that held a role; a failed or an empty
   *  answer leaves the one held. */
  private async readRoles(client: BackendClient): Promise<void> {
    const read = ++this.roleReadsBegun;
    let answer: unknown;
    try {
      answer = await client.authoringRoles();
    } catch {
      return;
    }
    const roles = (Array.isArray(answer) ? answer : [])
      .filter((role): role is Record<string, unknown> =>
        Boolean(role) && typeof role === "object" && typeof (role as Record<string, unknown>).role_id === "string")
      .map((role) => ({
        role_id: String(role.role_id),
        display_name: typeof role.display_name === "string" && role.display_name ? role.display_name : String(role.role_id),
      }));
    if (!roles.length || read <= this.roleReadApplied) {
      return;
    }
    this.roleReadApplied = read;
    this.roles = roles;
    if (this.entriesPosted) {
      this.postState();
    }
  }

  /** A list was applied: a pending audience goes with an entry the list no
   *  longer holds, and where a save the list follows stored it. */
  private listTaken(guidance: ProjectGuidanceResponse): void {
    this.renderedPath = String(guidance.rendered_path ?? "");
    for (const [id, pending] of [...this.pendingAudiences]) {
      const held = this.saves.entries.some((entry) => entry.id === id);
      if (!held || (this.storedTicks.get(id) ?? 0) >= pending.tick) {
        this.pendingAudiences.delete(id);
      }
    }
    this.postState();
  }

  /** An entry as the page is given it: a pending audience in place of the one
   *  its tags name. */
  private entryView(entry: ProjectGuidanceEntry): GuidanceEntryView {
    const { tags, ...fields } = entry;
    const read = readGuidanceTags(tags ?? [], this.roles);
    const pending = this.pendingAudiences.get(entry.id);
    const shown = pending ? readAudienceNames(pending.names, read.audience, this.roles) : read;
    return { ...fields, labels: read.labels, audience: shown.audience, noRole: shown.noRole };
  }

  private postState(): void {
    if (!this.hasPanel) {
      return;
    }
    this.entriesPosted = true;
    this.post("state", {
      entries: this.saves.entries.map((entry) => this.entryView(entry)),
      roles: this.roles ?? null,
      renderedPath: this.renderedPath,
      focusEntryId: this.focusEntryId ?? null,
      fieldErrors: this.saves.fieldErrors(),
    });
    this.focusEntryId = undefined;
  }

  protected onPanelDisposed(): void {
    this.entriesPosted = false;
  }

  protected handleError(error: unknown): void {
    const message = error instanceof Error ? error.message : String(error);
    this.deps.appendLine(`${GUIDANCE_ACTION_FAILED}${message}`);
    // A save the client did not send says so in its own sentence.
    vscode.window.showErrorMessage(error instanceof GuidanceNotSaved ? message : `${GUIDANCE_ACTION_FAILED}${message}`);
  }

  protected async handleMessage(message: any): Promise<void> {
    let client: BackendClient | undefined;
    try {
      client = await this.deps.clientProvider();
    } catch (error) {
      // The action is not applied: the page draws what the host holds.
      this.postState();
      throw error;
    }
    if (!client) {
      // A user action dropped on a missing daemon connection must not be a
      // silent no-op — that presents as a dead button.
      this.deps.appendLine(
        `OpenPhysics Project Guidance: '${String(message?.type ?? "?")}' dropped — engine not connected.`
      );
      if (!this.warnedNoClient) {
        this.warnedNoClient = true;
        vscode.window.showWarningMessage(NOT_CONNECTED);
      }
      this.postState();
      return;
    }
    this.warnedNoClient = false;
    if (isSmartFieldSaveRequest(message)) {
      await this.handleSmartFieldSave(message);
      return;
    }
    const id = String(message.id ?? "");
    if (message.type === "toggle-enabled") {
      await this.save(this.ask(() => this.saves.setEnabled(id, Boolean(message.enabled))));
    } else if (message.type === "set-audience") {
      await this.setAudience(id, message.names);
    } else if (message.type === "add") {
      // Held host-side until it gains content; the first content flush saves it.
      this.focusEntryId = this.saves.add();
      this.postState();
    } else if (message.type === "delete") {
      await this.save(this.ask(() => {
        const body = this.saves.remove(id);
        this.pendingAudiences.delete(id);
        return body;
      }));
    } else if (message.type === "move") {
      await this.save(this.ask(() => this.saves.move(id, message.dir === "up" ? -1 : 1)));
    } else if (message.type === "dismiss-lesson" && message.id) {
      // No catch: a failed ack must surface through handleError, not vanish —
      // a silently-swallowed failure here reads as a dead button.
      await client.ackAttentionItem(`lesson:${message.id}`);
      vscode.window.setStatusBarMessage(
        "OpenPhysics: lesson dismissed from the inbox — it stays listed here (disabled) until you enable or delete it.",
        6000
      );
      await this.refresh();
    }
  }

  /** A tick: the names now ticked become the entry's pending audience, shown
   *  at once and saved at once. A name the entry's tags hold is sent as its
   *  tag holds it, which the engine reads in lower case by its own rule. An
   *  entry without content is named by no save until it has some, and keeps
   *  its pending audience until then. */
  private async setAudience(id: string, names: unknown): Promise<void> {
    const entry = this.saves.entries.find((candidate) => candidate.id === id);
    if (!entry || !Array.isArray(names)) {
      return;
    }
    // In the picker's order, which is the order the engine adds tags in.
    const reading = readGuidanceTags(entry.tags ?? [], this.roles);
    const ticked = readAudienceNames(names.map((name) => String(name)), reading.audience, this.roles).audience
      .map((name) => reading.held.get(name)?.slice(AUDIENCE_TAG_PREFIX.length) ?? name);
    await this.save(this.ask(() => {
      const body = this.saves.setAudience(id, ticked);
      this.pendingAudiences.set(id, { names: ticked, tick: ++this.ticks });
      this.postState();
      return body;
    }));
  }

  /** Persist a single entry field edited as a smart-field; fieldId is
   *  `guidance:<entryId>:<field>`. Emptying a stored entry's content is
   *  refused in the field, and the stored text kept. A field whose save is
   *  refused keeps what was typed and its error when the list is read again,
   *  unless the field was edited again since. An edit of an entry the list no
   *  longer holds is said in the panel's error message, by itself. */
  private async handleSmartFieldSave(message: { fieldId: string; value: string }): Promise<void> {
    const parts = String(message.fieldId).split(":");
    const field = parts[parts.length - 1];
    const id = parts.slice(1, -1).join(":");
    if (parts[0] !== "guidance" || !id || !(GUIDANCE_FIELDS as readonly string[]).includes(field)) {
      return;
    }
    const reply = (answer: { type: string; payload: Record<string, unknown> }): void => this.post(answer.type, answer.payload);
    if (this.saves.emptiesStoredContent(id, field, message.value)) {
      this.saves.forgetRefusal(id, field);
      reply(smartFieldError(message.fieldId, GUIDANCE_SAVE_TEXT.emptiedContent));
      return;
    }
    const typed: TypedField = { id, field, value: message.value };
    try {
      const body = this.ask(() => this.saves.edit(id, field, message.value), typed);
      typed.ask = this.saves.askOf(id, field);
      if (body) {
        await this.save(body, typed);
      } else {
        // A still-blank new entry: held host-side until it has content.
        this.postState();
      }
      reply(smartFieldSaved(message.fieldId, null));
    } catch (error) {
      const text = error instanceof Error ? error.message : String(error);
      this.deps.appendLine(text);
      if (error instanceof GuidanceEntryNotHeld) {
        // The entry's card has left the page: the field is no place to say so.
        vscode.window.showErrorMessage(text);
      }
      reply(smartFieldError(message.fieldId, text));
    }
  }

  /** The body an action asks for. Where the client may not save, the list is
   *  read again and shown, a field's typed text and its error kept. */
  private ask(build: () => ProjectGuidanceSave | null, typed?: TypedField): ProjectGuidanceSave | null {
    try {
      return build();
    } catch (error) {
      this.failed(error, new Map(), typed);
      throw error;
    }
  }

  /** Send a save behind every save asked before it; where the action asks
   *  the engine for nothing, post the list as it left it. A save that fails
   *  or is refused drops the audiences it carried, but for an entry no answer
   *  has listed, and throws; the list is then read again and shown. The
   *  shell's refresh follows a save, outside the queue. */
  private async save(body: ProjectGuidanceSave | null, typed?: TypedField): Promise<void> {
    if (!body) {
      this.postState();
      return;
    }
    const carried = new Map<string, number>();
    for (const entry of body.entries ?? []) {
      const pending = this.pendingAudiences.get(entry.id);
      if (entry.audience && pending) {
        carried.set(entry.id, pending.tick);
      }
    }
    let applied: ProjectGuidanceResponse | null;
    try {
      applied = await this.saves.send(body, async (sent) => {
        const client = await this.deps.clientProvider();
        if (!client) {
          throw new Error(NOT_CONNECTED);
        }
        return client.updateProjectGuidance(sent);
      });
    } catch (error) {
      this.failed(error, carried, typed);
      throw error;
    }
    for (const [id, tick] of carried) {
      this.storedTicks.set(id, Math.max(this.storedTicks.get(id) ?? 0, tick));
    }
    if (applied) {
      this.listTaken(applied);
    }
    await this.deps.refresh();
  }

  /** A save not sent, failed or refused: it is not sent again, so the list is
   *  read again and shown. A field keeps the text of its refused save where it
   *  has not been edited since; an edit of an entry the list no longer holds
   *  keeps nothing. */
  private failed(error: unknown, carried: Map<string, number>, typed?: TypedField): void {
    if (typed && !(error instanceof GuidanceEntryNotHeld)) {
      const text = error instanceof Error ? error.message : String(error);
      this.saves.refuseField(typed.id, typed.field, typed.value, text, typed.ask);
    }
    this.clearCarried(carried);
    this.postState();
    void this.refresh().catch(() => undefined);
  }

  /** Clear each pending audience a failed save carried, where no tick of its
   *  entry came after the one the save carried. An entry no answer has listed
   *  keeps its audience: it goes whole, audience and all, with the next save. */
  private clearCarried(carried: Map<string, number>): void {
    for (const [id, tick] of carried) {
      if (this.saves.isListed(id) && this.pendingAudiences.get(id)?.tick === tick) {
        this.pendingAudiences.delete(id);
      }
    }
  }

  protected renderHtml(webview: vscode.Webview): string {
    const token = nonce();
    const katex = smartFieldKatexAssets(this.deps.context, webview);
    const smartField = smartFieldScriptUri(this.deps.context, webview);
    const text = JSON.stringify(GUIDANCE_PANEL_TEXT).replace(/</g, "\\u003c");
    return `<!doctype html>
<html>
<head>
  <meta charset="UTF-8">
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-${token}'; style-src 'unsafe-inline' ${webview.cspSource}; font-src ${webview.cspSource} data:;">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <link rel="stylesheet" href="${katex.cssHref}">
  <style>
    ${baseStyles()}
    ${smartFieldStyles()}
    ${guidanceEditorStyles()}
    ${guidanceAudienceStyles()}
  </style>
</head>
<body>
  <div class="toolbar">
    <button id="add" title="Add a new Project Guidance entry.">Add entry</button>
    <span class="muted" id="rendered"></span>
  </div>
  <div class="panel"><div id="entries"></div></div>
  <script nonce="${token}" src="${katex.scriptSrc}"></script>
  <script nonce="${token}" src="${smartField}"></script>
  <script nonce="${token}">
    const vscode = acquireVsCodeApi();
    OPSmartField.init(vscode);
    const TEXT = ${text};
    let entries = [];
    let roles = null;
    let focusId = null;
    // The state last drawn, as compared: its entries, roles and rendered path.
    let drawn = null;
    window.addEventListener('message', event => {
      const m = event.data;
      if (OPSmartField.applyMessage(m)) return;
      if (m.type !== 'state') return;
      if (OPSmartField.isEditing()) return; // never clobber an in-flight edit
      const signature = JSON.stringify([m.entries || [], m.roles || null, m.renderedPath || '', m.fieldErrors || []]);
      if (!m.focusEntryId && signature === drawn) return;
      drawn = signature;
      entries = (m.entries || []).map(e => ({ ...e, enabled: Boolean(e.enabled) }));
      roles = Array.isArray(m.roles) ? m.roles : null;
      focusId = m.focusEntryId || null;
      document.getElementById('rendered').textContent = m.renderedPath ? 'Rendered: ' + m.renderedPath : '';
      render();
      // A field whose save was refused keeps what was typed, and its error.
      (m.fieldErrors || []).forEach(function (refused) {
        OPSmartField.applyMessage({ type: 'smartfield:error', fieldId: refused.fieldId, message: refused.message });
      });
    });
    /** Post an action; the next state is drawn whatever it equals. */
    function send(message) {
      drawn = null;
      vscode.postMessage(message);
    }
    document.getElementById('add').onclick = () => send({ type: 'add' });
    function isLesson(e) { return !e.enabled && e.author_kind === 'agent'; }
    function fill(template, values) {
      return template.replace(/\\{(\\w+)\\}/g, function (whole, key) { return Object.prototype.hasOwnProperty.call(values, key) ? values[key] : whole; });
    }
    function roleOf(name) {
      return (roles || []).filter(function (role) { return String(role.role_id).toLowerCase() === name; })[0];
    }
    /** An audience by its name: the main agents, a role by its display name,
     *  and any other name by its tag, marked where it names no role. */
    function audienceName(e, name, main) {
      if (name === 'main') return main;
      const role = roleOf(name);
      if (role) return role.display_name;
      const tag = 'only-' + name;
      return (e.noRole || []).indexOf(name) >= 0 ? fill(TEXT.noSuchRole, { tag: tag }) : tag;
    }
    function labelsHtml(e) {
      const labels = (e.labels || []).filter(function (label) { return label !== ''; });
      if (!labels.length) return '';
      return '<div class="guidance-labels" data-labels>' + esc(fill(TEXT.labels, { labels: labels.join(', ') })) + '</div>';
    }
    function foldHtml(e, index) {
      const audience = e.audience || [];
      const summary = audience.length
        ? fill(TEXT.audience, { names: audience.map(function (name) { return audienceName(e, name, TEXT.mainAgents); }).join(', ') })
        : TEXT.everyAgent;
      const names = ['main'];
      (roles || []).forEach(function (role) { names.push(String(role.role_id).toLowerCase()); });
      audience.forEach(function (name) { if (names.indexOf(name) < 0) names.push(name); });
      const boxes = names.map(function (name) {
        return '<label><input type="checkbox" data-audience data-audience-name="' + esc(name) + '"' +
          (audience.indexOf(name) >= 0 ? ' checked' : '') + ' /> ' + esc(audienceName(e, name, TEXT.mainAgentsBox)) + '</label>';
      }).join('');
      const summaryId = 'guidance-audience-summary-' + index;
      const noteId = 'guidance-audience-note-' + index;
      return '<details class="guidance-audience" data-fold>' +
        '<summary data-fold-summary id="' + summaryId + '">' + esc(summary) + '</summary>' +
        '<div class="guidance-audience-boxes" role="group" aria-labelledby="' + summaryId + '" aria-describedby="' + noteId + '">' + boxes + '</div>' +
        '<div class="guidance-audience-note" id="' + noteId + '">' + esc(TEXT.noneTicked) + '</div>' +
      '</details>';
    }
    function entryElement(id) {
      return Array.from(document.querySelectorAll('#entries > [data-id]')).filter(function (el) { return el.getAttribute('data-id') === id; })[0];
    }
    /** The control holding the keyboard focus, by its entry and its kind. */
    function focusedControl() {
      const el = document.activeElement;
      const entry = el && el.closest ? el.closest('#entries > [data-id]') : null;
      if (!entry) return null;
      const id = entry.getAttribute('data-id');
      if (el.hasAttribute('data-audience')) return { id: id, attr: 'data-audience-name', key: el.getAttribute('data-audience-name') };
      if (el.hasAttribute('data-act')) return { id: id, attr: 'data-act', key: el.getAttribute('data-act') };
      if (el.hasAttribute('data-fold-summary')) return { id: id };
      return null;
    }
    /** Give the focus back to the control that held it, or to its entry's
     *  summary where the control is gone, without scrolling. */
    function restoreFocus(focused) {
      if (!focused) return;
      const entry = entryElement(focused.id);
      if (!entry) return;
      const target = (focused.attr && Array.from(entry.querySelectorAll('[' + focused.attr + ']')).filter(function (el) {
        return el.getAttribute(focused.attr) === focused.key;
      })[0]) || entry.querySelector('[data-fold-summary]');
      if (target) target.focus({ preventScroll: true });
    }
    function render() {
      const host = document.getElementById('entries');
      const folds = new Map();
      host.querySelectorAll('#entries > [data-id]').forEach(function (el) {
        const fold = el.querySelector('[data-fold]');
        if (fold) folds.set(el.getAttribute('data-id'), fold.open);
      });
      const focused = focusedControl();
      if (!entries.length) {
        host.innerHTML = '<div class="muted" style="padding:16px 4px;">' + esc(TEXT.empty) + '</div>';
        return;
      }
      host.innerHTML = entries.map(function (e, index) {
        return '<div class="entry' + (isLesson(e) ? ' lesson' : '') + '" data-id="' + esc(e.id) + '">' +
          (isLesson(e) ? '<div class="lesson-banner">Agent-proposed lesson — edit and <b>enable</b> to integrate it into your guidance, or dismiss it from the inbox.</div>' : '') +
          '<div class="entry-head">' +
            '<label><input type="checkbox" data-act="enabled"' + (e.enabled ? ' checked' : '') + ' /> Enabled</label>' +
            '<span class="grow"></span>' +
            '<button class="iconbtn" data-act="up" title="Move up">▲</button>' +
            '<button class="iconbtn" data-act="down" title="Move down">▼</button>' +
            (isLesson(e) ? '<button class="iconbtn" data-act="dismiss" title="Clear from the inbox; the disabled lesson stays in this list">✕ dismiss</button>' : '') +
            '<button class="iconbtn" data-act="delete" title="Remove this entry permanently">Delete</button>' +
          '</div>' +
          labelsHtml(e) +
          foldHtml(e, index) +
          '<div class="fld"><div class="fld-label">Title</div><div data-sf-mount data-sf-id="guidance:' + esc(e.id) + ':title"></div></div>' +
          '<div class="fld"><div class="fld-label">Content</div><div data-sf-mount data-sf-id="guidance:' + esc(e.id) + ':content"></div></div>' +
        '</div>';
      }).join('') || '<div class="section muted">No guidance yet. Add an entry to direct the agents.</div>';
      host.querySelectorAll('#entries > [data-id]').forEach(function (el) {
        if (folds.get(el.getAttribute('data-id'))) el.querySelector('[data-fold]').open = true;
      });
      OPSmartField.reset();
      mountFields();
      bind();
      // An entry asked to be shown takes the caret in its content field.
      if (!focusId) restoreFocus(focused);
      if (focusId) {
        const el = document.querySelector('[data-id="' + cssEscape(focusId) + '"]');
        if (el) { el.scrollIntoView({ block: 'center' }); el.classList.add('op-flash'); el.addEventListener('animationend', function () { el.classList.remove('op-flash'); }, { once: true }); }
        focusId = null;
      }
    }
    function entryById(id) { return entries.filter(function (e) { return e.id === id; })[0]; }
    function mountFields() {
      document.querySelectorAll('[data-sf-mount]').forEach(function (el) {
        const fieldId = el.getAttribute('data-sf-id');
        const parts = fieldId.split(':');
        const field = parts[parts.length - 1];
        const id = parts.slice(1, -1).join(':');
        const e = entryById(id);
        if (!e) return;
        const handle = OPSmartField.mount(el, {
          fieldId: fieldId,
          value: String(e[field] == null ? '' : e[field]),
          // Guidance carries physics (conventions, notation) — title and content
          // both render TeX on blur like every other prose surface.
          kind: 'tex', multiline: field === 'content', revision: null,
          label: field, debounceMs: 1000,
          placeholder: field === 'title' ? 'Short title' : 'Guidance the agents should follow'
        });
        if (focusId === id && field === 'content') { handle.focus(); }
      });
    }
    function bind() {
      document.querySelectorAll('[data-act]').forEach(function (btn) {
        btn.onclick = function () {
          const id = btn.closest('[data-id]').getAttribute('data-id');
          const act = btn.getAttribute('data-act');
          if (act === 'enabled') { send({ type: 'toggle-enabled', id: id, enabled: btn.checked }); }
          else if (act === 'up') { send({ type: 'move', id: id, dir: 'up' }); }
          else if (act === 'down') { send({ type: 'move', id: id, dir: 'down' }); }
          else if (act === 'delete') { send({ type: 'delete', id: id }); }
          else if (act === 'dismiss') { send({ type: 'dismiss-lesson', id: id }); }
        };
      });
      document.querySelectorAll('[data-audience]').forEach(function (box) {
        box.onchange = function () {
          const entry = box.closest('[data-id]');
          const names = Array.from(entry.querySelectorAll('[data-audience]'))
            .filter(function (each) { return each.checked; })
            .map(function (each) { return each.getAttribute('data-audience-name'); });
          send({ type: 'set-audience', id: entry.getAttribute('data-id'), names: names });
        };
      });
    }
    function cssEscape(value) { return String(value).replace(/["\\\\]/g, '\\\\$&'); }
    function esc(value) { return String(value == null ? '' : value).replace(/[&<>"']/g, function (ch) { return ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[ch]; }); }
    vscode.postMessage({ type: 'ready' });
  </script>
</body>
</html>`;
  }
}
