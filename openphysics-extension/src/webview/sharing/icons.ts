const iconPaths = {
  people: "M6 7.2a2.2 2.2 0 1 0 0-4.4 2.2 2.2 0 0 0 0 4.4Z M1.8 13c.3-2.2 2-3.6 4.2-3.6s3.9 1.4 4.2 3.6 M10.4 7a2 2 0 1 0-.5-3.9 M11.8 9.7c1.4.5 2.3 1.6 2.5 3.3",
  person: "M8 7.4a2.4 2.4 0 1 0 0-4.8 2.4 2.4 0 0 0 0 4.8Z M3.2 13.4c.4-2.6 2.3-4 4.8-4s4.4 1.4 4.8 4",
  more: "M3.5 8h.01 M8 8h.01 M12.5 8h.01",
  sync: "M13 5.4A5.4 5.4 0 0 0 3.4 5 M3 10.6A5.4 5.4 0 0 0 12.6 11 M13.2 2.6v2.9h-2.9 M2.8 13.4v-2.9h2.9",
  close: "M4 4l8 8M12 4l-8 8",
  anchor: "M8 4.6v9 M8 4.6a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3Z M3 9.4c.4 2.6 2.4 4.2 5 4.2s4.6-1.6 5-4.2 M5.6 7.2h4.8",
  chevron: "M4 6.2 8 10l4-3.8",
  download: "M8 2.6v7.8 M4.8 7.4 8 10.6l3.2-3.2 M2.8 10.4v2.8h10.4v-2.8",
  eye: "M1.6 8s2.4-4.2 6.4-4.2S14.4 8 14.4 8 12 12.2 8 12.2 1.6 8 1.6 8Z M8 9.8a1.8 1.8 0 1 0 0-3.6 1.8 1.8 0 0 0 0 3.6Z",
  folder: "M1.8 4.2c0-.6.4-1 1-1h3l1.3 1.5h6.1c.6 0 1 .4 1 1v6.6c0 .6-.4 1-1 1H2.8c-.6 0-1-.4-1-1Z",
  key: "M2.6 4.4h10.8 M2.6 8h10.8 M2.6 11.6h6.6",
  minus: "M3.6 8h8.8",
  pencil: "M10.8 2.6l2.6 2.6-7.6 7.6-3.2.6.6-3.2Z",
  plus: "M8 3.2v9.6M3.2 8h9.6",
  revisit: "M2.8 8a5.2 5.2 0 1 0 1.6-3.8 M2.6 2.4v2.9h2.9 M8 5.2V8l2 1.2",
  search: "M7 11.6a4.6 4.6 0 1 0 0-9.2 4.6 4.6 0 0 0 0 9.2Z M10.4 10.4l3.2 3.2",
  swap: "M3 5.4h9.4l-2.2-2.2 M13 10.6H3.6l2.2 2.2",
  trace: "M4.4 2.6v10.8 M4.4 9.4c0-3 7.2-1.6 7.2-5.2 M11.6 4.2a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3Z M4.4 14.4a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3Z",
};
export type SharingIcon = keyof typeof iconPaths;
export const sharingIcon = (name: SharingIcon) => `<svg class="sh-home-icon" width="16" height="16" viewBox="0 0 16 16" aria-hidden="true"><path d="${iconPaths[name]}"/></svg>`;

export function operationGlyph(kind: "pull" | "move" | "push"): string {
  const open = `<svg class="sh-home-operation-glyph" viewBox="0 0 56 50" width="56" height="50" aria-hidden="true">`;
  if (kind === "push") return `${open}
    <path class="base" d="M28 26V42"/><path class="base new" d="M28 9V26"/>
    <circle class="base-node" cx="28" cy="42" r="4.5"/><circle class="sealed-node" cx="28" cy="26" r="5"/>
    <circle class="workspace-ring" cx="28" cy="9" r="5.5"/><circle class="workspace-core" cx="28" cy="9" r="2"/></svg>`;
  const rail = "M13 9V42", reach = "M13 9C13 20 43 16 43 27";
  return `${open}
    <path d="M43 27C43 37 13 32 13 42"/>
    <path class="${kind === "pull" ? "base draft" : "gone"}" d="${rail}"/>
    <path class="${kind === "pull" ? "new" : "base new"}" d="${reach}"/>
    <circle class="base-node" cx="13" cy="42" r="4.5"/>
    <circle class="other-node" cx="43" cy="27" r="4.5"/>
    <circle class="workspace-ring" cx="13" cy="9" r="5.5"/>
    <circle class="workspace-core" cx="13" cy="9" r="2"/>
  </svg>`;
}
