import { strict as assert } from "node:assert";
import { describe, it } from "node:test";

import {
  arrangePapers,
  asCatalogSort,
  authorLastName,
  CatalogPaper,
  CATALOG_SORT_OPTIONS,
  DEFAULT_CATALOG_SORT,
  matchesCatalogQuery,
} from "../literatureCatalogView";

function paper(overrides: Partial<CatalogPaper> & { paper_key: string }): CatalogPaper {
  return {
    title: null,
    tier: 1,
    publication_year: null,
    tags: [],
    relevance: null,
    first_three_authors: [],
    added_at: null,
    ...overrides,
  };
}

const keys = (papers: readonly CatalogPaper[]): string[] =>
  papers.map((row) => String(row.paper_key));

describe("catalog search", () => {
  const catalog: CatalogPaper[] = [
    paper({
      paper_key: "Maldacena:1997re",
      title: "The Large N Limit of Superconformal Field Theories",
      tags: ["holography", "ads-cft"],
      first_three_authors: ["Maldacena, Juan"],
      relevance: "The correspondence this project rests on.",
    }),
    paper({
      paper_key: "Witten:1998qj",
      title: "Anti De Sitter Space And Holography",
      tags: ["holography"],
      first_three_authors: ["Witten, Edward"],
      relevance: "Boundary dictionary.",
    }),
    paper({
      paper_key: "Parke:1986gb",
      title: "An Amplitude for n Gluon Scattering",
      tags: ["amplitudes"],
      first_three_authors: ["Parke, Stephen", "Taylor, Tomasz"],
      relevance: null,
    }),
  ];

  it("matches on the title, case-insensitively", () => {
    assert.deepEqual(keys(arrangePapers(catalog, "SUPERCONFORMAL", "title")), [
      "Maldacena:1997re",
    ]);
  });

  it("matches a term carried by more than one field", () => {
    // Witten's title says it; Maldacena's tag does.
    assert.deepEqual(keys(arrangePapers(catalog, "holography", "title")), [
      "Witten:1998qj",
      "Maldacena:1997re",
    ]);
  });

  it("matches on the paper key, the tags, the authors, and the relevance note", () => {
    assert.deepEqual(keys(arrangePapers(catalog, "1986gb", "title")), ["Parke:1986gb"]);
    assert.deepEqual(keys(arrangePapers(catalog, "amplitudes", "title")), ["Parke:1986gb"]);
    assert.deepEqual(keys(arrangePapers(catalog, "taylor", "title")), ["Parke:1986gb"]);
    assert.deepEqual(keys(arrangePapers(catalog, "dictionary", "title")), ["Witten:1998qj"]);
  });

  it("matches a substring, not only a whole word", () => {
    assert.deepEqual(keys(arrangePapers(catalog, "onform", "title")), ["Maldacena:1997re"]);
  });

  it("treats an empty or whitespace-only query as no filter at all", () => {
    assert.equal(arrangePapers(catalog, "", "title").length, 3);
    assert.equal(arrangePapers(catalog, "   ", "title").length, 3);
    assert.ok(matchesCatalogQuery(paper({ paper_key: "X" }), ""));
  });

  it("survives rows whose optional text fields are absent", () => {
    const sparse = paper({ paper_key: "Bare:2020aaa" });
    assert.ok(matchesCatalogQuery(sparse, "bare"));
    assert.ok(!matchesCatalogQuery(sparse, "holography"));
  });

  it("returns nothing when the query matches nothing", () => {
    assert.deepEqual(arrangePapers(catalog, "supersymmetric quantum mechanics", "title"), []);
  });
});

