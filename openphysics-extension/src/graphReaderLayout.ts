/** Workspace preference shared by the graph host and its reader. Sizes are
 * remembered independently; temporary viewport clamping does not rewrite them. */
export interface GraphReaderLayout {
  dock: "auto" | "right" | "bottom";
  width: number;
  height: number;
}

export const DEFAULT_GRAPH_READER_LAYOUT: GraphReaderLayout = {
  dock: "auto", width: 380, height: 320,
};

export function readGraphReaderLayout(value: unknown): GraphReaderLayout | null {
  if (!value || typeof value !== "object") return null;
  const candidate = value as Partial<GraphReaderLayout>;
  if (candidate.dock !== "auto" && candidate.dock !== "right" && candidate.dock !== "bottom") return null;
  if (typeof candidate.width !== "number" || !Number.isFinite(candidate.width) || candidate.width <= 0 ||
      typeof candidate.height !== "number" || !Number.isFinite(candidate.height) || candidate.height <= 0) return null;
  return { dock: candidate.dock, width: Math.max(1, Math.round(candidate.width)),
    height: Math.max(1, Math.round(candidate.height)) };
}
