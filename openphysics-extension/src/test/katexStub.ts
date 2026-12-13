import type { JSDOM } from "jsdom";

/**
 * A stand-in for KaTeX in a mounted-webview test.
 *
 * The smart-field runtime reads `window.katex` and degrades to literal text
 * when it is absent, so a panel test that wants to prove a surface *renders*
 * has to supply one. This is `tex.test.ts`'s `fakeKatex` shape — a
 * `render(tex, el, opts)` — installed on the harness window where the runtime
 * looks for it, and marking the element it was handed so a query can find the
 * math nodes a render produced.
 */

export const KATEX_MARK = "op-katex-stub";

export function installKatexStub(dom: JSDOM): void {
  (dom.window as unknown as Record<string, unknown>).katex = {
    render(tex: string, element: HTMLElement): void {
      element.classList.add(KATEX_MARK);
      element.setAttribute("data-tex-source", tex);
      element.textContent = tex;
    },
  };
}

/** The math nodes the stub rendered inside `root`. */
export function mathNodes(root: ParentNode): Element[] {
  return [...root.querySelectorAll(`.${KATEX_MARK}`)];
}

/** The TeX sources the stub was asked to render inside `root`, in document order. */
export function mathSources(root: ParentNode): string[] {
  return mathNodes(root).map((el) => el.getAttribute("data-tex-source") ?? "");
}
