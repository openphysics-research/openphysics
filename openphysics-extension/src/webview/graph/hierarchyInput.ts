/**
 * The narrow boundary between the graph wire response and the hierarchy
 * placer.  This module intentionally does not import Scene (or any renderer
 * module): the graph response is a host concern and the layout input is a
 * placer concern.
 */

import {
  GraphHierarchyGoalPayload,
  GraphHierarchyNodeHomePayload,
  GraphHierarchyPayloadV1,
  GraphHierarchyProductPayload,
  GraphHierarchyStagePayload,
  HierarchyLayoutGoalInput,
  HierarchyLayoutInput,
  HierarchyLayoutNodeInput,
  HierarchyLayoutStageInput,
  OriginStageMethod,
} from "./hierarchyTypes";

/** The subset of GraphPayloadNode consumed by this adapter. */
export interface HierarchyWireNode {
  label: string;
  status?: string;
  dependencies?: readonly string[];
  tags?: readonly string[];
  created_at?: string;
  paper_references?: readonly string[];
  target_id?: string | null;
}

/** A descriptive alias for callers that do not use the Scene module. */
export type GraphHierarchyNodeInput = HierarchyWireNode;

export class HierarchyInputError extends Error {
  readonly path: string;

  constructor(path: string, message: string) {
    super(`${path}: ${message}`);
    this.name = "HierarchyInputError";
    this.path = path;
  }
}

const ORIGIN_METHODS: ReadonlySet<OriginStageMethod> = new Set([
  "no-stage-membership",
  "origin-report-match",
  "creation-window-fallback",
  "predates-all-membership-stages",
  "earliest-resolved-at-fallback",
]);

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function fail(path: string, message: string): never {
  throw new HierarchyInputError(path, message);
}

function stringAt(value: unknown, path: string, allowEmpty = false): string {
  if (typeof value !== "string" || (!allowEmpty && value.length === 0)) {
    fail(path, allowEmpty ? "expected a string" : "expected a non-empty string");
  }
  return value;
}

function nullableStringAt(value: unknown, path: string): string | null {
  if (value === null) return null;
  return stringAt(value, path);
}

/**
 * Timestamps are consumed by the placer as dates.  Keep the wire value
 * unchanged, but reject values that Date.parse cannot represent: the layout
 * code intentionally has no useful recovery for those and otherwise treats
 * them as the Unix epoch.
 */
function timestampAt(value: unknown, path: string): string {
  const timestamp = stringAt(value, path);
  if (!Number.isFinite(Date.parse(timestamp))) {
    fail(path, "expected a valid finite timestamp");
  }
  return timestamp;
}

function nullableTimestampAt(value: unknown, path: string): string | null {
  if (value === null) return null;
  return timestampAt(value, path);
}

function arrayAt(value: unknown, path: string): unknown[] {
  if (!Array.isArray(value)) fail(path, "expected an array");
  return value;
}

function stringArrayAt(value: unknown, path: string): string[] {
  return arrayAt(value, path).map((entry, index) => stringAt(entry, `${path}[${index}]`));
}

function uniqueStrings(values: readonly string[], path: string): void {
  const seen = new Set<string>();
  values.forEach((value, index) => {
    if (seen.has(value)) fail(`${path}[${index}]`, `duplicate "${value}"`);
    seen.add(value);
  });
}

function finiteNumberAt(value: unknown, path: string): number {
  if (typeof value !== "number" || !Number.isFinite(value)) {
    fail(path, "expected a finite number");
  }
  return value;
}

function booleanAt(value: unknown, path: string): boolean {
  if (typeof value !== "boolean") fail(path, "expected a boolean");
  return value;
}

function sortStrings(values: Iterable<string>): string[] {
  return [...values].sort(compareText);
}

function compareText(left: string, right: string): number {
  return left < right ? -1 : left > right ? 1 : 0;
}

