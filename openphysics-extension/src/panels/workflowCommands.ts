import * as vscode from "vscode";
import { BackendClient } from "../backendClient";
import { PROVIDER_MEMBERS } from "../generated/vocab";
import { PROVIDER_LABELS } from "../vocabLabels";
import { showProviderSwitchSetup } from "../providerSetupResult";
import { confirmFlagClearingRise, readFlagClearingWorkflow, showFlagClearingSweepNotice } from "./flagClearingConfirmation";
import {
  isRecord,
  openScaffoldedFile,
  validateScaffoldId
} from "./_workflowShared";

export async function openSkillSource(client: BackendClient | undefined): Promise<void> {
  if (!client) {
    vscode.window.showErrorMessage("The OpenPhysics engine is not connected.");
    return;
  }
  const tree = await client.skillSourceBlocks();
  type Item = vscode.QuickPickItem & { id: string; path?: string };
  const items: Item[] = [];
  for (const block of tree.skill_blocks) {
    items.push({
      label: block.display_name || block.block_id,
      description: `${block.kind} ${block.relative_path || ""}`,
      detail: block.role_summary || block.block_id,
      id: block.block_id,
      path: block.path || undefined
    });
  }
  for (const [kind, fragments] of Object.entries(tree.fragments)) {
    for (const fragment of fragments) {
      items.push({
        label: fragment.display_name,
        description: `${kind} ${fragment.relative_path || ""}`,
        detail: fragment.fragment_id,
        id: fragment.fragment_id,
        path: fragment.path || undefined
      });
    }
  }
  const picked = await vscode.window.showQuickPick(items, { title: "OpenPhysics Skill Source" });
  if (!picked) {
    return;
  }
  if (picked.path) {
    const document = await vscode.workspace.openTextDocument(vscode.Uri.file(picked.path));
    await vscode.window.showTextDocument(document, vscode.ViewColumn.Two);
    return;
  }
  const detail = await client.skillSourceBlock(picked.id);
  const document = await vscode.workspace.openTextDocument({
    language: "markdown",
    content: `---\n${JSON.stringify(detail.metadata, null, 2)}\n---\n\n${detail.body}`
  });
  await vscode.window.showTextDocument(document, vscode.ViewColumn.Two);
}

export async function showSkillManifest(client: BackendClient | undefined): Promise<void> {
  if (!client) {
    vscode.window.showErrorMessage("The OpenPhysics engine is not connected.");
    return;
  }
  const manifests = await client.skillManifests(20);
  if (!manifests.length) {
    vscode.window.showInformationMessage("No OpenPhysics skill manifests have been generated.");
    return;
  }
  const picked = await vscode.window.showQuickPick(
    manifests.map(manifest => ({
      label: String(manifest.manifest_id || manifest.generated_at || "manifest"),
      description: String(manifest.provider || ""),
      detail: String(manifest.stale_check_hash || ""),
      manifest
    })),
    { title: "OpenPhysics Skill Manifest" }
  );
  if (!picked) {
    return;
  }
  const document = await vscode.workspace.openTextDocument({
    language: "json",
    content: JSON.stringify(picked.manifest, null, 2)
  });
  await vscode.window.showTextDocument(document, vscode.ViewColumn.Two);
}

export async function scaffoldRoleCommand(
  client: BackendClient | undefined,
  refresh: () => Promise<void>,
): Promise<void> {
  if (!client) {
    vscode.window.showErrorMessage("The OpenPhysics engine is not connected.");
    return;
  }
  const id = await vscode.window.showInputBox({
    title: "New OpenPhysics role",
    prompt: "Role id (lowercase, digits, '_' or '-').",
    placeHolder: "annotator",
    validateInput: validateScaffoldId,
  });
  if (!id) {
    return;
  }
  try {
    const result = await client.scaffoldRole(id);
    await openScaffoldedFile(result.path);
    await refresh();
    vscode.window.showInformationMessage(`Created role file at ${result.path}.`);
  } catch (error) {
    vscode.window.showErrorMessage(
      `Failed to scaffold role '${id}': ${error instanceof Error ? error.message : String(error)}`,
    );
  }
}

export async function scaffoldCapabilityCommand(
  client: BackendClient | undefined,
  refresh: () => Promise<void>,
): Promise<void> {
  if (!client) {
    vscode.window.showErrorMessage("The OpenPhysics engine is not connected.");
    return;
  }
  const id = await vscode.window.showInputBox({
    title: "New OpenPhysics capability",
    prompt: "Capability id (lowercase, digits, '_' or '-').",
    placeHolder: "annotator",
    validateInput: validateScaffoldId,
  });
  if (!id) {
    return;
  }
  try {
    const result = await client.scaffoldCapability(id);
    await openScaffoldedFile(result.path);
    await refresh();
    vscode.window.showInformationMessage(`Created capability file at ${result.path}.`);
  } catch (error) {
    vscode.window.showErrorMessage(
      `Failed to scaffold capability '${id}': ${error instanceof Error ? error.message : String(error)}`,
    );
  }
}

export async function openTmpConfigCommand(workspaceRoot: string | undefined): Promise<void> {
  if (!workspaceRoot) {
    vscode.window.showErrorMessage("OpenPhysics: no workspace root available.");
    return;
  }
  const path = vscode.Uri.file(`${workspaceRoot}/.tmp/config.json`);
  try {
    const document = await vscode.workspace.openTextDocument(path);
    await vscode.window.showTextDocument(document, vscode.ViewColumn.One);
  } catch (error) {
    vscode.window.showErrorMessage(
      `Cannot open ${path.fsPath}: start the engine in authoring mode first. (${
        error instanceof Error ? error.message : String(error)
      })`,
    );
  }
}

