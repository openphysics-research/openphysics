import { compareRecords, sharingFieldLabel, SHARING_TEXT as T, type FieldComparison } from "../../sharingModel";
import type { SharingAssessment, SharingChoice, SharingPreviewChoiceResponse } from "../../types";
import type { SharingInspectionColumn } from "../../panels/sharingInspectionPanel";
import { renderReaderInto } from "../graph/reader";
import type { KatexLike } from "../graph/tex";

type HeldSide = SharingPreviewChoiceResponse["sides"][number];

export interface ReviewComparison {
  choice: SharingChoice;
  sides: HeldSide[];
  /** The engine's participating sides. Extra held sides can be toggled on. */
  sources: string[];
  selected: string | null;
  assessment?: SharingAssessment;
  sideName: (side: string) => string;
  canInspect: boolean;
}

export interface DiffComparisonColumn extends SharingInspectionColumn {
  side: string;
  family: string;
  id: string;
  shape?: HeldSide["shape"];
  checkpoint?: string;
}

type EvidenceInput = ReviewComparison & { diff?: ReadonlyMap<string, DiffComparisonColumn> };

const SCIENTIFIC_FIELDS = new Set(["content", "description", "statement", "summary", "feedback", "reason", "text"]);
const MEMBER_PREFIX = `${T.reviewMembers} / `;

function record(value: unknown): Record<string, unknown> | undefined {
  return value != null && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown> : undefined;
}

/** Project a directory to comparable members using the paths in its held manifest. */
export function directoryFields(content: unknown): Record<string, unknown> | undefined {
  const payload = record(content);
  if (!payload) return;
  const { entries, members, ...fields } = payload;
  const listing = Array.isArray(members) ? members : Array.isArray(entries) ? entries : [];
  const paths = new Map<string, unknown>();
  for (const member of listing) {
    if (Array.isArray(member) && typeof member[0] === "string") {
      const [path, object, size] = member;
      paths.set(path, size == null ? { object } : { size, object });
    } else {
      const row = record(member);
      if (typeof row?.path === "string") {
        const { path, ...details } = row;
        paths.set(path, details);
      }
    }
  }
  return { ...fields, [T.reviewMembers]: paths.size || T.reviewEmptyDirectory,
    ...Object.fromEntries([...paths].map(([path, details]) => [`${MEMBER_PREFIX}${path}`, details])) };
}

/** Compare projected directory members under the choice field that decides the listing. */
export function compareHeldRecords(records: readonly unknown[], fields?: readonly string[]) {
  if (!fields?.some(field => field === "entries" || field === "members")) {
    return compareRecords(records, fields?.length ? fields : undefined);
  }
  const members = records.flatMap(value => Object.keys(record(value) ?? {}).filter(key => key.startsWith(MEMBER_PREFIX)));
  return compareRecords(records, [...fields, T.reviewMembers, ...members]);
}

function comparablePayload(side: HeldSide): unknown {
  if (side.shape === "directory") return directoryFields(side.content);
  const payload = record(side.content);
  const assessment = record(payload?.assessment);
  if (!payload || !assessment) return side.content;
  const { assessment: _nested, ...fields } = payload;
  return { ...fields, review_state: assessment.review_state, locked: assessment.locked,
    concern: assessment.concern, reviewed_by: assessment.reviewed_by, reviewed_at: assessment.reviewed_at };
}

function decidingFields(choice: SharingChoice): string[] {
  if (choice.kind === "lock") return ["locked"];
  if (choice.kind === "review") return ["review_state"];
  return choice.fields;
}

export function choiceSubject(choice: SharingChoice, role?: string) {
  return (role === "Related record" || role === "Required support") && choice.related
    ? choice.related : choice.unit;
}

/** Use the actual workspace/source overlap, and retain other subjects as separate records. */
export function reviewVersions(choice: {kind?: string}, sides: readonly HeldSide[]): {
  versions: HeldSide[]; related: HeldSide[];
} {
  const selected = sides[0]?.role;
  if (choice.kind !== "overlap") {
    return { versions: sides.filter((side) => side.role === selected), related: sides.filter((side) => side.role !== selected) };
  }
  const subjects = new Map<string, HeldSide[]>();
  for (const entry of sides) {
    const known = subjects.get(entry.side) ?? [];
    known.push(entry);
    subjects.set(entry.side, known);
  }
  const versions: HeldSide[] = [];
  const related: HeldSide[] = [];
  for (const group of subjects.values()) {
    const preferred = group.find((entry) => entry.content != null && (entry.role === selected) === (entry.side !== "workspace"))
      ?? group.find((entry) => entry.content != null) ?? group[0];
    versions.push(preferred);
    related.push(...group.filter((entry) => (entry.id !== preferred.id || entry.family !== preferred.family) && entry.content != null));
  }
  return { versions, related };
}

