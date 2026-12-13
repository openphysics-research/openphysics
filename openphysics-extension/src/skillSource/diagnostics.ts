// Pure (no vscode) diagnostics pipeline. The vscode binding in
// `diagnosticsProvider.ts` runs this on document open / change / save.
//
// Class names are validated against `schemas/diagnostic-classes.json`
// (loaded as JSON). Both this validator and the daemon-side
// `validate_source_library` must use the same class strings; the
// validator-agreement fixtures under `tests/fixtures/skill_diagnostics/`
// enforce parity.

import Ajv, { ErrorObject } from "ajv";
import type { AuthoringCatalog } from "./catalog";
import { describeField, classifySkillSourcePath, FieldDescriptor, SkillBlockKind } from "./fieldMap";
import {
  OffsetRange,
  FrontmatterParse,
  listSequenceItems,
  parseFrontmatter,
} from "./frontmatter";

export type DiagnosticClass =
  | "yaml_parse_error"
  | "schema_violation"
  | "required_field_missing"
  | "type_mismatch"
  | "unresolved_fragment_id"
  | "unresolved_tool_id"
  | "duplicate_in_list";

export type DiagnosticSeverity = "error" | "warning";

export interface SkillDiagnostic {
  class: DiagnosticClass;
  severity: DiagnosticSeverity;
  field: string;
  value: string;
  range: OffsetRange;
  message: string;
}

export interface SchemaSet {
  /** Maps skill block kind ("role" / "capability" / "canon") and fragment kind to the JSON schema object. */
  forBlockKind(kind: SkillBlockKind, fragmentKind?: string): object | null;
}

const SEVERITY_FOR_CLASS: Record<DiagnosticClass, DiagnosticSeverity> = {
  yaml_parse_error: "error",
  schema_violation: "error",
  required_field_missing: "error",
  type_mismatch: "error",
  unresolved_fragment_id: "error",
  unresolved_tool_id: "error",
  duplicate_in_list: "warning",
};

function classForAjvError(err: ErrorObject): DiagnosticClass {
  if (err.keyword === "required") {
    return "required_field_missing";
  }
  if (err.keyword === "type" || err.keyword === "enum") {
    return "type_mismatch";
  }
  return "schema_violation";
}

export function validateSkillSource(
  text: string,
  sourceRelativePath: string,
  catalog: AuthoringCatalog,
  schemas: SchemaSet,
): SkillDiagnostic[] {
  const out: SkillDiagnostic[] = [];

  // Step 1: YAML parse.
  const parsed = parseFrontmatter(text);
  if (parsed.parseError) {
    const range = parsed.frontmatterRange ?? { start: 0, end: text.length };
    out.push({
      class: "yaml_parse_error",
      severity: SEVERITY_FOR_CLASS.yaml_parse_error,
      field: "",
      value: "",
      range,
      message: parsed.parseError,
    });
    return out;
  }
  if (!parsed.document || !parsed.document.contents) {
    return out;
  }

  const classification = classifySkillSourcePath(sourceRelativePath);
  if (!classification) {
    return out;
  }

  // Step 2: JSON Schema.
  const schema = schemas.forBlockKind(classification.blockKind, classification.fragmentKind);
  if (schema) {
    const data = parsed.document.toJS();
    const ajv = new Ajv({ allErrors: true, strict: false });
    const validate = ajv.compile(schema);
    if (!validate(data)) {
      for (const err of validate.errors ?? []) {
        const cls = classForAjvError(err);
        const location = locateSchemaDiagnostic(text, parsed, err);
        out.push({
          class: cls,
          severity: SEVERITY_FOR_CLASS[cls],
          field: location.field,
          value: location.value,
          range: location.range,
          message: err.message ?? `${err.keyword} violation`,
        });
      }
    }
  }

  // Step 3 & 4: catalog lookups + duplicate-within-list.
  const items = listSequenceItems(text);
  const itemsByField = new Map<string, typeof items>();
  for (const item of items) {
    const list = itemsByField.get(item.fieldName) ?? [];
    list.push(item);
    itemsByField.set(item.fieldName, list);
  }
  for (const [fieldName, list] of itemsByField) {
    const descriptor: FieldDescriptor | null = describeField(classification, fieldName);
    if (!descriptor || !descriptor.resolver) {
      continue;
    }
    const seen = new Set<string>();
    const knownIds = new Set(descriptor.resolver(catalog).map(e => e.id));
    for (const item of list) {
      if (seen.has(item.itemValue)) {
        out.push({
          class: "duplicate_in_list",
          severity: SEVERITY_FOR_CLASS.duplicate_in_list,
          field: fieldName,
          value: item.itemValue,
          range: item.valueRange,
          message: `Duplicate '${item.itemValue}' in ${fieldName}`,
        });
        continue;
      }
      seen.add(item.itemValue);
      if (descriptor.unresolvedDiagnostic && !knownIds.has(item.itemValue)) {
        const cls = descriptor.unresolvedDiagnostic;
        out.push({
          class: cls,
          severity: SEVERITY_FOR_CLASS[cls],
          field: fieldName,
          value: item.itemValue,
          range: item.valueRange,
          message: `Unresolved ${cls === "unresolved_tool_id" ? "tool id" : "fragment id"} '${item.itemValue}' in ${fieldName}`,
        });
      }
    }
  }

  return out;
}

