import {
  layoutNodeLabel,
  NODE_LABEL_LINE_HEIGHT,
  type PreparedNodeLabel,
} from "./nodeLabels";

export interface NodeLabelRecord {
  id: string;
  /** Full humanized title, independent of the fitted display lines. */
  text: string;
  prepared: PreparedNodeLabel;
  /** Card center and dimensions in local CSS screen pixels. */
  x: number;
  y: number;
  width: number;
  height: number;
  opacity: number;
  priority: boolean;
  hovered: boolean;
  reader: boolean;
}

export interface NodeLabelFrame {
  records: readonly NodeLabelRecord[];
  zoom: number;
  width: number;
  height: number;
  insets?: { right: number; bottom?: number };
  theme: { ink: string; readerInk: string; background: string; border: string };
}

interface Bounds { x0: number; y0: number; x1: number; y1: number }

export interface PaintedNodeLabel {
  id: string;
  text: string;
  lines: string[];
  fontPx: number;
  opacity: number;
  truncated: boolean;
  /** The card rectangle containing the painted text, in CSS screen pixels. */
  bounds: Bounds;
}

export interface NodeLabelLayerReadback {
  labels: PaintedNodeLabel[];
  tooltip: { id: string; text: string; bounds: Bounds } | null;
}

/** Canvas ownership and frame scheduling stay with the graph adapter. */
export function createNodeLabelLayer(host: HTMLElement, canvas: HTMLCanvasElement, fontFamily: string): {
  draw(frame: NodeLabelFrame): void;
  readback(): NodeLabelLayerReadback;
  destroy(): void;
} {
  const ctx = canvas.getContext("2d");
  const tooltip = host.ownerDocument.createElement("div");
  tooltip.dataset.graphNodeLabelTooltip = "";
  tooltip.setAttribute("role", "tooltip");
  tooltip.style.cssText = `position:absolute;display:none;box-sizing:border-box;pointer-events:none;z-index:1;padding:7px 9px;border:1px solid;border-radius:4px;white-space:normal;overflow-wrap:anywhere;overflow:hidden;font:12px/1.35 ${fontFamily};`;
  host.appendChild(tooltip);
  let destroyed = false;
  let painted: NodeLabelLayerReadback = { labels: [], tooltip: null };
  // Only the current tooltip's dimensions are retained; camera frames change
  // its anchor without forcing a DOM layout or accumulating zoom cache keys.
  let tooltipSizeKey = "";
  let tooltipWidth = 0;
  let tooltipHeight = 0;

  function hideTooltip(): void {
    tooltip.style.display = "none";
    painted.tooltip = null;
  }

  function drawTooltip(record: NodeLabelRecord | null, frame: NodeLabelFrame, width: number, height: number): void {
    const margin = 6;
    const availableWidth = width - margin * 2;
    const availableHeight = height - margin * 2;
    if (!record || !record.text.trim() || availableWidth < 30 || availableHeight < 24) {
      hideTooltip();
      return;
    }
    const maxWidth = Math.min(360, availableWidth);
    const sizeKey = `${record.text}\u0000${maxWidth}\u0000${availableHeight}`;
    tooltip.style.color = frame.theme.ink;
    tooltip.style.background = frame.theme.background;
    tooltip.style.borderColor = frame.theme.border;
    tooltip.style.display = "block";
    if (sizeKey !== tooltipSizeKey) {
      tooltip.textContent = record.text;
      tooltip.style.maxWidth = `${maxWidth}px`;
      tooltip.style.maxHeight = `${availableHeight}px`;
      // An explicit width makes wrapping independent of the previous anchor.
      tooltip.style.width = "max-content";
      const bounds = tooltip.getBoundingClientRect();
      tooltipWidth = Math.min(maxWidth, bounds.width);
      tooltipHeight = Math.min(availableHeight, bounds.height);
      tooltipSizeKey = sizeKey;
    }
    const left = Math.max(margin, Math.min(width - margin - tooltipWidth, record.x - tooltipWidth / 2));
    const below = record.y + record.height / 2 + 8;
    const preferredTop = below + tooltipHeight <= height - margin ? below : record.y - record.height / 2 - tooltipHeight - 8;
    const top = Math.max(margin, Math.min(height - margin - tooltipHeight, preferredTop));
    tooltip.style.left = `${left}px`;
    tooltip.style.top = `${top}px`;
    painted.tooltip = {
      id: record.id,
      text: record.text,
      bounds: { x0: left, y0: top, x1: left + tooltipWidth, y1: top + tooltipHeight },
    };
  }

  return {
    draw(frame: NodeLabelFrame): void {
      if (destroyed) return;
      painted = { labels: [], tooltip: null };
      if (!ctx) { hideTooltip(); return; }
      const width = Math.max(0, Number.isFinite(frame.width) ? frame.width : 0);
      const height = Math.max(0, Number.isFinite(frame.height) ? frame.height : 0);
      const unobscuredWidth = Math.max(0, width - Math.max(0, frame.insets?.right ?? 0));
      const unobscuredHeight = Math.max(0, height - Math.max(0, frame.insets?.bottom ?? 0));
      const ratio = host.ownerDocument.defaultView?.devicePixelRatio || 1;
      const pixelsWide = Math.round(width * ratio), pixelsHigh = Math.round(height * ratio);
      if (canvas.width !== pixelsWide || canvas.height !== pixelsHigh) {
        canvas.width = pixelsWide;
        canvas.height = pixelsHigh;
      }
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      ctx.save();
      ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
      ctx.beginPath();
      ctx.rect(0, 0, unobscuredWidth, unobscuredHeight);
      ctx.clip();
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      let hoveredHidden: NodeLabelRecord | null = null;
      for (const record of frame.records) {
        if (![record.x, record.y, record.width, record.height, record.opacity].every(Number.isFinite) ||
          record.width <= 0 || record.height <= 0 || record.opacity <= 0) continue;
        const bounds = {
          x0: record.x - record.width / 2, y0: record.y - record.height / 2,
          x1: record.x + record.width / 2, y1: record.y + record.height / 2,
        };
        if (bounds.x1 <= 0 || bounds.y1 <= 0 || bounds.x0 >= unobscuredWidth || bounds.y0 >= unobscuredHeight) continue;
        const layout = layoutNodeLabel(record.prepared, record.width, record.height, frame.zoom, record.priority);
        if (record.hovered && (!layout || layout.opacity <= 0 || layout.truncated)) hoveredHidden = record;
        if (!layout || layout.opacity <= 0) continue;
        const opacity = Math.min(1, record.opacity) * layout.opacity;
        ctx.globalAlpha = opacity;
        ctx.fillStyle = record.reader ? frame.theme.readerInk : frame.theme.ink;
        ctx.font = `${layout.fontPx}px ${fontFamily}`;
        const lineHeight = layout.fontPx * NODE_LABEL_LINE_HEIGHT;
        layout.lines.forEach((line, index) => {
          ctx.fillText(line, record.x, record.y + (index - (layout.lines.length - 1) / 2) * lineHeight);
        });
        painted.labels.push({ id: record.id, text: record.text, ...layout, opacity, bounds });
      }
      ctx.restore();
      drawTooltip(hoveredHidden, frame, unobscuredWidth, unobscuredHeight);
    },
    readback(): NodeLabelLayerReadback {
      return {
        labels: painted.labels.map((label) => ({ ...label, lines: [...label.lines], bounds: { ...label.bounds } })),
        tooltip: painted.tooltip ? { ...painted.tooltip, bounds: { ...painted.tooltip.bounds } } : null,
      };
    },
    destroy(): void {
      destroyed = true;
      tooltip.remove();
      ctx?.setTransform(1, 0, 0, 1, 0, 0);
      ctx?.clearRect(0, 0, canvas.width, canvas.height);
      painted = { labels: [], tooltip: null };
    },
  };
}
