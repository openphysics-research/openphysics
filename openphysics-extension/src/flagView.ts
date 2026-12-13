import type { FlagClearReceipt } from "./types";

export interface FlagFields {
  flagged?: boolean;
  flag_source?: "direct" | "inherited" | null;
  flag_source_label?: string | null;
  flag_inherited_from?: string | null;
}

/** Project both marks, including the single flag an older engine could send.
 * The inspector also embeds this function in its webview script. */
export function readFlagPresentation(node: FlagFields) {
  if (!node.flagged) return { flagSource: null, flagInheritedFrom: null };
  const flagInheritedFrom = node.flag_inherited_from === undefined
    ? node.flag_source_label ?? null
    : node.flag_inherited_from;
  const flagSource = node.flag_source ?? (flagInheritedFrom ? "inherited" : "direct");
  return { flagSource, flagInheritedFrom };
}

export const FLAG_REPAIR_HELP =
  "Allow agents to edit a flagged verified node while repairing it. The first substantive edit demotes the node to provisional. Any own flag stays, and inheritance follows the current dependencies.";

export const AGENT_FLAG_CLEARING_HELP =
  "Allow agents to clear own flags. You can always clear a node’s own flag. To address an inherited flag, open its source.";

export const AGENT_NODE_EDITS_HELP =
  "Allow agents to edit nodes directly, even verified nodes without a flag. Each substantive edit demotes the node to provisional for review. Agents may also delete verified nodes and repair-delete nodes with dependents. A repair delete removes the dependency from each dependent and adds an own flag to direct stable dependents that lack one.";

export const OWN_FLAG_CLEAR_HELP = "Clear this node’s own flag. The node can still inherit a flag from an ancestor.";

export const AGENT_FLAG_CLEARING_SWEEP =
  "Across this project, enabling agent flag clearing clears each own flag whose current concern has a passing review. Nodes may promote where their remaining flags and dependencies allow.";

export function flagClearMessage(label: string, receipt: FlagClearReceipt): string {
  if (receipt.outcome === "noop") return `${label} had no own flag to clear.`;
  const inherited = receipt.flag_inherited_from
    ? ` Still inherits a flag from ${receipt.flag_inherited_from}.`
    : "";
  const released = receipt.released.length;
  return `Cleared own flag on ${label}. Released ${released} descendant${released === 1 ? "" : "s"} from inheritance, leaving ${receipt.unflagged.length} of them unflagged and reopening ${receipt.reopened.length} for review.${inherited}`;
}
