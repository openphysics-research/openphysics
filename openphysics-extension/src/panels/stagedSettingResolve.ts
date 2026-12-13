import type { BackendClient } from "../backendClient";
import { confirmStagedFlagClearingAccept, showFlagClearingSweepNotice } from "./flagClearingConfirmation";

type ResolveClient = Pick<BackendClient, "resolvePendingConfigEdit" | "getPendingConfigEdit" | "settings">;

export type StagedSettingResolution =
  | { kind: "not-sent"; reason: "no-client" | "bad-keys" | "bad-token" | "declined" }
  | { kind: "refused"; errors: string[] }
  | { kind: "failed"; error: unknown }
  | { kind: "settled"; answer: Record<string, unknown> };

export async function resolveStagedSettings(
  clientProvider: () => Promise<ResolveClient | undefined>,
  accept: boolean,
  editToken: unknown,
  keys: unknown,
  options?: { showSweep?: boolean },
): Promise<StagedSettingResolution> {
  if (typeof editToken !== "string" || !editToken.length) {
    return { kind: "not-sent", reason: "bad-token" };
  }
  try {
    const client = await clientProvider();
    if (!client) {
      return { kind: "not-sent", reason: "no-client" };
    }
    if (!Array.isArray(keys) || !keys.length || !Array.from(keys).every(key => typeof key === "string")) {
      return { kind: "not-sent", reason: "bad-keys" };
    }
    if (accept && !await confirmStagedFlagClearingAccept(client, keys, editToken)) {
      return { kind: "not-sent", reason: "declined" };
    }
    const answer = await client.resolvePendingConfigEdit(accept, editToken, keys);
    if (answer?.ok === true) {
      if (accept && options?.showSweep !== false) { showFlagClearingSweepNotice(answer); }
      return { kind: "settled", answer };
    }
    const errors = answer?.errors;
    return {
      kind: "refused",
      errors: Array.isArray(errors) && Array.from(errors).every(error => typeof error === "string")
        ? errors
        : [],
    };
  } catch (error) {
    return { kind: "failed", error };
  }
}
