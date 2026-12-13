/** The home view consumes the listing projection, never a guessed base from
 * manifest order. Its local UI state is independent of the daemon snapshot. */
export interface LineageEdge {
  source: string; kind: "full" | "units"; order: number;
  adopted_scope?: string[]; considered_scope?: string[]; considered_kind?: "full" | "units";
}
export interface LineageRow {
  checkpoint_id: string; arrival: string; detail: string | null;
  collaborator_name: string | null; created_at: string | null;
  created_with?: { backend: string; frontend: string | null } | null; scope?: string[] | null;
  source_edges?: LineageEdge[] | null; locally_published?: boolean;
  database_modified?: boolean; database_warning?: string | null;
  note: { label: string; message: string; label_changed_at?: string | null; label_changed_by?: string | null; message_changed_at?: string | null; message_changed_by?: string | null };
}
export interface HomeDraft {
  base: { checkpoint_id: string; scope: string[] } | null;
  scope: string[]; pending_sources: Array<{ source: string; kind: "full" | "units"; research_published: boolean }>;
}
export interface HomeDisposition {
  family: string; id: string; name?: string; disposition: string;
  substitutions?: Array<{family: string; from: string; to: string; from_name?: string; to_name?: string}>;
  removals?: Array<{family: string; id: string; name?: string; decision: string}>;
}
export interface HomeState {
  selected: string | null;
  origins: Array<{ origin_id: string; label: string; available: boolean; folder: string | null; audience: string; last_seen_at?: string | null }>;
  checkpoints: LineageRow[]; draft: HomeDraft | null; attentionIds?: string[] | null; collaboratorName?: string | null;
  attempts?: Array<{ attempt_id: string; state: string; detail: string | null }>;
  loadErrors?: { origins?: string; checkpoints?: string; draft?: string }; busy?: boolean; resolvingAnswers?: boolean;
  pushPreview?: { manifest?: { provenance?: LineageEdge[] } } | null;
  provenance?: Record<string, Array<LineageEdge & { units?: HomeDisposition[] }> | {error: string}>;
  comparison?: { checkpoint: string; workspace?: HomeDiff; base?: HomeDiff; errors?: {workspace?: string; base?: string}; excerpt?: {name: string; payload: string; field?: string}; excerptError?: string } | null;
  highlight?: string[];
  running?: { zone: string; row?: string } | null; progressLine?: string | null;
  outcomes?: Record<string, {row?: string; notice?: string; errors?: string[]; warnings?: string[]}>;
}
export interface HomeDiffEntry { family: string; id?: string; name?: string; path?: string; anchor?: Record<string, unknown> & {kind: string}; fields?: string[] }
export interface HomeDiff { left: string; right: string; families: Record<string, {coverage: string; added: HomeDiffEntry[]; removed: HomeDiffEntry[]; changed: HomeDiffEntry[]}>; database_warning: string | null }
export type EdgeRole = "base" | "considered" | "carry";
export interface DrawEdge { child: string; source: string; role: EdgeRole; draft?: boolean; ghost?: boolean; path?: string; }
export const LINEAGE_ROW_HEIGHT = 56;

export function edgeRoles(edge: LineageEdge): EdgeRole[] {
  const merged = edge.adopted_scope != null;
  const base = edge.order === 0 || merged;
  const roles: EdgeRole[] = base ? ["base"] : [];
  if (!base || merged) roles.push((edge.considered_kind || edge.kind) === "units" ? "carry" : "considered");
  return roles;
}
const timestamp = (r: LineageRow): number => { const n = Date.parse(r.created_at || ""); return Number.isFinite(n) ? n : -Infinity; };
export const compareRows = (a: LineageRow, b: LineageRow): number => timestamp(b) - timestamp(a) || a.checkpoint_id.localeCompare(b.checkpoint_id);
export const laneKey = (row: LineageRow): string => row.locally_published ? "workspace" : `name:${row.collaborator_name || "Unknown"}`;

/** Children precede their known sources, even when timestamps disagree. Bad
 * cycles are broken deterministically, so malformed history remains readable. */
