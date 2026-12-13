import * as vscode from "vscode";
import type { BackendClient } from "../backendClient";
import { AGENT_FLAG_CLEARING_SWEEP } from "../flagView";
import { settingNameOf } from "../stagedSettings";
import { effectiveWorkflowFlag } from "../workflowModels";
import { isRecord } from "./_workflowShared";

export const FULL_AUTO_CONFIRMATION = {
  title: "Turn on full-auto?",
  // The full-auto confirmation, its list of what agents may do
  detail:
    "(Slop warning) This option is intended primarily for tests and is likely "
    + "to create lower-quality results than human-in-the-loop work.\n"
    + "With this option on, agents may promote targets, enable newly proposed "
    + "guidance (lessons already pending are not activated), edit flagged "
    + "verified nodes, clear own flags, resume blocked or completed "
    + "targets, accept a blocked result or an incomplete report's remainder, "
    + "edit targets without your accept, and mark any target completed.",
};

const FLAG_CLEARING_PATHS = ["workflow.auto_flag_clearing", "workflow.full_auto"] as const;
type FlagClearingPath = typeof FLAG_CLEARING_PATHS[number];
type WorkflowClient = Pick<BackendClient, "settings">;

export function isFlagClearingPath(path: string): path is FlagClearingPath {
  return FLAG_CLEARING_PATHS.some(switchPath => switchPath === path);
}

function workflowOf(settings: unknown): Record<string, unknown> {
  return isRecord(settings) && isRecord(settings.workflow) ? settings.workflow : {};
}

export async function readFlagClearingWorkflow(client: WorkflowClient): Promise<Record<string, unknown>> {
  try {
    return workflowOf(await client.settings());
  } catch {
    // Keep the confirmation available when the current permission cannot be read.
    return {};
  }
}

export async function confirmFlagClearingRise(
  workflow: Record<string, unknown>,
  enabled: boolean,
  fullAuto?: { title: string; detail: string },
): Promise<boolean> {
  if (!enabled || effectiveWorkflowFlag(workflow, "auto_flag_clearing")) return true;
  const detail = fullAuto ? `${fullAuto.detail} ${AGENT_FLAG_CLEARING_SWEEP}` : AGENT_FLAG_CLEARING_SWEEP;
  const choice = await vscode.window.showWarningMessage(
    fullAuto?.title ?? "Allow agents to clear flags?",
    { modal: true, detail },
    "Enable and sweep",
  );
  return choice === "Enable and sweep";
}

function normalizedConfigPath(path: string): string {
  return path.split(".").filter(Boolean).join(".");
}

function stagedFlagClearingPaths(path: "workflow" | FlagClearingPath, value: unknown): readonly FlagClearingPath[] {
  if (path !== "workflow") {
    return value === undefined || value === true ? [path] : [];
  }
  if (value === undefined) {
    return FLAG_CLEARING_PATHS;
  }
  if (!isRecord(value)) {
    return [];
  }
  const switches = new Map<FlagClearingPath, unknown>();
  for (const [key, child] of Object.entries(value)) {
    const childPath = `workflow.${normalizedConfigPath(key)}`;
    if (isFlagClearingPath(childPath)) {
      switches.set(childPath, child);
    }
  }
  return FLAG_CLEARING_PATHS.filter(switchPath => switches.get(switchPath) === true);
}

/**
 * Mirrors how the engine applies a staged config write. It drops empty path
 * segments and expands a workflow mapping by normalized child name, with the
 * last value for each name taking effect.
 */
export async function confirmStagedFlagClearingAccept(
  client: WorkflowClient & Pick<BackendClient, "getPendingConfigEdit">,
  keys: readonly string[],
  editToken: string,
): Promise<boolean> {
  const candidates = keys.flatMap(key => {
    const path = normalizedConfigPath(settingNameOf(key));
    return path === "workflow" || isFlagClearingPath(path) ? [{ key, path } as const] : [];
  });
  if (!candidates.length) {
    return true;
  }
  let fields: Record<string, unknown> | undefined;
  try {
    const edit = (await client.getPendingConfigEdit())?.pending_edit;
    // A changed edit can return to the same values and regain its token.
    if (edit?.edit_token === editToken && isRecord(edit.fields)) {
      fields = edit.fields;
    }
  } catch {
    // An unreadable value is treated as potentially enabling every named switch.
  }
  const switches = candidates.flatMap(({ key, path }) =>
    stagedFlagClearingPaths(path, fields && Object.hasOwn(fields, key) ? fields[key] : undefined),
  );
  for (const path of switches) {
    const dialog = path === "workflow.full_auto" ? FULL_AUTO_CONFIRMATION : undefined;
    if (!await confirmFlagClearingRise(await readFlagClearingWorkflow(client), true, dialog)) {
      return false;
    }
  }
  return true;
}

export function flagClearingResetEffect(
  resolved: Record<string, unknown>,
  path: FlagClearingPath,
  scope: "project" | "user",
): { before: boolean; after: boolean } {
  const layers = isRecord(resolved.layers) ? resolved.layers : {};
  const defaults = workflowOf(layers.default);
  const user = workflowOf(layers.user);
  const project = workflowOf(layers.project);
  const valueAfterReset = (leaf: string) => {
    const resetting = path === `workflow.${leaf}`;
    if ((!resetting || scope !== "project") && Object.hasOwn(project, leaf)) {
      return project[leaf];
    }
    if ((!resetting || scope !== "user") && Object.hasOwn(user, leaf)) {
      return user[leaf];
    }
    return defaults[leaf];
  };
  return {
    before: effectiveWorkflowFlag(workflowOf(resolved.effective), "auto_flag_clearing"),
    after: effectiveWorkflowFlag({
      auto_flag_clearing: valueAfterReset("auto_flag_clearing"),
      full_auto: valueAfterReset("full_auto"),
    }, "auto_flag_clearing"),
  };
}

export function showFlagClearingSweepNotice(answer: Record<string, unknown>): void {
  const sweep = answer.agent_flag_clearing_sweep;
  if (isRecord(sweep) && Array.isArray(sweep.cleared) && sweep.cleared.length) {
    void vscode.window.showInformationMessage(
      `Cleared ${sweep.cleared.length} flag(s) from standing review judgments: ` +
        sweep.cleared.map(String).join(", "),
    );
  }
}
