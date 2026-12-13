import { strict as assert } from "node:assert";
import { describe, it } from "node:test";

import {
  HIERARCHY_PERFORMANCE_PHASES,
  HierarchyPerformanceClock,
  HierarchyPerformanceMeasurement,
  measureHierarchyPerformance,
  measureHierarchyPerformanceSync,
} from "../webview/graph/hierarchyPerformance";

class FakeClock implements HierarchyPerformanceClock {
  private elapsed = 0;

  now(): number {
    return this.elapsed;
  }

  advance(milliseconds: number): void {
    this.elapsed += milliseconds;
  }
}

describe("hierarchy performance harness", () => {
  it("attributes each phase to its own work, including mixed sync and async work", async () => {
    const clock = new FakeClock();
    const seen: HierarchyPerformanceMeasurement[] = [];
    const report = await measureHierarchyPerformance({
      clock,
      sink: (measurement) => seen.push(measurement),
      operations: {
        coldPlacement: () => {
          clock.advance(3);
          return { structuralIdentity: "layout-a", cacheStatus: "miss" };
        },
        warmStateRestore: async ({ priorResults }) => {
          assert.equal(priorResults.get("coldPlacement"), undefined);
          clock.advance(5);
          return { structuralIdentity: "layout-a", cacheStatus: "hit" };
        },
        rendererMorph: () => {
          clock.advance(7);
          return { structuralIdentity: "scene-a", cacheStatus: "rebuilt" };
        },
      },
    });

    assert.deepEqual(
      seen.map(({ phase, durationMs }) => [phase, durationMs]),
      [
        ["coldPlacement", 3],
        ["warmStateRestore", 5],
        ["rendererMorph", 7],
      ],
    );
    assert.equal(report.measuredPhaseCount, 3);
    assert.equal(report.phases.coldPlacement?.durationMs.mean, 3);
    assert.equal(report.phases.warmStateRestore?.cacheStatusCounts.hit, 1);
    assert.equal(report.phases.rendererMorph?.cacheStatusCounts.rebuilt, 1);
  });

  it("supports sync probes and uses deterministic nearest-rank percentiles", () => {
    const clock = new FakeClock();
    const durations = [1, 2, 4, 8];
    const report = measureHierarchyPerformanceSync({
      samples: durations.length,
      clock,
      operations: {
        coldPlacement: ({ sampleIndex }) => {
          clock.advance(durations[sampleIndex]);
          return { structuralIdentity: `layout-${sampleIndex}`, cacheStatus: "miss" };
        },
      },
    });

    const summary = report.phases.coldPlacement!;
    assert.equal(summary.sampleCount, 4);
    assert.deepEqual(summary.durationMs, {
      count: 4,
      min: 1,
      max: 8,
      mean: 3.75,
      p50: 2,
      p95: 8,
      p99: 8,
    });
    assert.equal(summary.cacheStatusCounts.miss, 4);
  });

  it("records structural identity reuse and explicit cache status", () => {
    const clock = new FakeClock();
    const report = measureHierarchyPerformanceSync({
      samples: 3,
      clock,
      operations: {
        metadataOnlyReuse: ({ sampleIndex }) => {
          clock.advance(1);
          return {
            structuralIdentity: "structure-a",
            cacheStatus: "reused",
            value: { sampleIndex },
          };
        },
        explicitReflow: ({ sampleIndex }) => {
          clock.advance(2);
          return {
            structuralIdentity: `structure-${sampleIndex}`,
            cacheStatus: "rebuilt",
          };
        },
      },
    });

    const metadata = report.phases.metadataOnlyReuse!;
    assert.equal(metadata.cacheStatusCounts.reused, 3);
    assert.deepEqual(metadata.structuralIdentities, [{ identity: "structure-a", count: 3 }]);
    assert.equal(metadata.structuralIdentityReuseCount, 2);

    const reflow = report.phases.explicitReflow!;
    assert.equal(reflow.cacheStatusCounts.rebuilt, 3);
    assert.equal(reflow.structuralIdentityReuseCount, 0);
    assert.deepEqual(
      reflow.structuralIdentities,
      [0, 1, 2].map((sampleIndex) => ({ identity: `structure-${sampleIndex}`, count: 1 })),
    );
  });

  it("reports serialized state bytes independently of phase duration", () => {
    const clock = new FakeClock();
    const jsonState = JSON.stringify({ state: "π" });
    const jsonBytes = new TextEncoder().encode(jsonState).byteLength;
    const serialized = [new Uint8Array([1, 2, 3]), jsonState, 11];
    const report = measureHierarchyPerformanceSync({
      samples: serialized.length,
      clock,
      operations: {
        serializedStateBytes: ({ sampleIndex }) => {
          clock.advance(sampleIndex + 1);
          return {
            bytes: serialized[sampleIndex],
            structuralIdentity: "state-a",
            cacheStatus: "reused",
          };
        },
      },
    });

    const summary = report.phases.serializedStateBytes!;
    assert.deepEqual(summary.serializedStateBytes, {
      count: 3,
      min: 3,
      max: jsonBytes,
      mean: (3 + jsonBytes + 11) / 3,
      p50: 11,
      p95: jsonBytes,
      p99: jsonBytes,
    });
    assert.equal(summary.durationMs.mean, 2);
    assert.deepEqual(report.measurements.map((measurement) => measurement.serializedStateBytes), [3, jsonBytes, 11]);
  });

  it("keeps the public phase order stable", () => {
    assert.deepEqual(HIERARCHY_PERFORMANCE_PHASES, [
      "coldPlacement",
      "warmStateRestore",
      "incrementalReconciliation",
      "metadataOnlyReuse",
      "explicitReflow",
      "sceneConstruction",
      "structuralCommandCompilationPaint",
      "serializedStateBytes",
      "rendererMorph",
    ]);
  });
});
