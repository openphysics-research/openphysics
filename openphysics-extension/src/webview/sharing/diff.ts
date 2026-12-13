import type { SharingCheckpointRow, SharingDiffResponse } from "../../types";
import { diffEntries, type DiffKind } from "../../sharingDiff";
import { sharingFieldLabel } from "../../sharingModel";
import type { createSharingReview, DiffComparisonColumn } from "./review";

interface DiffState {
  selected: string | null;
  checkpoints: SharingCheckpointRow[];
  diff: SharingDiffResponse | null;
  diffEvidence?: {family: string; id: string; kind: DiffKind; columns: DiffComparisonColumn[]; fields?: string[]};
  busy?: string | null;
  progressLine?: string;
  diffRefreshing?: boolean;
}

const kinds = {changed: "Changed", removed: "Only on A", added: "Only on B"};
const coverageLabels: Record<string, string> = {
  omitted_left: "Outside A’s scope", omitted_right: "Outside B’s scope", omitted_both: "Outside both scopes",
};

export function createSharingDiff(container: HTMLElement, post: (message: Record<string, unknown>) => void) {
  container.innerHTML = `<header class="sh-diff-header"><div class="sh-diff-pickers"><button class="op-link-action" id="closeDiff">‹ Lineage</button><strong>Diff</strong>
    <label>A <select aria-label="Side A"></select></label><button class="secondary" data-swap aria-label="Swap sides">⇄</button><label>B <select aria-label="Side B"></select></label></div><div class="sh-diff-caption">Read-only comparison</div></header>
    <p class="warnings" data-database-modified hidden></p><p role="status" class="muted" data-diff-progress hidden></p>
    <div class="sh-diff-layout"><nav class="sh-diff-list" aria-label="Differences"></nav><article class="sh-diff-reading"><div class="sh-diff-title"><h3></h3><span data-diff-family></span></div><div data-diff-evidence></div></article></div>`;
  const get = <T extends HTMLElement>(selector: string) => container.querySelector<T>(selector)!;
  const [left, right] = Array.from(container.querySelectorAll("select"));
  const swap = get<HTMLButtonElement>("[data-swap]");
  const list = get<HTMLElement>(".sh-diff-list");
  const heading = get<HTMLElement>("h3");
  const body = get<HTMLElement>("[data-diff-evidence]");
  const status = get<HTMLElement>("[data-diff-progress]");
  const doc = container.ownerDocument;
  let current: SharingDiffResponse | null = null;
  let fingerprint = "", evidenceStamp = "", optionsStamp = "", requested = "";
  const compare = () => { if (left.value !== right.value) post({type: "diff", left: left.value, right: right.value}); };
  left.addEventListener("change", compare);
  right.addEventListener("change", compare);
  swap.addEventListener("click", () => { [left.value, right.value] = [right.value, left.value]; compare(); });
  get("#closeDiff").addEventListener("click", () => post({type: "close_diff"}));
  const select = (item: ReturnType<typeof diffEntries>[number]) => {
    if (!current) return;
    requested = JSON.stringify([current.left, current.right, item.entry.family, item.id, item.kind]);
    post({type: "inspect_diff_entry", left: current.left, right: current.right, family: item.entry.family, id: item.id, state: item.kind});
  };
  return { update(state: DiffState) {
    const diff = state.diff;
    if (!diff) { current = null; fingerprint = ""; evidenceStamp = ""; requested = ""; return; }
    const opening = !current;
    current = diff;
    const options = [{value: "workspace", title: "Your workspace"}, ...state.checkpoints.filter(cp => cp.arrival === "complete")
      .map(cp => ({value: state.selected + ":" + cp.checkpoint_id, title: [cp.note?.label, cp.checkpoint_id.slice(0, 12)].filter(Boolean).join(" · ")}))];
    const nextOptions = JSON.stringify(options);
    if (optionsStamp !== nextOptions) {
      optionsStamp = nextOptions;
      for (const picker of [left, right]) picker.replaceChildren(...options.map(o => {
        const option = doc.createElement("option"); option.value = o.value; option.text = o.title; return option;
      }));
    }
    left.value = diff.left; right.value = diff.right;
    for (const picker of [left, right]) {
      picker.disabled = !!state.busy;
      for (const option of picker.options) option.disabled = option.value === (picker === left ? right : left).value;
    }
    swap.disabled = !!state.busy;
    if (state.diffRefreshing) {
      requested = "";
      evidenceStamp = "";
      status.textContent = state.progressLine || "Comparing…";
      status.hidden = false;
      body.textContent = ""; heading.textContent = ""; get<HTMLElement>("[data-diff-family]").textContent = "";
      list.hidden = true;
      return;
    }
    list.hidden = false;
    const warning = get<HTMLElement>("[data-database-modified]");
    warning.textContent = diff.database_warning || ""; warning.hidden = !diff.database_modified;
    status.textContent = state.busy === "diff" ? state.progressLine || "Comparing…" : ""; status.hidden = !status.textContent;
    const all = diffEntries(diff);
    const hash = JSON.stringify(diff);
    if (hash !== fingerprint) {
      fingerprint = hash; evidenceStamp = ""; requested = "";
      list.replaceChildren();
      for (const [family, group] of Object.entries(diff.families)) {
        const rows = all.filter(item => item.entry.family === family);
        if (!rows.length && group.coverage === "compared") continue;
        const section = doc.createElement("section"); section.dataset.family = family;
        const title = doc.createElement("h3"); title.textContent = family === "node" ? "Result" : family.replace(/_/g, " "); section.append(title);
        if (group.coverage !== "compared") {
          const label = doc.createElement("small"); label.className = "muted"; label.textContent = coverageLabels[group.coverage] || group.coverage; section.append(label);
        }
        for (const item of rows) {
          const button = doc.createElement("button"); button.className = "sh-diff-unit";
          button.dataset.family = item.entry.family; button.dataset.id = item.id; button.dataset.kind = item.kind;
          button.title = item.id; button.setAttribute("aria-pressed", "false");
          const name = doc.createElement("strong"); name.textContent = item.entry.name || item.entry.path || item.id;
          const detail = doc.createElement("small");
          detail.textContent = item.kind === "changed" && item.entry.fields?.length
            ? item.entry.fields.map(field => sharingFieldLabel(field, item.entry.family)).join(", ") : kinds[item.kind];
          button.append(name, detail); button.addEventListener("click", () => select(item)); section.append(button);
        }
        list.append(section);
      }
    }
    const selected = state.diffEvidence;
    if (!selected && all.length && !requested && !state.busy) select(all[0]);
    const selectedItem = selected && all.find(item => item.entry.family === selected.family && item.id === selected.id && item.kind === selected.kind);
    for (const button of list.querySelectorAll<HTMLElement>(".sh-diff-unit")) {
      button.setAttribute("aria-pressed", String(!!selected && button.dataset.family === selected.family && button.dataset.id === selected.id && button.dataset.kind === selected.kind));
    }
    const stamp = JSON.stringify(selected || null);
    if (stamp !== evidenceStamp) {
      evidenceStamp = stamp;
      heading.textContent = selectedItem ? selectedItem.entry.name || selectedItem.entry.path || selectedItem.id : "";
      get<HTMLElement>("[data-diff-family]").textContent = selectedItem ? selectedItem.entry.family === "node" ? "Result" : selectedItem.entry.family.replace(/_/g, " ") : "";
      if (selected?.columns.length) {
        const reader = (window as unknown as {OPSharingReview: ReturnType<typeof createSharingReview>}).OPSharingReview;
        reader.renderDiff(body, selected.columns, selected.fields);
      } else {
        body.textContent = all.length ? "Reading comparison…" : "No differences in the families compared.";
      }
    }
    if (opening) container.focus({preventScroll: true});
  }};
}
