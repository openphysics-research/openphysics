# Scientific reader fonts

The four unmodified Latin Modern Roman 10 OpenType faces in `fonts/` come
from Latin Modern 2.005 (2021), distributed with TeX Live 2025:
`fonts/opentype/public/lm/lmroman10-{regular,bold,italic,bolditalic}.otf`.

Authors: Bogusław Jackowski and Janusz M. Nowacki. Copyright 2003–2021.
The upstream README, manifest, GUST Font License, and referenced LPPL are
included alongside the fonts. The only distribution change is selecting these
four faces; other faces and TeX support files are omitted. A complete upstream
copy is available from <https://www.gust.org.pl/projects/e-foundry/latin-modern/>.
The license applies to the fonts; `reader.css` is OpenPhysics code.

`esbuild.js` copies this directory into `dist/webview-vendor/reader/`.
The stylesheet loads the adjacent bundled KaTeX assets and registers the
prose family. No system font installation or network access is needed.
Reader typography is set in `src/webview/graph/reader.ts`, shared by the
graph tray and the other scientific prose surfaces.
