import test from "node:test";
import assert from "node:assert/strict";
import {
  replaceDiagnosticCollection,
  ReplaceableDiagnosticCollection,
} from "../diagnosticCollectionReplace";

class UpdatingCollection implements ReplaceableDiagnosticCollection<string, string> {
  readonly values = new Map<string, readonly string[]>();

  clear(): void {
    this.values.clear();
  }

  set(entries: ReadonlyArray<readonly [string, ReadonlyArray<string> | undefined]>): void {
    for (const [uri, diagnostics] of entries) {
      if (diagnostics === undefined) {
        this.values.delete(uri);
      } else {
        this.values.set(uri, diagnostics);
      }
    }
  }
}

test("successful diagnostic publication clears omitted URIs", () => {
  const collection = new UpdatingCollection();

  replaceDiagnosticCollection(collection, [["file:///A.md", ["A issue"]]]);
  assert.deepEqual(Array.from(collection.values), [["file:///A.md", ["A issue"]]]);

  replaceDiagnosticCollection(collection, []);
  assert.deepEqual(Array.from(collection.values), [], "A -> empty removes A");

  replaceDiagnosticCollection(collection, [["file:///A.md", ["new A issue"]]]);
  replaceDiagnosticCollection(collection, [["file:///B.md", ["B issue"]]]);
  assert.deepEqual(
    Array.from(collection.values),
    [["file:///B.md", ["B issue"]]],
    "A -> B removes A instead of retaining an omitted URI",
  );
});
