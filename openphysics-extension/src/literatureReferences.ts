import { PAPER_REFERENCE_READINGS_LOOKED_UP, paperReferenceReadings } from "./paperReferences";

/** A reader link names a registered paper, optionally at the same source
 * location used by paper_references. Paper keys and equation labels may both
 * contain colons, so the file/line anchor determines the split. */
export interface LiteratureReference {
  paperKey: string;
  file?: string;
  line?: number;
  endLine?: number;
  equation?: string;
}

export function resolveLiteratureReference(
  target: string, keys: ReadonlySet<string>,
): LiteratureReference | null {
  if (keys.has(target)) return { paperKey: target };
  // Anchor on an actual catalog identity: the first of the reference's first
  // readings whose key is registered and whose line is one.
  let looked = 0;
  for (const reading of paperReferenceReadings(target)) {
    if (looked++ === PAPER_REFERENCE_READINGS_LOOKED_UP) break;
    if (!keys.has(reading.paperKey)) continue;
    const [first, last] = reading.line.split("-");
    const line = Number(first), endLine = Number(last ?? first);
    if (!Number.isSafeInteger(line) || line < 1 || !Number.isSafeInteger(endLine) || endLine < line) continue;
    return { paperKey: reading.paperKey, file: reading.file, line, endLine, equation: reading.eqLabel || undefined };
  }
  return null;
}
