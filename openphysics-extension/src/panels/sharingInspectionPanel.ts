import * as vscode from "vscode";

import { fillText, SHARING_TEXT, type RecordComparison } from "../sharingModel";
import { listRowStyles } from "../listRowView";
import type { SharingReference } from "../types";
import { OpenPhysicsWebviewPanel, WebviewPanelOptions } from "./webviewPanelBase";
import { baseStyles, escapeHtml, nonce } from "./shared";

const T = SHARING_TEXT;

/**
 * The text helpers both sharing webviews' scripts use, set into each: `esc`
 * escapes text for markup, `fill` fills a template with text, and `sentence`
 * fills one with markup, each part isolated from the sentence around it as
 * `bdi` isolates a name.
 */
export const SHARING_SCRIPT_HELPERS = `
    function esc(value) {
      return String(value == null ? '' : value)
        .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
    }
    function fill(template, values) {
      return String(template).replace(/\\{(\\w+)\\}/g, function (marker, name) {
        return Object.prototype.hasOwnProperty.call(values, name) ? String(values[name]) : marker;
      });
    }
    /** Markup isolated from the direction of the text around it. */
    function bdi(html) { return '<bdi>' + html + '</bdi>'; }
    /** A template filled with markup: its own text escaped, each named part
     *  given as markup already escaped and isolated from the text around it. */
    function sentence(template, parts) {
      return String(template).split(/(\\{\\w+\\})/).map(function (piece) {
        const named = /^\\{(\\w+)\\}$/.exec(piece);
        return named && Object.prototype.hasOwnProperty.call(parts, named[1]) ? bdi(parts[named[1]]) : esc(piece);
      }).join('');
    }
`;

/** One version an inspection shows: the side it is read from and its role,
 *  and its content, or why there is none; `references` names the units its
 *  record's references name. */
export interface SharingInspectionColumn {
  title: string;
  content?: unknown;
  references?: SharingReference[];
  absent?: string;
  error?: string;
  /** Why some of the version's content is not shown. */
  note?: string;
  databaseWarning?: string;
}

/** A unit the inspection can open next: a related record or a contents row. */
export interface SharingInspectionLink {
  family: string;
  id: string;
  name: string;
  checkpoint: string;
}

/**
 * What the inspection shows, as the Sharing panel composes it: the unit by its
 * name with its identity as detail, the checkpoint it is read from, each
 * version beside the others, and their comparison where two or more are
 * present — the fields that differ, marked, and those that agree.
 */
export interface SharingInspectionView {
  /** Counts the inspections the Sharing panel opened: a new one takes the focus. */
  opened: number;
  generation: number;
  interactive: boolean;
  name: string;
  family: string;
  detail: string;
  /** The checkpoint read, by name, and its id, whose contents can be browsed. */
  checkpoint: string;
  checkpointId: string;
  loading: boolean;
  browseAvailable?: boolean;
  error?: string;
  /** A comparison whose preview set it aside or no longer offers it. */
  retired?: "choice" | "unit";
  preview?: { id: string; published: boolean };
  note?: string;
  columns: SharingInspectionColumn[];
  comparison?: RecordComparison;
  /** Records the inspection shows beside the versions, uncompared. */
  others?: SharingInspectionColumn[];
  members?: Array<{ path: string; size?: number; object?: string }>;
  related?: SharingInspectionLink[];
  contents?: { checkpoint: string; databaseWarning?: string; rows: SharingInspectionLink[] };
}

export interface SharingInspectionDeps {
  /** A message the inspection's webview sent, for the Sharing panel to act on. */
  onMessage: (message: any, senderCurrent: () => boolean) => Promise<void> | void;
  /** The user closed the inspection. */
  onClosed: () => void;
}

/**
 * The inspection of one unit a sharing view names, in an editor of its own
 * beside the Sharing panel, reused from one inspection to the next so the
 * Sharing panel keeps its place. The Sharing panel owns what is inspected;
 * this view renders it and hands every request back.
 */
export class SharingInspectionPanel extends OpenPhysicsWebviewPanel {
  /** Editor view type. The revival registry in `extension.ts` keys on it. */
  static readonly viewType = "openphysicsSharingInspection";

