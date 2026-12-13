export const PROJECT_PAGE_PATHS = ["research_question", "conventions"] as const;
type ProjectPagePath = typeof PROJECT_PAGE_PATHS[number];

export function isProjectPagePath(path: string): path is ProjectPagePath {
  return PROJECT_PAGE_PATHS.some(name => name === path);
}

export function showsLiterally(path: string): boolean {
  const name = path.slice(path.lastIndexOf(".") + 1);
  return /(?:_path|_command|_dirs)$/.test(name) ||
    ["interpreter", "executable", "engine", "restricted_symbols"].includes(name);
}

const NOT_SET = "(not set)";

function jsonText(value: unknown): string {
  return JSON.stringify(value) ?? String(value);
}

export function stagedValueText(value: unknown): string {
  if (typeof value === "boolean") {
    return value ? "on" : "off";
  }
  if (Array.isArray(value)) {
    return value.length
      ? value.map(item => typeof item === "string" ? (item.trim() ? item : '""') : jsonText(item)).join(" · ")
      : NOT_SET;
  }
  if (value == null || (typeof value === "string" && !value.trim())) {
    return NOT_SET;
  }
  if (typeof value === "object") {
    return Object.keys(value).length ? jsonText(value) : NOT_SET;
  }
  return String(value);
}

// Mirrors _v_conventions, including Python's splitlines boundaries.
export function stagedConventionItems(value: unknown): string[] {
  const entries = Array.isArray(value) ? value : [value];
  return entries.flatMap(entry =>
    typeof entry === "string"
      ? entry.split(/\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]/)
        .map(line => line.trim().replace(/^[-*•] /, "").trim())
        .filter(Boolean)
      : [jsonText(entry)]
  );
}

export function settingNameOf(servedKey: string): string {
  if (servedKey.startsWith('"')) {
    try {
      const name: unknown = JSON.parse(servedKey);
      if (typeof name === "string") {
        return name;
      }
    } catch {
      // A raw key can itself start with a quote.
    }
  }
  return servedKey;
}

type SettingsSectionLookup = (path: string) => string | undefined;

export type StagedSettingHome =
  | { panel: "project"; group?: never; capabilityId?: never }
  | { panel: "settings"; group: string; capabilityId?: string };

const FAMILY_GROUPS = new Map([
  ["integration", "integration"],
  ["workflow", "workflow"],
  ["digester", "workflow"],
  ["curator", "automation"],
  ["logging", "diagnostics"],
  ["summaries", "advanced"],
  ["search_weights", "advanced"],
]);

export function stagedSettingHome(path: string, sectionOfField?: SettingsSectionLookup): StagedSettingHome {
  if (isProjectPagePath(path)) {
    return { panel: "project" };
  }
  if (path === "staff") {
    return { panel: "settings", group: "staffing" };
  }
  const fieldGroup = sectionOfField?.(path);
  if (fieldGroup !== undefined) {
    return { panel: "settings", group: fieldGroup };
  }
  const capability = /^capabilities\.([^.]+)\..+/.exec(path);
  if (capability) {
    return { panel: "settings", group: "capabilities", capabilityId: capability[1] };
  }
  return { panel: "settings", group: FAMILY_GROUPS.get(path.split(".", 1)[0]) ?? "advanced" };
}

export type StagedSettingEntry = StagedSettingHome & {
  key: string;
  name: string;
  text: string;
  items?: string[];
  staff?: unknown;
  literal: boolean;
};

export function stagedSettingEntries(
  fields: Readonly<Record<string, unknown>>,
  sectionOfField?: SettingsSectionLookup,
): StagedSettingEntry[] {
  return Object.entries(fields).map(([key, value]) => {
    const name = settingNameOf(key);
    return {
      key,
      name,
      ...stagedSettingHome(name, sectionOfField),
      text: stagedValueText(value),
      ...(name === "conventions" ? { items: stagedConventionItems(value) } : {}),
      ...(name === "staff" ? { staff: value } : {}),
      literal: showsLiterally(name),
    };
  });
}