function assertArrayField<T>(value: unknown, path: string, convert: (value: unknown, path: string) => T): T[] {
  return arrayAt(value, path).map((entry, index) => convert(entry, `${path}[${index}]`));
}

function validateProduct(value: unknown, path: string): GraphHierarchyProductPayload {
  if (!isRecord(value)) fail(path, "expected an object");
  return {
    label: stringAt(value.label, `${path}.label`),
    label_snapshot: stringAt(value.label_snapshot, `${path}.label_snapshot`, true),
    sort_order: finiteNumberAt(value.sort_order, `${path}.sort_order`),
  };
}

interface NormalizedStage extends GraphHierarchyStagePayload {
  readonly productLabels: Set<string>;
  readonly updateLabels: Set<string>;
  readonly preOriginLabels: Set<string>;
  readonly unclassifiedLabels: Set<string>;
}

function validateStage(value: unknown, path: string): NormalizedStage {
  if (!isRecord(value)) fail(path, "expected an object");
  const products = assertArrayField(value.products, `${path}.products`, validateProduct);
  const updateProducts = assertArrayField(value.update_products, `${path}.update_products`, validateProduct);
  const preOriginProducts = assertArrayField(
    value.pre_origin_products,
    `${path}.pre_origin_products`,
    validateProduct,
  );
  const unclassifiedProducts = assertArrayField(
    value.unclassified_products,
    `${path}.unclassified_products`,
    validateProduct,
  );

  const categories: Array<[string, GraphHierarchyProductPayload[]]> = [
    ["products", products],
    ["update_products", updateProducts],
    ["pre_origin_products", preOriginProducts],
    ["unclassified_products", unclassifiedProducts],
  ];
  const categoryLabels = categories.map(([name, entries]) => {
    const labels = entries.map((entry) => entry.label);
    uniqueStrings(labels, `${path}.${name}`);
    return [name, new Set(labels)] as const;
  });
  for (let left = 0; left < categoryLabels.length; left += 1) {
    for (let right = left + 1; right < categoryLabels.length; right += 1) {
      for (const label of categoryLabels[left][1]) {
        if (categoryLabels[right][1].has(label)) {
          fail(path, `product "${label}" appears in both ${categoryLabels[left][0]} and ${categoryLabels[right][0]}`);
        }
      }
    }
  }

  return {
    handle: stringAt(value.handle, `${path}.handle`),
    description: stringAt(value.description, `${path}.description`, true),
    state: stringAt(value.state, `${path}.state`, true),
    target_id: nullableStringAt(value.target_id, `${path}.target_id`),
    created_at: timestampAt(value.created_at, `${path}.created_at`),
    updated_at: timestampAt(value.updated_at, `${path}.updated_at`),
    resolved_at: nullableTimestampAt(value.resolved_at, `${path}.resolved_at`),
    products,
    update_products: updateProducts,
    pre_origin_products: preOriginProducts,
    unclassified_products: unclassifiedProducts,
    productLabels: categoryLabels[0][1],
    updateLabels: categoryLabels[1][1],
    preOriginLabels: categoryLabels[2][1],
    unclassifiedLabels: categoryLabels[3][1],
  };
}

interface NormalizedHome extends GraphHierarchyNodeHomePayload {
  readonly stageHandles: Set<string>;
  readonly updateStageHandles: Set<string>;
  readonly preOriginStageHandles: Set<string>;
  readonly candidateHandles: Set<string>;
}

