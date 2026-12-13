// Field-to-catalog map: given a skill block kind and a frontmatter field
// name, what catalog section supplies valid values? Must stay in sync with
// the daemon-side `validate_source_library`.

import type { AuthoringCatalog } from "./catalog";

export type SkillBlockKind = "role" | "capability" | "canon" | "guide" | "fragment";

export interface CatalogEntry {
  id: string;
  displayName: string;
  summary: string;
  sourcePath?: string;
}

export type CatalogResolver = (catalog: AuthoringCatalog) => CatalogEntry[];

export interface FieldDescriptor {
  /** Catalog resolver, or `null` for fields that take free-form values (no completion / no resolution check). */
  resolver: CatalogResolver | null;
  /** Diagnostic class for unresolved values; `null` matches `resolver === null`. */
  unresolvedDiagnostic:
    | "unresolved_fragment_id"
    | "unresolved_tool_id"
    | null;
}

const fragmentResolver = (kind: string): CatalogResolver => (catalog) =>
  catalog.fragmentsByKind(kind).map(row => ({
    id: row.id,
    displayName: row.display_name,
    summary: row.summary,
    sourcePath: row.source_path,
  }));

const toolsResolver: CatalogResolver = (catalog) =>
  catalog.tools().map(row => ({
    id: row.id,
    displayName: row.display_name,
    summary: row.summary,
  }));

// ``provides_tools`` on a capability carries flat ``capability_tool_name``
// aliases (the capability's own tools — not namespaced MCP ``tool_id``s)
// and/or ``tool_group.*`` fragment refs (shared subsets handed to
// attachers). Both kinds resolve here.
const capabilityProvidesToolsResolver: CatalogResolver = (catalog) => [
  ...catalog.tools()
    .filter(row => row.capability_tool_name)
    .map(row => ({
      id: row.capability_tool_name as string,
      displayName: row.capability_tool_name as string,
      summary: row.summary,
    })),
  ...catalog.fragmentsByKind("tool_group").map(row => ({
    id: row.id,
    displayName: row.display_name,
    summary: row.summary,
    sourcePath: row.source_path,
  })),
];

const stateSubscriptionResolver: CatalogResolver = (catalog) =>
  catalog.stateSubscriptions().map(row => ({
    id: row.id,
    displayName: row.display_name,
    summary: row.summary,
    sourcePath: row.source_path,
  }));

const capabilityResolver: CatalogResolver = (catalog) =>
  catalog.skillBlocksByKind("capability").map(row => ({
    id: row.id,
    displayName: row.display_name,
    summary: row.summary,
    sourcePath: row.source_path ?? undefined,
  }));

const roleFields: Record<string, FieldDescriptor> = {
  // Renamed from the legacy ``optional_tool_groups`` to the ``tools`` section.
  tools: { resolver: fragmentResolver("tool_group"), unresolvedDiagnostic: "unresolved_fragment_id" },
  startup_contract: { resolver: fragmentResolver("startup_step"), unresolvedDiagnostic: "unresolved_fragment_id" },
  behavior_rules: { resolver: fragmentResolver("behavior_rule"), unresolvedDiagnostic: "unresolved_fragment_id" },
  failure_modes: { resolver: fragmentResolver("failure_mode"), unresolvedDiagnostic: "unresolved_fragment_id" },
  caller_passes: { resolver: fragmentResolver("handoff_slot"), unresolvedDiagnostic: "unresolved_fragment_id" },
  role_returns: { resolver: fragmentResolver("handoff_slot"), unresolvedDiagnostic: "unresolved_fragment_id" },
  durable_outputs: { resolver: fragmentResolver("deliverable_kind"), unresolvedDiagnostic: "unresolved_fragment_id" },
  success_criteria: { resolver: fragmentResolver("success_criterion"), unresolvedDiagnostic: "unresolved_fragment_id" },
  // State subscriptions are not a section; they validate against the
  // operational-state catalog with their own diagnostic class.
  startup_state_subscription: { resolver: stateSubscriptionResolver, unresolvedDiagnostic: "unresolved_fragment_id" },
  primary_tools: { resolver: toolsResolver, unresolvedDiagnostic: "unresolved_tool_id" },
  capability_skills: { resolver: capabilityResolver, unresolvedDiagnostic: "unresolved_fragment_id" },
};