export function orderLineage(rows: LineageRow[]): LineageRow[] {
  const pending = new Map(rows.map(row => [row.checkpoint_id, row]));
  const incoming = new Map(rows.map(row => [row.checkpoint_id, 0]));
  for (const row of rows) for (const edge of row.source_edges || []) {
    if (edge.source !== row.checkpoint_id && incoming.has(edge.source)) incoming.set(edge.source, incoming.get(edge.source)! + 1);
  }
  const result: LineageRow[] = [];
  while (pending.size) {
    const eligible = [...pending.values()].filter(row => incoming.get(row.checkpoint_id) === 0).sort(compareRows);
    const row = eligible[0] || [...pending.values()].sort(compareRows)[0];
    pending.delete(row.checkpoint_id); result.push(row);
    for (const edge of row.source_edges || []) if (pending.has(edge.source)) incoming.set(edge.source, incoming.get(edge.source)! - 1);
  }
  return result;
}

/** Full-source ancestry is not coverage in the currently selected scope. */
export function fullAncestry(rows: LineageRow[], draft: HomeDraft | null): Set<string> {
  const byId = new Map(rows.map(row => [row.checkpoint_id, row]));
  const stack = [...(draft?.base ? [draft.base.checkpoint_id] : []), ...(draft?.pending_sources || []).filter(p => p.kind === "full").map(p => p.source)];
  const seen = new Set<string>();
  while (stack.length) {
    const id = stack.pop()!; if (seen.has(id)) continue; seen.add(id);
    for (const edge of byId.get(id)?.source_edges || []) if (edge.kind === "full") stack.push(edge.source);
  }
  return seen;
}
/** A missing source or unreadable header prevents an outside-ancestry claim. */
export function fullAncestryIncomplete(rows: LineageRow[], draft: HomeDraft | null): boolean {
  if (!draft) return true;
  const byId = new Map(rows.map(row => [row.checkpoint_id, row]));
  const stack = [...(draft.base ? [draft.base.checkpoint_id] : []), ...draft.pending_sources.filter(p => p.kind === "full").map(p => p.source)];
  const seen = new Set<string>();
  while (stack.length) {
    const id = stack.pop()!; if (seen.has(id)) continue; seen.add(id);
    const row = byId.get(id); if (!row || row.source_edges == null) return true;
    for (const edge of row.source_edges) if (edge.kind === "full") stack.push(edge.source);
  }
  return false;
}
export function traceAncestry(rows: LineageRow[], draft: HomeDraft | null, selected: string): Set<string> {
  const byId = new Map(rows.map(row => [row.checkpoint_id, row]));
  const stack = selected === "workspace" ? ["workspace", ...(draft?.base ? [draft.base.checkpoint_id] : []), ...(draft?.pending_sources || []).map(p => p.source)] : [selected];
  const seen = new Set<string>();
  while (stack.length) { const id = stack.pop()!; if (seen.has(id)) continue; seen.add(id); for (const e of byId.get(id)?.source_edges || []) stack.push(e.source); }
  return seen;
}

