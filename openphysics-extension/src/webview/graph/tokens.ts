/**
 * Graph viewer palette: CSS custom properties layered over the
 * VS Code theme classes. Light and dark are separately designed and validated
 * with separate roles for quiet hierarchy surfaces and active graph states.
 * Color is accompanied by border patterns, labels, and interaction marks.
 */

/** Shared by Canvas labels and Cytoscape's measured node text. */
export const GRAPH_LABEL_FONT_FAMILY = 'system-ui, -apple-system, "Segoe UI", sans-serif';

export const TOKENS_LIGHT: Record<string, string> = {
  "--canvas": "#F6F7F9",
  "--hierarchy-goal-fill": "#F0F2F5",
  "--hierarchy-stage-fill": "#F8F9FA",
  "--hierarchy-goal-outline": "#8C9DB3",
  "--hierarchy-stage-outline": "#A3B1C3",
  "--hierarchy-goal-header-fill": "#DAE2EC",
  "--hierarchy-stage-header-fill": "#E1E7EF",
  "--hierarchy-goal-header-stroke": "#B8C3D0",
  "--hierarchy-stage-header-stroke": "#CBD3DD",
  "--hierarchy-goal-label": "#30465D",
  "--hierarchy-stage-label": "#22364B",
  "--ok": "#2F8A4C",
  "--ok-fill": "#DCEDE1",
  "--ok-strong": "#22703D",
  "--warm": "#C87E10",
  "--warm-fill": "#F6E7CB",
  "--bad": "#C43B3B",
  // A pending node-edit proposal. Held apart in hue from `--warm`, which
  // already means provisional, and from `--bad`, which means flagged.
  "--propose": "#A08C00",
  "--propose-fill": "#F3EDC6",
  // A Stage whose products moved out from under it. Deliberately the quietest
  // marker on the canvas: neutral, unsaturated, and never mistaken for either.
  "--stale": "#8A8778",
  "--stale-fill": "#E6E4DC",
  "--pin-hi": "#1B66D9",
  "--pin-lo": "#8FA8CF",
  "--hov-hi": "#0FA294",
  "--hov-lo": "#93BFB2",
  "--edge": "#B9B7AE",
  "--edge-soft": "#D3D1C8",
  "--tg1": "#3B72C8",
  "--tg2": "#B4589E",
  "--tg3": "#9A7F28",
  "--hull-a": "#A85D96",
  "--hull-b": "#4E8E8E",
  "--ghost": "#9AA0A8",
  "--ink": "#33342F",
  "--ink-soft": "#6E6F68",
};

export const TOKENS_DARK: Record<string, string> = {
  "--canvas": "#171B21",
  "--hierarchy-goal-fill": "#1D2128",
  "--hierarchy-stage-fill": "#21262E",
  "--hierarchy-goal-outline": "#60728B",
  "--hierarchy-stage-outline": "#4F6076",
  "--hierarchy-goal-header-fill": "#36455A",
  "--hierarchy-stage-header-fill": "#2D3A4B",
  "--hierarchy-goal-header-stroke": "#46556A",
  "--hierarchy-stage-header-stroke": "#394757",
  "--hierarchy-goal-label": "#CED8E6",
  "--hierarchy-stage-label": "#B3C1D2",
  "--ok": "#35A15C",
  "--ok-fill": "#22392B",
  "--ok-strong": "#45B36B",
  "--warm": "#C98500",
  "--warm-fill": "#3A2F16",
  "--bad": "#D64F4F",
  "--propose": "#D9C34A",
  "--propose-fill": "#38331A",
  "--stale": "#7C8290",
  "--stale-fill": "#262A33",
  "--pin-hi": "#6AA6FF",
  "--pin-lo": "#47618D",
  "--hov-hi": "#3AD0BE",
  "--hov-lo": "#40695F",
  "--edge": "#4C5364",
  "--edge-soft": "#383E4A",
  "--tg1": "#4E86D6",
  "--tg2": "#C863AE",
  "--tg3": "#A08838",
  "--hull-a": "#B0679A",
  "--hull-b": "#5FA0A0",
  "--ghost": "#6E7580",
  "--ink": "#D7DAE0",
  "--ink-soft": "#9BA1AB",
};

function block(selector: string, tokens: Record<string, string>): string {
  const lines = Object.entries(tokens)
    .map(([k, v]) => `  ${k}: ${v};`)
    .join("\n");
  return `${selector} {\n${lines}\n}`;
}

/** Stylesheet text defining the palette for VS Code's theme body classes. */
export function tokensCss(): string {
  return [
    block("body, body.vscode-light", TOKENS_LIGHT),
    block("body.vscode-dark, body.vscode-high-contrast", TOKENS_DARK),
  ].join("\n");
}

/** Resolve the active palette from a body class list (webview or harness). */
export function activeTokens(bodyClassName: string): Record<string, string> {
  return /vscode-dark|vscode-high-contrast/.test(bodyClassName) ? TOKENS_DARK : TOKENS_LIGHT;
}
