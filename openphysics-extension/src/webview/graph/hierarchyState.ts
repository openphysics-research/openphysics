/**
 * Validation and canonical serialization for the semantic hierarchy fold
 * state.
 *
 * This module deliberately does not know how a hierarchy is placed.  A state
 * value is untrusted persistence input: it is checked, copied, and returned in
 * a deterministic form before a placement implementation is allowed to see
 * it.  Pixel coordinates are not accepted or derived here.
 */

import type {
  HierarchyColumnStateV2,
  HierarchyFoldStateV2,
  HierarchyFrameStateV2,
  HierarchyLayoutPolicyV1,
  HierarchyTenantStateV2,
} from "./hierarchyTypes";

const ROOT_KEYS = [
  "version",
  "policy",
  "sourceHierarchyIdentity",
  "revision",
  "nextColumnId",
  "processedBatchKeys",
  "columns",
  "westColumnIds",
  "anchorColumnById",
  "frames",
  "nodeOffsets",
  "verticalOrigin",
  "horizontalOrigin",
  "edgeTensions",
] as const;

const POLICY_KEYS = ["version", "stageShape", "stageCollision", "stageMembers", "routingSpacing"] as const;
const COLUMN_KEYS = ["id", "width", "tenants"] as const;
const TENANT_KEYS = ["goalId", "horizontalOffset", "layer0", "layer1", "foundedAtMs", "lastActiveAtMs"] as const;
const FRAME_KEYS = [
  "key",
  "goalId",
  "relativeX",
  "width",
  "layer0",
  "layer1",
  "foundedAtMs",
  "memberLabels",
] as const;

/** Bounds are defensive persistence limits, not placement coordinates. */
export const HIERARCHY_STATE_MAX_NUMBER = 1e15;
export const HIERARCHY_STATE_MAX_LAYER = 1e9;
export const HIERARCHY_STATE_MAX_COLUMN_ID = 1e9;
export const HIERARCHY_STATE_MAX_ITEMS = 100_000;

type StateRecord = Record<string, unknown>;

/** A path-aware error suitable for reporting a rejected persisted state. */
export class HierarchyStateValidationError extends TypeError {
  readonly path: string;

  constructor(path: string, message: string) {
    super(`Invalid hierarchy fold state at ${path}: ${message}`);
    this.name = "HierarchyStateValidationError";
    this.path = path;
  }
}

function fail(path: string, message: string): never {
  throw new HierarchyStateValidationError(path, message);
}

function isPlainRecord(value: unknown): value is StateRecord {
  if (value === null || typeof value !== "object" || Array.isArray(value)) return false;
  const proto = Object.getPrototypeOf(value);
  return proto === Object.prototype || proto === null;
}

/**
 * Read only data properties from a JSON-like object.  Accessors, symbols,
 * inherited properties, and non-plain objects are deliberately not accepted;
 * this keeps hostile objects and prototype aliases outside the state domain.
 */
function record(value: unknown, path: string): StateRecord {
  if (!isPlainRecord(value)) fail(path, "expected a plain object");
  let keys: (string | symbol)[];
  let descriptors: Record<string | symbol, PropertyDescriptor>;
  try {
    keys = Reflect.ownKeys(value);
    descriptors = Object.getOwnPropertyDescriptors(value);
  } catch {
    fail(path, "could not inspect object");
  }
  for (const key of keys) {
    if (typeof key !== "string") fail(path, "symbol properties are not allowed");
    const descriptor = descriptors[key];
    if (!descriptor || !("value" in descriptor)) fail(`${path}.${key}`, "accessor properties are not allowed");
  }
  return value;
}

function exactKeys(value: StateRecord, expected: readonly string[], path: string): void {
  const actual = Object.keys(value).sort(compareStrings);
  const wanted = [...expected].sort(compareStrings);
  if (actual.length !== wanted.length || actual.some((key, index) => key !== wanted[index])) {
    const unknown = actual.filter((key) => !wanted.includes(key));
    const missing = wanted.filter((key) => !actual.includes(key));
    const detail = [
      unknown.length ? `unknown field(s): ${unknown.join(", ")}` : "",
      missing.length ? `missing field(s): ${missing.join(", ")}` : "",
    ].filter(Boolean).join("; ");
    fail(path, detail || "fields do not match the V2 contract");
  }
}