  protected readonly options: WebviewPanelOptions = {
    viewType: SharingInspectionPanel.viewType,
    title: fillText(T.inspectionPanelTitle, { name: "" }).trim(),
    viewColumn: vscode.ViewColumn.Beside,
  };

  /** Set while the Sharing panel closes the inspection itself. */
  private closing = false;
  private lastControls?: { generation: number; previewId: string; interactive: boolean; waiting: boolean };

  constructor(private readonly deps: SharingInspectionDeps) {
    super();
  }

  /** Show `view`, opening the inspection beside the Sharing panel or
   *  revealing it where it stands. */
  show(view: SharingInspectionView): void {
    this.ensurePanel();
    this.update(view);
  }

  /** Show `view` where the inspection is open, without revealing it. */
  update(view: SharingInspectionView): void {
    if (!this.isOpen) {
      return;
    }
    this.setTitle(fillText(T.inspectionPanelTitle, { name: view.name }));
    this.lastControls = view.preview ? {generation: view.generation, previewId: view.preview.id,
      interactive: view.interactive, waiting: view.note === T.reviewEvidenceWaiting} : undefined;
    this.post("inspection", { view });
  }

  /** Close the inspection, as the Sharing panel does when what it showed
   *  belongs to an origin no longer shown. */
  close(): void {
    if (!this.isOpen) {
      return;
    }
    this.closing = true;
    this.dispose();
  }

  protected onPanelDisposed(): void {
    const asked = !this.closing;
    this.closing = false;
    if (asked) {
      this.deps.onClosed();
    }
  }

  controls(generation: number, previewId: string, interactive: boolean, waiting: boolean): void {
    const previous = this.lastControls;
    if (previous?.generation === generation && previous.previewId === previewId &&
        previous.interactive === interactive && previous.waiting === waiting) return;
    this.lastControls = {generation, previewId, interactive, waiting};
    this.post("inspection_controls", this.lastControls);
  }

  protected async handleMessage(message: any, senderCurrent: () => boolean): Promise<void> {
    if (message?.type === "close_inspection") {
      this.dispose();
      return;
    }
    await this.deps.onMessage(message, senderCurrent);
  }

