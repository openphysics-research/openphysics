import { AGENT_NODE_EDITS_HELP, FLAG_REPAIR_HELP, OWN_FLAG_CLEAR_HELP, readFlagPresentation } from "./flagView";

/**
 * Node inspector webview view layer — the stylesheet and client runtime the
 * panel inlines, kept vscode-free so the node:test suite can render it in jsdom
 * and a browser harness can be assembled from the same strings. The
 * smart-field runtime it calls into is a bundle the panel
 * loads by URI (`panels/smartField.ts`), not another inlined string.
 *
 * Visual language follows the graph viewer's workbench: semantic
 * chips on the shared token palette, uppercase section rails, dependency rows
 * with status chips, dependent chips, state-gated actions. The inspector is
 * the deep flag-resolution surface, so it keeps the full
 * ledger the drawer omits: notes, annotations, provenance, attribution, change
 * history, and the flag-resolution flow.
 *
 * Editing follows the spec's cross-cutting mechanics: description, statement,
 * notes, and annotation bodies are smart-fields (idle-autosave + flush-on-blur,
 * render-on-blur TeX); the only buttons are semantic actions.
 */

import { HUMANIZE_LABEL_SCRIPT } from "./labels";
import { baseStyles } from "./panelStyles";
import { tokensCss } from "./webview/graph/tokens";

/** The salvage-vs-discard decision guide the flag card points the user at. */
export const RESOLVE_FLAG_GUIDE = "openphysics-resolve-flag";

/** Node text fields edited in-place as smart-fields (`node:<label>:<field>`). */
export const NODE_SMARTFIELDS = ["description", "content", "notes"] as const;

export function nodeInspectorStyles(): string {
  return `
    ${tokensCss()}
    ${baseStyles()}
    #content { max-width: 860px; margin: 0 auto; padding: 12px 18px 48px; box-sizing: border-box; }

    .jump { margin: 2px 0 10px; }
    .jump summary { cursor: pointer; color: var(--vscode-descriptionForeground); font-size: 11.5px; user-select: none; }
    .jump .row { display: flex; gap: 6px; margin-top: 6px; }
    .jump input { flex: 1; }

    .head h2 { margin: 0 0 6px; font-size: 16px; overflow-wrap: anywhere; }
    .label-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 6px;
      font-size: 11.5px; color: var(--vscode-descriptionForeground); }
    code.copy { font-family: var(--vscode-editor-font-family, monospace); cursor: copy;
      text-decoration: underline dotted; }

    .chips { display: flex; flex-wrap: wrap; gap: 4px; }
    .chip { border: 1px solid var(--vscode-panel-border); border-radius: 999px; padding: 1px 8px;
      font-size: 11px; white-space: nowrap; }
    .chip.ok { color: var(--ok); border-color: var(--ok); }
    .chip.warm { color: var(--warm); border-color: var(--warm); }
    .chip.bad { color: var(--bad); border-color: var(--bad); }
    .chip.pin { color: var(--pin-hi); border-color: var(--pin-hi); }
    /* A tag is free text: its chip wraps a long one rather than widening the page. */
    .chip.tag-chip { white-space: normal; overflow-wrap: anywhere; max-width: 100%; box-sizing: border-box; }
    .tag-chip button.quiet { margin-left: 2px; padding: 0 1px; font-size: 12px; line-height: 1; }
    .tag-add { margin: 4px 0 8px; }
    .tag-add input { width: 100%; max-width: 320px; box-sizing: border-box; }

    .rail { margin: 20px 0 6px; font-weight: 600; font-size: 11px; letter-spacing: 0.06em;
      text-transform: uppercase; color: var(--vscode-descriptionForeground); }
    .hint { margin: 0 0 6px; font-size: 11.5px; color: var(--vscode-descriptionForeground); }

    .duo { display: grid; grid-template-columns: 1fr 1fr; gap: 0 24px; }
    @media (max-width: 640px) { .duo { grid-template-columns: 1fr; } }

    .line { margin: 3px 0; font-size: 12px; overflow-wrap: anywhere; }
    .vars { display: flex; flex-wrap: wrap; gap: 3px 10px; }
    .var { font-family: var(--vscode-editor-font-family, monospace); font-size: 11.5px;
      border-bottom: 1px dotted var(--vscode-descriptionForeground); cursor: pointer; }
    .var:hover { color: var(--pin-hi); border-bottom-color: var(--pin-hi); }
    .assume, .own-assume { margin: 0 0 5px; overflow-wrap: anywhere; }
    .assume:last-child, .own-assume:last-child, .shadow:last-child { margin-bottom: 0; }
    .assume .dep-chip, .shadow .dep-chip { margin-left: 6px; font-size: 10.5px; }
    .shadow { margin: 0 0 5px; color: var(--warm); overflow-wrap: anywhere; }

    .dep { display: flex; align-items: center; gap: 8px; border: 1px solid var(--vscode-panel-border);
      border-radius: 5px; padding: 4px 8px; margin: 4px 0; cursor: pointer; }
    .dep:hover { border-color: var(--pin-hi); }
    .dep .name { flex: 1; overflow-wrap: anywhere; }
    .dep-chips { display: flex; flex-wrap: wrap; gap: 4px; }
    .dep-chip { border: 1px solid var(--vscode-panel-border); border-radius: 999px; padding: 1px 8px;
      font-size: 11px; cursor: pointer; white-space: nowrap; max-width: 100%;
      overflow: hidden; text-overflow: ellipsis; }
    .dep-chip:hover { border-color: var(--pin-hi); color: var(--pin-hi); }
    .dep-chip.bad { color: var(--bad); border-color: var(--bad); }

    .action-row { display: flex; gap: 6px; flex-wrap: wrap; }
    .action-row button { color: var(--vscode-button-secondaryForeground);
      background: var(--vscode-button-secondaryBackground);
      border: 1px solid var(--vscode-panel-border); border-radius: 4px; padding: 3px 10px; }
    .action-row button.danger { color: var(--bad); border-color: var(--bad); background: none; }

    .flag-flow { border: 1px solid var(--warm); border-radius: 6px; padding: 10px 12px; margin: 12px 0; }
    .flag-flow .rail { margin-top: 0; }
    /* Pending node-edit proposals, in the flag card's position and idiom — the
       yellow the graph outlines a proposed node in. The diff itself is never
       inlined here: the box names the proposals and links to the panel. */
    .proposal-flow { border: 1px solid var(--propose); border-radius: 6px; padding: 10px 12px; margin: 12px 0; }
    .proposal-flow .rail { margin-top: 0; }
    .proposal-flow .chips { margin-bottom: 6px; }
    .proposal-flow .chip.propose { color: var(--propose); border-color: var(--propose); }
    .linklike { font: inherit; color: var(--vscode-textLink-foreground); cursor: pointer;
      background: none; border: none; padding: 0; text-align: left; }
    .linklike:hover { text-decoration: underline; }
    .flag-meta { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 6px; }
    /* A draft's standing Critic verdict, in a group of its own. Where it
       applies no longer it stands in a dashed box of the panel's border
       colour, its line and what changed in muted text; it is not coloured by
       its word. */
    .verdict { margin: 8px 0; }
    .verdict-lapsed { border: 1px dashed var(--vscode-panel-border); border-radius: 6px; padding: 8px 10px; }
    .verdict-fold { margin: 4px 0; }
    .verdict-fold summary { cursor: pointer; font-size: 12px; }
    .judgment-ok { border: 1px solid var(--ok); border-radius: 6px; padding: 6px 10px; margin: 8px 0; }
    /* Flag prose is authored text: keep its line breaks the way a smart-field
       view does, since OPSmartField.renderReaderInto fills these two spans.
       The reader style the panel writes after this sheet sets .op-reader to
       white-space: normal at the same weight, so each prose mount also carries
       the rule on itself (PROSE_MOUNT in the client script). */
    [data-tex-flag-reason], [data-tex-clear-feedback] { white-space: pre-wrap; }
    .repair-row { display: flex; align-items: center; gap: 8px; margin: 8px 0; }
    .switch { cursor: pointer; }
    .decision { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin: 8px 0; }
    @media (max-width: 640px) { .decision { grid-template-columns: 1fr; } }
    .decision .opt { border: 1px solid var(--vscode-panel-border); border-radius: 5px; padding: 8px 10px; }
    .decision .opt h4 { margin: 0 0 4px; font-size: 12px; }
    .decision .opt p { margin: 0; }
    .handoff { background: var(--vscode-textBlockQuote-background);
      border-left: 3px solid var(--vscode-textBlockQuote-border); padding: 6px 10px; margin: 8px 0; }
    .invoke { font-family: var(--vscode-editor-font-family, monospace); }

    .ann { border: 1px solid var(--vscode-panel-border); border-radius: 6px; padding: 8px 10px; margin: 8px 0; }
    .ann-meta { display: flex; align-items: baseline; gap: 8px; font-size: 11px;
      color: var(--vscode-descriptionForeground); margin-bottom: 4px; }
    button.quiet { color: var(--vscode-descriptionForeground); background: none; border: none;
      cursor: pointer; padding: 0 2px; font-size: 11px; margin-left: auto; }
    button.quiet:hover { color: var(--bad); }
    .compose { display: flex; flex-direction: column; gap: 6px; margin-top: 8px; }
    .compose textarea { min-height: 52px; resize: vertical; }
    .compose button { align-self: flex-start; }

    details.prov { margin: 6px 0; }
    details.prov summary { cursor: pointer; font-size: 12px; }
    .prov-body { margin: 6px 0 0 14px; display: flex; flex-direction: column; gap: 6px; font-size: 12px; }

    /* shared key-column minimum (clears the longest key, "adds assumptions")
       so every kv grid on the page shares one value edge */
    .kv { display: grid; grid-template-columns: minmax(132px, max-content) 1fr; gap: 4px 14px; font-size: 12px; margin: 4px 0 10px; }
    .kv .k { color: var(--vscode-descriptionForeground); white-space: nowrap; }
    .kv .k.warm { color: var(--warm); }
    .kv .v { overflow-wrap: anywhere; }
    .kv .v.mono { font-family: var(--vscode-editor-font-family, monospace); font-size: 11.5px; }

    .hist { display: grid; grid-template-columns: max-content max-content max-content 1fr;
      gap: 2px 12px; font-size: 12px; align-items: baseline; }
    .hist .when { color: var(--vscode-descriptionForeground); font-variant-numeric: tabular-nums;
      white-space: nowrap; }
    .hist .op { font-weight: 600; }
    .hist .fld { font-family: var(--vscode-editor-font-family, monospace); font-size: 11.5px; }
    .mono { font-family: var(--vscode-editor-font-family, monospace); }

    textarea { width: 100%; min-height: 64px; box-sizing: border-box; }
  `;
}