function array(value: unknown, path: string): unknown[] {
  if (!Array.isArray(value)) fail(path, "expected an array");
  if (value.length > HIERARCHY_STATE_MAX_ITEMS) fail(path, "too many entries");
  // Arrays carrying arbitrary own properties are not JSON arrays and are an
  // easy way to smuggle aliases through a loose validator.
  for (const key of Reflect.ownKeys(value)) {
    if (typeof key === "symbol") fail(path, "symbol properties are not allowed");
    if (key !== "length" && !/^(0|[1-9][0-9]*)$/.test(key)) fail(`${path}.${key}`, "unexpected array property");
  }
  for (let index = 0; index < value.length; index++) {
    if (!Object.prototype.hasOwnProperty.call(value, index)) fail(`${path}[${index}]`, "sparse arrays are not allowed");
  }
  return value;
}

function get(value: StateRecord, key: string, path: string): unknown {
  if (!Object.prototype.hasOwnProperty.call(value, key)) fail(`${path}.${key}`, "missing field");
  return value[key];
}

function compareStrings(a: string, b: string): number {
  return a < b ? -1 : a > b ? 1 : 0;
}

function text(value: unknown, path: string, maxLength = 4096): string {
  if (typeof value !== "string") fail(path, "expected a string");
  if (value.length === 0) fail(path, "must not be empty");
  if (value.length > maxLength) fail(path, "is too long");
  return value;
}

function finiteNumber(value: unknown, path: string): number {
  if (typeof value !== "number" || !Number.isFinite(value)) fail(path, "expected a finite number");
  if (Math.abs(value) > HIERARCHY_STATE_MAX_NUMBER) fail(path, "is outside the supported numeric bounds");
  // JSON.stringify(-0) is 0; canonical state should not retain two spellings
  // for one semantic offset.
  return Object.is(value, -0) ? 0 : value;
}

function integer(value: unknown, path: string, min: number, max: number): number {
  const n = finiteNumber(value, path);
  if (!Number.isSafeInteger(n) || n < min || n > max) fail(path, `expected an integer in [${min}, ${max}]`);
  return n;
}

function layer(value: unknown, path: string): number {
  return integer(value, path, -HIERARCHY_STATE_MAX_LAYER, HIERARCHY_STATE_MAX_LAYER);
}

function timestamp(value: unknown, path: string): number {
  // Epoch milliseconds may legitimately be before 1970, but must still be an
  // exact, bounded integer and preserve the authored value.
  return integer(value, path, -HIERARCHY_STATE_MAX_NUMBER, HIERARCHY_STATE_MAX_NUMBER);
}

function positiveNumber(value: unknown, path: string): number {
  const n = finiteNumber(value, path);
  if (!(n > 0)) fail(path, "expected a positive number");
  return n;
}

function nonnegativeNumber(value: unknown, path: string): number {
  const n = finiteNumber(value, path);
  if (n < 0) fail(path, "expected a nonnegative number");
  return n;
}

function sortedUniqueStrings(value: unknown, path: string): string[] {
  const values = array(value, path).map((entry, index) => text(entry, `${path}[${index}]`));
  const seen = new Set<string>();
  for (const entry of values) {
    if (seen.has(entry)) fail(path, `duplicate value ${JSON.stringify(entry)}`);
    seen.add(entry);
  }
  return values.sort(compareStrings);
}

function sortedUniqueNumbers(value: unknown, path: string): number[] {
  const values = array(value, path).map((entry, index) => integer(entry, `${path}[${index}]`, 0, HIERARCHY_STATE_MAX_COLUMN_ID));
  const seen = new Set<number>();
  for (const entry of values) {
    if (seen.has(entry)) fail(path, `duplicate value ${entry}`);
    seen.add(entry);
  }
  return values.sort((a, b) => a - b);
}

function canonicalRecordNumbers(value: unknown, path: string): Record<string, number> {
  const input = record(value, path);
  const keys = Object.keys(input);
  if (keys.length > HIERARCHY_STATE_MAX_ITEMS) fail(path, "too many entries");
  const entries = keys.sort(compareStrings).map((key) => {
    if (key.length === 0) fail(path, "record keys must not be empty");
    return [key, finiteNumber(get(input, key, path), `${path}.${key}`)] as const;
  });
  return Object.fromEntries(entries);
}

