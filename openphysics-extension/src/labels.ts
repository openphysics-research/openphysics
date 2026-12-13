export function humanizeLabel(label: string | null | undefined): string {
  if (!label) {
    return "";
  }
  const trimmed = String(label).trim();
  if (!trimmed) {
    return "";
  }
  const spaced = trimmed.replace(/_/g, " ").toLowerCase();
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}

/**
 * Webview-injectable source of the same transform as `humanizeLabel`, for inline
 * `<script>` blocks that cannot import. Inject once per webview
 * (`${HUMANIZE_LABEL_SCRIPT}`) and call `humanize(label)`.
 */
export const HUMANIZE_LABEL_SCRIPT = `function humanize(label) {
      if (!label) return '';
      const trimmed = String(label).trim();
      if (!trimmed) return '';
      const spaced = trimmed.replace(/_/g, ' ').toLowerCase();
      return spaced.charAt(0).toUpperCase() + spaced.slice(1);
    }`;