  protected renderHtml(webview: vscode.Webview): string {
    const scriptNonce = nonce();
    const text = (key: keyof typeof T): string => escapeHtml(T[key] as string);
    const textJson = JSON.stringify(T).replace(/</g, "\\u003c");
    return /* html */ `
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-${scriptNonce}'; style-src 'unsafe-inline' ${webview.cspSource}; font-src ${webview.cspSource} data:;" />
  <style>
    ${baseStyles()}
    ${listRowStyles()}
    .sh-head { display: flex; gap: 8px; align-items: baseline; flex-wrap: wrap; margin-bottom: 4px; }
    .sh-head strong { font-size: 14px; }
    .notice { color: var(--vscode-descriptionForeground); font-size: 12px; margin: 6px 0; }
    .error-line { color: var(--vscode-errorForeground); font-size: 12px; margin: 6px 0; }
    .warnings { border-left: 3px solid var(--vscode-editorWarning-foreground); padding: 4px 8px; margin: 6px 0; font-size: 12px; }
    .sh-sub { font-size: 11px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.04em; color: var(--vscode-descriptionForeground); margin: 10px 0 4px; }
    .sh-columns { display: grid; grid-template-columns: repeat(var(--sh-columns, 2), minmax(0, 1fr)); gap: 12px; }
    .sh-columns > section { min-width: 0; }
    .sh-columns h3 { font-size: 12px; margin: 6px 0; overflow-wrap: anywhere; }
    .sh-value { white-space: pre-wrap; overflow-wrap: anywhere; font-family: var(--vscode-editor-font-family, monospace); font-size: 12px; margin: 0; }
    .sh-ln { min-height: 1.2em; }
    .sh-ln-removed { background: var(--vscode-diffEditor-removedLineBackground, rgba(255,0,0,0.12)); }
    .sh-ln-added { background: var(--vscode-diffEditor-insertedLineBackground, rgba(0,255,0,0.12)); }
    del { background: var(--vscode-diffEditor-removedTextBackground, rgba(255,0,0,0.3)); text-decoration: line-through; }
    ins { background: var(--vscode-diffEditor-insertedTextBackground, rgba(0,255,0,0.3)); text-decoration: none; }
    button[data-preview-id][aria-disabled="true"] { color: var(--vscode-disabledForeground); cursor: default; text-decoration: none; }
    .sh-absent { color: var(--vscode-descriptionForeground); font-style: italic; font-size: 12px; }
    details summary { cursor: pointer; margin: 8px 0; }
    .sh-content-list { max-height: 320px; overflow-y: auto; padding-left: 18px; }
    .sh-content-list li, .sh-links li { overflow-wrap: anywhere; font-size: 12px; }
    .sh-refs { font-size: 12px; overflow-wrap: anywhere; }
    #contentsFilter { max-width: 100%; box-sizing: border-box; }
    @media (max-width: 560px) { .sh-columns { grid-template-columns: minmax(0, 1fr); } }
  </style>
</head>
<body>
  <div class="panel">
    <div class="sh-head">
      <strong id="inspectionTitle" tabindex="-1"></strong>
      <span id="inspectionFamily" class="muted"></span>
      <span class="spacer"></span>
      <button id="closeInspection" class="secondary">${text("closeInspection")}</button>
    </div>
    <div id="inspectionDetail" class="muted"></div>
    <div id="inspectionCheckpoint" class="muted"></div>
    <div id="inspectedContent" aria-live="polite"><div class="notice">${text("inspectionEmpty")}</div></div>
    <details id="contentsBrowser" hidden><summary>${text("researchAndEvidence")}</summary>
      <label>${text("findRecord")} <input id="contentsFilter" type="search" placeholder="${text("findRecordPlaceholder")}" /></label>
      <div id="contentsList"></div>
    </details>
  </div>
  <script nonce="${scriptNonce}">
    const vscode = acquireVsCodeApi();
    const T = ${textJson};
    let last = null;
    let opened = null;
    /** The folded sections the reader opened, kept while one inspection is
     *  shown, through every update it takes. */
    const openFolds = new Set();
    function fold(name) { return openFolds.has(name) ? ' open' : ''; }
    const el = (id) => document.getElementById(id);
    ${SHARING_SCRIPT_HELPERS}
    /** A unit by its name, opening its inspection; its identity as the tooltip. */
    function link(item, preview) {
      return '<button class="op-link-action" data-inspect-family="' + esc(item.family) + '" data-inspect-id="' + esc(item.id) +
        '" data-generation="' + last.generation + '" data-inspect-checkpoint="' + esc(item.checkpoint) + '" data-inspect-name="' + esc(item.name) +
        '" title="' + esc(item.id) + '"' +
        (preview ? ' data-preview-id="' + esc(preview.id) + '" data-published="' + preview.published + '"' : '') +
        '>' + bdi(esc(item.name)) + '</button>';
    }
    /** The field of a record a reference's field steps from. */
    function topField(field) { return String(field).split(/[.[]/)[0]; }
    /** The units a version's references name in a field, each by name. */
    function referred(column, field) {
      return ((column && column.references) || []).filter((ref) => topField(ref.field) === field);
    }
    /** References as named links; where another version's are given, each
     *  one that version lacks marked with the \`mark\` element. */
    function refsHtml(refs, other, mark) {
      const held = new Set((other || []).map((ref) => ref.family + ':' + ref.id));
      return '<div class="sh-refs">' + refs.map((ref) => {
        const html = link(Object.assign({}, ref, { checkpoint: last.checkpointId }), last.preview);
        return other && !held.has(ref.family + ':' + ref.id) ? '<' + mark + '>' + html + '</' + mark + '>' : html;
      }).join(', ') + '</div>';
    }
    /** Whether every reference in a field is the field itself, whose names then
     *  show in place of its value. */
    function inPlace(refs, field) { return refs.length > 0 && refs.every((ref) => ref.field === field); }
    /** A compared value: its lines, each changed one marked, its changed words
     *  marked inside it. */
    function linesHtml(lines) {
      return '<pre class="sh-value">' + lines.map((line) =>
        '<div class="sh-ln' + (line.mark ? ' sh-ln-' + line.mark : '') + '"' + (line.mark ? ' data-line="' + line.mark + '"' : '') + '>' +
          line.segments.map((part) => part.mark === 'removed' ? '<del>' + esc(part.text) + '</del>'
            : part.mark === 'added' ? '<ins>' + esc(part.text) + '</ins>' : esc(part.text)).join('') +
        '</div>').join('') + '</pre>';
    }
    function valueHtml(value) {
      if (!value.present) { return '<div class="sh-absent">—</div>'; }
      return value.lines ? linesHtml(value.lines) : '<pre class="sh-value">' + esc(value.text) + '</pre>';
    }
    function columnsHtml(columns, body, titled) {
      return '<div class="sh-columns" style="--sh-columns: ' + columns.length + '">' +
        columns.map((column, index) => '<section data-column="' + index + '">' +
          (titled ? '<h3>' + esc(column.title) + '</h3>' + (column.note ? '<div class="notice">' + esc(column.note) + '</div>' : '') : '') +
          body(column, index) + '</section>').join('') +
        '</div>';
    }
    /** The units a field refers to, below its value, where its value is not
     *  their names. */
    function referredHtml(refs) {
      return refs.length ? '<div class="muted">' + esc(T.refersTo) + '</div>' + refsHtml(refs) : '';
    }
    /** Every field of one version, its text as it stands, a reference by the
     *  name of the unit it names; a file's bytes as text where they are,
     *  otherwise by size alone. */
    function recordHtml(column) {
      const content = column.content;
      if (content == null || typeof content !== 'object') { return '<pre class="sh-value">' + esc(content) + '</pre>'; }
      const textual = content.encoding === 'utf-8' || content.size === undefined;
      const sized = content.size !== undefined && !textual
        ? '<div class="muted">' + esc(fill(T.bytes, { size: content.size })) + ' · ' +
          esc(content.encoding === 'base64' ? T.binaryContent : T.inspectionLimit) + '</div>' : '';
      return sized + Object.keys(content).filter((key) =>
        (key !== 'members' || last.preview) && key !== 'encoding' && (textual || key !== 'data')
      ).map((key) => {
        const value = content[key];
        const refs = referred(column, key);
        return '<div class="sh-sub">' + esc(key) + '</div>' + (inPlace(refs, key) ? refsHtml(refs)
          : '<pre class="sh-value">' + esc(typeof value === 'string' ? value : JSON.stringify(value, null, 2)) + '</pre>' + referredHtml(refs));
      }).join('');
    }
    /** One compared field, each version's value beside the others'; a
     *  reference by the names of the units it names, each one the first
     *  version lacks, or the other lacks of the first's, marked. */
    function fieldHtml(view, field, attribute) {
      const refs = view.columns.map((column) => referred(column, field.field));
      const named = refs.some((list) => inPlace(list, field.field));
      return '<div ' + attribute + '="' + esc(field.field) + '"><div class="sh-sub">' + esc(field.field) + '</div>' +
        (field.lineEndings ? '<div class="notice" data-line-endings>' + esc(T.lineEndings) + '</div>' : '') +
        columnsHtml(view.columns, (_column, index) => named
          ? refsHtml(refs[index], field.same ? null : refs[index === 0 ? 1 : 0], index === 0 ? 'del' : 'ins')
          : valueHtml(field.values[index]) + referredHtml(refs[index]), false) + '</div>';
    }
    function comparisonHtml(view) {
      const comparison = view.comparison;
      let html = columnsHtml(view.columns, () => '', true);
      if (!comparison.differing.length) { html += '<div class="notice" data-versions-agree>' + esc(T.versionsAgree) + '</div>'; }
      html += comparison.differing.map((field) => fieldHtml(view, field, 'data-differing')).join('');
      if ((comparison.undecided || []).length) {
        html += '<details data-undecided data-fold="undecided"' + fold('undecided') + '><summary>' + esc(fill(T.undecidedFields, { count: comparison.undecided.length })) + '</summary>' +
          comparison.undecided.map((field) => fieldHtml(view, field, 'data-undecided-field')).join('') + '</details>';
      }
      if (comparison.agreeing.length) {
        html += '<details data-agreeing data-fold="agreeing"' + fold('agreeing') + '><summary>' + esc(fill(T.agreeingFields, { count: comparison.agreeing.length })) + '</summary>' +
          comparison.agreeing.map((field) => {
            if (view.preview && field.field.startsWith(T.reviewMembers + ' / ')) {
              return fieldHtml(view, field, 'data-agreeing-field');
            }
            const value = field.values.find((item) => item.present);
            const refs = referred(view.columns[0], field.field);
            return '<div data-agreeing-field="' + esc(field.field) + '"><div class="sh-sub">' + esc(field.field) + '</div>' +
              (inPlace(refs, field.field) ? refsHtml(refs)
                : '<pre class="sh-value">' + esc(value ? value.text : '') + '</pre>' + referredHtml(refs)) + '</div>';
          }).join('') + '</details>';
      }
      return html;
    }
    function bodyHtml(view) {
      if (view.loading) { return '<div role="status">' + esc(T.loadingContents) + '</div>'; }
      let html = '';
      if (view.retired) {
        const notice = view.retired === 'choice' ? T.retiredInspection : T.retiredPreviewInspection;
        return '<div class="notice" data-retired>' + esc(notice) + '</div>';
      }
      if (view.error) { html += '<div class="error-line" data-read-error>' + esc(view.error) + '</div>'; }
      if (view.note) { html += '<div class="notice" data-read-note>' + esc(view.note) + '</div>'; }
      for (const column of view.columns) {
        if (column.databaseWarning) { html += '<div class="warnings">' + esc(column.databaseWarning) + '</div>'; }
      }
      const records = (columns) => columnsHtml(columns, (column) => column.error ? '<div class="error-line">' + esc(column.error) + '</div>'
        : column.absent ? '<div class="sh-absent">' + esc(column.absent) + '</div>' : recordHtml(column), true);
      if (view.comparison) {
        html += comparisonHtml(view);
      } else if (view.columns.length) {
        html += records(view.columns);
      }
      if (view.others && view.others.length) {
        html += '<div data-others>' + records(view.others) + '</div>';
      }
      if (!view.preview && view.members && view.members.length) {
        html += '<ul class="sh-links">' + view.members.map((member) => '<li><button class="op-link-action" data-generation="' + view.generation + '" data-inspect-member="' + esc(member.path) + '"' +
          (member.object ? ' title="' + esc(member.object) + '"' : '') + '>' + bdi(esc(member.path)) + '</button>' +
          (member.size == null ? '' : ' · ' + esc(fill(T.bytes, { size: member.size }))) + '</li>').join('') + '</ul>';
      }
      if (!view.contents && view.browseAvailable !== false) {
        html += '<button class="op-link-action" data-generation="' + view.generation + '"' +
          (view.preview ? ' data-preview-id="' + esc(view.preview.id) + '"' : '') + ' data-browse-checkpoint="' + esc(view.checkpointId) + '">' + esc(T.browseEvidence) + '</button>';
      }
      if (view.related && view.related.length) {
        html += '<div class="sh-sub">' + esc(T.relatedEvidence) + '</div><ul class="sh-links">' +
          view.related.map((item) => '<li>' + link(item) + ' <span class="muted">' + esc(item.family) + '</span></li>').join('') + '</ul>';
      }
      return html;
    }
    function renderContents() {
      const contents = last && last.contents;
      el('contentsBrowser').hidden = !contents;
      if (!contents) { el('contentsList').innerHTML = ''; return; }
      const query = el('contentsFilter').value.trim().toLowerCase();
      const rows = contents.rows.filter((row) => [row.family, row.name, row.id].join(' ').toLowerCase().includes(query));
      el('contentsList').innerHTML = (contents.databaseWarning ? '<div class="warnings">' + esc(contents.databaseWarning) + '</div>' : '') +
        '<div class="muted">' + esc(fill(T.recordCount, { count: rows.length })) + (rows.length > 100 ? ' · ' + esc(T.firstRecords) : '') + '</div>' +
        '<ul class="sh-content-list">' + rows.slice(0, 100).map((row) => '<li>' + link(row) + ' <span class="muted">' + esc(row.family) + '</span></li>').join('') + '</ul>';
    }
    function updateControls(interactive) {
      for (const button of document.querySelectorAll('button[data-preview-id]')) {
        if (interactive) button.removeAttribute('aria-disabled');
        else button.setAttribute('aria-disabled', 'true');
      }
    }
    function render(previous) {
      const view = last;
      const fresh = opened !== view.opened;
      if (fresh) { openFolds.clear(); }
      el('inspectionTitle').textContent = view.name;
      el('inspectionTitle').title = view.detail;
      el('inspectionFamily').textContent = view.family;
      el('inspectionDetail').textContent = view.detail;
      el('inspectionCheckpoint').textContent = view.checkpoint;
      el('inspectedContent').innerHTML = bodyHtml(view);
      renderContents();
      updateControls(view.interactive);
      if (fresh) {
        opened = view.opened;
        if (!view.family || !view.contents || view.contents.checkpoint !== previous?.contents?.checkpoint) {
          el('contentsBrowser').open = !view.family;
        }
        el('inspectionTitle').focus();
      }
    }
    el('contentsFilter').addEventListener('input', renderContents);
    el('inspectedContent').addEventListener('toggle', (ev) => {
      const name = ev.target.getAttribute && ev.target.getAttribute('data-fold');
      if (!name) { return; }
      if (ev.target.open) { openFolds.add(name); } else { openFolds.delete(name); }
    }, true);
    el('closeInspection').addEventListener('click', () => vscode.postMessage({ type: 'close_inspection' }));
    const unavailable = (ev) => ev.target.closest('button[data-preview-id][aria-disabled="true"]');
    for (const type of ['keydown', 'keyup']) {
      document.addEventListener(type, ev => {
        if ((ev.key === 'Enter' || ev.key === ' ') && unavailable(ev)) ev.preventDefault();
      });
    }
    document.addEventListener('click', (ev) => {
      if (unavailable(ev)) { ev.preventDefault(); return; }
      const inspect = ev.target.closest('[data-inspect-family]');
      if (inspect) {
        if (inspect.disabled) return;
        const unit = { generation: Number(inspect.dataset.generation), family: inspect.dataset.inspectFamily, id: inspect.dataset.inspectId, name: inspect.dataset.inspectName };
        if (inspect.dataset.previewId) {
          vscode.postMessage({ type: 'inspect_preview_ref', previewId: inspect.dataset.previewId,
            published: inspect.dataset.published === 'true', ...unit });
        } else {
          vscode.postMessage({ type: 'inspect_unit', checkpoint: inspect.dataset.inspectCheckpoint, ...unit });
        }
        return;
      }
      const member = ev.target.closest('[data-inspect-member]');
      if (member) { vscode.postMessage({ type: 'inspect_member', generation: Number(member.dataset.generation), member: member.dataset.inspectMember }); return; }
      const browse = ev.target.closest('[data-browse-checkpoint]');
      if (browse && !browse.disabled) vscode.postMessage({ type: 'browse', generation: Number(browse.dataset.generation),
        checkpoint: browse.dataset.browseCheckpoint, ...(browse.dataset.previewId ? {previewId: browse.dataset.previewId} : {}) });
    });
    window.addEventListener('message', (event) => {
      const msg = event.data;
      if (msg?.type === 'inspection_controls' && last?.generation === msg.generation && last.preview?.id === msg.previewId) {
        updateControls(msg.interactive);
        if (msg.waiting) {
          el('inspectedContent').querySelector('[data-read-error]')?.remove();
          const note = el('inspectedContent').querySelector('[data-read-note]');
          if (note && note.textContent !== T.reviewEvidenceWaiting) note.textContent = T.reviewEvidenceWaiting;
        }
      }
      if (msg && msg.type === 'inspection') {
        const previous = last;
        last = msg.view;
        render(previous);
      }
    });
    vscode.postMessage({ type: 'ready' });
  </script>
</body>
</html>`;
  }
}