function canonicalColumnKey(value: string, path: string): number {
  // Record<number, ...> is represented by decimal string keys.  Requiring the
  // canonical spelling avoids aliases such as "01" and "-0".
  if (!/^(0|[1-9][0-9]*)$/.test(value)) fail(path, "expected a canonical nonnegative column id key");
  return integer(Number(value), path, 0, HIERARCHY_STATE_MAX_COLUMN_ID);
}

function normalizePolicy(value: unknown): HierarchyLayoutPolicyV1 {
  const path = "$.policy";
  const input = record(value, path);
  exactKeys(input, POLICY_KEYS, path);
  const version = integer(get(input, "version", path), `${path}.version`, 1, 1);
  const stageShape = get(input, "stageShape", path);
  const stageCollision = get(input, "stageCollision", path);
  const stageMembers = get(input, "stageMembers", path);
  if (stageShape !== "boxy") fail(`${path}.stageShape`, "must be exactly \"boxy\"");
  if (stageCollision !== "clean") fail(`${path}.stageCollision`, "must be exactly \"clean\"");
  if (stageMembers !== "cards") fail(`${path}.stageMembers`, "must be exactly \"cards\"");
  return {
    version: 1,
    stageShape,
    stageCollision,
    stageMembers,
    routingSpacing: nonnegativeNumber(get(input, "routingSpacing", path), `${path}.routingSpacing`),
  };
}

interface ParsedColumn extends HierarchyColumnStateV2 {
  readonly tenantByGoal: Map<string, HierarchyTenantStateV2>;
}

function normalizeTenant(value: unknown, path: string): HierarchyTenantStateV2 {
  const input = record(value, path);
  exactKeys(input, TENANT_KEYS, path);
  const layer0 = layer(get(input, "layer0", path), `${path}.layer0`);
  const layer1 = layer(get(input, "layer1", path), `${path}.layer1`);
  if (layer1 < layer0) fail(path, "layer1 must be greater than or equal to layer0");
  const foundedAtMs = timestamp(get(input, "foundedAtMs", path), `${path}.foundedAtMs`);
  const lastActiveAtMs = timestamp(get(input, "lastActiveAtMs", path), `${path}.lastActiveAtMs`);
  if (lastActiveAtMs < foundedAtMs) fail(path, "lastActiveAtMs must be greater than or equal to foundedAtMs");
  return {
    goalId: text(get(input, "goalId", path), `${path}.goalId`),
    horizontalOffset: finiteNumber(get(input, "horizontalOffset", path), `${path}.horizontalOffset`),
    layer0,
    layer1,
    foundedAtMs,
    lastActiveAtMs,
  };
}

function normalizeColumns(value: unknown): { columns: ParsedColumn[]; goals: Map<string, { columnId: number; tenant: HierarchyTenantStateV2 }> } {
  const entries = array(value, "$.columns");
  const columns: ParsedColumn[] = [];
  const byId = new Map<number, ParsedColumn>();
  const goals = new Map<string, { columnId: number; tenant: HierarchyTenantStateV2 }>();
  entries.forEach((entry, index) => {
    const path = `$.columns[${index}]`;
    const input = record(entry, path);
    exactKeys(input, COLUMN_KEYS, path);
    const id = integer(get(input, "id", path), `${path}.id`, 0, HIERARCHY_STATE_MAX_COLUMN_ID);
    if (byId.has(id)) fail(`${path}.id`, `duplicate column id ${id}`);
    const tenants = array(get(input, "tenants", path), `${path}.tenants`).map((tenant, tenantIndex) =>
      normalizeTenant(tenant, `${path}.tenants[${tenantIndex}]`),
    );
    if (tenants.length === 0) fail(`${path}.tenants`, "must contain at least one tenant");
    const tenantByGoal = new Map<string, HierarchyTenantStateV2>();
    for (const [tenantIndex, tenant] of tenants.entries()) {
      if (tenantByGoal.has(tenant.goalId)) fail(`${path}.tenants[${tenantIndex}].goalId`, `duplicate goal ${tenant.goalId}`);
      if (goals.has(tenant.goalId)) fail(`${path}.tenants[${tenantIndex}].goalId`, `goal ${tenant.goalId} appears in multiple columns`);
      tenantByGoal.set(tenant.goalId, tenant);
      goals.set(tenant.goalId, { columnId: id, tenant });
    }
    // Tenant order is not a spatial address; sorting it makes equivalent
    // persisted states serialize identically while columns remain ordered.
    tenants.sort((a, b) => compareStrings(a.goalId, b.goalId));
    const column: ParsedColumn = {
      id,
      width: positiveNumber(get(input, "width", path), `${path}.width`),
      tenants,
      tenantByGoal,
    };
    byId.set(id, column);
    columns.push(column);
  });
  return { columns, goals };
}

