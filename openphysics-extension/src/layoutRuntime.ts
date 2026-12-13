import { BackendHttpError } from "./backendClient";

export interface LayoutRuntimeConfig {
  node_executable: string;
  electron: boolean;
  idle_timeout_minutes: number;
}

interface LayoutRuntimeClient {
  readonly connectionGeneration: string;
  configureLayoutRuntime(config: LayoutRuntimeConfig & { retry_native?: boolean }): Promise<unknown>;
}

/** Register the extension host's runtime once per daemon/configuration pair.
 * Serializing updates keeps an older HTTP request from restoring stale settings.
 * Registration supplies a runtime; it neither starts a worker nor runs a solve. */
export class LayoutRuntimeRegistration {
  private acceptedKey: string | undefined;
  private tail: Promise<unknown> = Promise.resolve();

  ensure(client: LayoutRuntimeClient, config: LayoutRuntimeConfig, retryNative = false): Promise<void> {
    const key = JSON.stringify([client.connectionGeneration, config]);
    const operation = this.tail.then(async () => {
      if (!retryNative && this.acceptedKey === key) return;
      try {
        await client.configureLayoutRuntime(retryNative ? { ...config, retry_native: true } : config);
      } catch (error) {
        // A running backend from before this feature can still serve native
        // layouts. Do not repeatedly call an endpoint it does not have.
        if (retryNative || !(error instanceof BackendHttpError) || error.status !== 404) throw error;
      }
      this.acceptedKey = key;
    });
    this.tail = operation.catch(() => undefined);
    return operation;
  }
}
