/**
 * Catalog browse logic for the Literature panel: the toolbar's search filter
 * and its sort order, as pure functions over the catalog rows.
 *
 * Kept vscode-free (the `listRowView.ts` convention) so the ordering rules are
 * assertable without a webview. The panel host owns the query and sort as view
 * state and arranges the rows here before posting them, so the webview renders
 * the list it is given and this module is the single statement of the rules.
 */

/** The catalog fields the browse controls read. Structural, so the wire type
 *  `LiteraturePaperRow` satisfies it without this module importing it. */
export interface CatalogPaper {
  paper_key?: string | null;
  title?: string | null;
  tier?: number | null;
  publication_year?: number | null;
  tags?: readonly string[] | null;
  relevance?: string | null;
  first_three_authors?: readonly string[] | null;
  added_at?: string | null;
}

/** Why the Open-PDF affordance is inert on a row whose paper has no local
 *  file yet, naming both routes that would produce one. */
export const PDF_NOT_DOWNLOADED =
  "PDF not downloaded yet — `lit.fetch_paper` (or `openphysics literature fetch`) downloads it.";

export type CatalogSort = "tier" | "year" | "title" | "added";

/** The sort dropdown's options, in display order; the first is the default. */
export const CATALOG_SORT_OPTIONS: ReadonlyArray<{ value: CatalogSort; label: string }> = [
  { value: "tier", label: "Tier" },
  { value: "year", label: "Year" },
  { value: "title", label: "Title" },
  { value: "added", label: "Added" },
];

export const DEFAULT_CATALOG_SORT: CatalogSort = "tier";

/** Coerce a posted sort id back to a known one. */
export function asCatalogSort(value: unknown): CatalogSort {
  return CATALOG_SORT_OPTIONS.some((option) => option.value === value)
    ? (value as CatalogSort)
    : DEFAULT_CATALOG_SORT;
}

/**
 * An author's family name, for the tier tie-break.
 *
 * Catalog rows carry whatever the source published: INSPIRE's canonical
 * "Family, Given" and a plain "Given Family" both occur, so the comma decides
 * which side holds the family name.
 *
 * Without a comma this takes the final word, which splits a multi-word family
 * name ("Jan van der Berg" sorts under Berg). Accepted: the comma form carries
 * these correctly and is what INSPIRE publishes, and the cost of guessing
 * wrong on the other form is one row out of place in a tie-break.
 */
export function authorLastName(author: string | null | undefined): string {
  const name = String(author ?? "").trim();
  if (!name) {
    return "";
  }
  const comma = name.indexOf(",");
  if (comma >= 0) {
    return name.slice(0, comma).trim();
  }
  const parts = name.split(/\s+/);
  return parts[parts.length - 1];
}

function firstAuthorLastName(paper: CatalogPaper): string {
  return authorLastName((paper.first_three_authors ?? [])[0]).toLowerCase();
}

/** Everything the search box matches against. */
function haystack(paper: CatalogPaper): string {
  return [
    paper.title ?? "",
    paper.paper_key ?? "",
    ...(paper.tags ?? []),
    ...(paper.first_three_authors ?? []),
    paper.relevance ?? "",
  ]
    .join(" ")
    .toLowerCase();
}

/** Case-insensitive substring match over title, key, tags, authors, and the
 *  relevance note. An empty or whitespace-only query matches everything. */
export function matchesCatalogQuery(paper: CatalogPaper, query: string): boolean {
  const needle = String(query ?? "").trim().toLowerCase();
  return needle ? haystack(paper).includes(needle) : true;
}

/** Compare two possibly-absent values, sorting absent ones last whichever
 *  direction the comparison itself runs. */
function withMissingLast<T>(
  left: T | null | undefined,
  right: T | null | undefined,
  compare: (a: T, b: T) => number
): number {
  const leftMissing = left === null || left === undefined || left === "";
  const rightMissing = right === null || right === undefined || right === "";
  if (leftMissing || rightMissing) {
    return leftMissing === rightMissing ? 0 : leftMissing ? 1 : -1;
  }
  return compare(left as T, right as T);
}

function byTitle(left: CatalogPaper, right: CatalogPaper): number {
  const leftTitle = String(left.title ?? left.paper_key ?? "");
  const rightTitle = String(right.title ?? right.paper_key ?? "");
  return leftTitle.localeCompare(rightTitle, undefined, { sensitivity: "base" });
}

/** The stable last resort, so equal rows keep one order across renders. */
function byKey(left: CatalogPaper, right: CatalogPaper): number {
  return String(left.paper_key ?? "").localeCompare(String(right.paper_key ?? ""));
}

const COMPARATORS: Record<CatalogSort, (left: CatalogPaper, right: CatalogPaper) => number> = {
  // Tier 2 is the deliberately promoted working set — the papers whose content
  // is on disk lead — and within one tier the first author's family name orders
  // them.
  tier: (left, right) =>
    Number(right.tier ?? 0) - Number(left.tier ?? 0) ||
    firstAuthorLastName(left).localeCompare(firstAuthorLastName(right)) ||
    byTitle(left, right),
  year: (left, right) =>
    withMissingLast(
      left.publication_year,
      right.publication_year,
      (a, b) => Number(b) - Number(a)
    ) || byTitle(left, right),
  title: byTitle,
  added: (left, right) =>
    withMissingLast(left.added_at, right.added_at, (a, b) => String(b).localeCompare(String(a))) ||
    byTitle(left, right),
};

/** Filter by the search query, then order by the chosen sort. Returns a new
 *  array; the input is never mutated. */
export function arrangePapers<T extends CatalogPaper>(
  papers: readonly T[],
  query: string,
  sort: CatalogSort
): T[] {
  const compare = COMPARATORS[asCatalogSort(sort)];
  return papers
    .filter((paper) => matchesCatalogQuery(paper, query))
    .sort((left, right) => compare(left, right) || byKey(left, right));
}