function validateHome(value: unknown, path: string): NormalizedHome {
  if (!isRecord(value)) fail(path, "expected an object");
  const stageHandles = stringArrayAt(value.stage_handles, `${path}.stage_handles`);
  const updateStageHandles = stringArrayAt(value.update_stage_handles, `${path}.update_stage_handles`);
  const preOriginStageHandles = stringArrayAt(value.pre_origin_stage_handles, `${path}.pre_origin_stage_handles`);
  const candidateHandles = stringArrayAt(
    value.origin_stage_candidate_handles,
    `${path}.origin_stage_candidate_handles`,
  );
  uniqueStrings(stageHandles, `${path}.stage_handles`);
  uniqueStrings(updateStageHandles, `${path}.update_stage_handles`);
  uniqueStrings(preOriginStageHandles, `${path}.pre_origin_stage_handles`);
  uniqueStrings(candidateHandles, `${path}.origin_stage_candidate_handles`);

  const method = stringAt(value.origin_stage_method, `${path}.origin_stage_method`);
  if (!ORIGIN_METHODS.has(method as OriginStageMethod)) {
    fail(`${path}.origin_stage_method`, `unknown origin method "${method}"`);
  }
  const originStageHandle = nullableStringAt(value.origin_stage_handle, `${path}.origin_stage_handle`);
  const originStageAmbiguous = booleanAt(value.origin_stage_ambiguous, `${path}.origin_stage_ambiguous`);
  if (originStageHandle !== null && !stageHandles.includes(originStageHandle)) {
    fail(`${path}.origin_stage_handle`, "origin stage must be present in stage_handles");
  }
  if (method === "no-stage-membership" && (stageHandles.length > 0 || originStageHandle !== null || candidateHandles.length > 0)) {
    fail(path, "no-stage-membership cannot carry stage membership, an origin, or candidates");
  }
  if (method === "predates-all-membership-stages" && (originStageHandle !== null || candidateHandles.length > 0)) {
    fail(path, "predates-all-membership-stages cannot carry an origin or candidates");
  }
  if (method !== "no-stage-membership" && method !== "predates-all-membership-stages" && originStageHandle === null) {
    fail(`${path}.origin_stage_handle`, `${method} must select an origin stage`);
  }
  if (originStageHandle !== null && !candidateHandles.includes(originStageHandle)) {
    fail(`${path}.origin_stage_handle`, "origin stage must be present in origin_stage_candidate_handles");
  }
  if (originStageAmbiguous !== (candidateHandles.length > 1)) {
    fail(`${path}.origin_stage_ambiguous`, "must agree with origin_stage_candidate_handles cardinality");
  }
  if (updateStageHandles.some((handle) => preOriginStageHandles.includes(handle))) {
    fail(path, "a stage cannot be both an update and pre-origin membership");
  }
  if (originStageHandle !== null && (updateStageHandles.includes(originStageHandle) || preOriginStageHandles.includes(originStageHandle))) {
    fail(path, "origin stage cannot also be update or pre-origin membership");
  }
  const classified = new Set([
    ...updateStageHandles,
    ...preOriginStageHandles,
    ...(originStageHandle === null ? [] : [originStageHandle]),
  ]);
  if (classified.size !== stageHandles.length || stageHandles.some((handle) => !classified.has(handle))) {
    fail(path, "origin/update/pre-origin classification must cover stage_handles exactly");
  }
  if (method === "predates-all-membership-stages" && !sameSet(new Set(stageHandles), new Set(updateStageHandles))) {
    fail(path, "predates-all-membership-stages must classify every membership as an update");
  }
  if (candidateHandles.some((handle) => !stageHandles.includes(handle))) {
    fail(path, "origin Stage candidates must be present in stage_handles");
  }

  return {
    label: stringAt(value.label, `${path}.label`),
    target_id: nullableStringAt(value.target_id, `${path}.target_id`),
    stage_handles: stageHandles,
    origin_stage_handle: originStageHandle,
    origin_stage_method: method as OriginStageMethod,
    origin_stage_ambiguous: originStageAmbiguous,
    origin_stage_candidate_handles: candidateHandles,
    update_stage_handles: updateStageHandles,
    pre_origin_stage_handles: preOriginStageHandles,
    stageHandles: new Set(stageHandles),
    updateStageHandles: new Set(updateStageHandles),
    preOriginStageHandles: new Set(preOriginStageHandles),
    candidateHandles: new Set(candidateHandles),
  };
}

