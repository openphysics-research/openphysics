/**
 * Smart-field webview bundle entry (`dist/webview/smartfield.js`). A panel
 * loads it as `<script nonce src>` before its own client script, which then
 * reaches for `window.OPSmartField`.
 */

import { createSmartField, SmartFieldApi } from "./runtime";

const host = window as unknown as { OPSmartField?: SmartFieldApi };
if (!host.OPSmartField) host.OPSmartField = createSmartField(window);
