/** A Project Guidance entry's tags, read as the engine reads them.
 *
 * A tag is read trimmed of the white space the engine trims. One whose lower
 * case begins `only-` names an audience, and the rest of it, in lower case and
 * whole, is the audience's name: `main` the main agents, a role id the members
 * holding that role. Every other tag is a label. An entry with no audience is
 * for every agent. */

export const AUDIENCE_TAG_PREFIX = "only-";
/** The audience name of the main agents. */
export const MAIN_AUDIENCE = "main";

/** A role of the catalogue, as `GET /skills/authoring/roles` answers it. */
export interface GuidanceRole {
  role_id: string;
  display_name: string;
}

/** What an entry's tags say. `audience` holds each audience's name, in lower
 *  case and once, in the picker's order: the main agents, the catalogue's roles
 *  in its order, then the names that are no role in the order the tags held
 *  them. `noRole` holds the names of `audience` that are neither `main` nor a
 *  role of the catalogue, and is empty where no catalogue is given. `held`
 *  holds, for each name of `audience`, the first tag that named it, trimmed and
 *  in its own letter case. */
export interface GuidanceTagReading {
  labels: string[];
  audience: string[];
  noRole: string[];
  held: Map<string, string>;
}

/** The characters Python's `str.strip()` takes from either end of a tag. */
const ENGINE_WHITESPACE = new Set(
  [
    0x09, 0x0a, 0x0b, 0x0c, 0x0d, 0x1c, 0x1d, 0x1e, 0x1f, 0x20, 0x85, 0xa0, 0x1680,
    0x2000, 0x2001, 0x2002, 0x2003, 0x2004, 0x2005, 0x2006, 0x2007, 0x2008, 0x2009, 0x200a,
    0x2028, 0x2029, 0x202f, 0x205f, 0x3000,
  ].map((code) => String.fromCharCode(code)),
);

/** A tag trimmed as the engine trims it. */
export function engineTrim(text: string): string {
  let start = 0;
  let end = text.length;
  while (start < end && ENGINE_WHITESPACE.has(text[start])) {
    start += 1;
  }
  while (end > start && ENGINE_WHITESPACE.has(text[end - 1])) {
    end -= 1;
  }
  return text.slice(start, end);
}

function tagList(tags: unknown): string[] {
  if (typeof tags === "string") {
    return [tags];
  }
  return Array.isArray(tags) ? tags.map((tag) => String(tag)) : [];
}

function isRole(name: string, roles: readonly GuidanceRole[] | undefined): boolean {
  return (roles ?? []).some((role) => role.role_id.toLowerCase() === name);
}

/** Audience names in the picker's order: `main`, the catalogue's roles in its
 *  order, then every other name in the order `held` gives them, and a name
 *  `held` lacks after those. */
export function inPickerOrder(
  names: readonly string[],
  held: readonly string[],
  roles: readonly GuidanceRole[] | undefined,
): string[] {
  const wanted = new Set(names);
  const ordered: string[] = [];
  const take = (name: string): void => {
    if (wanted.has(name) && !ordered.includes(name)) {
      ordered.push(name);
    }
  };
  take(MAIN_AUDIENCE);
  for (const role of roles ?? []) {
    take(role.role_id.toLowerCase());
  }
  for (const name of held) {
    take(name);
  }
  for (const name of names) {
    take(name);
  }
  return ordered;
}

/** Read an entry's tags. `roles` is the role catalogue, where one was read. */
export function readGuidanceTags(
  tags: unknown,
  roles?: readonly GuidanceRole[],
): GuidanceTagReading {
  const labels: string[] = [];
  const held = new Map<string, string>();
  for (const tag of tagList(tags)) {
    const text = engineTrim(tag);
    const lowered = text.toLowerCase();
    if (!lowered.startsWith(AUDIENCE_TAG_PREFIX)) {
      labels.push(text);
      continue;
    }
    const name = lowered.slice(AUDIENCE_TAG_PREFIX.length);
    if (!held.has(name)) {
      held.set(name, text);
    }
  }
  const names = [...held.keys()];
  return { labels, ...readAudienceNames(names, names, roles), held };
}

/** Audience names, read in lower case and once, in the picker's order (the
 *  names that are no role in the order `held` gives them), with the names of
 *  them that are neither `main` nor a role of the catalogue; none is said to
 *  name no role where no catalogue is given. */
export function readAudienceNames(
  names: readonly string[],
  held: readonly string[],
  roles: readonly GuidanceRole[] | undefined,
): Pick<GuidanceTagReading, "audience" | "noRole"> {
  const audience = inPickerOrder([...new Set(names.map((name) => name.toLowerCase()))], held, roles);
  return {
    audience,
    noRole: roles === undefined
      ? []
      : audience.filter((name) => name !== MAIN_AUDIENCE && !isRole(name, roles)),
  };
}
