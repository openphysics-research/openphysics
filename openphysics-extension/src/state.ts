import type { HostStateEvent } from "./hostStateCoordinator";
import { ExtensionSnapshot, GraphCounts, GraphResponse } from "./types";

type FastExtensionSnapshotPatch = Partial<Omit<
  ExtensionSnapshot,
  "host" | "readiness" | "readinessOverall" | "capabilities"
>>;

export class ExtensionState {
  private snapshotValue: ExtensionSnapshot = {
    connected: false,
    readiness: [],
    capabilities: [],
    skillManifests: [],
    host: {
      connectionGeneration: "disconnected",
      applicability: {
        initializedResearchProject: false,
        authoringMode: false,
      },
      epoch: 0,
      loading: false,
      current: false,
      stale: false,
      disconnected: true,
    },
  };

  snapshot(): ExtensionSnapshot {
    return this.snapshotValue;
  }

  update(patch: FastExtensionSnapshotPatch): ExtensionSnapshot {
    this.snapshotValue = {
      ...this.snapshotValue,
      ...patch
    };
    return this.snapshotValue;
  }

  /** Publish one already-guarded coordinator event without touching fast state. */
  publishHostState(event: HostStateEvent): ExtensionSnapshot {
    const base = {
      connectionGeneration: event.connectionGeneration,
      applicability: event.applicability,
      epoch: event.epoch,
    };
    if (event.type === "result") {
      this.snapshotValue = {
        ...this.snapshotValue,
        readiness: event.value.readiness.checks.slice(),
        readinessOverall: event.value.readiness.overall_status,
        capabilities: event.value.capabilities.slice(),
        host: {
          ...base,
          loading: false,
          current: true,
          stale: false,
          disconnected: false,
          readiness: event.value.readiness,
          capabilities: event.value.capabilities,
          completedAt: event.completedAt,
        },
      };
      return this.snapshotValue;
    }
    if (event.type === "disconnected") {
      this.snapshotValue = {
        ...this.snapshotValue,
        readiness: [],
        readinessOverall: undefined,
        capabilities: [],
        host: {
          ...base,
          loading: false,
          current: false,
          stale: false,
          disconnected: true,
        },
      };
      return this.snapshotValue;
    }

    const lastGood = event.lastGood;
    const readiness = lastGood?.value.readiness;
    const capabilities = lastGood?.value.capabilities;
    this.snapshotValue = {
      ...this.snapshotValue,
      readiness: readiness?.checks.slice() ?? [],
      readinessOverall: readiness?.overall_status,
      capabilities: capabilities?.slice() ?? [],
      host: {
        ...base,
        loading: event.type === "loading",
        current: false,
        stale: lastGood !== undefined,
        disconnected: false,
        readiness,
        capabilities,
        completedAt: lastGood?.completedAt,
        error: event.type === "error" ? formatError(event.error) : undefined,
      },
    };
    return this.snapshotValue;
  }

  markDisconnected(error: unknown): ExtensionSnapshot {
    return this.update({
      connected: false,
      connection: undefined,
      // Nothing from the fast surface was read. Slow host clearing is owned by
      // the coordinator's separate disconnect publication.
      degraded: false,
      lastError: formatError(error)
    });
  }
}

/** The Graph Viewer and its navigation use the same project flag as the Cartographer. */
export function cartographyEnabled(snapshot: ExtensionSnapshot | undefined): boolean {
  const capabilities = snapshot?.settings?.capabilities as { cartography?: { enabled?: boolean } } | undefined;
  return snapshot?.connected === true && capabilities?.cartography?.enabled === true;
}

export function graphCounts(graph: GraphResponse | undefined): GraphCounts | undefined {
  if (!graph) {
    return undefined;
  }
  const byStatus: Record<string, number> = {};
  let flagged = 0;
  for (const node of graph.nodes) {
    byStatus[node.status] = (byStatus[node.status] ?? 0) + 1;
    if (node.flagged) {
      flagged += 1;
    }
  }
  return {
    nodes: graph.nodes.length,
    edges: graph.edges.length,
    byStatus,
    flagged
  };
}

export function formatError(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}
