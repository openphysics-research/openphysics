/**
 * Measurement-only support for the hierarchy layout integration.
 *
 * This module deliberately does not import the hierarchy placer or any
 * renderer.  The production caller supplies those operations, which keeps the
 * measurements useful while the placement and scene boundaries are changing.
 * Fixture-specific budgets belong to the caller, where graph cardinality and
 * renderer work are known; the production-scale integration probe supplies
 * those gates.
 */

export const HIERARCHY_PERFORMANCE_PHASES = [
  "coldPlacement",
  "warmStateRestore",
  // The callback represents one bounded graph/hierarchy batch.
  "incrementalReconciliation",
  "metadataOnlyReuse",
  "explicitReflow",
  "sceneConstruction",
  "structuralCommandCompilationPaint",
  "serializedStateBytes",
  "rendererMorph",
] as const;

export type HierarchyPerformancePhase = (typeof HIERARCHY_PERFORMANCE_PHASES)[number];

/** A phase may report explicit cache evidence, or leave it unspecified. */
export type HierarchyCacheStatus =
  | "hit"
  | "miss"
  | "reused"
  | "rebuilt"
  | "not-applicable"
  | "unspecified";

export type Awaitable<T> = T | PromiseLike<T>;

/** Injectable so tests and deterministic probes do not depend on wall-clock time. */
export interface HierarchyPerformanceClock {
  now(): number;
}

/** The default is monotonic in browsers and in current Node runtimes. */
export const defaultHierarchyPerformanceClock: HierarchyPerformanceClock = {
  now: () => {
    const performanceObject = globalThis.performance;
    return performanceObject ? performanceObject.now() : Date.now();
  },
};

export interface HierarchyPerformancePhaseContext<TInput = unknown> {
  phase: HierarchyPerformancePhase;
  sampleIndex: number;
  sampleCount: number;
  input: TInput;
  /** Results from earlier phases in this sample, keyed by fixed phase name. */
  priorResults: ReadonlyMap<HierarchyPerformancePhase, unknown>;
}

/**
 * Return metadata alongside the operation result.  `value` is intentionally
 * opaque: the harness never interprets a placer, scene, or renderer result.
 */
export interface HierarchyPerformancePhaseResult<T = unknown> {
  value?: T;
  structuralIdentity?: string;
  /** `identity` is accepted as a concise alias for adapters. */
  identity?: string;
  cacheStatus?: HierarchyCacheStatus;
  /** Used by the serialized-state phase when the result is not a byte array. */
  serializedStateBytes?: number | string | Uint8Array;
  /** `bytes` is an alias useful for a serializer adapter. */
  bytes?: number | string | Uint8Array;
}

export type HierarchyPerformancePhaseWork<TInput = unknown, TResult = unknown> = (
  context: HierarchyPerformancePhaseContext<TInput>,
) => Awaitable<TResult | HierarchyPerformancePhaseResult<TResult>>;

export type HierarchySerializedStateWork<TInput = unknown> = HierarchyPerformancePhaseWork<
  TInput,
  number | string | Uint8Array
>;

/** Each phase is optional so a probe can measure a bounded subset. */
export type HierarchyPerformanceOperations<TInput = unknown> = Partial<
  Record<HierarchyPerformancePhase, HierarchyPerformancePhaseWork<TInput>>
> & {
  serializedStateBytes?: HierarchySerializedStateWork<TInput>;
};

export interface HierarchyPerformanceMeasurement {
  phase: HierarchyPerformancePhase;
  sampleIndex: number;
  durationMs: number;
  /** Present only for the serialized-state phase or an explicitly reported size. */
  serializedStateBytes?: number;
  structuralIdentity?: string;
  cacheStatus: HierarchyCacheStatus;
}

export interface HierarchyPerformanceDistribution {
  count: number;
  min: number;
  max: number;
  mean: number;
  p50: number;
  p95: number;
  p99: number;
}

export interface HierarchyIdentityCount {
  identity: string;
  count: number;
}

export interface HierarchyPerformancePhaseSummary {
  phase: HierarchyPerformancePhase;
  sampleCount: number;
  durationMs: HierarchyPerformanceDistribution;
  serializedStateBytes?: HierarchyPerformanceDistribution;
  cacheStatusCounts: Readonly<Record<HierarchyCacheStatus, number>>;
  structuralIdentities: readonly HierarchyIdentityCount[];
  /** Number of adjacent samples with the same reported structural identity. */
  structuralIdentityReuseCount: number;
}

