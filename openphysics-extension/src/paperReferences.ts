/** One reading of a `paperKEY:fileName:lineNumber[:eqLabel]` reference.
 *  `eqLabel` is null where nothing follows the line field, and empty for a
 *  bare trailing colon. */
export interface PaperReferenceReading {
  paperKey: string;
  file: string;
  line: string;
  eqLabel: string | null;
}

/** How many of a reference's readings, from the first, a reader with the
 *  catalogue at hand looks through for one whose key is a registered paper. */
export const PAPER_REFERENCE_READINGS_LOOKED_UP = 8;

/** A `lineNumber` field: ASCII digits, or two runs of them joined by a hyphen. */
const LINE = /^[0-9]+(?:-[0-9]+)?$/;

/** The readings of a paper reference, read left to right, in order, as the
 *  backend reads them. A reading is a line-shaped colon-delimited field with a
 *  non-empty `fileName` field and a non-empty `paperKEY` before it; `eqLabel`
 *  is everything after it, so the key may contain colons and the label may be
 *  a number. A string with no reading, or one that holds a line break, yields
 *  nothing. A reading is built only when it is asked for. */
export function* paperReferenceReadings(reference: string): Generator<PaperReferenceReading> {
  if (/[\r\n]/.test(reference)) return;
  const fields = reference.split(":");
  for (let index = 2; index < fields.length; index++) {
    if (!fields[index - 1] || !LINE.test(fields[index])) continue;
    const paperKey = fields.slice(0, index - 1).join(":");
    if (!paperKey) continue;
    const rest = fields.slice(index + 1);
    yield {
      paperKey,
      file: fields[index - 1],
      line: fields[index],
      eqLabel: rest.length ? rest.join(":") : null,
    };
  }
}