export function layoutLineage(rows: LineageRow[], draft: HomeDraft | null, ghost?: { target: string; role: EdgeRole } | null) {
  const ordered = orderLineage(rows), lanes = ["workspace"];
  for (const row of [...rows].sort((a, b) => timestamp(a) - timestamp(b) || a.checkpoint_id.localeCompare(b.checkpoint_id))) {
    if (!lanes.includes(laneKey(row))) lanes.push(laneKey(row));
  }
  const positions = new Map<string, { lane: number; row: number; x: number; y: number }>();
  const rowHeight = LINEAGE_ROW_HEIGHT, trackSpacing = 8, jog = 18;
  positions.set("workspace", { lane: 0, row: 0, x: 0, y: rowHeight / 2 });
  ordered.forEach((row, i) => positions.set(row.checkpoint_id, { lane: lanes.indexOf(laneKey(row)), row: i + 1, x: 0, y: (i + 1.5) * rowHeight }));
  const edges: DrawEdge[] = [];
  for (const row of ordered) for (const edge of row.source_edges || []) for (const role of edgeRoles(edge)) edges.push({ child: row.checkpoint_id, source: edge.source, role });
  if (draft?.base) edges.push({ child: "workspace", source: draft.base.checkpoint_id, role: "base", draft: true });
  for (const p of draft?.pending_sources || []) edges.push({ child: "workspace", source: p.source, role: p.kind === "units" ? "carry" : "considered", draft: true });
  if (ghost) edges.push({ child: "workspace", source: ghost.target, role: ghost.role, ghost: true });
  const drawable = edges.filter(e => positions.has(e.source) && positions.get(e.source)!.row > positions.get(e.child)!.row);
  const occupied = lanes.map(() => [] as number[]);
  for (const position of positions.values()) occupied[position.lane].push(position.row);
  const tracks: Array<{lane: number; track: number; start: number; end: number; key: string}> = [];
  const left = lanes.map(() => 0), right = lanes.map(() => 0);
  const route = new Map<DrawEdge, {lane: number; track: number}>();
  const priority = { base: 0, considered: 1, carry: 2 };
  const routingOrder = [...drawable].sort((a, b) => Number(!!a.ghost) - Number(!!b.ghost) || priority[a.role] - priority[b.role]
    || positions.get(a.child)!.row - positions.get(b.child)!.row);
  for (const e of routingOrder) {
    const a = positions.get(e.child)!, b = positions.get(e.source)!;
    const base = e.role === "base";
    if (b.row <= a.row + 1 || (base && !occupied[a.lane].some(row => a.row < row && row < b.row))) continue;
    const lane = base ? a.lane : b.lane;
    const direction = (b.lane < a.lane ? -1 : 1) * (base ? 1 : -1);
    const key = base ? `c:${e.child}` : `p:${e.source}`;
    let track = 0;
    for (let n = 1; !track; n++) for (const candidate of [direction * n, -direction * n]) {
      if (!tracks.some(t => t.lane === lane && t.track === candidate && t.key !== key && t.start < b.row && a.row < t.end)) { track = candidate; break; }
    }
    tracks.push({ lane, track, start: a.row, end: b.row, key }); route.set(e, { lane, track });
    if (track < 0) left[lane] = Math.max(left[lane], -track); else right[lane] = Math.max(right[lane], track);
  }
  const lanePositions = [Math.max(22, 12 + left[0] * trackSpacing)];
  for (let i = 1; i < lanes.length; i++) {
    lanePositions.push(lanePositions[i - 1] + Math.max(32, (right[i - 1] + left[i]) * trackSpacing + 22));
  }
  for (const p of positions.values()) p.x = lanePositions[p.lane];
  const bend = (x1: number, y1: number, x2: number, y2: number) => {
    const midpoint = (y1 + y2) / 2;
    return `C ${x1} ${midpoint} ${x2} ${midpoint} ${x2} ${y2}`;
  };
  for (const e of drawable) {
    const a = positions.get(e.child)!, b = positions.get(e.source)!, track = route.get(e);
    const sameLane = a.lane === b.lane, start = `M ${a.x} ${a.y}`, end = `L ${b.x} ${b.y}`;
    if (track) {
      const x = lanePositions[track.lane] + track.track * trackSpacing;
      const out = a.y + (sameLane || e.role === "base" ? jog : rowHeight * 0.9);
      const into = b.y - (sameLane || e.role !== "base" ? jog : rowHeight);
      e.path = `${start} ${bend(a.x, a.y, x, out)} L ${x} ${into} ${bend(x, into, b.x, b.y)}`;
    } else if (b.row > a.row + 1) {
      e.path = sameLane ? `${start} ${end}` : `${start} L ${a.x} ${b.y - rowHeight} ${bend(a.x, b.y - rowHeight, b.x, b.y)}`;
    } else {
      const dual = e.role !== "base" && drawable.some(other => other.child === e.child && other.source === e.source && other.role === "base");
      const midpoint = (a.y + b.y) / 2;
      const curve = dual ? `C ${a.x + 9} ${midpoint} ${b.x + 9} ${midpoint} ${b.x} ${b.y}` : bend(a.x, a.y, b.x, b.y);
      e.path = `${start} ${sameLane && !dual ? end : curve}`;
    }
  }
  return { ordered, lanes, lanePositions, positions, edges, drawable, width: lanePositions.at(-1)! + right.at(-1)! * trackSpacing + 20, height: positions.size * rowHeight };
}