interface LocatedSchemaDiagnostic {
  field: string;
  value: string;
  range: OffsetRange;
}

function locateSchemaDiagnostic(
  text: string,
  parsed: FrontmatterParse,
  err: ErrorObject,
): LocatedSchemaDiagnostic {
  if (err.keyword === "required") {
    const missing = String((err.params as { missingProperty?: string }).missingProperty ?? "");
    return {
      field: missing,
      value: missing,
      range: insertionRange(parsed),
    };
  }

  if (err.keyword === "additionalProperties") {
    const field = String((err.params as { additionalProperty?: string }).additionalProperty ?? "");
    return {
      field,
      value: field,
      range: fieldRange(text, parsed, field) ?? insertionRange(parsed),
    };
  }

  const path = decodeInstancePath(err.instancePath);
  const field = path[0] ?? "";
  const listIndex = path.length > 1 ? Number(path[1]) : Number.NaN;
  if (field && Number.isInteger(listIndex)) {
    const item = listSequenceItems(text)
      .filter(entry => entry.fieldName === field)
      .at(listIndex);
    if (item) {
      return {
        field,
        value: item.itemValue,
        range: item.valueRange,
      };
    }
  }

  return {
    field,
    value: "",
    range: fieldRange(text, parsed, field) ?? insertionRange(parsed),
  };
}

function decodeInstancePath(path: string): string[] {
  return path
    .split("/")
    .filter(Boolean)
    .map(part => part.replace(/~1/g, "/").replace(/~0/g, "~"));
}

function insertionRange(parsed: FrontmatterParse): OffsetRange {
  const start = parsed.yamlBlockStart || parsed.frontmatterRange?.start || 0;
  return { start, end: start };
}

function fieldRange(
  text: string,
  parsed: FrontmatterParse,
  fieldName: string,
): OffsetRange | null {
  if (!fieldName || !parsed.frontmatterRange) {
    return null;
  }
  const yamlStart = parsed.yamlBlockStart;
  const yamlText = text.slice(yamlStart, parsed.frontmatterRange.end);
  const lines = yamlText.split(/\n/);
  let offset = yamlStart;
  for (const line of lines) {
    const withoutCr = line.endsWith("\r") ? line.slice(0, -1) : line;
    const match = /^([A-Za-z_][A-Za-z0-9_]*):(\s*)(.*)$/.exec(withoutCr);
    if (match && match[1] === fieldName) {
      const valueStart = offset + match[1].length + 1 + match[2].length;
      if (match[3].length > 0) {
        return { start: valueStart, end: valueStart + match[3].length };
      }
      return { start: offset, end: offset + match[1].length };
    }
    offset += line.length + 1;
  }
  return null;
}