export interface HierarchyPerformanceReport {
  sampleCount: number;
  measuredPhaseCount: number;
  measurements: readonly HierarchyPerformanceMeasurement[];
  /** Keys are in HIERARCHY_PERFORMANCE_PHASES order. */
  phases: Readonly<Partial<Record<HierarchyPerformancePhase, HierarchyPerformancePhaseSummary>>>;
}

export interface HierarchyPerformanceMeasurementSink {
  record(measurement: HierarchyPerformanceMeasurement): void;
}

export interface HierarchyPerformanceOptions<TInput = unknown> {
  operations: HierarchyPerformanceOperations<TInput>;
  /** Number of complete samples. Defaults to one. */
  samples?: number;
  clock?: HierarchyPerformanceClock;
  input?: TInput | ((sampleIndex: number) => Awaitable<TInput>);
  sink?: HierarchyPerformanceMeasurementSink | ((measurement: HierarchyPerformanceMeasurement) => void);
}

const CACHE_STATUSES: readonly HierarchyCacheStatus[] = [
  "hit",
  "miss",
  "reused",
  "rebuilt",
  "not-applicable",
  "unspecified",
];

function validateSampleCount(samples: number | undefined): number {
  const count = samples ?? 1;
  if (!Number.isInteger(count) || count < 1) {
    throw new RangeError("hierarchy performance samples must be a positive integer");
  }
  return count;
}

function assertFiniteDuration(durationMs: number, phase: HierarchyPerformancePhase): number {
  if (!Number.isFinite(durationMs) || durationMs < 0) {
    throw new RangeError(`clock returned an invalid duration for ${phase}: ${durationMs}`);
  }
  return durationMs;
}

function isPromiseLike(value: unknown): value is PromiseLike<unknown> {
  return (
    typeof value === "object" &&
    value !== null &&
    "then" in value &&
    typeof (value as { then?: unknown }).then === "function"
  );
}

function isPhaseResult(value: unknown): value is HierarchyPerformancePhaseResult {
  if (typeof value !== "object" || value === null) return false;
  return (
    "value" in value ||
    "identity" in value ||
    "structuralIdentity" in value ||
    "cacheStatus" in value ||
    "serializedStateBytes" in value ||
    "bytes" in value
  );
}

function normalizeResult(value: unknown): HierarchyPerformancePhaseResult {
  return isPhaseResult(value) ? value : { value };
}

function byteLength(value: number | string | Uint8Array): number {
  if (typeof value === "number") {
    if (!Number.isFinite(value) || value < 0 || !Number.isInteger(value)) {
      throw new RangeError(`serialized state byte count must be a non-negative integer: ${value}`);
    }
    return value;
  }
  if (value instanceof Uint8Array) return value.byteLength;
  return new TextEncoder().encode(value).byteLength;
}

/** Convert the serialized phase result to a byte count when possible. */
export function serializedStateByteLength(result: unknown): number | undefined {
  if (typeof result === "number" || typeof result === "string" || result instanceof Uint8Array) {
    return byteLength(result);
  }
  if (!isPhaseResult(result)) return undefined;
  const candidate = result.serializedStateBytes ?? result.bytes ?? result.value;
  if (typeof candidate === "number" || typeof candidate === "string" || candidate instanceof Uint8Array) {
    return byteLength(candidate);
  }
  return undefined;
}

function distribution(values: readonly number[]): HierarchyPerformanceDistribution {
  if (values.length === 0) {
    throw new RangeError("cannot summarize an empty measurement set");
  }
  const ordered = [...values].sort((a, b) => a - b);
  const percentile = (percent: number): number => {
    // Nearest-rank is deterministic for every sample count and does not imply
    // precision that the clock did not provide.
    const index = Math.max(0, Math.ceil((percent / 100) * ordered.length) - 1);
    return ordered[index];
  };
  let total = 0;
  for (const value of ordered) total += value;
  return {
    count: ordered.length,
    min: ordered[0],
    max: ordered[ordered.length - 1],
    mean: total / ordered.length,
    p50: percentile(50),
    p95: percentile(95),
    p99: percentile(99),
  };
}

