// Pure (no vscode) definition-resolution helper. The vscode binding in
// `definition.ts` thinly wraps this and turns the result into
// `vscode.Location`.

import type { AuthoringCatalog } from "./catalog";
import { classifySkillSourcePath, describeField } from "./fieldMap";
import { OffsetRange, findListItemAtOffset } from "./frontmatter";

export interface DefinitionPayload {
  /** Workspace-relative source path of the resolved entry. */
  sourcePath: string;
  /** Range (byte offsets in the *source* doc) covering the value being clicked. */
  originRange: OffsetRange;
}

export function computeDefinition(
  text: string,
  offset: number,
  sourceRelativePath: string,
  catalog: AuthoringCatalog,
): DefinitionPayload | null {
  const classification = classifySkillSourcePath(sourceRelativePath);
  if (!classification) {
    return null;
  }
  const hit = findListItemAtOffset(text, offset);
  if (!hit) {
    return null;
  }
  const descriptor = describeField(classification, hit.fieldName);
  if (!descriptor || !descriptor.resolver) {
    return null;
  }
  const entry = descriptor.resolver(catalog).find(e => e.id === hit.itemValue);
  if (!entry || !entry.sourcePath) {
    return null;
  }
  return { sourcePath: entry.sourcePath, originRange: hit.valueRange };
}