export function nodeInspectorClientScript(): string {
  return `
    const vscode = acquireVsCodeApi();
    const flagPresentation = ${readFlagPresentation.toString()};
    OPSmartField.init(vscode);
    ${HUMANIZE_LABEL_SCRIPT}
    // Two readings of the same pair of settings. The checkboxes show and write
    // the stored leaf; the copy beside them says what agents may do right now,
    // which the umbrella setting can raise without touching either leaf.
    let flagRepairOn = false;
    let autoNodeEditsOn = false;
    let flagClearOn = false;
    let autoNodeEditsInForce = false;
    let flagClearInForce = false;
    let sfValues = {};
    let mountedFields = new Map();
    let renderedSubject = null;
    let pendingNode = null;
    let editExitTimer = null;
    // Pending node-edit proposals against this subject, as the host read them.
    let proposals = [];
    /** Raw texts the render's mounts stand for, in mount order: the rationale
     *  previews from proposalFlow, the assumptions from upstreamScope, the
     *  node's own assumptions from ownScope, and the variables both scopes name. */
    let proposalPreviews = [];
    let assumeTexts = [];
    let ownAssumeTexts = [];
    let varTexts = [];
    // The project's tags the tag control offers, as the host last sent them;
    // every render writes them into the input's list.
    let offeredTags = [];
    // The stored label of the stable node the page shows, which a tag message
    // names; empty where the page shows no stable node.
    let pageLabel = '';
    // The tag input's text as it stood when the page sent an add, until the
    // edit's answer takes it off the input; a remove forgets it, having sent
    // nothing from the input.
    let sentTagText = null;
    // What the flag hand-off line writes before the guide's name: the
    // provider's skill prefix, or nothing where no provider is known.
    let skillPrefix = '';
    // The Critic verdict folds that stand open, each by the Critic's key, the
    // round and the fold, for the subject the page shows: every redraw of that
    // subject puts them back, and another subject starts them closed.
    let openVerdictFolds = new Set();
    let verdictFoldSubject = null;
    /** The feedback and diff texts the verdict block's mounts stand for. */
    let verdictTexts = [];
    const clearing = new Set();
    // Agent prose keeps its line breaks. On the element, since the shared
    // reader style's white-space: normal follows the page's own rules.
    const PROSE_MOUNT = ' style="white-space: pre-wrap"';

    window.addEventListener('message', event => {
      const message = event.data;
      if (message.type === 'clear-flag-finished') {
        clearing.delete(message.label);
        const clear = document.querySelector('[data-action="clear-flag"]');
        if (clear?.getAttribute('data-label') === message.label) clear.disabled = false;
        return;
      }
      if (OPSmartField.applyMessage(message)) {
        if (editExitTimer === null) drawPendingNode();
        return;
      }
      if (message.type === 'offered-tags') {
        offeredTags = Array.isArray(message.tags) ? message.tags.map(String) : [];
        fillTagOptions();
      }
      if (message.type === 'node') {
        if (pendingNode?.type === 'node' && subjectOf(pendingNode.detail) === subjectOf(message.detail) && pendingNode.tagEditAnswer) {
          message.tagEditAnswer = true;
        }
        pendingNode = message;
        if (editExitTimer === null) drawPendingNode();
      }
      if (message.type === 'empty') {
        pendingNode = message;
        const active = document.activeElement;
        if (active?.matches('.op-sf-input')) active.blur();
        drawPendingNode();
      }
    });

    // Capture blur from a smart-field editor, including the blur after Escape.
    // Let the click that moved focus finish before replacing its DOM target.
    document.getElementById('content').addEventListener('blur', event => {
      if (!event.target.matches('.op-sf-input')) return;
      clearTimeout(editExitTimer);
      editExitTimer = setTimeout(() => {
        editExitTimer = null;
        drawPendingNode();
      }, 150);
    }, true);
    document.getElementById('content').addEventListener('click', event => {
      if (event.target.closest('.op-sf-conflict-actions') && editExitTimer === null) drawPendingNode();
    });

    function subjectOf(detail) {
      return detail.draft_handle || (detail.node || detail).label || '';
    }

    function drawPendingNode() {
      if (!pendingNode || OPSmartField.isEditing()) return;
      const message = pendingNode;
      const subject = message.type === 'empty' ? null : subjectOf(message.detail);
      // The old field still owns its replies and may have to send a second
      // save against the revision returned by the first one.
      if (subject !== renderedSubject &&
          [...mountedFields.values()].some(field => field.handle.hasPendingChanges())) return;
      pendingNode = null;
      if (message.type === 'empty') {
        renderEmpty();
        return;
      }
      const kept = keptTagInput(message);
      renderNode(message.detail, message.blame, message.context, message);
      restoreTagInput(kept, Boolean(message.tagEditAnswer));
    }

    /** The tag input's text, caret and focus, for a redraw of the node the
     *  page shows. A redraw for another node keeps nothing. */
    function keptTagInput(message) {
      const input = document.getElementById('tag-input');
      if (!input) return null;
      const detail = message.detail || {};
      const next = (detail.node && detail.node.label) || '';
      if (!next || next !== pageLabel) return null;
      return {
        value: input.value,
        start: input.selectionStart,
        end: input.selectionEnd,
        focused: document.activeElement === input,
      };
    }

    /** After a redraw: the text, caret and focus kept from before it. On the
     *  edit's answer the text the page sent with an add comes off the front of
     *  the input where the input still begins with it, what follows and
     *  whatever else it holds stays, and the focus is put in the input. */
    function restoreTagInput(kept, answer) {
      const input = document.getElementById('tag-input');
      if (!input) return;
      if (answer) {
        const sent = sentTagText;
        sentTagText = null;
        let value = kept ? kept.value : '';
        let cut = 0;
        if (sent && value.indexOf(sent) === 0) {
          cut = sent.length;
          value = value.slice(cut);
        }
        input.value = value;
        input.focus();
        if (kept && kept.focused && kept.start != null && kept.end != null) {
          input.setSelectionRange(Math.max(0, kept.start - cut), Math.max(0, kept.end - cut));
        }
        return;
      }
      if (!kept) return;
      input.value = kept.value;
      if (kept.focused) {
        input.focus();
        if (kept.start != null && kept.end != null) input.setSelectionRange(kept.start, kept.end);
      }
    }

    function renderEmpty() {
      keepVerdictFolds('');
      clearFields();
      renderedSubject = null;
      pageLabel = '';
      document.getElementById('content').innerHTML = jumpHtml('') +
        '<div class="hint" style="margin-top:14px">Select a node in the graph viewer, the attention inbox, or the activity pulse to inspect it here.</div>';
      bindJump();
    }

    function renderNode(detail, blame, context, flags) {
      flags = flags || {};
      flagRepairOn = Boolean(flags.flagRepairMode);
      autoNodeEditsOn = Boolean(flags.autoNodeEdits);
      flagClearOn = Boolean(flags.allowFlagClearing);
      // Absent (an older host, or a message that carries only the leaves): the
      // leaf is the best available reading of what is in force.
      autoNodeEditsInForce = flags.autoNodeEditsEffective === undefined
        ? autoNodeEditsOn
        : Boolean(flags.autoNodeEditsEffective);
      flagClearInForce = flags.allowFlagClearingEffective === undefined
        ? flagClearOn
        : Boolean(flags.allowFlagClearingEffective);
      proposals = Array.isArray(flags.proposals) ? flags.proposals : [];
      skillPrefix = typeof flags.skillPrefix === 'string' ? flags.skillPrefix : '';
      sfValues = {};
      ownAssumeTexts = [];
      varTexts = [];
      const node = detail.node || detail;
      const isNode = Boolean(detail.node);
      const label = node.label || detail.draft_handle || '';
      keepVerdictFolds(label);
      const isDraft = label.indexOf('draft:') === 0;
      // The tag control is on every stable node, a locked one and one a draft
      // produced among them, and on no draft.
      const tagsEditable = isNode && node.status !== 'prenode';
      pageLabel = tagsEditable ? String(node.label || '') : '';
      const dependencies = detail.dependency_details || [];
      const dependents = detail.dependent_details || [];
      const annotations = detail.annotations || [];
      const provenance = detail.provenance || [];
      const changes = detail.change_history || [];
      const pendingClosure = node.status === 'provisional' && node.review_state === 'local_verified';

      let html = jumpHtml(label);
      html += '<div class="head"><h2>' + esc(humanize(label)) + '</h2>' +
        '<div class="label-row"><code class="copy" data-copy="' + esc(label) + '" title="Copy the raw label — the name agents know this node by">' + esc(label) + '</code></div>' +
        '<div class="chips">' + headChips(node, detail) + '</div></div>';
      if (node.flagged) html += flagFlow(node, detail, label);
      html += proposalFlow(proposals);
      html += verdictBlock(detail.critic_verdicts);

      if ((isNode || isDraft) && !(isDraft && detail.origin_label === null)) {
        html += '<div class="rail">Description</div>' + sfMount('node:' + label + ':description', node.description, 'tex', 'Describe this node…');
        html += '<div class="rail">Statement</div>' +
          '<p class="hint">Click to edit in place; TeX renders on blur.' + (isDraft ? '' : ' Editing a verified node demotes it and clears the review pass of everything that depends on it directly.') + '</p>' +
          sfMount('node:' + label + ':content', node.content, 'tex', 'State the result — TeX welcome.');
      } else if (isDraft) {
        html += '<div class="rail">Description</div><p class="line" data-tex-draft-description></p>';
      }
      if (!isNode) {
        html += '<div class="rail">Resolution</div><p class="line" data-tex-resolution>' + esc(detail.resolution_note || 'No resolution note.') + '</p>' + draftTargets(detail);
      }

      html += '<div class="rail">Scope &amp; Tags</div>' + ownScope(node, tagsEditable);
      const upstream = upstreamScope(context);
      if (upstream) html += '<div class="rail">Upstream Scope</div>' + upstream;
      html += '<div class="rail">Trust</div>' + trustRows(node, detail, pendingClosure);

      html += '<div class="duo">' +
        '<div><div class="rail">Rests On (' + dependencies.length + ')</div>' + depRows(dependencies) + '</div>' +
        '<div><div class="rail">Supports (' + dependents.length + ')</div>' + depChips(dependents) + '</div></div>';

      html += '<div class="rail">Actions</div><div class="action-row">' + actionButtons(node, detail) + '</div>';

      if (isNode) {
        if (!isDraft) html += '<div class="rail">Notes</div><p class="hint">Private scratchpad. Agents never see this field.</p>' +
          sfMount('node:' + label + ':notes', node.notes, 'tex', 'Jot working notes…');
        html += '<div class="rail">Annotations</div><p class="hint">Comments agents read alongside the node.</p>' +
          annotations.map(a => annotationHtml(label, a)).join('') +
          '<div class="compose"><textarea id="new-annotation" placeholder="Add a note agents will see…"></textarea>' +
          '<button data-action="add-annotation" title="Publish this note to agents">Add Annotation</button></div>';
      }

      html += '<div class="rail">Provenance</div>' + provenanceList(provenance);
      html += '<div class="rail">Attribution</div>' + blameSection(blame);
      html += '<div class="rail">Change History</div>' + changeHistory(changes, node.uid, node.label);

      const subject = subjectOf(detail);
      if (subject !== renderedSubject) clearFields();
      renderedSubject = subject;
      document.getElementById('content').innerHTML = html;
      OPSmartField.setReferences(Array.isArray(flags.referenceLabels) ? flags.referenceLabels : []);
      OPSmartField.setLiterature(Array.isArray(flags.literatureKeys) ? flags.literatureKeys : []);
      mountFields();
      bindActions();
      // These are complete read-only prose surfaces, so use the same document
      // reader as node statements. Diff fragments elsewhere keep renderTexInto.
      const flagReasonEl = document.querySelector('[data-tex-flag-reason]');
      if (flagReasonEl) OPSmartField.renderReaderInto(flagReasonEl, node.flag_reason || '');
      const clearFeedbackEl = document.querySelector('[data-tex-clear-feedback]');
      if (clearFeedbackEl) {
        const suggestion = detail.clear_suggestion_judgment || {};
        OPSmartField.renderReaderInto(clearFeedbackEl, suggestion.feedback || '');
      }
      const resolutionEl = document.querySelector('[data-tex-resolution]');
      if (resolutionEl) {
        OPSmartField.renderReaderInto(resolutionEl, detail.resolution_note || 'No resolution note.');
      }
      const draftDescriptionEl = document.querySelector('[data-tex-draft-description]');
      if (draftDescriptionEl) OPSmartField.renderReaderInto(draftDescriptionEl, node.description || '');
      // The preview is the rationale's first line: a delimiter the line cut
      // leaves open stays literal, which the strict wrapper is exactly what does.
      document.querySelectorAll('[data-tex-rationale]').forEach(function (el) {
        const text = proposalPreviews[Number(el.getAttribute('data-tex-rationale'))];
        if (text != null) OPSmartField.renderReaderInto(el, text);
      });
      document.querySelectorAll('[data-tex-assume]').forEach(function (el) {
        const text = assumeTexts[Number(el.getAttribute('data-tex-assume'))];
        if (text != null) OPSmartField.renderReaderInto(el, text);
      });
      document.querySelectorAll('[data-tex-own-assume]').forEach(function (el) {
        const text = ownAssumeTexts[Number(el.getAttribute('data-tex-own-assume'))];
        if (text != null) OPSmartField.renderReaderInto(el, text);
      });
      // A variable sits inline in a list, so it takes the fragment renderer,
      // which adds no paragraph around it.
      document.querySelectorAll('[data-tex-var]').forEach(function (el) {
        const text = varTexts[Number(el.getAttribute('data-tex-var'))];
        if (text != null) OPSmartField.renderTexInto(el, text);
      });
      // The feedback is agent prose, read as the flag's is; the diff is drawn
      // as the Communications panel draws one. Both are whole texts.
      document.querySelectorAll('[data-tex-verdict-feedback]').forEach(function (el) {
        const texts = verdictTexts[Number(el.getAttribute('data-tex-verdict-feedback'))];
        if (texts) OPSmartField.renderReaderInto(el, texts.feedback);
      });
      document.querySelectorAll('[data-tex-verdict-diff]').forEach(function (el) {
        const texts = verdictTexts[Number(el.getAttribute('data-tex-verdict-diff'))];
        if (texts) OPSmartField.renderTexInto(el, texts.diff);
      });
      document.querySelectorAll('details[data-verdict-fold]').forEach(function (el) {
        el.addEventListener('toggle', function () {
          if (el.isConnected) noteVerdictFold(el);
        });
      });
    }

    /** Before a redraw: for the subject the page shows, the open state of each
     *  verdict fold as the page has it; for another subject, every fold closed. */
    function keepVerdictFolds(subject) {
      if (subject !== verdictFoldSubject) {
        openVerdictFolds = new Set();
        verdictFoldSubject = subject;
        return;
      }
      document.querySelectorAll('details[data-verdict-fold]').forEach(function (el) {
        noteVerdictFold(el);
      });
    }

    function noteVerdictFold(el) {
      const key = el.getAttribute('data-verdict-fold');
      if (el.open) openVerdictFolds.add(key);
      else openVerdictFolds.delete(key);
    }

    /** A draft's standing Critic verdict, the one the detail serves: where it
     *  applies, by its standing and its words; where it applies no longer,
     *  boxed, with what changed since. */
    function verdictBlock(served) {
      const verdicts = Array.isArray(served)
        ? served.filter(function (row) { return row && typeof row === 'object'; })
        : [];
      if (!verdicts.length) return '';
      verdictTexts = [];
      // The heading for a draft's standing Critic verdict
      let html = '<div class="rail">Critic Verdict</div>';
      verdicts.forEach(function (row) {
        const words = verdictWords(row.verdict);
        const meta = ' (' + String(row.critic_role_set || '') + verdictRoundWord() + String(row.round) + ', ' + fmtDate(row.created_at) + ')';
        const slot = verdictTexts.push({
          feedback: String(row.feedback == null ? '' : row.feedback),
          diff: row.suggested_diff == null ? '' : String(row.suggested_diff),
        }) - 1;
        if (row.counts) {
          const line = verdictStanding(Boolean(row.approved)) + ': ' + words + meta;
          html += '<div class="verdict" role="group" aria-label="' + esc(line) + '">' +
            '<p class="line">' + esc(line) + '</p>' + verdictFolds(row, slot) + '</div>';
          return;
        }
        const line = words.charAt(0).toUpperCase() + words.slice(1) + meta;
        const changed = Array.isArray(row.changed_since) ? row.changed_since : [];
        html += '<div class="verdict verdict-lapsed" role="group" aria-label="' + esc(line) + '">' +
          // The label of the latest verdict where it applies no longer
          '<p class="line">⧗ Latest verdict, no longer applies</p>' +
          '<p class="line muted">' + esc(line) + '</p>' +
          (changed.length
            // The lead-in of the line naming what changed since the verdict
            ? '<p class="line muted">' + esc('Changed since the verdict: ' + changed.map(verdictChange).join(', ')) + '</p>'
            : '') +
          verdictFolds(row, slot) + '</div>';
      });
      return html;
    }

    /** The two folds of one verdict, each open where the page last had it open;
     *  a verdict with no suggested diff has no diff fold. */
    function verdictFolds(row, slot) {
      const fold = function (name) {
        const key = JSON.stringify([String(row.critic_role_set || ''), row.round, name]);
        return ' data-verdict-fold="' + esc(key) + '"' + (openVerdictFolds.has(key) ? ' open' : '');
      };
      let html = '<details class="verdict-fold"' + fold('feedback') + '>' +
        // The fold of a verdict's feedback
        '<summary>Feedback</summary>' +
        '<div data-tex-verdict-feedback="' + slot + '"' + PROSE_MOUNT + '></div></details>';
      if (row.suggested_diff != null && String(row.suggested_diff) !== '') {
        html += '<details class="verdict-fold"' + fold('diff') + '>' +
          // The fold of a verdict's suggested diff
          '<summary>Suggested diff</summary>' +
          '<pre data-tex-verdict-diff="' + slot + '"></pre></details>';
      }
      return html;
    }

    function verdictWords(code) {
      const words = {
        // The words of the verdict FATAL
        FATAL: 'fatal issue(s)',
        // The words of the verdict SERIOUS
        SERIOUS: 'serious issue(s)',
        // The words of the verdict WARNING
        WARNING: 'warning(s)',
        // The words of the verdict MINOR
        MINOR: 'minor issue(s)',
        // The words of the verdict NOISSUE
        NOISSUE: 'no issues',
      };
      return Object.prototype.hasOwnProperty.call(words, code) ? words[code] : String(code || '');
    }

    function verdictStanding(approved) {
      return approved
        // The standing of a verdict that applies and approves
        ? 'Approved'
        // The standing of a verdict that applies and does not approve
        : 'Not approved';
    }

    function verdictRoundWord() {
      // The round's word in a verdict's line, before its stored number
      return ', round ';
    }

    /** One entry of what changed since a verdict: a draft's own field by the
     *  name this page heads it with, a dependency by its humanized label. */
    function verdictChange(entry) {
      const text = String(entry);
      const fields = {
        // The name of a draft's statement in the line of what changed
        content: 'Statement',
        // The name of a draft's description in the line of what changed
        description: 'Description',
        // The name of a draft's dependencies in the line of what changed
        dependencies: 'Rests On',
        // The name of a draft's paper references in the line of what changed
        paper_references: 'paper references',
      };
      if (Object.prototype.hasOwnProperty.call(fields, text)) return fields[text];
      if (text.indexOf('dependency ') === 0) {
        // A dependency's lead-in in the line of what changed
        return 'dependency ' + humanize(text.slice('dependency '.length).replace(/^draft:/i, ''));
      }
      return text;
    }

    function headChips(node, detail) {
      const chips = [];
      const status = node.status || detail.resolution_state || 'draft';
      chips.push(chip(status === 'locked' ? '🔒 locked' : status,
        status === 'verified' || status === 'locked' ? 'ok' : status === 'provisional' ? 'warm' : ''));
      if (node.review_state && node.review_state !== 'unreviewed') chips.push(chip(node.review_state, 'ok'));
      chips.push(flagChips(node));
      if (detail.draft_handle) chips.push(chip(detail.draft_handle + (detail.draft_resolution_state ? ' · ' + detail.draft_resolution_state : ''), 'pin'));
      return chips.join('');
    }

    function chip(text, cls) {
      return '<span class="chip' + (cls ? ' ' + cls : '') + '">' + esc(text) + '</span>';
    }

    function flagChips(node, compact = false) {
      if (!node.flagged) return '';
      if (compact && node.flag_source === undefined && node.flag_inherited_from === undefined && !node.flag_source_label) {
        return chip('⚑', 'bad');
      }
      const { flagSource, flagInheritedFrom } = flagPresentation(node);
      const own = flagSource === 'direct' ? chip('⚑ flagged', 'bad') : '';
      const inherited = compact && flagInheritedFrom
        ? '<button type="button" class="chip bad" data-nav="' + esc(flagInheritedFrom) + '">⚑ inherited from ' +
          esc(humanize(flagInheritedFrom)) + '</button>'
        : flagSource === 'inherited' || flagInheritedFrom ? chip('⚑ inherited', 'bad') : '';
      return own + inherited;
    }

    function ownScope(node, tagsEditable) {
      const parts = [];
      const tags = node.tags || [];
      if (tags.length) parts.push('<div class="chips" style="margin:4px 0 8px">' + tags.map(t => tagsEditable ? tagChip(t) : chip(t, '')).join('') + '</div>');
      if (tagsEditable) parts.push(tagControl());
      const rows = [];
      if ((node.variables_introduced || []).length) rows.push(kvRow('introduces', node.variables_introduced.map(name => varMount('', name)).join(', '), 'mono'));
      if ((node.variables_used || []).length) rows.push(kvRow('uses', node.variables_used.map(name => varMount('', name)).join(', '), 'mono'));
      if ((node.assumptions || []).length) rows.push(kvRow('adds assumptions', node.assumptions.map(text =>
        '<div class="own-assume"><span data-tex-own-assume="' + (ownAssumeTexts.push(String(text)) - 1) + '">' + esc(text) + '</span></div>').join('')));
      if ((node.paper_references || []).length) rows.push(kvRow('paper references', esc(node.paper_references.join(' · ')), 'mono'));
      if (rows.length) parts.push('<div class="kv">' + rows.join('') + '</div>');
      return parts.join('') || '<p class="line muted">Nothing recorded.</p>';
    }

    /** A tag's chip on a stable node, with its remove control. */
    function tagChip(tag) {
      return '<span class="chip tag-chip"><span class="tag-text">' + esc(tag) + '</span>' +
        '<button type="button" class="quiet" data-tag-remove="' + esc(tag) + '"' +
        // The remove control's title, on a tag's chip
        ' title="Remove this tag"' +
        // The remove control's accessible name, on a tag's chip
        ' aria-label="Remove this tag"' +
        '>×</button></span>';
    }

    /** The add input; Enter adds, and the project's tags are its list. */
    function tagControl() {
      return '<div class="tag-add"><input id="tag-input" list="tag-options"' +
        // The add input's placeholder, in Scope & Tags
        ' placeholder="Add a tag…"' +
        // The add input's accessible name, in Scope & Tags
        ' aria-label="Add a tag…"' +
        ' /><datalist id="tag-options">' + tagOptionsHtml() + '</datalist></div>';
    }

    function tagOptionsHtml() {
      return offeredTags.map(tag => '<option value="' + esc(tag) + '"></option>').join('');
    }

    /** Fill the input's list in place; nothing else on the page is redrawn. */
    function fillTagOptions() {
      const list = document.getElementById('tag-options');
      if (list) list.innerHTML = tagOptionsHtml();
    }

    /** What the input holds as tags: split at commas, each part trimmed, a
     *  blank part left out and a repeated one taken once. */
    function typedTags(text) {
      const tags = [];
      String(text).split(',').forEach(part => {
        const tag = part.trim();
        if (tag && tags.indexOf(tag) === -1) tags.push(tag);
      });
      return tags;
    }

    /** The workbench scope strip, at inspector depth: every in-scope variable
     *  and standing assumption links back to the upstream node introducing it. */
    function upstreamScope(context) {
      if (!context) return '';
      const rows = [];
      const vars = context.cumulative_variables || {};
      const varNames = Object.keys(vars);
      if (varNames.length) {
        rows.push(kvRow('in scope', '<div class="vars">' + varNames.map(name => {
          const sources = vars[name] || [];
          return varMount(' class="var" data-nav="' + esc(sources[0] || '') + '" title="Introduced by ' +
            esc(sources.map(humanize).join(', ')) + '"', name);
        }).join('') + '</div>'));
      }
      const assumptions = context.cumulative_assumptions || {};
      const texts = Object.keys(assumptions);
      if (texts.length) {
        assumeTexts = texts.slice();
        rows.push(kvRow('assumes', texts.map((text, index) =>
          '<div class="assume"><span data-tex-assume="' + index + '">' + esc(text) + '</span>' +
          (assumptions[text] || []).map(source =>
            '<span class="dep-chip" data-nav="' + esc(source) + '">' + esc(humanize(source)) + '</span>').join('') +
          '</div>').join('')));
      }
      const shadows = context.shadowing_warnings || [];
      if (shadows.length) {
        rows.push(kvRow('⚠ shadows', shadows.map(warning =>
          '<div class="shadow">' + varMount(' class="mono"', warning.variable) + ' is already introduced by' +
          (warning.upstream_sources || []).map(source =>
            '<span class="dep-chip" data-nav="' + esc(source) + '">' + esc(humanize(source)) + '</span>').join('') +
          '</div>').join(''), '', 'warm'));
      }
      return rows.length ? '<div class="kv">' + rows.join('') + '</div>' : '';
    }

    /** One kv grid row; valueHtml is pre-escaped by the caller. */
    function kvRow(key, valueHtml, valueCls, keyCls) {
      return '<span class="k' + (keyCls ? ' ' + keyCls : '') + '">' + esc(key) + '</span>' +
        '<span class="v' + (valueCls ? ' ' + valueCls : '') + '">' + valueHtml + '</span>';
    }

    /** A span holding one variable's escaped source, a mount the render fills
     *  with its TeX; attrs is pre-escaped by the caller. */
    function varMount(attrs, name) {
      return '<span' + attrs + ' data-tex-var="' + (varTexts.push(String(name)) - 1) + '">' + esc(name) + '</span>';
    }

    /** The reason recorded against the node's own most recent demotion, or ''.
     *  Status carries a when and a who but no why, so the account of what took a
     *  node out of verified rides its unverify change-log row. Rows written
     *  before that reason existed carry NULL, which is most of them on any
     *  existing project — the row omits itself rather than inventing a fallback.
     *  Strictly the most recent unverify, not the most recent one that happens
     *  to have a reason: an older demotion's reason does not explain this one. */
    function lastUnverifyReason(detail) {
      const changes = detail.change_history || [];
      for (let i = changes.length - 1; i >= 0; i--) {
        if (changes[i].operation === 'unverify') return changes[i].reason || '';
      }
      return '';
    }

    function trustRows(node, detail, pendingClosure) {
      const rows = [];
      if (node.status) rows.push(kvRow('review state', esc(node.review_state || 'unreviewed')));
      const demotedReason = node.status === 'provisional' ? lastUnverifyReason(detail) : '';
      if (demotedReason) rows.push(kvRow('demoted', esc(demotedReason)));
      if (pendingClosure) rows.push(kvRow('pending closure', esc('locally reviewed; waiting on upstream trust'), '', 'warm'));
      if (node.created_at) rows.push(kvRow('created', esc(fmtDate(node.created_at))));
      if (detail.draft_handle) rows.push(kvRow('draft handle', esc(detail.draft_handle + (detail.draft_resolution_state ? ' (' + detail.draft_resolution_state + ')' : ''))));
      return rows.length ? '<div class="kv">' + rows.join('') + '</div>' : '<p class="line muted">Nothing recorded.</p>';
    }

    function depRows(items) {
      if (!items.length) return '<p class="line muted">None — this node rests on axioms alone.</p>';
      return items.map(item =>
        '<div class="dep" data-nav="' + esc(item.label) + '" title="' + esc(item.label) + '">' +
          '<button type="button" class="name linklike" data-nav="' + esc(item.label) + '">' + esc(humanize(item.label)) + '</button>' +
          flagChips(item, true) +
          chip(item.status || '', item.status === 'provisional' ? 'warm' : 'ok') +
        '</div>').join('');
    }

    function depChips(items) {
      if (!items.length) return '<p class="line muted">Nothing rests on this node yet.</p>';
      return '<div class="dep-chips" style="margin:4px 0">' + items.map(item =>
        '<span class="dep-chip' + (item.flagged ? ' bad' : '') + '" data-nav="' + esc(item.label) + '" title="' + esc(item.label) + '">' +
        '<button type="button" class="linklike" data-nav="' + esc(item.label) + '">' + esc(humanize(item.label)) + '</button>' +
        (item.flag_source !== undefined || item.flag_inherited_from !== undefined || item.flag_source_label ? flagChips(item, true) : '') +
        '</span>').join('') + '</div>';
    }

    function actionButtons(node, detail) {
      const buttons = [];
      if (node.status === 'provisional') {
        buttons.push(actionButton('review', 'Judge…', 'Record a review verdict; the system derives pass or flag from the review threshold.'));
      }
      if (node.status === 'verified' && !node.flagged) {
        buttons.push(actionButton('lock', 'Lock', 'Freeze this verified node so agents cannot edit it.'));
      }
      if (node.status === 'locked') {
        buttons.push(actionButton('unlock', 'Unlock', 'Remove the lock. The node’s usual edit permissions apply.'));
      }
      if (node.status !== 'prenode') {
        const flagLabel = node.flagged
          ? (flagPresentation(node).flagSource === 'direct' ? 'Update Flag' : 'Flag (upgrade to tip)')
          : 'Flag';
        buttons.push('<button data-action="flag" data-label="' + esc(node.label || '') + '" class="danger" title="Mark this node untrusted — the doubt propagates downstream.">' + flagLabel + '</button>');
      }
      // A locked node shows Unlock instead, and a draft is no stable node.
      if (node.status === 'provisional' || node.status === 'verified') {
        // The Delete button's label and title
        buttons.push('<button data-action="delete-node" data-label="' + esc(node.label || '') + '" class="danger" title="Delete this node from the graph.">Delete…</button>');
      }
      if (detail.draft_handle) {
        buttons.push(actionButton('draft-resolution', 'Resolve Draft…', 'Record this draft as resolved or abandoned.'));
      }
      return buttons.join('');
    }

    function actionButton(action, label, title) {
      return '<button data-action="' + esc(action) + '" title="' + esc(title) + '">' + esc(label) + '</button>';
    }

    function draftTargets(detail) {
      const targets = detail.draft_target_labels || [];
      if (!targets.length) return '';
      return '<div class="rail">Produced</div><div class="dep-chips">' + targets.map(t =>
        '<span class="dep-chip" data-nav="' + esc(t) + '">' + esc(humanize(t)) + '</span>').join('') + '</div>';
    }

    function flagFlow(node, detail, label) {
      const { flagSource, flagInheritedFrom } = flagPresentation(node);
      const clearAttrs = ' data-action="clear-flag" data-label="' + esc(label) + '"' +
        (typeof detail.flag_token === 'string' ? ' data-flag-token="' + esc(detail.flag_token) + '"' : '') +
        (clearing.has(label) ? ' disabled' : '');
      // A prenode carries no flag, so only a row written before that rule can
      // reach here. The repair flow below is stable-node trust bookkeeping and
      // describes nothing that can happen to a draft: name the reason, offer
      // the clear, stop.
      if (node.status === 'prenode') {
        return '<div class="flag-flow">' +
          '<div class="rail">Flag Resolution</div>' +
          '<div class="flag-meta">' + chip('⚑ flagged', 'bad') +
          '<span>Draft work carries no flag; this one predates that rule.</span></div>' +
          (node.flag_reason ? '<p class="line"><b>Reason:</b> <span data-tex-flag-reason' + PROSE_MOUNT + '></span></p>' : '') +
          '<div class="action-row"><button' + clearAttrs + ' title="Remove this flag — drafts are not part of the flag overlay">Clear Flag</button></div>' +
          '</div>';
      }
      const own = flagSource === 'direct';
      const count = Number(detail.downstream_affected || 0);
      const source = flagInheritedFrom
        ? 'Inherited from <button class="dep-chip" data-nav="' + esc(flagInheritedFrom) + '">' + esc(humanize(flagInheritedFrom)) + '</button>'
        : '';
      const origin = 'Source flag (a tip)' + (count > 0 ? ' · ' + count + ' flagged node' + (count === 1 ? '' : 's') + ' downstream' : '');
      const judgment = detail.active_flag_judgment || null;
      const suggestion = detail.clear_suggestion_judgment || null;
      return '<div class="flag-flow">' +
        '<div class="rail">Flag Resolution</div>' +
        (own ? '<div class="flag-meta">' + chip('⚑ flagged', 'bad') + '<span>' + origin + '</span></div>' : '') +
        (source ? '<div class="flag-meta">' + chip('⚑ inherited', 'bad') + '<span>' + source + '</span></div>' : '') +
        (node.flag_reason ? '<p class="line"><b>Reason:</b> <span data-tex-flag-reason' + PROSE_MOUNT + '></span></p>' : '') +
        (own && judgment
          ? '<p class="line muted">Review judgment ' + esc(judgment.verdict || '') + ' (' +
            esc(String(judgment.role_set || judgment.actor || '')) + ', ' + esc(fmtDate(judgment.created_at)) + ')</p>'
          : '') +
        (own && suggestion
          ? '<div class="judgment-ok"><b>✓ ' + esc(suggestion.verdict || '') + ':</b> <span data-tex-clear-feedback' + PROSE_MOUNT + '></span>' +
            '<p class="hint">A passing review addresses this own flag. Consider Clear Flag below.</p></div>'
          : '') +
        (own
          ? repairFlowHtml(label, clearAttrs)
          : '<p class="hint">Open the source node to resolve its own flag.</p>') +
        '</div>';
    }

    /** Pending proposals against this node: who proposed each and the first
     *  line of why, plus the link to the panel that carries the diff. The diff
     *  itself never appears here — one surface owns it. */
    function proposalFlow(items) {
      if (!items.length) return '';
      proposalPreviews = [];
      const chips = items.map(function (item) {
        const summary = String(item.rationale || '').split(/\\r?\\n/).filter(function (line) {
          return line.trim().length;
        })[0] || 'no rationale given';
        const text = (item.proposer || 'someone') + ' — ' + summary.trim();
        const slot = proposalPreviews.push(text) - 1;
        // The title stays escaped plain text; the visible span is the mount.
        return '<span class="chip propose" title="' + esc(text) + '" data-tex-rationale="' + slot + '">' + esc(text) + '</span>';
      }).join('');
      const count = items.length;
      return '<div class="proposal-flow">' +
        '<div class="rail">Proposed Edits</div>' +
        '<div class="chips">' + chips + '</div>' +
        '<p class="hint">Nothing is written until you accept. ' +
        '<button class="linklike" data-open-proposal="' + esc(String(items[0].id)) + '">' +
        'Review ' + count + ' proposed edit' + (count === 1 ? '' : 's') + ' →</button></p>' +
        '</div>';
    }

    function repairFlowHtml(label, clearAttrs) {
      // The umbrella can put an autonomy leaf's permission in force without
      // setting it. The checkbox keeps showing the stored leaf, because that is
      // the value its own click writes, so the row says the rest out loud —
      // otherwise a click would set the leaf for real with nothing on screen
      // changing. Flag repair mode is outside the umbrella, so its stored value
      // is already what is in force and it carries no such note.
      const umbrellaNote = (inForce, stored) => inForce && !stored
        ? ' Full auto is granting this now; the checkbox flips the underlying setting.'
        : '';
      const repairToggle = '<div class="repair-row"><label class="switch"><input type="checkbox" id="flagRepairToggle"' + (flagRepairOn ? ' checked' : '') + ' /> Flag repair mode</label>' +
        '<span class="muted">' + ${JSON.stringify(FLAG_REPAIR_HELP)} + '</span></div>' +
        '<div class="repair-row"><label class="switch"><input type="checkbox" id="autoNodeEditsToggle"' + (autoNodeEditsOn ? ' checked' : '') + ' /> Allow agent node edits</label>' +
        // The sentence on what agent node edits let an agent delete
        '<span class="muted">' + ${JSON.stringify(AGENT_NODE_EDITS_HELP)} + umbrellaNote(autoNodeEditsInForce, autoNodeEditsOn) + '</span></div>' +
        '<div class="repair-row"><label class="switch"><input type="checkbox" id="flagClearToggle"' + (flagClearOn ? ' checked' : '') + ' /> Allow agent flag-clearing</label>' +
        '<span class="muted">' + (flagClearInForce ? 'on — agents may clear own flags' : 'off — only you can clear a node’s own flag') + '</span></div>';
      const handoff = '<div class="handoff">Discuss with the <em>Assistant</em> — mention node <code class="copy" data-copy="' + esc(label) + '" title="Copy to clipboard">' + esc(label) + '</code> (click to copy) and <span class="invoke">' + esc(skillPrefix) + '${RESOLVE_FLAG_GUIDE}</span>.</div>';
      const decision = '<div class="decision">' +
        '<div class="opt"><h4>(a) Salvage</h4><p class="hint">Edit the node in place and ask for a new review. A substantive edit keeps its own flag and sends the node back to provisional. If agent flag clearing is enabled, a passing review can clear the own flag.</p></div>' +
        '<div class="opt"><h4>(b) Discard</h4><p class="hint">Tear-out: an Analyst diagnoses the failure, the broken subgraph is snipped, and replacement work returns as draft targets for your review.</p></div>' +
        '</div>';
      const clear = '<div class="action-row"><button' + clearAttrs + ' title="' + esc(${JSON.stringify(OWN_FLAG_CLEAR_HELP)}) + '">Clear Flag</button></div>';
      return repairToggle + handoff + decision + clear;
    }

    function annotationHtml(label, item) {
      const fieldId = 'ann:' + label + ':' + item.annotation_id;
      const when = item.updated_at || item.created_at;
      return '<div class="ann"><div class="ann-meta">' +
        (item.actor ? '<span>' + esc(item.actor) + '</span>' : '') +
        (when ? '<span>' + esc(fmtDate(when)) + '</span>' : '') +
        '<button class="quiet" data-ann-delete="' + esc(String(item.annotation_id)) + '" title="Delete this annotation">Delete</button>' +
        '</div>' + sfMount(fieldId, item.content, 'tex', 'Annotation text…') + '</div>';
    }

    function provenanceList(items) {
      if (!items.length) return '<p class="line muted">None.</p>';
      return items.map(item => {
        const details = [];
        if (item.input) details.push('<div><b>Input</b><pre>' + esc(item.input) + '</pre></div>');
        if (item.output) details.push('<div><b>Output</b><pre>' + esc(item.output) + '</pre></div>');
        if (Array.isArray(item.libraries) && item.libraries.length) details.push('<div><b>Libraries</b> ' + esc(item.libraries.join(', ')) + '</div>');
        if (item.session_id) details.push('<div><b>Session</b> <span class="mono">' + esc(item.session_id) + '</span></div>');
        return '<details class="prov"><summary><b>' + esc(item.backend || 'unknown backend') + '</b>' +
          (item.created_at ? ' <span class="muted">' + esc(fmtDate(item.created_at)) + '</span>' : '') +
          '</summary><div class="prov-body">' + (details.join('') || '<span class="muted">No detail recorded.</span>') + '</div></details>';
      }).join('');
    }

    function blameSection(blame) {
      if (!blame || (!blame.created && !blame.last_modified)) return '<p class="line muted">No attribution recorded.</p>';
      return blameEntry('Created', blame.created) + blameEntry('Last modified', blame.last_modified);
    }

    function blameEntry(title, entry) {
      if (!entry) return '';
      const session = entry.session || {};
      const turn = entry.turn || {};
      const change = entry.change || {};
      const rows = [];
      const push = (k, v) => { if (v) rows.push(kvRow(k, esc(v))); };
      push('operation', change.operation);
      push('actor', change.actor);
      push('attribution', change.attribution_status);
      push('session', session.display_name || session.session_id);
      push('session kind', session.session_kind);
      if (session.provider || session.model) push('model', (session.provider || '?') + ' / ' + (session.model || '?'));
      if (session.role_attribution) push('role', session.role_attribution + (session.role_attribution_confidence ? ' (' + session.role_attribution_confidence + ')' : ''));
      push('turn', turn.turn_id);
      if (!rows.length) return '';
      return '<div class="line"><b>' + esc(title) + '</b></div><div class="kv">' + rows.join('') + '</div>';
    }

    /** Every row as its time, operation, field and actor. A cascade row that
     *  lists the node shown says, in place of the field, what it did to it. */
    function changeHistory(items, uid, label) {
      if (!items.length) return '<p class="line muted">None.</p>';
      const cells = items.slice().reverse().map(item =>
        '<span class="when">' + esc(fmtDate(item.created_at)) + '</span>' +
        '<span class="op">' + esc(item.operation || '') + '</span>' +
        '<span class="fld">' + esc(cascadeMemberLine(item, uid, label) || item.field || '') + '</span>' +
        '<span class="muted">' + esc(item.actor || '') + '</span>').join('');
      return '<div class="hist">' + cells + '</div>';
    }

    /** What the cascade did to the displayed node. Older node payloads have
     *  no UID, so their history still matches by label. */
    function cascadeMemberLine(item, uid, label) {
      if (item.operation !== 'flag_cascade' && item.operation !== 'unflag_cascade') return '';
      if (!item.new_value) return '';
      let payload;
      try {
        payload = JSON.parse(item.new_value);
      } catch (error) {
        return '';
      }
      if (!payload || typeof payload !== 'object') return '';
      const kinds = [
        // The Change History line of a cascade that stamped the node shown
        ['stamped', 'flag inherited'],
        // The Change History line of a cascade that cleared the node shown
        ['cleared', 'inherited flag cleared'],
        // The Change History line of a cascade that re-pointed the node shown
        ['repointed', 'flag re-pointed'],
      ];
      for (const [kind, line] of kinds) {
        const members = payload[kind];
        if (Array.isArray(members) && members.some(member => member && (uid ? member.uid === uid : member.label === label))) return line;
      }
      return '';
    }

    function sfMount(fieldId, value, kind, placeholder) {
      sfValues[fieldId] = String(value == null ? '' : value);
      return '<div data-sf-mount data-sf-id="' + esc(fieldId) + '" data-sf-kind="' + esc(kind) + '" data-sf-ph="' + esc(placeholder) + '"></div>';
    }

    function clearFields() {
      OPSmartField.reset();
      mountedFields.clear();
    }

    function mountFields() {
      const prior = mountedFields;
      mountedFields = new Map();
      document.querySelectorAll('[data-sf-mount]').forEach(function (el) {
        const fieldId = el.getAttribute('data-sf-id');
        const previous = prior.get(fieldId);
        prior.delete(fieldId);
        // A blur can already have posted a save. Keep its field alive for the
        // acknowledgement, a follow-up save, or the conflict controls.
        if (previous && previous.handle.hasPendingChanges()) {
          el.replaceWith(previous.el);
          mountedFields.set(fieldId, previous);
          return;
        }
        const handle = OPSmartField.mount(el, {
          fieldId: fieldId,
          value: sfValues[fieldId] || '',
          kind: el.getAttribute('data-sf-kind'), multiline: true, revision: null,
          label: fieldId.split(':').pop(), debounceMs: 1000,
          placeholder: el.getAttribute('data-sf-ph')
        });
        mountedFields.set(fieldId, { el, handle });
      });
      for (const fieldId of prior.keys()) OPSmartField.unmount(fieldId);
    }

    function bindActions() {
      bindJump();
      document.querySelectorAll('[data-action]').forEach(button => {
        button.onclick = () => {
          const action = button.getAttribute('data-action');
          if (action === 'add-annotation') vscode.postMessage({ type: action, content: document.getElementById('new-annotation').value });
          // The host deletes the node this page shows, and refuses a click for
          // any other node.
          else if (action === 'delete-node' || action === 'flag') {
            vscode.postMessage({ type: action, label: button.getAttribute('data-label') });
          }
          else if (action === 'clear-flag') {
            const label = button.getAttribute('data-label');
            if (button.disabled || clearing.has(label)) return;
            clearing.add(label);
            button.disabled = true;
            vscode.postMessage({ type: action, label, flag_token: button.getAttribute('data-flag-token') });
          }
          else vscode.postMessage({ type: action });
        };
      });
      document.querySelectorAll('[data-nav]').forEach(el => {
        el.onclick = event => {
          event.stopPropagation();
          vscode.postMessage({ type: 'navigate', label: el.getAttribute('data-nav') });
        };
        // Resting on a link also rings its node in the graph viewer.
        el.addEventListener('mouseenter', () => vscode.postMessage({ type: 'hover-node', label: el.getAttribute('data-nav') }));
        el.addEventListener('mouseleave', () => vscode.postMessage({ type: 'hover-node', label: null }));
      });
      const repair = document.getElementById('flagRepairToggle');
      if (repair) repair.onchange = () => vscode.postMessage({ type: 'toggle-flag-repair', enabled: repair.checked });
      const nodeEdits = document.getElementById('autoNodeEditsToggle');
      if (nodeEdits) nodeEdits.onchange = () => vscode.postMessage({ type: 'toggle-auto-node-edits', enabled: nodeEdits.checked });
      const flagClear = document.getElementById('flagClearToggle');
      if (flagClear) flagClear.onchange = () => vscode.postMessage({ type: 'toggle-flag-clearing', enabled: flagClear.checked });
      document.querySelectorAll('[data-open-proposal]').forEach(el => el.onclick = () =>
        vscode.postMessage({ type: 'open-proposal', proposalId: Number(el.getAttribute('data-open-proposal')) }));
      document.querySelectorAll('[data-copy]').forEach(el => el.onclick = () => vscode.postMessage({ type: 'copy', text: el.getAttribute('data-copy') }));
      document.querySelectorAll('[data-ann-delete]').forEach(button => button.onclick = () =>
        vscode.postMessage({ type: 'delete-annotation', annotation_id: button.getAttribute('data-ann-delete') }));
      // A tag message names the node this page shows; the host refuses it for
      // any other node. The input keeps its text until the edit's answer.
      const tagInput = document.getElementById('tag-input');
      if (tagInput) tagInput.addEventListener('keydown', event => {
        if (event.key !== 'Enter' || event.isComposing) return;
        event.preventDefault();
        const tags = typedTags(tagInput.value);
        if (!tags.length) return;
        sentTagText = tagInput.value;
        vscode.postMessage({ type: 'add-tag', label: pageLabel, tags: tags });
      });
      document.querySelectorAll('[data-tag-remove]').forEach(button => button.onclick = () => {
        sentTagText = null;
        vscode.postMessage({ type: 'remove-tag', label: pageLabel, tag: button.getAttribute('data-tag-remove') });
      });
    }

    function jumpHtml(label) {
      return '<details class="jump"><summary>Open by label</summary><div class="row">' +
        '<input id="label-input" placeholder="node label or draft:handle" value="' + esc(label || '') + '" />' +
        '<button id="load">Open</button></div></details>';
    }

    function bindJump() {
      const jump = document.getElementById('load');
      if (jump) {
        jump.onclick = () => vscode.postMessage({ type: 'load-label', label: document.getElementById('label-input').value });
      }
    }

    function fmtDate(value) {
      if (!value) return '';
      const d = new Date(value);
      if (isNaN(d.getTime())) return String(value);
      const p = n => String(n).padStart(2, '0');
      return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
    }

    function esc(value) {
      return String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
    }

    vscode.postMessage({ type: 'ready' });
  `;
}
