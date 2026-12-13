import type { JSDOM } from "jsdom";

import { createSmartField } from "../webview/smartfield/runtime";

/**
 * Install the shipped smart-field runtime into a jsdom window.
 *
 * A panel loads it as `<script src="…/dist/webview/smartfield.js">`, which
 * jsdom will not fetch, so a harness that mounts panel HTML has to stand the
 * bundle up itself. `createSmartField` takes the window precisely so the
 * runtime renders into the harness realm rather than the test's.
 */
export function installSmartFieldRuntime(dom: JSDOM): void {
  const win = dom.window as unknown as Window;
  (win as unknown as Record<string, unknown>).OPSmartField = createSmartField(win);
}