function element(doc: Document, tag: string, className: string, content?: string): HTMLElement {
  const node = doc.createElement(tag);
  node.className = className;
  if (content !== undefined) node.textContent = content;
  return node;
}

function link(doc: Document, label: string, disabled: boolean): HTMLButtonElement {
  const button = doc.createElement("button");
  button.type = "button";
  button.className = "op-link-action";
  button.disabled = disabled;
  button.textContent = label;
  return button;
}

function inspectionLink(doc: Document, comparison: EvidenceInput, side: HeldSide, label: string, member?: string): HTMLButtonElement {
  const button = link(doc, label, !comparison.canInspect);
  button.dataset.inspectSide = side.side;
  if (member !== undefined) button.dataset.inspectMember = member;
  if (comparison.diff) {
    button.dataset.inspectFamily = side.family;
    button.dataset.inspectId = side.id;
    return button;
  }
  button.dataset.inspectChoice = comparison.choice.choice_id;
  button.dataset.inspectRole = side.role;
  button.title = side.id;
  return button;
}

function sourceValue(doc: Document, value: FieldComparison["values"][number]): HTMLElement {
  if (!value.present) return element(doc, "div", "sh-review-absent", "—");
  const pre = element(doc, "pre", "sh-review-source");
  if (!value.lines) { pre.textContent = value.text; return pre; }
  for (const line of value.lines) {
    const row = element(doc, "span", "sh-review-source-line");
    if (line.mark) row.dataset.line = line.mark;
    for (const part of line.segments) {
      row.append(part.mark
        ? element(doc, part.mark === "added" ? "ins" : "del", "", part.text)
        : doc.createTextNode(part.text));
    }
    pre.append(row);
  }
  return pre;
}

