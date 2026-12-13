/**
 * Shared fixture loader for graph-viewer tests: the golden fold fixture
 * reshaped into a `GET /graph`-style init payload (the scenario overlay
 * supplies statuses, flags, clusters, and targets).
 */
import * as fs from "node:fs";
import * as path from "node:path";

import { GraphPayloadNode, InitPayload } from "../webview/graph/scene";
import type { GraphHierarchyPayloadV1 } from "../webview/graph/hierarchyTypes";

export interface FoldFixture {
  constants: Record<string, unknown>;
  inputs: {
    nodes: Array<{ label: string; created_at: string; stage: number; deps: string[]; lit: boolean }>;
    edges: [string, string][];
  };
  expected: Record<string, any>;
  scenario: Record<string, any>;
}

export function loadFixture(): FoldFixture {
  return JSON.parse(
    fs.readFileSync(path.join(process.cwd(), "src", "test", "fixtures", "graph-fold.json"), "utf8"),
  );
}

const FIXTURE_HIERARCHY_IDENTITY = "graph-fold-fixture-v1";
const FALLBACK_GOAL_TIME = "1970-01-01T00:00:00.000Z";

function targetTime(
  target: Record<string, any>,
  nodes: FoldFixture["inputs"]["nodes"],
  key: "created_at" | "updated_at",
  fallback: string,
): string {
  if (typeof target[key] === "string" && target[key].length > 0) return target[key];
  const times = nodes
    .map((node) => node.created_at)
    .filter((time): time is string => typeof time === "string" && time.length > 0)
    .sort();
  return key === "created_at" ? times[0] ?? fallback : times.at(-1) ?? fallback;
}

function fixtureHierarchy(
  fixture: FoldFixture,
  targetOf: ReadonlyMap<string, string>,
): GraphHierarchyPayloadV1 {
  const targetIds = new Set<string>(fixture.scenario.targets.map((target: any) => target.id));
  const stableNodes = fixture.inputs.nodes.filter(
    (node) => fixture.scenario.state[node.label]?.status !== "prenode",
  );

  return {
    schema_version: 1,
    identity: FIXTURE_HIERARCHY_IDENTITY,
    goals: fixture.scenario.targets.map((target: any) => ({
      id: target.id,
      label: typeof target.label === "string" && target.label.length > 0 ? target.label : target.id,
      state: typeof target.state === "string" ? target.state : "unknown",
      // The golden scenario has no target lifecycle field.  Keep its goals
      // active rather than deriving lifecycle from the display state.
      active: typeof target.active === "boolean" ? target.active : true,
      // Targets in this fixture do not carry goal dependencies.  In
      // particular, do not infer them from node edges or invent relationships.
      dependencies: Array.isArray(target.dependencies)
        ? [...new Set(target.dependencies)].filter(
          (dependency): dependency is string => typeof dependency === "string" && targetIds.has(dependency),
        ).sort()
        : [],
      created_at: targetTime(
        target,
        fixture.inputs.nodes.filter((node) => target.members.includes(node.label)),
        "created_at",
        FALLBACK_GOAL_TIME,
      ),
      updated_at: targetTime(
        target,
        fixture.inputs.nodes.filter((node) => target.members.includes(node.label)),
        "updated_at",
        FALLBACK_GOAL_TIME,
      ),
    })),
    // `expected.stages` contains legacy fold snapshots keyed by node label,
    // not canonical Stage records.  Do not turn those visual snapshots into
    // structural Stage ownership in this shared fixture.
    stages: [],
    // Prenodes are graph queue entries, not hierarchy products.  Every stable
    // node receives an explicit stageless home so hierarchyInput can reconcile
    // the complete stable graph without fabricating Stage membership.
    node_homes: stableNodes.map((node) => ({
      label: node.label,
      target_id: targetOf.get(node.label) ?? null,
      stage_handles: [],
      origin_stage_handle: null,
      origin_stage_method: "no-stage-membership" as const,
      origin_stage_ambiguous: false,
      origin_stage_candidate_handles: [],
      update_stage_handles: [],
      pre_origin_stage_handles: [],
    })),
  };
}

export function fixturePayload(fixture: FoldFixture = loadFixture()): InitPayload {
  const targetOf = new Map<string, string>();
  for (const t of fixture.scenario.targets) {
    for (const m of t.members) targetOf.set(m, t.id);
  }
  const nodes: GraphPayloadNode[] = fixture.inputs.nodes.map((n) => {
    const state = fixture.scenario.state[n.label];
    return {
      label: n.label,
      description: n.label.toLowerCase().replaceAll("_", " "),
      status: state.status,
      // the daemon never serves null here; "unreviewed" is the wire default
      review_state: state.review ?? "unreviewed",
      flagged: Boolean(state.flag),
      flag_reason: state.flag?.reason ?? null,
      flag_source: state.flag ? state.flag.kind : null,
      flag_source_label: state.flag?.source ?? null,
      dependencies: n.deps,
      tags: n.lit ? ["literature"] : ["derivation"],
      created_at: n.created_at,
      paper_references: n.lit ? ["sample2024:paper.tex:12"] : [],
      target_id: targetOf.get(n.label) ?? null,
    };
  });
  return {
    nodes,
    clusters: fixture.scenario.clusters.map((c: any) => ({
      cluster_id: c.id,
      label: c.id,
      member_ids: c.members,
    })),
    targets: fixture.scenario.targets.map((t: any, i: number) => ({
      id: t.id,
      label: t.id,
      state: t.state,
      deliverables: [`deliverable ${i + 1}a`, `deliverable ${i + 1}b`],
      stageCount: i + 1,
    })),
    hierarchy: fixtureHierarchy(fixture, targetOf),
    foldState: null,
  };
}