const capabilityFields: Record<string, FieldDescriptor> = {
  provides_tools: { resolver: capabilityProvidesToolsResolver, unresolvedDiagnostic: "unresolved_tool_id" },
  // Capability section-contribution fields use the bare section ids from
  // sections.yaml — the same vocabulary as role section fields. Entries are
  // appended to the attaching role's section list at compose time. The
  // tools section is deliberately absent: tool routing (own tools and
  // shared tool_group refs alike) goes through provides_tools.
  startup_contract: { resolver: fragmentResolver("startup_step"), unresolvedDiagnostic: "unresolved_fragment_id" },
  behavior_rules: { resolver: fragmentResolver("behavior_rule"), unresolvedDiagnostic: "unresolved_fragment_id" },
  failure_modes: { resolver: fragmentResolver("failure_mode"), unresolvedDiagnostic: "unresolved_fragment_id" },
  durable_outputs: { resolver: fragmentResolver("deliverable_kind"), unresolvedDiagnostic: "unresolved_fragment_id" },
  caller_passes: { resolver: fragmentResolver("handoff_slot"), unresolvedDiagnostic: "unresolved_fragment_id" },
  role_returns: { resolver: fragmentResolver("handoff_slot"), unresolvedDiagnostic: "unresolved_fragment_id" },
  success_criteria: { resolver: fragmentResolver("success_criterion"), unresolvedDiagnostic: "unresolved_fragment_id" },
};

// A guide is a standalone authored skill: no section-contribution fields, and
// `provides_tools` routes exactly as a capability's does.
const guideFields: Record<string, FieldDescriptor> = {
  provides_tools: { resolver: capabilityProvidesToolsResolver, unresolvedDiagnostic: "unresolved_tool_id" },
};

const fragmentToolGroupFields: Record<string, FieldDescriptor> = {
  tool_ids: { resolver: toolsResolver, unresolvedDiagnostic: "unresolved_tool_id" },
};

/**
 * Determine the skill block kind from a workspace-relative source path.
 * Returns null for paths outside the skill source tree.
 */
export function classifySkillSourcePath(relativePath: string): {
  blockKind: SkillBlockKind;
  fragmentKind?: string;
} | null {
  const segments = relativePath.split(/[\\/]/);
  const idx = segments.indexOf("skill-source");
  if (idx === -1 || idx + 1 >= segments.length) {
    return null;
  }
  const dir = segments[idx + 1];
  if (dir === "roles") return { blockKind: "role" };
  if (dir === "capabilities") return { blockKind: "capability" };
  if (dir === "canon") return { blockKind: "canon" };
  if (dir === "guides") return { blockKind: "guide" };
  if (dir === "fragments") {
    const fragmentKind = segments[idx + 2];
    return fragmentKind ? { blockKind: "fragment", fragmentKind } : null;
  }
  return null;
}

const BLOCK_SCHEMA_FILES: Record<string, string> = {
  role: "skill-block-role.schema.json",
  capability: "skill-block-capability.schema.json",
  canon: "skill-block-canon.schema.json",
  guide: "skill-block-guide.schema.json",
};

/** The universal fragment schema — the fallback for a kind that ships no file of its own. */
export const UNIVERSAL_FRAGMENT_SCHEMA = "fragment.schema.json";

/**
 * Schema file names to try for a classification, in priority order.
 *
 * Fragment kinds are an open set — a folder under `skill-source/fragments/`
 * declares one — so the per-kind schema is resolved by name convention rather
 * than a fixed table, falling back to the universal fragment schema. Mirrors
 * `skills/diagnostics.py::_load_schema`.
 */
export function schemaFileCandidates(
  classification: { blockKind: SkillBlockKind; fragmentKind?: string },
): string[] {
  if (classification.blockKind === "fragment") {
    if (!classification.fragmentKind) {
      return [];
    }
    return [
      `fragment-${classification.fragmentKind.replace(/_/g, "-")}.schema.json`,
      UNIVERSAL_FRAGMENT_SCHEMA,
    ];
  }
  const file = BLOCK_SCHEMA_FILES[classification.blockKind];
  return file ? [file] : [];
}

export function describeField(
  classification: { blockKind: SkillBlockKind; fragmentKind?: string },
  fieldName: string,
): FieldDescriptor | null {
  if (classification.blockKind === "role") {
    return roleFields[fieldName] ?? null;
  }
  if (classification.blockKind === "capability") {
    return capabilityFields[fieldName] ?? null;
  }
  if (classification.blockKind === "guide") {
    return guideFields[fieldName] ?? null;
  }
  if (classification.blockKind === "fragment" && classification.fragmentKind === "tool_group") {
    return fragmentToolGroupFields[fieldName] ?? null;
  }
  return null;
}
