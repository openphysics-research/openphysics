/**
 * Proposal review view layer — the stylesheet, the diff computation, and the
 * structured card the panel host posts into the webview. Kept vscode-free (same
 * convention as `nodeInspectorView.ts`) so the node:test suite can compute the
 * diff and run the client script in jsdom.
 *
 * A proposal is prose, so it renders: the host posts the card as data and the
 * webview builds the DOM, mounting the rationale and each diff block through
 * the existing lexer and `OPSmartField.renderTexInto`. The diff keeps its shape
 * as a patch, with a marker gutter beside each block. Inline annotations mark
 * changed prose; complete equations and fences remain intact rendering units.
 *
 * The card wears the pending-edit visual language the settings and target
 * surfaces already use for a staged agent write — a warning-toned bordered
 * block with Accept, Accept and clear own flag where the node carries a flag of
 * its own, and a secondary Reject — because a proposal is the same kind of
 * thing: a write waiting on the user.
 */

import { FlagClearReceipt, GraphNode, NodeEditProposal, PROPOSAL_FIELDS, ProposalField } from "./types";
import { DiffBlock, DiffLine, diffTextBlocks, groupDiffBlocks } from "./proposalDiff";
export { DiffBlock, DiffLine, DiffLineKind, diffLines, groupDiffBlocks } from "./proposalDiff";

/** Set difference both ways over two ordered lists, preserving each list's own
 *  order. Duplicates are not meaningful in these fields, so membership decides. */
export function diffListItems(
  before: readonly string[],
  after: readonly string[],
): { removed: string[]; added: string[] } {
  const has = (list: readonly string[], value: string): boolean => list.indexOf(value) >= 0;
  return {
    removed: before.filter((item) => !has(after, item)),
    added: after.filter((item) => !has(before, item)),
  };
}

/** The fields a proposal names, in the declared order rather than the
 *  payload's — so two proposals over the same node read the same way. */
export function proposedFields(proposal: NodeEditProposal): ProposalField[] {
  const proposed = proposal.proposed ?? {};
  return PROPOSAL_FIELDS.filter((field) => Object.prototype.hasOwnProperty.call(proposed, field));
}

const LIST_FIELDS: ReadonlySet<string> = new Set([
  "dependencies",
  "variables_introduced",
  "variables_used",
  "assumptions",
]);

function asText(value: unknown): string {
  return value === undefined || value === null ? "" : String(value);
}

function asList(value: unknown): string[] {
  if (Array.isArray(value)) return value.map((item) => String(item));
  return asText(value) ? [asText(value)] : [];
}

/** One proposed field's diff, grouped into blocks. */
export interface ProposalFieldDiff {
  field: string;
  blocks: DiffBlock[];
}

/** A proposal as the webview receives it: the header facts verbatim, and the
 *  diff already computed. Nothing here is markup. */
export interface ProposalCard {
  id: number;
  subject: string;
  subject_kind: string;
  subject_label_snapshot: string;
  proposer: string;
  created_at: string;
  rationale: string;
  stale: boolean;
  fields: ProposalFieldDiff[];
  /** The subject's flag (`direct`, `inherited`, or null; null where the
   *  engine served none), and the reason of a flag of its own. */
  subject_flag: string | null;
  subject_flag_reason: string | null;
  subject_flag_inherited_from?: string | null;
  subject_flag_token: string | null;
}

function fieldDiff(proposal: NodeEditProposal, field: ProposalField): ProposalFieldDiff {
  const proposed = proposal.proposed?.[field];
  const current = proposal.current?.[field];
  const blocks = LIST_FIELDS.has(field)
    ? groupDiffBlocks(listDiffLines(asList(current), asList(proposed)))
    : diffTextBlocks(asText(current), asText(proposed));
  return { field, blocks };
}

function listDiffLines(before: readonly string[], after: readonly string[]): DiffLine[] {
  const { removed, added } = diffListItems(before, after);
  return [
    ...removed.map((text) => ({ kind: "del" as const, text })),
    ...added.map((text) => ({ kind: "add" as const, text })),
  ];
}

export function proposalCard(proposal: NodeEditProposal): ProposalCard {
  return {
    id: proposal.id,
    subject: proposal.subject,
    subject_kind: proposal.subject_kind,
    subject_label_snapshot: proposal.subject_label_snapshot,
    proposer: proposal.proposer,
    created_at: proposal.created_at,
    rationale: proposal.rationale,
    stale: Boolean(proposal.stale),
    fields: proposedFields(proposal).map((field) => fieldDiff(proposal, field)),
    subject_flag: proposal.subject_flag ?? null,
    subject_flag_reason: proposal.subject_flag_reason ?? null,
    subject_flag_inherited_from: proposal.subject_flag_inherited_from,
    subject_flag_token: proposal.subject_flag_token ?? null,
  };
}