function emptyCacheStatusCounts(): Record<HierarchyCacheStatus, number> {
  return {
    hit: 0,
    miss: 0,
    reused: 0,
    rebuilt: 0,
    "not-applicable": 0,
    unspecified: 0,
  };
}

function summarizePhase(
  phase: HierarchyPerformancePhase,
  measurements: readonly HierarchyPerformanceMeasurement[],
): HierarchyPerformancePhaseSummary {
  const durations = measurements.map((measurement) => measurement.durationMs);
  const bytes = measurements
    .map((measurement) => measurement.serializedStateBytes)
    .filter((value): value is number => value !== undefined);
  const cacheStatusCounts = emptyCacheStatusCounts();
  const identityCounts = new Map<string, number>();
  let structuralIdentityReuseCount = 0;
  let previousIdentity: string | undefined;
  for (const measurement of measurements) {
    cacheStatusCounts[measurement.cacheStatus] += 1;
    if (measurement.structuralIdentity !== undefined) {
      identityCounts.set(
        measurement.structuralIdentity,
        (identityCounts.get(measurement.structuralIdentity) ?? 0) + 1,
      );
      if (previousIdentity === measurement.structuralIdentity) structuralIdentityReuseCount += 1;
      previousIdentity = measurement.structuralIdentity;
    } else {
      previousIdentity = undefined;
    }
  }
  const structuralIdentities = [...identityCounts.entries()]
    .sort(([left], [right]) => (left < right ? -1 : left > right ? 1 : 0))
    .map(([identity, count]) => ({ identity, count }));
  return {
    phase,
    sampleCount: measurements.length,
    durationMs: distribution(durations),
    ...(bytes.length > 0 ? { serializedStateBytes: distribution(bytes) } : {}),
    cacheStatusCounts: Object.fromEntries(
      CACHE_STATUSES.map((status) => [status, cacheStatusCounts[status]]),
    ) as Record<HierarchyCacheStatus, number>,
    structuralIdentities,
    structuralIdentityReuseCount,
  };
}

function emit(
  sink: HierarchyPerformanceMeasurementSink | ((measurement: HierarchyPerformanceMeasurement) => void) | undefined,
  measurement: HierarchyPerformanceMeasurement,
): void {
  if (typeof sink === "function") sink(measurement);
  else sink?.record(measurement);
}

function makeReport(
  sampleCount: number,
  measurements: readonly HierarchyPerformanceMeasurement[],
): HierarchyPerformanceReport {
  const phases: Partial<Record<HierarchyPerformancePhase, HierarchyPerformancePhaseSummary>> = {};
  for (const phase of HIERARCHY_PERFORMANCE_PHASES) {
    const phaseMeasurements = measurements.filter((measurement) => measurement.phase === phase);
    if (phaseMeasurements.length > 0) phases[phase] = summarizePhase(phase, phaseMeasurements);
  }
  return {
    sampleCount,
    measuredPhaseCount: measurements.length,
    measurements,
    phases,
  };
}

function phaseResultMetadata(
  phase: HierarchyPerformancePhase,
  rawResult: unknown,
): { structuralIdentity?: string; cacheStatus: HierarchyCacheStatus; serializedStateBytes?: number } {
  const result = normalizeResult(rawResult);
  const structuralIdentity = result.structuralIdentity ?? result.identity;
  const cacheStatus = result.cacheStatus ?? "unspecified";
  if (phase !== "serializedStateBytes") return { structuralIdentity, cacheStatus };
  const serializedStateBytes = serializedStateByteLength(rawResult);
  return { structuralIdentity, cacheStatus, ...(serializedStateBytes === undefined ? {} : { serializedStateBytes }) };
}

function ensureSync<T>(value: Awaitable<T>, phase: HierarchyPerformancePhase): T {
  if (isPromiseLike(value)) {
    throw new TypeError(`phase ${phase} returned a promise; use measureHierarchyPerformance for async work`);
  }
  return value;
}

function resolveInputSync<TInput>(
  input: TInput | ((sampleIndex: number) => Awaitable<TInput>) | undefined,
  sampleIndex: number,
): TInput {
  if (typeof input === "function") {
    return ensureSync((input as (sampleIndex: number) => Awaitable<TInput>)(sampleIndex), "coldPlacement");
  }
  return input as TInput;
}

