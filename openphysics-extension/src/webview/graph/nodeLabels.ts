/** Node labels are measured once, then fitted entirely in screen coordinates. */
export const NODE_LABEL_REFERENCE_FONT_PX = 10.5;
export const NODE_LABEL_MIN_FONT_PX = 9;
export const NODE_LABEL_MAX_FONT_PX = 12;
export const NODE_LABEL_LINE_HEIGHT = 1.2;
export const NODE_LABEL_PADDING_PX = 2;
export const NODE_LABEL_FADE_ROOM_PX = 4;
export const NODE_LABEL_MIN_PREFIX_CHARACTERS = 6;

const ELLIPSIS = "…";
const FIT_EPSILON = 1e-7;

interface LabelCandidate {
  /** Codepoint indices; a space at a wrap is omitted from both lines. */
  readonly end: number;
  readonly split: number;
  readonly secondStart: number;
  readonly lineCount: 1 | 2;
  readonly width: number;
  /** Whole words, final-word truncation, then hard wrapping. */
  readonly preference: 0 | 1 | 2;
}

export interface PreparedNodeLabel {
  readonly text: string;
  /** Prepared data contains no Canvas or zoom-dependent state. */
  readonly codepoints: readonly string[];
  readonly candidates: readonly LabelCandidate[];
}

export interface NodeLabelLayout {
  lines: string[];
  fontPx: number;
  opacity: number;
  truncated: boolean;
}

/** The callback measures in NODE_LABEL_REFERENCE_FONT_PX and the paint font. */
export function prepareNodeLabel(text: string, measure: (text: string) => number): PreparedNodeLabel {
  const normalized = text.replace(/\s+/gu, " ").trim();
  const codepoints = Array.from(normalized);
  if (codepoints.length === 0) return { text: normalized, codepoints, candidates: [] };

  const widthOf = (value: string): number => {
    const width = measure(value);
    return Number.isFinite(width) && width >= 0 ? width : Infinity;
  };
  const offsets = [0];
  const prefixWidths = [0];
  const significantCharacters = [0];
  const wordBreaks: number[] = [];
  for (let index = 0; index < codepoints.length; index++) {
    offsets.push(offsets[index] + codepoints[index].length);
    prefixWidths.push(widthOf(normalized.slice(0, offsets[index + 1])));
    significantCharacters.push(significantCharacters[index] + (codepoints[index] === " " ? 0 : 1));
    if (codepoints[index] === " ") wordBreaks.push(index);
  }

  const ellipsisWidth = widthOf(ELLIPSIS);
  const candidates: LabelCandidate[] = [];
  // One candidate per prefix and wrap style, rather than every combination of
  // first-line break and final-line truncation. Only indices and widths survive
  // preparation; long titles do not retain a quadratic collection of strings.
  for (let end = codepoints.length; end > 0; end--) {
    if (codepoints[end - 1] === " ") continue;
    const suffix = end === codepoints.length ? "" : ELLIPSIS;
    const meaningful = end === codepoints.length || significantCharacters[end] >= NODE_LABEL_MIN_PREFIX_CHARACTERS;
    if (!meaningful) continue;
    const prefix = normalized.slice(0, offsets[end]);
    const wordEnd = end === codepoints.length || codepoints[end] === " ";
    candidates.push({
      end, split: end, secondStart: end, lineCount: 1,
      width: suffix ? widthOf(prefix + suffix) : prefixWidths[end],
      preference: wordEnd ? 0 : 2,
    });
    if (end < 2) continue;

    const target = (prefixWidths[end] + (suffix ? ellipsisWidth : 0)) / 2;
    const findWrap = (breaks: readonly number[], wordWrap: boolean): LabelCandidate | null => {
      // Neighbours of the measured midpoint give a balanced wrap without
      // enumerating all splits for every possible visible prefix.
      let low = 0;
      let high = breaks.length;
      while (low < high) {
        const middle = (low + high) >>> 1;
        if (prefixWidths[breaks[middle]] < target) low = middle + 1;
        else high = middle;
      }
      let best: LabelCandidate | null = null;
      for (const position of [low - 1, low]) {
        let split = breaks[position];
        if (split === undefined) continue;
        let secondStart = split + (wordWrap ? 1 : 0);
        if (!wordWrap && codepoints[split - 1] === " ") split--;
        if (!wordWrap && codepoints[secondStart] === " ") secondStart++;
        if (split <= 0 || secondStart >= end) continue;
        const width = Math.max(
          prefixWidths[split],
          widthOf(normalized.slice(offsets[secondStart], offsets[end]) + suffix),
        );
        if (!best || width < best.width) {
          const boundaryWrap = secondStart > split;
          best = { end, split, secondStart, lineCount: 2, width,
            preference: boundaryWrap ? (wordEnd ? 0 : 1) : 2 };
        }
      }
      return best;
    };

    const wordWrap = findWrap(wordBreaks, true);
    if (wordWrap) candidates.push(wordWrap);
    // Hard wrapping remains available when a long identifier cannot fit at a
    // word boundary. Layout prefers readable words over a longer hard wrap.
    let low = 1;
    let high = end;
    while (low < high) {
      const middle = (low + high) >>> 1;
      if (prefixWidths[middle] < target) low = middle + 1;
      else high = middle;
    }
    const hardWrap = findWrap([Math.max(1, low - 1), Math.min(end - 1, low)], false);
    if (hardWrap && (!wordWrap || hardWrap.split !== wordWrap.split)) candidates.push(hardWrap);
  }
  return { text: normalized, codepoints, candidates };
}