/** A field's name as the card's rail prints it. */
export function railName(field: string): string {
  return field.replace(/_/g, " ");
}

/** The fields the card shows as changed, in the card's order and named as its
 *  rail names them: a field whose diff holds an added or a removed block. A
 *  list reordered and nothing else, or a text proposed equal to its current
 *  value, shows no change. */
export function changedFieldNames(card: Pick<ProposalCard, "fields">): string[] {
  return card.fields
    .filter((entry) => entry.blocks.some((block) => block.kind === "add" || block.kind === "del"))
    .map((entry) => railName(entry.field));
}

/** What became of the flag-clearing a combined accept sent. */
export type ProposalClearing = FlagClearReceipt;

/** What the line after an accept says of the node's flag. */
export type LandedFlag = "still" | "now" | FlagClearReceipt;

/** The flag sentence the line after an accept carries, or null for none.
 *  `entry` is the proposal as the host held it at the press; `node` the node
 *  the accept answered. Where a clearing was sent, its outcome, whatever else
 *  holds. Where none was: a prenode's line says nothing of a flag, and
 *  neither does the line of an entry served without `subject_flag` (an older
 *  engine) or of a press whose entry the host no longer holds; otherwise,
 *  for an answered node that is flagged, "still flagged" where the card
 *  showed the node flagged and "now flagged" where it showed it unflagged. */
export function landedFlag(
  entry: NodeEditProposal | undefined,
  node: Pick<GraphNode, "status" | "flagged"> | undefined,
  clearing: ProposalClearing | undefined,
): LandedFlag | null {
  if (clearing !== undefined) {
    return clearing;
  }
  if (entry === undefined || !Object.prototype.hasOwnProperty.call(entry, "subject_flag")) {
    return null;
  }
  if (entry.subject_kind === "prenode" || node?.status === "prenode") {
    return null;
  }
  if (!node?.flagged) {
    return null;
  }
  if (entry.subject_flag === "direct" || entry.subject_flag === "inherited") {
    return "still";
  }
  return entry.subject_flag === null ? "now" : null;
}

/** The line after an accept that answered ok: the node's label, the fields
 *  the card showed as changed in brackets (none where it showed none), then
 *  what became of its flag. */
export function proposalLandedLine(
  label: string,
  fields: readonly string[],
  flag: LandedFlag | null,
): string {
  // The line above the proposals after an accept, naming the node and the fields the card showed as changed
  const head = `Accepted the edit to «${label}»${fields.length ? ` (${fields.join(", ")})` : ""}.`;
  if (flag === null) {
    return head;
  }
  if (flag === "still") {
    // The line's sentence where the node the card showed flagged is flagged still
    return `${head} The node is still flagged.`;
  }
  if (flag === "now") {
    // The line's sentence where a node the card showed unflagged is flagged after the accept
    return `${head} The node is now flagged.`;
  }
  if (flag.outcome === "noop") return `${head} The node had no own flag to clear.`;
  const cleared = `${head} Its own flag is cleared.`;
  return flag.flag_inherited_from
    ? `${cleared} It still inherits a flag from «${flag.flag_inherited_from}».`
    : cleared;
}

/** The whole line after an accept that answered ok, or null where it has
 *  nothing to name. The label is the answered node's (the entry's subject
 *  where the answer carries no node); the fields are those the pressed card
 *  showed as changed, none where the host no longer holds its entry. */
export function proposalLandedMessage(
  entry: NodeEditProposal | undefined,
  node: (Pick<GraphNode, "label" | "status" | "flagged">) | undefined,
  clearing: ProposalClearing | undefined,
): string | null {
  const label = node?.label ?? entry?.subject;
  if (label === undefined) {
    return null;
  }
  const fields = entry === undefined ? [] : changedFieldNames(proposalCard(entry));
  return proposalLandedLine(label, fields, landedFlag(entry, node, clearing));
}

export function proposalCards(proposals: readonly NodeEditProposal[]): ProposalCard[] {
  return proposals.map(proposalCard);
}

/** The one-line summary an inbox card carries for a proposal. */
export function rationaleSummary(rationale: string): string {
  const first = String(rationale ?? "").split(/\r?\n/).find((line) => line.trim().length > 0) ?? "";
  return first.trim();
}

export const STALE_BANNER_TEXT =
  "The subject changed since this was proposed. Accept is refused — ask for a fresh proposal against the current text.";

export const PROPOSALS_EMPTY_TEXT = "No proposals are waiting on you.";

