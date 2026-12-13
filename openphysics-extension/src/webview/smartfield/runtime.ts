/**
 * The smart-field client runtime — the `window.OPSmartField` surface every
 * editable webview surface mounts through. Bundled to
 * `dist/webview/smartfield.js` by `esbuild.js` and loaded by a panel as a
 * `<script nonce src>`; `main.ts` is the entry that installs it on `window`.
 *
 * `createSmartField` takes the window it renders into rather than reaching for
 * globals, so a jsdom test can install the shipped runtime into its own realm
 * exactly as the `<script src>` does in a webview.
 *
 * Complete TeX fields use the shared scientific reader. The public
 * `renderTexInto` method keeps its original fragment semantics for callers
 * such as proposal diff hunks; `renderReaderInto` opts read-only prose into
 * the document reader. Plain fields retain literal rendering.
 *
 * See `panels/smartField.ts` for the component overview, the panel wiring
 * sketch, and the optimistic concurrency model.
 */

import { KatexLike, renderTexInto as renderTexFragmentInto } from "../graph/tex";
import { referenceLabel, renderReaderInto as renderScientificReaderInto } from "../graph/reader";

const DEBOUNCE_MS = 700;
const SAVED_HINT_MS = 1500;

/** A smart-field holds the whole field value, so nothing can orphan an opener;
 *  a lone `$` in prose stays literal instead of swallowing the line. */
const TEX_OPTIONS = { orphanTolerant: false } as const;

export interface SmartFieldPoster {
  postMessage(message: unknown): void;
}

export interface SmartFieldMountOptions {
  fieldId: unknown;
  value?: unknown;
  revision?: unknown;
  kind?: unknown;
  multiline?: unknown;
  placeholder?: unknown;
  label?: unknown;
  debounceMs?: unknown;
}

export interface SmartFieldHandle {
  readonly value: string;
  /** Keep the field mounted while editing, saving, or awaiting resolution. */
  hasPendingChanges(): boolean;
  /** Send this field’s outstanding edit when no save is in flight. */
  flush(): void;
  focus(): void;
  setValue(next: unknown, rev?: unknown): void;
  /** Adopt an incoming value only when this field has nothing unsaved. */
  setValueIfClean(next: unknown, rev?: unknown): boolean;
}

export interface SmartFieldApi {
  init(api: SmartFieldPoster): void;
  mount(el: HTMLElement, opts: SmartFieldMountOptions): SmartFieldHandle;
  /** Flush outstanding edits before switching the surrounding surface. */
  flush(): void;
  /** Release a detached field after its handle reports no pending changes. */
  unmount(fieldId: string): void;
  applyMessage(message: unknown): boolean;
  reset(): void;
  isEditing(): boolean;
  /** Fragment renderer: preserves whitespace and unclosed diff/math text. */
  renderTexInto(el: HTMLElement, text: unknown): void;
  /** Full scientific document renderer with exact graph references. */
  renderReaderInto(el: HTMLElement, text: unknown): void;
  /** Exact graph labels from the current host snapshot. Unknown refs stay text. */
  setReferences(labels: string[]): void;
  setLiterature(keys: string[]): void;
}

type Editor = HTMLInputElement | HTMLTextAreaElement;

interface FieldState {
  fieldId: string;
  kind: "tex" | "plain";
  placeholder: string;
  debounceMs: number;
  el: HTMLElement;
  view: HTMLElement;
  editor: Editor;
  status: HTMLElement;
  diffBox: HTMLElement;
  diffMine: HTMLElement;
  diffTheirs: HTMLElement;
  value: string;
  committedValue: string;
  baseRevision: unknown;
  dirty: boolean;
  editing: boolean;
  saving: boolean;
  inFlightValue: string | null;
  saveError: string | null;
  pendingConflict: boolean;
  conflictOpen: boolean;
  diffOpen: boolean;
  timer: number | null;
  savedTimer: number | null;
  serverValue: string | null;
  serverRevision: unknown;
}

type StatusKind = "saved" | "stale" | "error" | null;