/** Width and height include the node's padding and are already projected to pixels. */
export function layoutNodeLabel(
  prepared: PreparedNodeLabel,
  widthPx: number,
  heightPx: number,
  zoom: number,
  priority: boolean,
): NodeLabelLayout | null {
  if (![widthPx, heightPx, zoom].every(Number.isFinite) || zoom <= 0) return null;
  const width = widthPx - NODE_LABEL_PADDING_PX * 2;
  const height = heightPx - NODE_LABEL_PADDING_PX * 2;
  if (width <= 0 || height <= 0 || prepared.candidates.length === 0) return null;

  const desiredFont = Math.max(NODE_LABEL_MIN_FONT_PX,
    Math.min(NODE_LABEL_MAX_FONT_PX, NODE_LABEL_REFERENCE_FONT_PX * zoom));
  const fonts = [0, 0, 0];
  let room = -Infinity;
  for (const candidate of prepared.candidates) {
    if (!Number.isFinite(candidate.width)) continue;
    fonts[candidate.preference] = Math.max(fonts[candidate.preference], Math.min(
      desiredFont,
      candidate.width === 0 ? desiredFont : width * NODE_LABEL_REFERENCE_FONT_PX / candidate.width,
      height / (candidate.lineCount * NODE_LABEL_LINE_HEIGHT),
    ));
    room = Math.max(room, Math.min(
      width - candidate.width * NODE_LABEL_MIN_FONT_PX / NODE_LABEL_REFERENCE_FONT_PX,
      height - candidate.lineCount * NODE_LABEL_LINE_HEIGHT * NODE_LABEL_MIN_FONT_PX,
    ));
  }
  const preference = fonts.findIndex((font) => font + FIT_EPSILON >= NODE_LABEL_MIN_FONT_PX);
  if (preference < 0) return null;
  const fontPx = Math.max(NODE_LABEL_MIN_FONT_PX, fonts[preference]);

  // Search whole words before final-word truncation or hard wrapping, even
  // when breaking words could squeeze a longer prefix into the same card.
  const candidate = prepared.candidates.find((entry) =>
    entry.preference === preference &&
    entry.width * fontPx / NODE_LABEL_REFERENCE_FONT_PX <= width + FIT_EPSILON &&
    entry.lineCount * NODE_LABEL_LINE_HEIGHT * fontPx <= height + FIT_EPSILON);
  if (!candidate) return null;
  const truncated = candidate.end < prepared.codepoints.length;
  const suffix = truncated ? ELLIPSIS : "";
  const lines = candidate.lineCount === 1
    ? [prepared.codepoints.slice(0, candidate.end).join("") + suffix]
    : [
      prepared.codepoints.slice(0, candidate.split).join(""),
      prepared.codepoints.slice(candidate.secondStart, candidate.end).join("") + suffix,
    ];
  const fade = Math.max(0, Math.min(1, room / NODE_LABEL_FADE_ROOM_PX));
  return { lines, fontPx, opacity: priority ? 1 : fade * fade * (3 - 2 * fade), truncated };
}