function appendReferences(
  cell: HTMLElement, side: HeldSide, field: string, comparison: EvidenceInput, other: HeldSide | undefined, index: number,
): boolean {
  const refs = side.references?.filter((ref) => ref.field.split(/[.[]/)[0] === field) ?? [];
  if (!refs.length) return false;
  const doc = cell.ownerDocument;
  const list = element(doc, "div", "sh-review-refs");
  for (const ref of refs) {
    if (list.childNodes.length) list.append(", ");
    const label = ref.name || ref.id;
    const button = link(doc, label, !comparison.canInspect);
    if (comparison.diff) {
      button.dataset.inspectSide = side.side;
      button.dataset.inspectFamily = ref.family;
      button.dataset.inspectId = ref.id;
      button.dataset.inspectName = label;
    } else {
      button.dataset.inspectRef = "";
      button.dataset.refFamily = ref.family;
      button.dataset.refId = ref.id;
      button.dataset.refName = label;
      button.dataset.refSide = side.side;
    }
    button.title = ref.id;
    if (other?.content != null && !other.references?.some((otherRef) => otherRef.field === ref.field &&
      otherRef.family === ref.family && otherRef.id === ref.id)) {
      const mark = doc.createElement(index === 0 ? "del" : "ins");
      mark.append(button);
      list.append(mark);
    } else {
      list.append(button);
    }
  }
  cell.append(list);
  return refs.every((ref) => ref.field === field);
}

function versionName(comparison: EvidenceInput, side: HeldSide): string {
  return comparison.diff?.get(side.side)?.title ?? (side.side === "workspace" ? T.reviewHeldWorkspace : comparison.sideName(side.side));
}

function appendField(
  parent: HTMLElement | DocumentFragment, comparison: EvidenceInput, sides: HeldSide[], field: FieldComparison,
  mode: "rendered" | "source", katex: KatexLike | null, controls?: HTMLElement,
): void {
  const doc = parent.ownerDocument;
  const row = element(doc, "section", "sh-review-field");
  const member = field.field.startsWith(MEMBER_PREFIX) ? field.field.slice(MEMBER_PREFIX.length) : undefined;
  const bar = element(doc, "div", "sh-review-field-bar");
  const label = member ?? sharingFieldLabel(field.field, sides[0]?.family);
  bar.append(element(doc, "h4", "sh-sub", label));
  if (controls?.childNodes.length) bar.append(controls);
  row.append(bar);
  const columns = element(doc, "div", "sh-review-columns");
  columns.style.setProperty("--review-columns", String(sides.length));
  for (const [index, side] of sides.entries()) {
    const cell = element(doc, "div", "sh-review-column");
    cell.dataset.side = side.side;
    if (comparison.selected === side.side || (comparison.selected === "keep_both" &&
      (side.side === "workspace" || comparison.choice.sources.includes(side.side)))) cell.dataset.chosen = "";
    const heading = element(doc, "div", "sh-review-column-label");
    const title = versionName(comparison, side);
    const name = element(doc, "span", "sh-review-side-name", title);
    name.title = title;
    heading.append(name);
    const value = field.values[index];
    if (comparison.diff && side.content != null && (!member || value.present)) {
      heading.append(inspectionLink(doc, comparison, side, member === undefined ? T.reviewInspectVersion : T.reviewInspectMember, member));
    } else if (!comparison.diff && controls && side.content != null) {
      heading.append(inspectionLink(doc, comparison, side, T.reviewInspectVersion));
    }
    cell.append(heading);
    const body = element(doc, "div", "sh-review-column-body");
    const candidate = comparison.assessment?.candidates[side.side];
    const other = sides[index === 0 ? 1 : 0];
    if (candidate && comparison.choice.kind === "review") {
      body.append(element(doc, "div", "muted", candidate.applies ? T.applies : T.reviewDoesNotApply));
    }
    if (side.content == null) {
      const column = comparison.diff?.get(side.side);
      body.append(element(doc, "div", column?.error ? "error-line" : "sh-review-absent", column?.error ?? column?.absent ?? T.absentSide));
    } else if (!appendReferences(body, side, field.field, comparison, other, index)) {
      if (mode === "rendered" && side.shape === "unit" && SCIENTIFIC_FIELDS.has(field.field) &&
        typeof record(side.content)?.[field.field] === "string") {
        const content = element(doc, "div", "sh-review-rendered");
        renderReaderInto(content, value.text, katex);
        body.append(content);
      } else {
        body.append(sourceValue(doc, value));
      }
    }
    cell.append(body);
    columns.append(cell);
  }
  row.append(columns);
  parent.append(row);
}

interface EvidenceView {
  mode: "rendered" | "source";
  showComparison: boolean;
  openFields: boolean;
  openRelated: boolean;
}

/** Draw evidence solely from the aligned records held for this choice. */
export function createSharingReview(win: Window, renderer?: KatexLike | null) {
  const doc = win.document;
  const reviewView: EvidenceView = { mode: "rendered", showComparison: false, openFields: false, openRelated: false };
  const diffView: EvidenceView = { ...reviewView };
  const katex = () => renderer === undefined ? (win as unknown as { katex?: KatexLike }).katex ?? null : renderer;

  function render(host: HTMLElement, comparison: EvidenceInput): void {
    const view = comparison.diff ? diffView : reviewView;
    const { versions, related } = reviewVersions(comparison.choice, comparison.sides);
    if (!versions.length) {
      host.textContent = T.reviewEvidenceUnavailable;
      return;
    }
    const isExtra = (side: HeldSide) => side.side !== "workspace" && !comparison.sources.includes(side.side);
    const extras = versions.some((side) => isExtra(side) && side.content != null);
    const sides = versions.filter((side) => !isExtra(side) || (view.showComparison && side.content != null));
    const visible = sides.length ? sides : versions;
    const records = visible.map(comparablePayload);
    const deciding = decidingFields(comparison.choice);
    const compared = comparison.diff ? compareRecords(records, deciding.length ? deciding : undefined)
      : compareHeldRecords(records, deciding);
    const fields = [...compared.differing, ...compared.undecided, ...compared.agreeing];
    const controls = element(doc, "div", "sh-review-evidence-tools");
    const scientific = visible.some((side) => side.shape === "unit" && Object.entries(record(side.content) ?? {})
      .some(([key, value]) => SCIENTIFIC_FIELDS.has(key) && typeof value === "string"));
    if (extras) {
      const toggle = doc.createElement("input");
      toggle.type = "checkbox";
      toggle.checked = view.showComparison;
      toggle.addEventListener("change", () => { view.showComparison = toggle.checked; render(host, comparison); });
      const label = doc.createElement("label");
      label.append(toggle, ` ${T.reviewComparison}`);
      controls.append(label);
    }
    if (scientific) {
      const modes = element(doc, "span", "sh-review-modes");
      for (const mode of ["rendered", "source"] as const) {
        const node = doc.createElement("button");
        node.className = "secondary";
        node.textContent = mode === "rendered" ? T.reviewRendered : T.reviewSource;
        node.setAttribute("aria-pressed", String(mode === view.mode));
        node.addEventListener("click", () => { view.mode = mode; render(host, comparison); });
        modes.append(node);
      }
      controls.append(modes);
    }
    const body = doc.createDocumentFragment();
    for (const column of comparison.diff?.values() ?? []) {
      if (column.databaseWarning) body.append(element(doc, "div", "warnings", `${column.title} · ${column.databaseWarning}`));
      if (column.note) body.append(element(doc, "div", "notice", `${column.title} · ${column.note}`));
    }
    const isFile = visible.some((side) => side.shape === "file");
    const isDirectory = visible.some((side) => side.shape === "directory");
    const preferred = (isFile ? fields.find((field) => field.field === "data" || field.field === "size")
      : isDirectory ? fields.find((field) => field.field.startsWith(MEMBER_PREFIX) && !field.same)
      : fields.find((field) => deciding.includes(field.field)))
      ?? fields.find((field) => SCIENTIFIC_FIELDS.has(field.field)) ?? fields[0];
    // Diff reads the changed fields together; review keeps secondary evidence folded.
    const primary = comparison.diff
      ? deciding.length
        ? deciding.flatMap((name) => fields.filter((field) => field.field === name))
        : fields.filter((field) => !field.same)
      : preferred ? [preferred] : [];
    if (!primary.length && preferred) primary.push(preferred);
    primary.forEach((field, index) => appendField(body, comparison, visible, field, view.mode, katex(), index === 0 ? controls : undefined));
    const rest = fields.filter((field) => !primary.includes(field));
    if (rest.length) {
      const details = doc.createElement("details");
      details.className = "sh-review-other";
      details.open = view.openFields;
      details.addEventListener("toggle", () => { view.openFields = details.open; });
      details.append(element(doc, "summary", "", T.reviewOtherFields.replace("{count}", String(rest.length))));
      for (const field of rest) appendField(details, comparison, visible, field, view.mode, katex());
      body.append(details);
    }
    if (!fields.length) {
      for (const side of visible) {
        const column = comparison.diff?.get(side.side);
        body.append(element(doc, "p", "sh-review-absent", `${versionName(comparison, side)} · ${column?.error ?? column?.absent ?? T.absentSide}`));
      }
    }
    if (related.length) {
      const details = doc.createElement("details");
      details.className = "sh-review-other";
      details.open = view.openRelated;
      details.addEventListener("toggle", () => { view.openRelated = details.open; });
      details.append(element(doc, "summary", "", T.reviewRelated));
      for (const side of related.filter((entry) => entry.content != null)) {
        const name = choiceSubject(comparison.choice, side.role).name || side.id;
        const row = element(doc, "div", "sh-review-related");
        row.append(inspectionLink(doc, comparison, side, name), ` · ${versionName(comparison, side)}`);
        details.append(row);
      }
      if (details.childNodes.length > 1) body.append(details);
    }
    const focused = Array.from(host.querySelectorAll("button, input")).indexOf(doc.activeElement as HTMLElement);
    host.replaceChildren(body);
    if (focused >= 0) host.querySelectorAll<HTMLElement>("button, input")[focused]?.focus({ preventScroll: true });
  }

  function renderDiff(host: HTMLElement, columns: DiffComparisonColumn[], fields: string[] = []): void {
    const entries = columns.map((column): HeldSide => ({
      ...column, content: column.content, role: "", shape: column.shape ?? (record(column.content)?.members ? "directory" : "unit"),
    }));
    const first = columns[0];
    render(host, {
      choice: { choice_id: "", unit: { family: first?.family ?? "", id: first?.id ?? "" }, kind: "field",
        fields, options: [], selected: null, sources: [], contribution: null, related: null },
      sides: entries, sources: columns.map((column) => column.side), selected: null,
      sideName: (side) => side, canInspect: true, diff: new Map(columns.map((column) => [column.side, column])),
    });
  }

  return { render, renderDiff };
}

export function installSharingReview(): void {
  (window as unknown as { OPSharingReview: ReturnType<typeof createSharingReview> }).OPSharingReview = createSharingReview(window);
}