export function createSmartField(win: Window, katexRenderer?: KatexLike | null): SmartFieldApi {
  const doc = win.document;
  let poster: SmartFieldPoster | null = null;
  const fields = new Map<string, FieldState>();
  let references = new Set<string>();
  let literature = new Set<string>();

  function post(type: string, payload?: Record<string, unknown>): void {
    if (poster) poster.postMessage(Object.assign({ type: type }, payload || {}));
  }

  function katex(): KatexLike | null {
    if (katexRenderer !== undefined) return katexRenderer;
    return (win as unknown as { katex?: KatexLike }).katex ?? null;
  }

  function renderReader(el: HTMLElement, text: unknown): void {
    renderScientificReaderInto(el, text == null ? "" : String(text), katex(), {
      ...TEX_OPTIONS,
      resolveReference(target) {
        const label = referenceLabel(target);
        return label !== null && references.has(label) ? label : null;
      },
      onReference(label) {
        post("reveal-reference", { label });
      },
      literatureKeys: literature,
      onLiterature(reference) {
        post("open-literature-reference", { reference });
      },
    });
  }

  function isReferenceTarget(target: EventTarget | null): boolean {
    return Boolean(target && typeof (target as Element).closest === "function" &&
      (target as Element).closest("a[data-op-reference],a[data-op-literature]"));
  }

  function renderRich(state: FieldState): void {
    const container = state.view;
    container.innerHTML = "";
    const text = state.value == null ? "" : String(state.value);
    if (!text.trim()) {
      const empty = doc.createElement("span");
      empty.className = "op-sf-empty";
      empty.textContent = state.placeholder || "Empty";
      container.appendChild(empty);
      return;
    }
    if (state.kind !== "tex") {
      const span = doc.createElement("span");
      span.style.whiteSpace = "pre-wrap";
      span.textContent = text;
      container.appendChild(span);
      return;
    }
    renderReader(container, text);
  }

  function setFlag(state: FieldState, name: string, on: boolean): void {
    if (on) state.el.classList.add(name);
    else state.el.classList.remove(name);
  }

  function setStatus(state: FieldState, text: string, kind: StatusKind): void {
    state.status.textContent = text || "";
    setFlag(state, "op-sf--saved", kind === "saved");
    setFlag(state, "op-sf--stale", kind === "stale");
    setFlag(state, "op-sf--error", kind === "error");
  }

  function enterEdit(state: FieldState): void {
    if (state.editing) return;
    // Open the editor at the rendered view's height so a tall field does not
    // snap down to the textarea's min-height when clicked. Measured before the
    // editing class hides the view.
    const viewHeight = state.view ? state.view.offsetHeight : 0;
    state.editing = true;
    setFlag(state, "op-sf--editing", true);
    state.editor.value = state.value;
    if (viewHeight > 0 && state.editor.tagName === "TEXTAREA") {
      state.editor.style.height = viewHeight + "px";
    }
    state.editor.focus();
    const len = state.editor.value.length;
    try {
      state.editor.setSelectionRange(len, len);
    } catch {
      /* input types without selection */
    }
  }

  function scheduleSave(state: FieldState): void {
    if (state.timer) win.clearTimeout(state.timer);
    state.timer = win.setTimeout(() => {
      state.timer = null;
      flush(state);
    }, state.debounceMs);
  }

  function onInput(state: FieldState): void {
    state.value = state.editor.value;
    state.dirty = true;
    state.saveError = null;
    setStatus(state, "Editing…", null);
    scheduleSave(state);
  }

  function flush(state: FieldState): void {
    if (state.timer) {
      win.clearTimeout(state.timer);
      state.timer = null;
    }
    if (state.pendingConflict || state.conflictOpen || !state.dirty || state.saving) return;
    state.saving = true;
    state.inFlightValue = state.value;
    state.saveError = null;
    setStatus(state, "Saving…", null);
    post("smartfield:save", {
      fieldId: state.fieldId,
      value: state.value,
      baseRevision: state.baseRevision,
    });
  }

  function onBlur(state: FieldState): void {
    // Escape already closed the editor. Its ensuing blur must not retry a
    // failed write or undo the cancellation decision.
    if (!state.editing) return;
    state.value = state.editor.value;
    state.editing = false;
    setFlag(state, "op-sf--editing", false);
    renderRich(state);
    if (state.pendingConflict) {
      showConflict(state);
      return;
    }
    flush(state);
  }

  function cancelEdit(state: FieldState): void {
    if (state.timer) {
      win.clearTimeout(state.timer);
      state.timer = null;
    }
    if (!state.pendingConflict && !state.conflictOpen && state.saveError === null) {
      // A posted write cannot be cancelled. Discard only input typed since
      // that write, then let its acknowledgement establish the new baseline.
      state.value = state.inFlightValue ?? state.committedValue;
      state.dirty = state.value !== state.committedValue;
    }
    state.editor.value = state.value;
    state.editing = false;
    setFlag(state, "op-sf--editing", false);
    if (state.pendingConflict) showConflict(state);
    else if (state.saving) setStatus(state, "Saving…", null);
    else if (!state.conflictOpen && state.saveError === null) setStatus(state, "", null);
    renderRich(state);
  }

  function flashSaved(state: FieldState): void {
    setStatus(state, "Saved", "saved");
    if (state.savedTimer) win.clearTimeout(state.savedTimer);
    state.savedTimer = win.setTimeout(() => {
      state.savedTimer = null;
      if (!state.dirty && !state.saving) setStatus(state, "", null);
    }, SAVED_HINT_MS);
  }

  function showConflict(state: FieldState): void {
    state.pendingConflict = false;
    state.conflictOpen = true;
    setFlag(state, "op-sf--conflict", true);
    setStatus(state, "Changed under you", "stale");
  }

  function clearConflict(state: FieldState): void {
    state.pendingConflict = false;
    state.conflictOpen = false;
    setFlag(state, "op-sf--conflict", false);
    state.diffOpen = false;
    state.diffBox.style.display = "none";
  }

  function reloadServer(state: FieldState): void {
    if (state.serverValue != null) {
      state.value = String(state.serverValue);
      state.committedValue = state.value;
    }
    state.baseRevision = state.serverRevision;
    state.dirty = false;
    state.saving = false;
    state.inFlightValue = null;
    state.saveError = null;
    state.editor.value = state.value;
    clearConflict(state);
    setStatus(state, "", null);
    renderRich(state);
  }

  function overwriteServer(state: FieldState): void {
    state.baseRevision = state.serverRevision;
    state.dirty = true;
    state.saving = false;
    clearConflict(state);
    flush(state);
  }

  function toggleDiff(state: FieldState): void {
    state.diffOpen = !state.diffOpen;
    state.diffBox.style.display = state.diffOpen ? "block" : "none";
    if (state.diffOpen) {
      state.diffMine.textContent = state.value;
      state.diffTheirs.textContent = state.serverValue == null ? "" : String(state.serverValue);
    }
  }

  function mount(el: HTMLElement, opts: SmartFieldMountOptions): SmartFieldHandle {
    opts = opts || ({} as SmartFieldMountOptions);
    const fieldId = opts.fieldId == null ? "" : String(opts.fieldId);
    if (!fieldId) throw new Error("OPSmartField.mount: opts.fieldId is required");
    const prior = fields.get(fieldId);
    if (prior) {
      if (prior.timer) win.clearTimeout(prior.timer);
      if (prior.savedTimer) win.clearTimeout(prior.savedTimer);
    }
    const multiline = Boolean(opts.multiline);
    el.classList.add("op-sf");
    el.setAttribute("data-sf-id", fieldId);
    el.innerHTML = "";

    const view = doc.createElement("div");
    view.className = "op-sf-view";
    view.tabIndex = 0;
    view.setAttribute("role", "button");
    view.setAttribute("aria-label", opts.label ? "Edit " + String(opts.label) : "Edit field");

    const cue = doc.createElement("span");
    cue.className = "op-sf-cue";
    cue.textContent = "✎";
    cue.setAttribute("aria-hidden", "true");

    const editor = doc.createElement(multiline ? "textarea" : "input") as Editor;
    editor.className = "op-sf-input";
    if (!multiline) (editor as HTMLInputElement).type = "text";
    if (opts.placeholder) editor.setAttribute("placeholder", String(opts.placeholder));

    const status = doc.createElement("div");
    status.className = "op-sf-status";

    const conflict = doc.createElement("div");
    conflict.className = "op-sf-conflict";
    const conflictMsg = doc.createElement("div");
    conflictMsg.textContent = "This field changed elsewhere while you were editing.";
    const actions = doc.createElement("div");
    actions.className = "op-sf-conflict-actions";
    const reloadBtn = doc.createElement("button");
    reloadBtn.className = "secondary";
    reloadBtn.textContent = "Reload";
    const diffBtn = doc.createElement("button");
    diffBtn.className = "secondary";
    diffBtn.textContent = "Diff";
    const overwriteBtn = doc.createElement("button");
    overwriteBtn.className = "secondary";
    overwriteBtn.textContent = "Overwrite";
    actions.append(reloadBtn, diffBtn, overwriteBtn);
    const diffBox = doc.createElement("div");
    diffBox.className = "op-sf-diff";
    const mineLabel = doc.createElement("div");
    mineLabel.className = "op-sf-diff-label";
    mineLabel.textContent = "Yours";
    const diffMine = doc.createElement("pre");
    const theirsLabel = doc.createElement("div");
    theirsLabel.className = "op-sf-diff-label";
    theirsLabel.textContent = "On disk";
    const diffTheirs = doc.createElement("pre");
    diffBox.append(mineLabel, diffMine, theirsLabel, diffTheirs);
    conflict.append(conflictMsg, actions, diffBox);

    el.append(view, cue, editor, status, conflict);

    const value = opts.value == null ? "" : String(opts.value);
    const state: FieldState = {
      fieldId: fieldId,
      kind: opts.kind === "tex" ? "tex" : "plain",
      placeholder: opts.placeholder ? String(opts.placeholder) : "",
      debounceMs:
        typeof opts.debounceMs === "number" && opts.debounceMs >= 0 ? opts.debounceMs : DEBOUNCE_MS,
      el: el,
      view: view,
      editor: editor,
      status: status,
      diffBox: diffBox,
      diffMine: diffMine,
      diffTheirs: diffTheirs,
      value: value,
      committedValue: value,
      baseRevision: opts.revision == null ? null : opts.revision,
      dirty: false,
      editing: false,
      saving: false,
      inFlightValue: null,
      saveError: null,
      pendingConflict: false,
      conflictOpen: false,
      diffOpen: false,
      timer: null,
      savedTimer: null,
      serverValue: null,
      serverRevision: null,
    };
    fields.set(fieldId, state);

    view.addEventListener("click", (e) => {
      if (!isReferenceTarget(e.target)) enterEdit(state);
    });
    view.addEventListener("keydown", (e) => {
      // Enter on a focused anchor belongs to the reader; Space should neither
      // activate edit mode nor steal the reader's keyboard behavior.
      if (isReferenceTarget(e.target)) return;
      const key = (e as KeyboardEvent).key;
      if (key === "Enter" || key === " ") {
        e.preventDefault();
        enterEdit(state);
      }
    });
    editor.addEventListener("focus", () => enterEdit(state));
    editor.addEventListener("input", () => onInput(state));
    editor.addEventListener("blur", () => onBlur(state));
    editor.addEventListener("keydown", (e) => {
      const key = (e as KeyboardEvent).key;
      if (key === "Escape") {
        e.preventDefault();
        cancelEdit(state);
        editor.blur();
      } else if (key === "Enter" && !multiline) {
        e.preventDefault();
        editor.blur();
      }
    });
    reloadBtn.addEventListener("click", () => reloadServer(state));
    diffBtn.addEventListener("click", () => toggleDiff(state));
    overwriteBtn.addEventListener("click", () => overwriteServer(state));

    renderRich(state);
    const handle: SmartFieldHandle = {
      get value() {
        return state.value;
      },
      hasPendingChanges() {
        return state.editing || state.dirty || state.saving || state.pendingConflict || state.conflictOpen;
      },
      flush() {
        flush(state);
      },
      focus() {
        enterEdit(state);
      },
      setValue(next: unknown, rev?: unknown) {
        state.value = next == null ? "" : String(next);
        state.committedValue = state.value;
        if (rev !== undefined) state.baseRevision = rev;
        state.dirty = false;
        if (state.editing) state.editor.value = state.value;
        else renderRich(state);
      },
      // Adopt an incoming value only when this field has nothing unsaved. Tests
      // dirty as well as editing: on blur editing clears while the debounced save
      // is still in flight (dirty clears on the saved ack), and a value arriving
      // in that window would silently overwrite an unsaved edit.
      setValueIfClean(next: unknown, rev?: unknown) {
        if (handle.hasPendingChanges()) return false;
        handle.setValue(next, rev);
        return true;
      },
    };
    return handle;
  }

  function applyMessage(message: unknown): boolean {
    const frame = message as { type?: unknown; fieldId?: unknown } & Record<string, unknown>;
    if (!frame || typeof frame.type !== "string") return false;
    if (frame.type.indexOf("smartfield:") !== 0) return false;
    const state = fields.get(String(frame.fieldId));
    if (!state) return true;
    if (frame.type === "smartfield:saved") {
      // The editor may have advanced while the host persisted this snapshot.
      // Acknowledge only the submitted text, then send the remaining edit
      // against the revision the host just returned.
      if (state.inFlightValue === null) return true;
      state.saving = false;
      state.committedValue = state.inFlightValue;
      state.inFlightValue = null;
      state.saveError = null;
      state.dirty = state.value !== state.committedValue;
      if (frame.revision != null) state.baseRevision = frame.revision;
      clearConflict(state);
      if (state.dirty) flush(state);
      else flashSaved(state);
    } else if (frame.type === "smartfield:conflict") {
      state.saving = false;
      state.inFlightValue = null;
      state.saveError = null;
      state.dirty = true;
      state.serverValue = frame.serverValue == null ? "" : String(frame.serverValue);
      state.serverRevision = frame.serverRevision == null ? null : frame.serverRevision;
      if (state.editing) {
        state.pendingConflict = true;
        setStatus(state, "Changed under you — review on exit", "stale");
      } else {
        showConflict(state);
      }
    } else if (frame.type === "smartfield:external") {
      const incomingValue = frame.value == null ? "" : String(frame.value);
      const incomingRev = frame.revision == null ? null : frame.revision;
      if (state.editing || state.dirty) {
        state.serverValue = incomingValue;
        state.serverRevision = incomingRev;
        setStatus(state, "Updated elsewhere", "stale");
      } else {
        state.value = incomingValue;
        state.committedValue = incomingValue;
        state.baseRevision = incomingRev;
        state.editor.value = incomingValue;
        renderRich(state);
      }
    } else if (frame.type === "smartfield:error") {
      state.saving = false;
      state.inFlightValue = null;
      state.dirty = true;
      state.saveError = frame.message ? String(frame.message) : "Save failed";
      setStatus(state, state.saveError, "error");
    }
    return true;
  }

  function unmount(fieldId: string): void {
    const state = fields.get(fieldId);
    if (!state) return;
    if (state.timer) win.clearTimeout(state.timer);
    if (state.savedTimer) win.clearTimeout(state.savedTimer);
    fields.delete(fieldId);
  }

  function reset(): void {
    fields.forEach((state) => unmount(state.fieldId));
  }

  function isEditing(): boolean {
    let editing = false;
    fields.forEach((state) => {
      if (state.editing) editing = true;
    });
    return editing;
  }

  return {
    init(api: SmartFieldPoster) {
      poster = api;
    },
    mount: mount,
    flush() {
      fields.forEach(flush);
    },
    unmount: unmount,
    applyMessage: applyMessage,
    reset: reset,
    isEditing: isEditing,
    renderTexInto(el: HTMLElement, text: unknown) {
      el.classList.remove("op-reader");
      renderTexFragmentInto(el, text == null ? "" : String(text), katex(), TEX_OPTIONS);
    },
    renderReaderInto: renderReader,
    setReferences(labels: string[]) {
      references = new Set(Array.isArray(labels) ? labels.filter((label) => typeof label === "string") : []);
      fields.forEach((state) => {
        if (state.kind === "tex" && !state.editing) renderRich(state);
      });
    },
    setLiterature(keys: string[]) {
      literature = new Set(keys);
      fields.forEach((state) => {
        if (state.kind === "tex" && !state.editing) renderRich(state);
      });
    },
  };
}
