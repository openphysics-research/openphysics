import test from "node:test";
import assert from "node:assert/strict";
import * as fs from "node:fs";
import * as path from "node:path";
import { AuthoringCatalog } from "../skillSource/catalog";
import type { BackendClient } from "../backendClient";
import type { SkillAuthoringCatalog } from "../types";

/**
 * Where the per-kind JSON Schemas come from.
 *
 * `diagnosticsProvider.ts` imports `vscode` and is therefore excluded from the
 * test build (tsconfig.test.json), so its resolution order is asserted against
 * the source text — the convention `extensionSkillDiagnosticsWiring.test.ts`
 * already uses. The catalog accessor it depends on is plain TypeScript and gets
 * real behavioral coverage.
 */

const providerSource = fs.readFileSync(
  path.join(process.cwd(), "src", "skillSource", "diagnosticsProvider.ts"),
  "utf8",
);

function catalogWith(payload: Partial<SkillAuthoringCatalog>): AuthoringCatalog {
  const full: SkillAuthoringCatalog = {
    registry_revision: 1,
    fragments: [],
    skill_blocks: [],
    tools: [],
    state_subscriptions: [],
    substitutions: [],
    ...payload,
  };
  return new AuthoringCatalog({} as BackendClient, { initial: full });
}

test("the catalog surfaces the daemon's schemas root", () => {
  const catalog = catalogWith({
    source_roots: {
      skill_source: "src/openphysics/skill-source",
      schemas: "src/openphysics/skill-source/schemas",
    },
  });
  assert.equal(catalog.schemasRoot(), "src/openphysics/skill-source/schemas");
});

test("an absolute schemas root passes through unchanged", () => {
  const catalog = catalogWith({
    source_roots: { schemas: "/opt/venv/lib/python3.12/site-packages/openphysics/skill-source/schemas" },
  });
  assert.equal(
    catalog.schemasRoot(),
    "/opt/venv/lib/python3.12/site-packages/openphysics/skill-source/schemas",
  );
});

test("no catalog and no source_roots both mean undefined, not a guess", () => {
  assert.equal(new AuthoringCatalog({} as BackendClient).schemasRoot(), undefined);
  assert.equal(catalogWith({}).schemasRoot(), undefined);
});

test("the provider prefers the daemon's root and falls back to the package path", () => {
  assert.match(
    providerSource,
    /const directory = this\.schemaDirectory\(\) \?\? FALLBACK_SCHEMA_DIRECTORY;/,
    "the daemon-supplied directory must win over the fallback",
  );
  assert.match(
    providerSource,
    /FALLBACK_SCHEMA_DIRECTORY = "src\/openphysics\/skill-source\/schemas"/,
    "the fallback must name the package-data location",
  );
  assert.match(
    providerSource,
    /\(\) => catalog\.schemasRoot\(\)/,
    "the directory must be read per lookup, not captured at registration",
  );
});

test("the schema cache is keyed by directory so the pre-catalog window cannot poison it", () => {
  // Separated by NUL: a directory name may contain any other character, and a
  // collision here would serve one directory's schema under another's key.
  assert.match(
    providerSource,
    /\$\{directory\}\\u0000fragment:/,
    "the fragment cache key must include the resolved directory",
  );
  assert.match(
    providerSource,
    /\$\{directory\}\\u0000block:/,
    "the block cache key must include the resolved directory",
  );
});

test("a total schema miss is reported rather than silently disabling diagnostics", () => {
  assert.match(providerSource, /if \(parsed === null && attempted\.length > 0\)/);
  assert.match(providerSource, /this\.reportMiss\(/);
  assert.match(providerSource, /tried: \$\{attempted\.join\(", "\)\}/);
});
