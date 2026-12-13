---
# yaml-language-server: $schema=../schemas/skill-block-capability.schema.json
block_id: capability.latex
kind: capability
capability_id: latex
display_name: LaTeX

render_as_separate_skill_file: true
render_when_unattached: true

skill_summary: "OpenPhysics convention and style guide for LaTeX typesetting."

pointer: "LaTeX is available locally. Use the `openphysics-latex` skill before writing LaTeX to learn OpenPhysics conventions and style rules."

provides_tools:
  - new_latex_document
  - compile_latex

max_words: 800
---

- Always use `latex.new_latex_document` to create a new `.tex` document. This generates a new `.tex` with preamble, `sections/` and `img/` directories, and bib in OpenPhysics style. `path` is the folder the document lives in. Without `name` the document is `<path>/main.tex`; pass `name` where the folder holds, or will hold, more than one document, which places this one at `<path>/<name>/<name>.tex`.
- Creating your own `.tex` is anti-pattern. Only use `latex.new_latex_document` and edit the generated file.
- Always use `latex.compile_latex` to compile LaTeX. Never call the local TeX compiler directly. The tool will report errors/warnings/badboxes directly to you when relevant.

## Style guide

### Indentation

Tabs (not spaces). +1 tab inside every `\begin/\end` pair, except `\begin/\end{document}` whose content starts at indentation level 0 (unindented). Keep sections and subsections at the current environment indent level.

### Environments

- Separate environments from surrounding text with `%` on its own line to prevent spurious whitespace.
- Place `\label` inside the environment at the same indent as content.
- For `itemize` / `enumerate`, put `\item` on its own line and indent the body +1 tab from `\item`.

### Cross-referencing

- Use `\cref{...}` (cleveref) for every reference.
- Do not write `eq.~(\ref{...})` or other similar variations.
- Label namespaces: `eq:`, `sec:`, `fig:`, `tab:`, `thm:`, `lem:`.

### Draft mode

Use `\wip` for incomplete content. Use `\todo{...}` and `\note{...}` for margin notes.

### Bibliography

- Cite via `\cite{...}`.
- OpenPhysics `latex.compile_latex` manages bibliography generation.
- All project literature is available in the common bib file located at `literature/references.bib`.

### Example

```latex
<OpenPhysics-generated preamble>
% End OpenPhysics-managed preamble

\begin{document}
\section{Introduction}

Text of the introduction.
%
\begin{equation}
	E = mc^2
	\label{eq:einstein}
\end{equation}
%
Key points:
%
\begin{itemize}
	\item
		First point, may span
		multiple lines at this indent.
	\item
		Second point.
\end{itemize}

\subsection{Motivation}

\begin{align}
	a &= b + c
	\label{eq:first} \\
	d &= e + f
	\label{eq:second}
\end{align}

% Start OpenPhysics-managed bib lines
<OpenPhysics-generated bib lines>
\end{document}
```