function normalizeAnchors(value: unknown, columns: readonly ParsedColumn[]): Record<string, number> {
  const input = record(value, "$.anchorColumnById");
  if (Object.keys(input).length > HIERARCHY_STATE_MAX_ITEMS) fail("$.anchorColumnById", "too many entries");
  const ids = new Set(columns.map((column) => column.id));
  const anchors = new Map<number, number>();
  for (const key of Object.keys(input)) {
    const source = canonicalColumnKey(key, `$.anchorColumnById.${key}`);
    const target = integer(get(input, key, "$.anchorColumnById"), `$.anchorColumnById.${key}`, 0, HIERARCHY_STATE_MAX_COLUMN_ID);
    if (!ids.has(source)) fail(`$.anchorColumnById.${key}`, `unknown source column ${source}`);
    if (!ids.has(target)) fail(`$.anchorColumnById.${key}`, `unknown anchor column ${target}`);
    if (source === target) fail(`$.anchorColumnById.${key}`, "a column cannot anchor to itself");
    anchors.set(source, target);
  }
  // Anchors form a parent relation between columns.  Cycles would make the
  // spatial history unreconstructible and are rejected even though all IDs
  // individually exist.
  for (const source of anchors.keys()) {
    const seen = new Set<number>();
    let cursor: number | undefined = source;
    while (cursor !== undefined && anchors.has(cursor)) {
      if (seen.has(cursor)) fail("$.anchorColumnById", "anchor relation contains a cycle");
      seen.add(cursor);
      cursor = anchors.get(cursor);
    }
  }
  return Object.fromEntries([...anchors.entries()].sort(([a], [b]) => a - b).map(([key, target]) => [String(key), target]));
}

function normalizeFrames(
  value: unknown,
  goals: Map<string, { columnId: number; tenant: HierarchyTenantStateV2 }>,
  columns: readonly ParsedColumn[],
): { frames: HierarchyFrameStateV2[]; members: Set<string> } {
  const entries = array(value, "$.frames");
  const frames: HierarchyFrameStateV2[] = [];
  const keys = new Set<string>();
  const members = new Set<string>();
  const widths = new Map(columns.map((column) => [column.id, column.width]));
  entries.forEach((entry, index) => {
    const path = `$.frames[${index}]`;
    const input = record(entry, path);
    exactKeys(input, FRAME_KEYS, path);
    const key = text(get(input, "key", path), `${path}.key`);
    if (keys.has(key)) fail(`${path}.key`, `duplicate frame key ${JSON.stringify(key)}`);
    keys.add(key);
    const goalId = text(get(input, "goalId", path), `${path}.goalId`);
    const goal = goals.get(goalId);
    if (!goal) fail(`${path}.goalId`, `unknown goal ${JSON.stringify(goalId)}`);
    const relativeX = nonnegativeNumber(get(input, "relativeX", path), `${path}.relativeX`);
    const width = positiveNumber(get(input, "width", path), `${path}.width`);
    const columnWidth = widths.get(goal.columnId)!;
    if (relativeX + width > columnWidth) fail(path, "frame does not fit within its goal column");
    const layer0 = layer(get(input, "layer0", path), `${path}.layer0`);
    const layer1 = layer(get(input, "layer1", path), `${path}.layer1`);
    if (layer1 < layer0) fail(path, "layer1 must be greater than or equal to layer0");
    if (layer0 < goal.tenant.layer0 || layer1 > goal.tenant.layer1) fail(path, "frame layer interval is outside its tenant interval");
    const foundedAtMs = timestamp(get(input, "foundedAtMs", path), `${path}.foundedAtMs`);
    if (foundedAtMs < goal.tenant.foundedAtMs || foundedAtMs > goal.tenant.lastActiveAtMs) {
      fail(path, "frame timestamp is outside its tenant lifetime");
    }
    const memberLabels = sortedUniqueStrings(get(input, "memberLabels", path), `${path}.memberLabels`);
    if (memberLabels.length === 0) fail(`${path}.memberLabels`, "must contain at least one member");
    for (const member of memberLabels) {
      if (members.has(member)) fail(`${path}.memberLabels`, `node ${JSON.stringify(member)} has duplicate frame ownership`);
      members.add(member);
    }
    frames.push({ key, goalId, relativeX, width, layer0, layer1, foundedAtMs, memberLabels });
  });
  // Frame order is not itself an address.  Founded time and key recover the
  // stable stage order; columns retain their explicit west-to-east sequence.
  frames.sort((a, b) => compareStrings(a.goalId, b.goalId) || a.foundedAtMs - b.foundedAtMs || compareStrings(a.key, b.key));
  return { frames, members };
}