function validateGoal(value: unknown, path: string): GraphHierarchyGoalPayload {
  if (!isRecord(value)) fail(path, "expected an object");
  const dependencies = stringArrayAt(value.dependencies, `${path}.dependencies`);
  uniqueStrings(dependencies, `${path}.dependencies`);
  return {
    id: stringAt(value.id, `${path}.id`),
    label: stringAt(value.label, `${path}.label`, true),
    state: stringAt(value.state, `${path}.state`, true),
    active: booleanAt(value.active, `${path}.active`),
    dependencies,
    created_at: timestampAt(value.created_at, `${path}.created_at`),
    updated_at: timestampAt(value.updated_at, `${path}.updated_at`),
  };
}

function validateNode(value: unknown, index: number): HierarchyWireNode {
  const path = `nodes[${index}]`;
  if (!isRecord(value)) fail(path, "expected an object");
  const node: HierarchyWireNode = {
    label: stringAt(value.label, `${path}.label`),
    status: value.status === undefined ? undefined : stringAt(value.status, `${path}.status`, true),
    dependencies:
      value.dependencies === undefined
        ? []
        : stringArrayAt(value.dependencies, `${path}.dependencies`),
    tags: value.tags === undefined ? [] : stringArrayAt(value.tags, `${path}.tags`),
    created_at: timestampAt(value.created_at, `${path}.created_at`),
    paper_references:
      value.paper_references === undefined
        ? []
        : stringArrayAt(value.paper_references, `${path}.paper_references`),
    target_id: value.target_id === undefined ? null : nullableStringAt(value.target_id, `${path}.target_id`),
  };
  uniqueStrings(node.dependencies!, `${path}.dependencies`);
  return node;
}

type NormalizedPayload = Omit<GraphHierarchyPayloadV1, "stages" | "node_homes"> & {
  stages: NormalizedStage[];
  node_homes: NormalizedHome[];
};

function validatePayload(payload: unknown): NormalizedPayload {
  if (!isRecord(payload)) fail("hierarchy", "expected an object");
  if (payload.schema_version !== 1) fail("hierarchy.schema_version", "expected version 1");
  const identity = stringAt(payload.identity, "hierarchy.identity");
  const goals = assertArrayField(payload.goals, "hierarchy.goals", validateGoal);
  const stages = assertArrayField(payload.stages, "hierarchy.stages", validateStage);
  const homes = assertArrayField(payload.node_homes, "hierarchy.node_homes", validateHome);
  return { schema_version: 1, identity, goals, stages, node_homes: homes };
}

function assertUniqueIds(values: readonly string[], path: string): void {
  uniqueStrings(values, path);
}

/**
 * Convert the wire hierarchy and graph rows to the placer input.
 *
 * The canonical call form is `(hierarchy, nodes)`.  `(nodes, hierarchy)` is
 * accepted as a small compatibility affordance for callers that start from a
 * GET /graph response.  Both forms run through exactly the same validation
 * path and produce byte-for-byte equivalent output.
 */
