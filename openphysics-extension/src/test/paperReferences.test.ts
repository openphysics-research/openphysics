import assert from "node:assert/strict";
import * as fs from "node:fs";
import * as path from "node:path";
import { describe, it } from "node:test";

import { resolveLiteratureReference } from "../literatureReferences";
import { paperReferenceReadings } from "../paperReferences";
import { paperKey } from "../webview/graph/scene";

/** Reference strings with their readings, read by this test and by the
 *  backend's own test of its reader (`tests/unit/store/test_paper_references.py`). */
interface CorpusReading { key: string; file: string; line: string; label: string | null }
interface CorpusCase { name: string; reference: string; readings: CorpusReading[] }

const REPO_ROOT = path.resolve(__dirname, "..", "..", "..");
const CORPUS: CorpusCase[] = JSON.parse(
  fs.readFileSync(path.join(REPO_ROOT, "tests", "fixtures", "paper_references", "readings.json"), "utf8"),
).cases;

describe("the corpus of paper references", () => {
  it("holds cases", () => assert.ok(CORPUS.length > 0));

  for (const { name, reference, readings } of CORPUS) {
    it(`reads ${name} as written`, () => {
      const read = [...paperReferenceReadings(reference)].map(
        (reading): CorpusReading => ({
          key: reading.paperKey, file: reading.file, line: reading.line, label: reading.eqLabel,
        }),
      );
      assert.deepEqual(read, readings);
    });

    it(`keys ${name} by its first reading`, () => {
      assert.equal(paperKey(reference), readings.length ? readings[0].key : reference);
    });

    it(`links ${name} to its first reading where that key alone is registered`, () => {
      const first = readings[0];
      if (!first) {
        assert.equal(resolveLiteratureReference(reference, new Set(["weinberg", "K", "a"])), null);
        return;
      }
      const [lo, hi] = first.line.split("-");
      assert.deepEqual(resolveLiteratureReference(reference, new Set([first.key])), {
        paperKey: first.key,
        file: first.file,
        line: Number(lo),
        endLine: Number(hi ?? lo),
        equation: first.label || undefined,
      });
    });
  }
});