/** Run a state-changing daemon request, reporting failure as a message.
 *
 * These commands can now be handed the connection that is being replaced (a
 * client is no longer withheld while lifecycle work runs), so a write can meet a
 * daemon partway through shutting down. Rethrowing would surface as an untitled
 * command failure and drop the follow-up refresh; a named message tells the user
 * the write did not land and can be retried.
 */
async function runWrite(label: string, write: () => Promise<unknown>): Promise<boolean> {
  try {
    await write();
    return true;
  } catch (error) {
    vscode.window.showErrorMessage(
      `${label}: ${error instanceof Error ? error.message : String(error)}`,
    );
    return false;
  }
}

export async function composeSkillsCommand(client: BackendClient | undefined, refresh: () => Promise<void>): Promise<void> {
  if (!client) {
    vscode.window.showErrorMessage("The OpenPhysics engine is not connected.");
    return;
  }
  let result: Awaited<ReturnType<BackendClient["composeSkills"]>> | undefined;
  const wrote = await runWrite("Failed to compose OpenPhysics skills", async () => {
    result = await client.composeSkills();
  });
  if (!wrote) {
    return;
  }
  await refresh();
  const ok = result?.ok === true;
  vscode.window.showInformationMessage(ok ? "OpenPhysics skill composition completed." : "OpenPhysics skill composition finished with errors.");
}

export async function setProviderCommand(
  client: BackendClient | undefined,
  refresh: () => Promise<void>,
  appendLine: (line: string) => void = () => undefined,
): Promise<void> {
  if (!client) {
    vscode.window.showErrorMessage("The OpenPhysics engine is not connected.");
    return;
  }
  const picked = await vscode.window.showQuickPick(
    PROVIDER_MEMBERS.map((provider) => ({ label: PROVIDER_LABELS[provider], provider })),
    { title: "OpenPhysics Provider" }
  );
  if (!picked) {
    return;
  }
  // Two durable writes, reported separately. Grouping them would let a
  // recompose failure be announced as "the provider could not be set" after the
  // provider had in fact changed, and would skip the refresh that shows it.
  let answer: unknown;
  const selected = await runWrite(
    "Failed to set the OpenPhysics provider",
    async () => {
      answer = await client.updateProvider(picked.provider);
    },
  );
  if (!selected) {
    return;
  }
  // What the incoming provider's setup did is shown as soon as the switch has
  // answered, ahead of the compose.
  showProviderSwitchSetup(answer, appendLine);
  await runWrite(
    `Selected ${PROVIDER_LABELS[picked.provider]}, but composing its skills failed`,
    () => client.composeSkills(),
  );
  // The provider changed either way, so the UI must be brought up to date even
  // when the follow-on composition did not land.
  await refresh();
}

export async function toggleFlagRepairModeCommand(client: BackendClient | undefined, settings: Record<string, unknown> | undefined, refresh: () => Promise<void>): Promise<void> {
  if (!client) {
    vscode.window.showErrorMessage("The OpenPhysics engine is not connected.");
    return;
  }
  const workflow = isRecord(settings?.workflow) ? settings.workflow : {};
  const wrote = await runWrite(
    "Failed to change OpenPhysics flag repair mode",
    () => client.updateFlagRepairMode(!Boolean(workflow.flag_repair_mode)),
  );
  if (!wrote) {
    return;
  }
  await refresh();
}

export async function toggleAutoNodeEditsCommand(client: BackendClient | undefined, settings: Record<string, unknown> | undefined, refresh: () => Promise<void>): Promise<void> {
  if (!client) {
    vscode.window.showErrorMessage("The OpenPhysics engine is not connected.");
    return;
  }
  const workflow = isRecord(settings?.workflow) ? settings.workflow : {};
  const wrote = await runWrite(
    "Failed to change OpenPhysics agent node edits",
    () => client.patchSetting("workflow.auto_node_edits", !Boolean(workflow.auto_node_edits)),
  );
  if (!wrote) {
    return;
  }
  await refresh();
}

export async function toggleAgentFlagClearingCommand(client: BackendClient | undefined, settings: Record<string, unknown> | undefined, refresh: () => Promise<void>): Promise<void> {
  if (!client) {
    vscode.window.showErrorMessage("The OpenPhysics engine is not connected.");
    return;
  }
  const workflow = isRecord(settings?.workflow) ? settings.workflow : {};
  const enabled = !Boolean(workflow.auto_flag_clearing);
  if (enabled && !await confirmFlagClearingRise(await readFlagClearingWorkflow(client), true)) {
    return;
  }
  let answer: Awaited<ReturnType<BackendClient["updateAgentFlagClearing"]>> | undefined;
  const wrote = await runWrite(
    "Failed to change OpenPhysics agent flag clearing",
    async () => { answer = await client.updateAgentFlagClearing(enabled); },
  );
  if (!wrote) {
    return;
  }
  if (answer) {
    showFlagClearingSweepNotice(answer);
  }
  await refresh();
}

export async function setLabelsLockedCommand(client: BackendClient | undefined, enabled: boolean, refresh: () => Promise<void>): Promise<void> {
  if (!client) {
    vscode.window.showErrorMessage("The OpenPhysics engine is not connected.");
    return;
  }
  const wrote = await runWrite(
    `Failed to ${enabled ? "lock" : "unlock"} OpenPhysics labels`,
    () => client.updateLabelsLocked(enabled),
  );
  if (!wrote) {
    return;
  }
  await refresh();
}