function normalizeNodeOffsets(value: unknown, members: Set<string>): Record<string, number> {
  const offsets = canonicalRecordNumbers(value, "$.nodeOffsets");
  for (const key of Object.keys(offsets)) {
    if (!members.has(key)) fail(`$.nodeOffsets.${key}`, "has no unique frame owner");
  }
  for (const member of members) {
    if (!Object.prototype.hasOwnProperty.call(offsets, member)) fail("$.nodeOffsets", `missing offset for frame member ${JSON.stringify(member)}`);
  }
  return offsets;
}

function normalizeEdgeTensions(value: unknown): Record<string, readonly [number, number]> {
  const input = record(value, "$.edgeTensions");
  const output: Record<string, readonly [number, number]> = {};
  const keys = Object.keys(input);
  if (keys.length > HIERARCHY_STATE_MAX_ITEMS) fail("$.edgeTensions", "too many entries");
  for (const key of keys.sort(compareStrings)) {
    if (key.length === 0) fail("$.edgeTensions", "edge keys must not be empty");
    const pair = array(get(input, key, "$.edgeTensions"), `$.edgeTensions.${key}`);
    if (pair.length !== 2) fail(`$.edgeTensions.${key}`, "expected a two-value tension pair");
    const a = finiteNumber(pair[0], `$.edgeTensions.${key}[0]`);
    const b = finiteNumber(pair[1], `$.edgeTensions.${key}[1]`);
    if (a < 0 || a > 1 || b < 0 || b > 1) {
      fail(`$.edgeTensions.${key}`, "tensions must be in [0, 1]");
    }
    output[key] = [a, b];
  }
  return output;
}

function normalizeImpl(value: unknown): HierarchyFoldStateV2 {
  const input = record(value, "$");
  exactKeys(input, ROOT_KEYS, "$");
  const version = integer(get(input, "version", "$"), "$.version", 2, 2);
  const policy = normalizePolicy(get(input, "policy", "$") as unknown);
  const sourceHierarchyIdentity = text(get(input, "sourceHierarchyIdentity", "$"), "$.sourceHierarchyIdentity");
  const revision = integer(get(input, "revision", "$"), "$.revision", 0, HIERARCHY_STATE_MAX_NUMBER);
  const nextColumnId = integer(get(input, "nextColumnId", "$"), "$.nextColumnId", 0, HIERARCHY_STATE_MAX_COLUMN_ID);
  const processedBatchKeys = sortedUniqueStrings(get(input, "processedBatchKeys", "$"), "$.processedBatchKeys");
  const { columns, goals } = normalizeColumns(get(input, "columns", "$"));
  const columnIds = new Set(columns.map((column) => column.id));
  const maxColumnId = columns.reduce((max, column) => Math.max(max, column.id), -1);
  if (nextColumnId <= maxColumnId) fail("$.nextColumnId", "must be greater than every existing column id");
  const westColumnIds = sortedUniqueNumbers(get(input, "westColumnIds", "$"), "$.westColumnIds");
  for (const id of westColumnIds) if (!columnIds.has(id)) fail("$.westColumnIds", `unknown column ${id}`);
  const anchorColumnById = normalizeAnchors(get(input, "anchorColumnById", "$"), columns);
  const { frames, members } = normalizeFrames(get(input, "frames", "$"), goals, columns);
  const nodeOffsets = normalizeNodeOffsets(get(input, "nodeOffsets", "$"), members);
  const verticalOrigin = finiteNumber(get(input, "verticalOrigin", "$"), "$.verticalOrigin");
  const horizontalOrigin = finiteNumber(get(input, "horizontalOrigin", "$"), "$.horizontalOrigin");
  const edgeTensions = normalizeEdgeTensions(get(input, "edgeTensions", "$"));
  return {
    version: 2,
    policy,
    sourceHierarchyIdentity,
    revision,
    nextColumnId,
    processedBatchKeys,
    columns: columns.map(({ tenantByGoal: _tenantByGoal, ...column }) => column),
    westColumnIds,
    anchorColumnById,
    frames,
    nodeOffsets,
    verticalOrigin,
    horizontalOrigin,
    edgeTensions,
  };
}

