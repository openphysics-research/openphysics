/**
 * Pure host-side graph snapshot diff for the graph viewer's live-delta path.
 * SSE drives diffed updates; the viewer never tears down and rebuilds the
 * scene. Changed nodes ship as full records; message FIFO
 * order is the consistency guarantee.
 */

import { GraphNode } from "./types";

export interface GraphDelta {
  added: GraphNode[];
  changed: GraphNode[];
  removed: string[];
}

function sameNode(a: GraphNode, b: GraphNode): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

/** Diff two node snapshots; null when nothing changed. */
export function diffGraph(
  prev: GraphNode[] | undefined,
  next: GraphNode[],
): GraphDelta | null {
  if (!prev) {
    return { added: [...next], changed: [], removed: [] };
  }
  const prevByLabel = new Map(prev.map((n) => [n.label, n]));
  const nextByLabel = new Map(next.map((n) => [n.label, n]));
  const added: GraphNode[] = [];
  const changed: GraphNode[] = [];
  const removed: string[] = [];
  for (const node of next) {
    const before = prevByLabel.get(node.label);
    if (!before) added.push(node);
    else if (!sameNode(before, node)) changed.push(node);
  }
  for (const node of prev) {
    if (!nextByLabel.has(node.label)) removed.push(node.label);
  }
  if (added.length === 0 && changed.length === 0 && removed.length === 0) {
    return null;
  }
  return { added, changed, removed };
}