describe("author family names", () => {
  it("takes the part before the comma from the canonical form", () => {
    assert.equal(authorLastName("Witten, Edward"), "Witten");
    assert.equal(authorLastName("van Nieuwenhuizen, Peter"), "van Nieuwenhuizen");
  });

  it("takes the final token when the name is written given-name first", () => {
    assert.equal(authorLastName("Alice Smith"), "Smith");
    assert.equal(authorLastName("A. Author"), "Author");
  });

  it("is empty for an absent author", () => {
    assert.equal(authorLastName(undefined), "");
    assert.equal(authorLastName("  "), "");
  });

  it("splits a multi-word family name written without a comma", () => {
    // Pinned, not endorsed: the comma form carries these correctly and is what
    // INSPIRE publishes. Changing the fallback should be a deliberate act, so
    // it has to come through this test.
    assert.equal(authorLastName("Jan van der Berg"), "Berg");
    assert.equal(authorLastName("van der Berg, Jan"), "van der Berg");
  });
});

describe("catalog sorting", () => {
  it("leads with the fetched tier, then the first author's family name", () => {
    const catalog = [
      paper({ paper_key: "T1_W", tier: 1, first_three_authors: ["Witten, Edward"] }),
      paper({ paper_key: "T2_Z", tier: 2, first_three_authors: ["Zumino, Bruno"] }),
      paper({ paper_key: "T1_A", tier: 1, first_three_authors: ["Abbott, Larry"] }),
      paper({ paper_key: "T2_A", tier: 2, first_three_authors: ["Arkani-Hamed, Nima"] }),
    ];
    assert.deepEqual(keys(arrangePapers(catalog, "", "tier")), ["T2_A", "T2_Z", "T1_A", "T1_W"]);
  });

  it("orders years newest-first and puts undated papers last", () => {
    const catalog = [
      paper({ paper_key: "OLD", publication_year: 1974 }),
      paper({ paper_key: "NONE", publication_year: null }),
      paper({ paper_key: "NEW", publication_year: 2024 }),
    ];
    assert.deepEqual(keys(arrangePapers(catalog, "", "year")), ["NEW", "OLD", "NONE"]);
  });

  it("orders titles A-Z, ignoring case, and falls back to the key when untitled", () => {
    const catalog = [
      paper({ paper_key: "K1", title: "zeta functions" }),
      paper({ paper_key: "K2", title: "Anomalies" }),
      paper({ paper_key: "Bare" }),
    ];
    assert.deepEqual(keys(arrangePapers(catalog, "", "title")), ["K2", "Bare", "K1"]);
  });

  it("orders by most recently added, undated last", () => {
    const catalog = [
      paper({ paper_key: "FIRST", added_at: "2026-01-04T09:00:00Z" }),
      paper({ paper_key: "UNSET", added_at: null }),
      paper({ paper_key: "LATEST", added_at: "2026-08-01T09:00:00Z" }),
    ];
    assert.deepEqual(keys(arrangePapers(catalog, "", "added")), ["LATEST", "FIRST", "UNSET"]);
  });

  it("breaks a full tie on the paper key, so re-renders never reshuffle", () => {
    const catalog = [
      paper({ paper_key: "Bbb", tier: 2, title: "Same" }),
      paper({ paper_key: "Aaa", tier: 2, title: "Same" }),
    ];
    assert.deepEqual(keys(arrangePapers(catalog, "", "tier")), ["Aaa", "Bbb"]);
  });

  it("leaves the caller's array untouched", () => {
    const catalog = [paper({ paper_key: "B", tier: 1 }), paper({ paper_key: "A", tier: 2 })];
    arrangePapers(catalog, "", "tier");
    assert.deepEqual(keys(catalog), ["B", "A"]);
  });

  it("falls back to the default sort for an unknown id", () => {
    assert.equal(asCatalogSort("relevance"), DEFAULT_CATALOG_SORT);
    assert.equal(asCatalogSort(undefined), DEFAULT_CATALOG_SORT);
    assert.equal(asCatalogSort("year"), "year");
    assert.equal(CATALOG_SORT_OPTIONS[0].value, DEFAULT_CATALOG_SORT);
  });
});