/** Normalize hostile unknown input into a deep, canonical V2 state. */
export function normalizeHierarchyFoldState(value: unknown): HierarchyFoldStateV2 {
  try {
    return normalizeImpl(value);
  } catch (error) {
    if (error instanceof HierarchyStateValidationError) throw error;
    const message = error instanceof Error ? error.message : "could not inspect value";
    throw new HierarchyStateValidationError("$", message);
  }
}

/** Alias for callers that use “validate” for a throwing parser. */
export const validateHierarchyFoldState = normalizeHierarchyFoldState;

/** A non-throwing validation probe for persistence adapters. */
export function tryNormalizeHierarchyFoldState(value: unknown):
  | { ok: true; state: HierarchyFoldStateV2 }
  | { ok: false; error: HierarchyStateValidationError } {
  try {
    return { ok: true, state: normalizeHierarchyFoldState(value) };
  } catch (error) {
    if (error instanceof HierarchyStateValidationError) return { ok: false, error };
    return { ok: false, error: new HierarchyStateValidationError("$", "could not validate value") };
  }
}

export function isHierarchyFoldStateV2(value: unknown): value is HierarchyFoldStateV2 {
  return tryNormalizeHierarchyFoldState(value).ok;
}

function canonicalJson(value: unknown): string {
  if (value === null) return "null";
  if (typeof value === "string") return JSON.stringify(value);
  if (typeof value === "number") {
    if (!Number.isFinite(value)) throw new Error("non-finite number in canonical JSON");
    return JSON.stringify(Object.is(value, -0) ? 0 : value);
  }
  if (typeof value === "boolean") return value ? "true" : "false";
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(",")}]`;
  if (typeof value === "object") {
    const object = value as Record<string, unknown>;
    return `{${Object.keys(object).sort(compareStrings).map((key) => `${JSON.stringify(key)}:${canonicalJson(object[key])}`).join(",")}}`;
  }
  throw new Error("unsupported value in canonical JSON");
}

/** Deterministic JSON representation of the normalized semantic state. */
export function serializeHierarchyFoldState(value: unknown): string {
  return canonicalJson(normalizeHierarchyFoldState(value));
}

/**
 * Stable renderer-independent identity uses FNV-1a deliberately. (lang-audit: allow)
 * Hashing the canonical JSON keeps this helper synchronous in both the webview and
 * extension host; callers must treat it as an identity/change detector, not
 * as a cryptographic authenticity check.
 */
export function hierarchyFoldStateIdentity(value: unknown): string {
  const serialized = serializeHierarchyFoldState(value);
  let hash = 0xcbf29ce484222325n;
  for (let index = 0; index < serialized.length; index++) {
    hash ^= BigInt(serialized.charCodeAt(index));
    hash = BigInt.asUintN(64, hash * 0x100000001b3n);
  }
  return `v2-${hash.toString(16).padStart(16, "0")}`;
}

/** Short aliases for adapters that use “canonical” terminology. */
export const canonicalHierarchyFoldState = normalizeHierarchyFoldState;
export const canonicalHierarchyFoldStateJson = serializeHierarchyFoldState;
export const canonicalHierarchyFoldStateIdentity = hierarchyFoldStateIdentity;