export function buildHierarchyLayoutInput(
  hierarchy: GraphHierarchyPayloadV1,
  nodes: readonly HierarchyWireNode[],
): HierarchyLayoutInput;
export function buildHierarchyLayoutInput(
  nodes: readonly HierarchyWireNode[],
  hierarchy: GraphHierarchyPayloadV1,
): HierarchyLayoutInput;
export function buildHierarchyLayoutInput(input: {
  hierarchy: GraphHierarchyPayloadV1;
  nodes: readonly HierarchyWireNode[];
}): HierarchyLayoutInput;
export function buildHierarchyLayoutInput(
  first:
    | GraphHierarchyPayloadV1
    | readonly HierarchyWireNode[]
    | { hierarchy: GraphHierarchyPayloadV1; nodes: readonly HierarchyWireNode[] },
  second?: GraphHierarchyPayloadV1 | readonly HierarchyWireNode[],
): HierarchyLayoutInput {
  let hierarchy: GraphHierarchyPayloadV1;
  let graphNodes: readonly HierarchyWireNode[];
  if (Array.isArray(first)) {
    hierarchy = second as GraphHierarchyPayloadV1;
    graphNodes = first;
  } else if (second === undefined && isRecord(first) && "hierarchy" in first && "nodes" in first) {
    hierarchy = first.hierarchy as GraphHierarchyPayloadV1;
    graphNodes = first.nodes as readonly HierarchyWireNode[];
  } else {
    hierarchy = first as GraphHierarchyPayloadV1;
    graphNodes = second as readonly HierarchyWireNode[];
  }
  const canonicalHierarchy = validatePayload(hierarchy);
  if (!Array.isArray(graphNodes)) fail("nodes", "expected an array");
  const allLabels = new Set<string>();
  graphNodes.forEach((node, index) => {
    if (!isRecord(node)) fail(`nodes[${index}]`, "expected an object");
    const label = stringAt(node.label, `nodes[${index}].label`);
    if (allLabels.has(label)) fail(`nodes[${index}].label`, `duplicate "${label}"`);
    allLabels.add(label);
  });
  // Prenodes remain outside stable hierarchy placement. Their looser graph-card
  // shape does not need to satisfy stable-node layout requirements.
  const allNodes = graphNodes.flatMap((node, index) => {
    if (isRecord(node) && node.status === "prenode") return [];
    return [validateNode(node, index)];
  });

  const stableNodes = allNodes;
  const stableLabels = new Set(stableNodes.map((node) => node.label));

  const goalsById = new Map<string, GraphHierarchyGoalPayload>();
  assertUniqueIds(canonicalHierarchy.goals.map((goal) => goal.id), "hierarchy.goals");
  for (const goal of canonicalHierarchy.goals) goalsById.set(goal.id, goal);
  for (const [index, goal] of canonicalHierarchy.goals.entries()) {
    for (const dependency of goal.dependencies) {
      if (!goalsById.has(dependency)) {
        fail(`hierarchy.goals[${index}].dependencies`, `dangling goal "${dependency}"`);
      }
      if (dependency === goal.id) fail(`hierarchy.goals[${index}].dependencies`, "goal cannot depend on itself");
    }
  }

  const stagesByHandle = new Map<string, NormalizedStage>();
  assertUniqueIds(canonicalHierarchy.stages.map((stage) => stage.handle), "hierarchy.stages");
  for (const stage of canonicalHierarchy.stages) {
    if (stagesByHandle.has(stage.handle)) fail("hierarchy.stages", `duplicate "${stage.handle}"`);
    if (stage.target_id !== null && !goalsById.has(stage.target_id)) {
      fail(`hierarchy.stages[${canonicalHierarchy.stages.indexOf(stage)}].target_id`, `dangling goal "${stage.target_id}"`);
    }
    stagesByHandle.set(stage.handle, stage);
  }

  const homesByLabel = new Map<string, NormalizedHome>();
  assertUniqueIds(canonicalHierarchy.node_homes.map((home) => home.label), "hierarchy.node_homes");
  for (const [index, home] of canonicalHierarchy.node_homes.entries()) {
    if (homesByLabel.has(home.label)) fail(`hierarchy.node_homes[${index}].label`, `duplicate "${home.label}"`);
    if (!stableLabels.has(home.label)) fail(`hierarchy.node_homes[${index}].label`, `dangling stable node "${home.label}"`);
    if (home.target_id !== null && !goalsById.has(home.target_id)) {
      fail(`hierarchy.node_homes[${index}].target_id`, `dangling goal "${home.target_id}"`);
    }
    for (const handle of [...home.stageHandles, ...home.candidateHandles]) {
      if (!stagesByHandle.has(handle)) {
        fail(`hierarchy.node_homes[${index}]`, `dangling stage "${handle}"`);
      }
    }
    homesByLabel.set(home.label, home);
  }
  for (const [index, node] of stableNodes.entries()) {
    if (!homesByLabel.has(node.label)) fail(`nodes[${index}].label`, "stable node has no node_home");
  }
  for (const [index, node] of allNodes.entries()) {
    if (!stableLabels.has(node.label)) continue;
    const home = homesByLabel.get(node.label)!;
    if (node.target_id !== home.target_id) {
      fail(`nodes[${index}].target_id`, `does not agree with node_home target_id for "${node.label}"`);
    }
    for (const dependency of node.dependencies!) {
      if (!allLabels.has(dependency)) fail(`nodes[${index}].dependencies`, `dangling node "${dependency}"`);
      if (dependency === node.label) fail(`nodes[${index}].dependencies`, "node cannot depend on itself");
    }
  }

  // Every product occurrence is checked against a stable node home.  A
  // canonical product is deliberately a stronger relation than an update or
  // pre-origin relation: it names the node's spatial origin.
  const canonicalOwner = new Map<string, string>();
  const categoryByLabel = new Map<string, {
    update: Set<string>;
    preOrigin: Set<string>;
    stages: Set<string>;
  }>();
  const productAt = (label: string, stage: NormalizedStage, path: string): void => {
    if (!stableLabels.has(label)) fail(path, `dangling node "${label}"`);
    if (!homesByLabel.has(label)) fail(path, `node "${label}" has no node_home`);
    let record = categoryByLabel.get(label);
    if (!record) {
      record = { update: new Set(), preOrigin: new Set(), stages: new Set() };
      categoryByLabel.set(label, record);
    }
    record.stages.add(stage.handle);
  };
  for (const [stageIndex, stage] of canonicalHierarchy.stages.entries()) {
    for (const [productIndex, product] of stage.products.entries()) {
      productAt(product.label, stage, `hierarchy.stages[${stageIndex}].products[${productIndex}].label`);
      if (canonicalOwner.has(product.label)) {
        fail(`hierarchy.stages[${stageIndex}].products[${productIndex}].label`, `canonical product "${product.label}" appears more than once`);
      }
      canonicalOwner.set(product.label, stage.handle);
    }
    for (const [productIndex, product] of stage.update_products.entries()) {
      productAt(product.label, stage, `hierarchy.stages[${stageIndex}].update_products[${productIndex}].label`);
      categoryByLabel.get(product.label)!.update.add(stage.handle);
    }
    for (const [productIndex, product] of stage.pre_origin_products.entries()) {
      productAt(product.label, stage, `hierarchy.stages[${stageIndex}].pre_origin_products[${productIndex}].label`);
      categoryByLabel.get(product.label)!.preOrigin.add(stage.handle);
    }
    // Unclassified rows are retained for auditability and may refer to a
    // deleted/non-emitted node. They never contribute layout ownership.
  }

  // A product is either explicitly classified as update/pre-origin or is an
  // unclassified membership.  Stage membership, and both classification sets,
  // are therefore all independently reconciled with node_home.
  for (const [homeIndex, home] of canonicalHierarchy.node_homes.entries()) {
    const owner = canonicalOwner.get(home.label);
    if (owner !== undefined && home.origin_stage_handle !== owner) {
      fail(`hierarchy.node_homes[${homeIndex}].origin_stage_handle`, `must be "${owner}" for canonical product`);
    }
    if (owner !== undefined && !home.stageHandles.has(owner)) {
      fail(`hierarchy.node_homes[${homeIndex}].stage_handles`, `must include origin stage "${owner}"`);
    }
    const categories = categoryByLabel.get(home.label);
    const actualUpdate = categories?.update ?? new Set<string>();
    const actualPreOrigin = categories?.preOrigin ?? new Set<string>();
    const actualStages = categories?.stages ?? new Set<string>();
    if (!sameSet(home.updateStageHandles, actualUpdate)) {
      fail(`hierarchy.node_homes[${homeIndex}].update_stage_handles`, "does not reconcile with update_products");
    }
    if (!sameSet(home.preOriginStageHandles, actualPreOrigin)) {
      fail(`hierarchy.node_homes[${homeIndex}].pre_origin_stage_handles`, "does not reconcile with pre_origin_products");
    }
    if (!sameSet(home.stageHandles, actualStages)) {
      fail(`hierarchy.node_homes[${homeIndex}].stage_handles`, "does not reconcile with stage product membership");
    }
    if (home.origin_stage_handle !== null && !canonicalOwner.has(home.label)) {
      fail(`hierarchy.node_homes[${homeIndex}].origin_stage_handle`, "origin stage has no canonical product");
    }
    if (owner !== undefined) {
      const originStage = stagesByHandle.get(owner)!;
      if (originStage.target_id !== home.target_id) {
        fail(`hierarchy.stages`, `origin Stage "${owner}" target disagrees with node_home "${home.label}"`);
      }
    }
  }
  for (const [label, stageHandle] of canonicalOwner) {
    const home = homesByLabel.get(label)!;
    if (home.origin_stage_handle !== stageHandle) {
      fail(`hierarchy.node_homes`, `canonical product "${label}" has the wrong origin stage`);
    }
  }

  const outputNodes: HierarchyLayoutNodeInput[] = stableNodes
    .slice()
    .sort((left, right) => compareText(left.label, right.label))
    .map((node) => {
      const home = homesByLabel.get(node.label)!;
      const dependencies = node.dependencies!.filter((dependency) => stableLabels.has(dependency));
      dependencies.sort(compareText);
      return {
        label: node.label,
        createdAt: node.created_at!,
        dependencies,
        literature: (node.paper_references?.length ?? 0) > 0,
        goalId: home.target_id,
        originStageHandle: home.origin_stage_handle,
      };
    });

  const outputStages: HierarchyLayoutStageInput[] = canonicalHierarchy.stages
    .slice()
    .sort((left, right) => compareText(left.handle, right.handle))
    .map((stage) => ({
      handle: stage.handle,
      description: stage.description,
      state: stage.state,
      goalId: stage.target_id,
      createdAt: stage.created_at,
      updatedAt: stage.updated_at,
      resolvedAt: stage.resolved_at,
      memberLabels: stage.products
        .slice()
        .sort((left, right) => left.sort_order - right.sort_order || compareText(left.label, right.label))
        .map((product) => product.label),
    }));

  const outputGoals: HierarchyLayoutGoalInput[] = canonicalHierarchy.goals
    .slice()
    .sort((left, right) => compareText(left.id, right.id))
    .map((goal) => ({
      id: goal.id,
      label: goal.label,
      state: goal.state,
      active: goal.active,
      dependencies: sortStrings(goal.dependencies),
      createdAt: goal.created_at,
      updatedAt: goal.updated_at,
    }));

  return {
    hierarchyIdentity: canonicalHierarchy.identity,
    nodes: outputNodes,
    stages: outputStages,
    goals: outputGoals,
  };
}

function sameSet(left: ReadonlySet<string>, right: ReadonlySet<string>): boolean {
  if (left.size !== right.size) return false;
  for (const value of left) if (!right.has(value)) return false;
  return true;
}

export const toHierarchyLayoutInput = buildHierarchyLayoutInput;
export const adaptHierarchyPayload = buildHierarchyLayoutInput;
export const adaptGraphHierarchyPayload = buildHierarchyLayoutInput;
export const wireToHierarchyLayoutInput = buildHierarchyLayoutInput;

export default buildHierarchyLayoutInput;