async function resolveInput<TInput>(
  input: TInput | ((sampleIndex: number) => Awaitable<TInput>) | undefined,
  sampleIndex: number,
): Promise<TInput> {
  if (typeof input === "function") {
    return await (input as (sampleIndex: number) => Awaitable<TInput>)(sampleIndex);
  }
  return input as TInput;
}

/** Run all supplied phases, accepting both synchronous and asynchronous work. */
export async function measureHierarchyPerformance<TInput = unknown>(
  options: HierarchyPerformanceOptions<TInput>,
): Promise<HierarchyPerformanceReport> {
  const sampleCount = validateSampleCount(options.samples);
  const clock = options.clock ?? defaultHierarchyPerformanceClock;
  const measurements: HierarchyPerformanceMeasurement[] = [];

  for (let sampleIndex = 0; sampleIndex < sampleCount; sampleIndex += 1) {
    const input = await resolveInput(options.input, sampleIndex);
    const priorResults = new Map<HierarchyPerformancePhase, unknown>();
    for (const phase of HIERARCHY_PERFORMANCE_PHASES) {
      const work = options.operations[phase];
      if (!work) continue;
      const context: HierarchyPerformancePhaseContext<TInput> = {
        phase,
        sampleIndex,
        sampleCount,
        input,
        priorResults,
      };
      const startedAt = clock.now();
      const rawResult = await work(context);
      const durationMs = assertFiniteDuration(clock.now() - startedAt, phase);
      const metadata = phaseResultMetadata(phase, rawResult);
      const measurement: HierarchyPerformanceMeasurement = {
        phase,
        sampleIndex,
        durationMs,
        cacheStatus: metadata.cacheStatus,
        ...(metadata.structuralIdentity === undefined ? {} : { structuralIdentity: metadata.structuralIdentity }),
        ...(metadata.serializedStateBytes === undefined ? {} : { serializedStateBytes: metadata.serializedStateBytes }),
      };
      measurements.push(measurement);
      emit(options.sink, measurement);
      priorResults.set(phase, normalizeResult(rawResult).value);
    }
  }
  return makeReport(sampleCount, measurements);
}

/** Synchronous counterpart; it fails clearly if a phase accidentally returns a promise. */
export function measureHierarchyPerformanceSync<TInput = unknown>(
  options: HierarchyPerformanceOptions<TInput>,
): HierarchyPerformanceReport {
  const sampleCount = validateSampleCount(options.samples);
  const clock = options.clock ?? defaultHierarchyPerformanceClock;
  const measurements: HierarchyPerformanceMeasurement[] = [];

  for (let sampleIndex = 0; sampleIndex < sampleCount; sampleIndex += 1) {
    const input = resolveInputSync(options.input, sampleIndex);
    const priorResults = new Map<HierarchyPerformancePhase, unknown>();
    for (const phase of HIERARCHY_PERFORMANCE_PHASES) {
      const work = options.operations[phase];
      if (!work) continue;
      const context: HierarchyPerformancePhaseContext<TInput> = {
        phase,
        sampleIndex,
        sampleCount,
        input,
        priorResults,
      };
      const startedAt = clock.now();
      const rawResult = ensureSync(work(context), phase);
      const durationMs = assertFiniteDuration(clock.now() - startedAt, phase);
      const metadata = phaseResultMetadata(phase, rawResult);
      const measurement: HierarchyPerformanceMeasurement = {
        phase,
        sampleIndex,
        durationMs,
        cacheStatus: metadata.cacheStatus,
        ...(metadata.structuralIdentity === undefined ? {} : { structuralIdentity: metadata.structuralIdentity }),
        ...(metadata.serializedStateBytes === undefined ? {} : { serializedStateBytes: metadata.serializedStateBytes }),
      };
      measurements.push(measurement);
      emit(options.sink, measurement);
      priorResults.set(phase, normalizeResult(rawResult).value);
    }
  }
  return makeReport(sampleCount, measurements);
}

/** Small object form for callers that prefer to retain a configured probe. */
export class HierarchyPerformanceHarness<TInput = unknown> {
  constructor(private readonly options: HierarchyPerformanceOptions<TInput>) {}

  measure(): Promise<HierarchyPerformanceReport> {
    return measureHierarchyPerformance(this.options);
  }

  measureSync(): HierarchyPerformanceReport {
    return measureHierarchyPerformanceSync(this.options);
  }
}