export const NO_FIELDS_TEXT = "This proposal names no fields.";

export const NO_CHANGE_TEXT = "No change in this field.";

export const ACCEPT_TITLE = "Apply this edit; the usual edit cascade follows";

// The line on a proposal's card, above its buttons, giving the reason of the node's own flag
export const FLAG_REASON_PREFIX = "Flagged: ";

// The proposal card's second button, beside Accept, where the node carries a flag of its own
export const ACCEPT_CLEAR_LABEL = "Accept and clear own flag";

// The hover of the proposal card's "Accept and clear own flag" button
export const ACCEPT_CLEAR_TITLE = "Accept this edit and clear the node’s own flag";

export function proposalPanelStyles(): string {
  return `
    #content { max-width: 860px; margin: 0 auto; padding: 12px 18px 48px; box-sizing: border-box; }
    .pending-edit { margin: 12px 0; padding: 10px 12px; border: 1px solid var(--vscode-editorWarning-foreground, var(--vscode-panel-border)); border-radius: 4px; }
    .proposal-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
    .proposal-subject { font-weight: 600; overflow-wrap: anywhere; }
    .chip { border: 1px solid var(--vscode-panel-border); border-radius: 999px; padding: 1px 8px; font-size: 11px; white-space: nowrap; }
    .proposal-meta { margin-top: 4px; font-size: 0.86em; color: var(--vscode-descriptionForeground); }
    .proposal-rationale, .proposal-flag { margin-top: 6px; white-space: pre-wrap; overflow-wrap: anywhere; }
    /* The line on what the last accept landed: above the list and laid out as
       it is, outside what a refresh empties. */
    .proposal-landed { max-width: 860px; margin: 0 auto; padding: 12px 18px 0; box-sizing: border-box; overflow-wrap: anywhere; }
    .proposal-landed:empty { display: none; }
    .proposal-stale { margin-top: 8px; padding: 6px 8px; border: 1px solid var(--vscode-editorWarning-foreground); border-radius: 4px; font-size: 0.9em; }
    .rail { margin: 12px 0 4px; font-weight: 600; font-size: 11px; letter-spacing: 0.06em; text-transform: uppercase; color: var(--vscode-descriptionForeground); }
    .diff { line-height: 1.45; }
    /* Marker gutter beside the rendered text: the block keeps a patch's shape
       while its content is prose, so the mount wraps rather than scrolls. */
    .diff-block { display: grid; grid-template-columns: 1.2em 1fr; column-gap: 4px; align-items: start; }
    .diff-marker { font-family: var(--vscode-editor-font-family, monospace); user-select: none; text-align: center; }
    .diff-text { white-space: pre-wrap; overflow-wrap: anywhere; }
    .diff-block.del { color: var(--vscode-gitDecoration-deletedResourceForeground, var(--vscode-errorForeground)); }
    .diff-block.add { color: var(--vscode-gitDecoration-addedResourceForeground, var(--vscode-charts-green)); }
    .diff-change { border-radius: 2px; box-decoration-break: clone; -webkit-box-decoration-break: clone; }
    .diff-block.del .diff-change { background: var(--vscode-diffEditor-removedTextBackground, rgba(255, 80, 80, 0.22)); outline: 1px solid var(--vscode-diffEditor-removedTextBorder, transparent); }
    .diff-block.add .diff-change { background: var(--vscode-diffEditor-insertedTextBackground, rgba(70, 200, 110, 0.22)); outline: 1px solid var(--vscode-diffEditor-insertedTextBorder, transparent); }
    .pending-edit .actions { display: flex; gap: 6px; align-items: center; margin-top: 10px; }
    .proposal-error:empty { display: none; }
  `;
}

/**
 * The webview runtime. The host computes the diff (one place, one test) and
 * posts the cards as data; this builds the DOM from them, so every piece of
 * agent prose reaches a live element and can be rendered rather than
 * concatenated into a string. It binds the verbs and paints a refusal by the
 * buttons that raised it, the way the dashboard's inbox rows do. A press
 * disables the card's buttons until the host answers it; the host answers
 * every press with the list, a refusal, or the line on what an accept landed,
 * which stands above the list until the next press.
 */
