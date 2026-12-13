/** Minimal structural surface shared with VS Code's DiagnosticCollection. */
export interface ReplaceableDiagnosticCollection<TUri, TDiagnostic> {
  clear(): void;
  set(entries: ReadonlyArray<readonly [TUri, ReadonlyArray<TDiagnostic> | undefined]>): void;
}

/**
 * Replace every published URI, including removing files omitted by the next
 * successful result. DiagnosticCollection.set(entries) updates only the URIs
 * present in `entries`, so the clear is part of the replacement operation.
 */
export function replaceDiagnosticCollection<TUri, TDiagnostic>(
  collection: ReplaceableDiagnosticCollection<TUri, TDiagnostic>,
  entries: ReadonlyArray<readonly [TUri, ReadonlyArray<TDiagnostic> | undefined]>,
): void {
  collection.clear();
  collection.set(entries);
}