export function proposalPanelClientScript(): string {
  const strings = JSON.stringify({
    stale: STALE_BANNER_TEXT,
    empty: PROPOSALS_EMPTY_TEXT,
    noFields: NO_FIELDS_TEXT,
    noChange: NO_CHANGE_TEXT,
    acceptTitle: ACCEPT_TITLE,
    flagReason: FLAG_REASON_PREFIX,
    acceptClear: ACCEPT_CLEAR_LABEL,
    acceptClearTitle: ACCEPT_CLEAR_TITLE,
  });
  return `
    const vscode = acquireVsCodeApi();
    if (window.OPSmartField) { OPSmartField.init(vscode); }
    const TEXT = ${strings};
    const MARKERS = { add: '+', del: '-', context: '' };

    // The line on what the last accept landed. It sits above the list, outside
    // the content a refresh empties, so it stands through the refreshes that
    // follow until the next press.
    const landed = document.createElement('div');
    landed.className = 'proposal-landed';
    landed.setAttribute('role', 'status');
    const contentRoot = document.getElementById('content');
    if (contentRoot && contentRoot.parentNode) { contentRoot.parentNode.insertBefore(landed, contentRoot); }

    window.addEventListener('message', function (event) {
      const message = event.data;
      if (message.type === 'proposals') { render(message.proposals, message.focusId); return; }
      if (message.type === 'proposal-error') { setError(message.id, message.message); liven(message.id); return; }
      if (message.type === 'proposal-landed') { landed.textContent = message.line == null ? '' : String(message.line); liven(message.id); return; }
    });

    function el(tag, className) {
      const node = document.createElement(tag);
      if (className) { node.className = className; }
      return node;
    }

    function withText(node, text) {
      node.textContent = text == null ? '' : String(text);
      return node;
    }

    /** Prose: rendered through the shared renderer when the runtime is loaded,
     *  the literal text otherwise. */
    function prose(node, text) {
      withText(node, text);
      if (window.OPSmartField) { OPSmartField.renderTexInto(node, text == null ? '' : String(text)); }
      return node;
    }

    function diffText(block) {
      const node = el('div', 'diff-text');
      if (!block.fragments) { return prose(node, block.text); }
      block.fragments.forEach(function (fragment) {
        const changes = fragment.changes || [];
        if (fragment.kind === 'math' || fragment.kind === 'fence') {
          const part = prose(el(fragment.kind === 'fence' || fragment.display ? 'div' : 'span'), fragment.text);
          if (changes.length) { part.classList.add('diff-change'); }
          node.appendChild(part);
          return;
        }
        const tags = { bold: 'strong', italic: 'em', code: 'code', text: 'span' };
        const part = el(tags[fragment.kind] || 'span', fragment.kind === 'code' ? 'md-code' : '');
        let from = 0;
        changes.forEach(function (range) {
          part.appendChild(document.createTextNode(fragment.text.slice(from, range.start)));
          part.appendChild(withText(el('span', 'diff-change'), fragment.text.slice(range.start, range.end)));
          from = range.end;
        });
        part.appendChild(document.createTextNode(fragment.text.slice(from)));
        node.appendChild(part);
      });
      return node;
    }

    function fieldBody(blocks) {
      if (!blocks.length) { return withText(el('p', 'muted'), TEXT.noChange); }
      const wrap = el('div', 'diff');
      blocks.forEach(function (block) {
        const row = el('div', 'diff-block ' + block.kind);
        row.appendChild(withText(el('span', 'diff-marker'), MARKERS[block.kind]));
        row.appendChild(diffText(block));
        wrap.appendChild(row);
      });
      return wrap;
    }

    function card(model) {
      const root = el('div', 'pending-edit proposal');
      root.setAttribute('data-proposal', String(model.id));

      const head = el('div', 'proposal-head');
      head.appendChild(withText(el('span', 'proposal-subject'), model.subject_label_snapshot));
      head.appendChild(withText(el('span', 'chip'), model.subject_kind));
      if (model.subject !== model.subject_label_snapshot) {
        const live = withText(el('span', 'chip muted'), 'now ' + model.subject);
        live.title = "The subject's live handle";
        head.appendChild(live);
      }
      root.appendChild(head);
      root.appendChild(withText(el('div', 'proposal-meta'), model.proposer + ' \u00b7 ' + model.created_at));
      root.appendChild(prose(el('div', 'proposal-rationale'), model.rationale));
      if (model.stale) { root.appendChild(withText(el('div', 'proposal-stale'), '\u26a0 ' + TEXT.stale)); }

      const fields = model.fields || [];
      if (!fields.length) {
        root.appendChild(withText(el('p', 'muted'), TEXT.noFields));
      } else {
        fields.forEach(function (entry) {
          root.appendChild(withText(el('div', 'rail'), entry.field.replace(/_/g, ' ')));
          root.appendChild(fieldBody(entry.blocks || []));
        });
      }

      // A node with a flag of its own: the flag's reason above the buttons,
      // and the accept that clears the flag beside Accept.
      const ownFlag = model.subject_flag === 'direct';
      if (ownFlag && model.subject_flag_reason) {
        root.appendChild(prose(el('div', 'proposal-flag'), TEXT.flagReason + model.subject_flag_reason));
      } else if (ownFlag) {
        root.appendChild(withText(el('div', 'proposal-flag'), 'Flagged'));
      }
      if (model.subject_flag_inherited_from) {
        const inherited = withText(el('div', 'proposal-flag'), 'Inherited from ');
        const source = withText(el('button', 'linklike'), model.subject_flag_inherited_from);
        source.setAttribute('data-flag-source', model.subject_flag_inherited_from);
        source.onclick = function () {
          vscode.postMessage({ type: 'open-flag-source', label: model.subject_flag_inherited_from });
        };
        inherited.appendChild(source);
        root.appendChild(inherited);
      } else if (model.subject_flag === 'inherited') {
        root.appendChild(withText(el('div', 'proposal-flag'), 'Inherited flag'));
      }

      const actions = el('div', 'actions');
      actions.appendChild(acceptButton('Accept', 'accept', TEXT.acceptTitle, model.stale));
      if (ownFlag && typeof model.subject_flag_token === 'string' && model.subject_flag_token) {
        const clear = acceptButton(TEXT.acceptClear, 'accept-clear', TEXT.acceptClearTitle, model.stale);
        clear.setAttribute('data-flag-token', model.subject_flag_token);
        actions.appendChild(clear);
      }
      const reject = withText(el('button', 'secondary'), 'Reject\u2026');
      reject.setAttribute('data-proposal-act', 'reject');
      reject.title = 'Discard this proposal';
      const error = el('span', 'error proposal-error');
      error.setAttribute('data-proposal-error', String(model.id));
      actions.appendChild(reject);
      actions.appendChild(error);
      root.appendChild(actions);
      return root;
    }

    /** An accepting button: disabled on a stale card, under the stale
     *  notice's hover, and held so when the card's buttons come live again. */
    function acceptButton(label, act, title, stale) {
      const button = withText(el('button'), label);
      button.setAttribute('data-proposal-act', act);
      button.disabled = !!stale;
      button.title = stale ? TEXT.stale : title;
      if (stale) { button.setAttribute('data-held-disabled', ''); }
      return button;
    }

    function render(proposals, focusId) {
      const content = document.getElementById('content');
      content.textContent = '';
      const list = proposals || [];
      if (!list.length) {
        content.appendChild(withText(el('p', 'muted'), TEXT.empty));
        return;
      }
      // Each card is built and typeset detached, then attached. That is
      // deliberate: KaTeX builds its markup from the TeX alone and never
      // measures layout, so a detached subtree renders exactly as an attached
      // one would, and the page takes one insertion per card instead of
      // reflowing on every span.
      list.forEach(function (model) { content.appendChild(card(model)); });
      content.querySelectorAll('[data-proposal]').forEach(function (node) {
        const id = node.getAttribute('data-proposal');
        node.querySelectorAll('[data-proposal-act]').forEach(function (button) {
          button.onclick = function () {
            landed.textContent = '';
            setError(id, '');
            // Until the host answers the press, none of the card's buttons
            // can be pressed again.
            node.querySelectorAll('[data-proposal-act]').forEach(function (each) { each.disabled = true; });
            const type = button.getAttribute('data-proposal-act');
            const message = { type: type, id: Number(id) };
            if (type === 'accept-clear') { message.flag_token = button.getAttribute('data-flag-token'); }
            vscode.postMessage(message);
          };
        });
      });
      if (focusId === undefined || focusId === null) { return; }
      // An inbox card deep-linked one proposal out of the queue: bring it into
      // view and flash it, the same gesture the dashboard's own deep links use.
      const target = document.querySelector('[data-proposal="' + String(focusId) + '"]');
      if (!target) { return; }
      if (target.scrollIntoView) { target.scrollIntoView({ block: 'center' }); }
      target.classList.add('op-flash');
      target.addEventListener('animationend', function () { target.classList.remove('op-flash'); });
    }

    function setError(id, text) {
      const el = document.querySelector('[data-proposal-error="' + String(id) + '"]');
      if (el) { el.textContent = text || ''; }
    }

    /** The host answered a press on this card: its buttons are live again,
     *  but for those a stale card holds disabled. */
    function liven(id) {
      const node = document.querySelector('[data-proposal="' + String(id) + '"]');
      if (!node) { return; }
      node.querySelectorAll('[data-proposal-act]').forEach(function (button) {
        button.disabled = button.hasAttribute('data-held-disabled');
      });
    }

    vscode.postMessage({ type: 'ready' });
  `;
}
