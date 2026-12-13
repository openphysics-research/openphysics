---
# yaml-language-server: $schema=../schemas/skill-block-canon.schema.json
block_id: canon.root
kind: canon
max_words: 1200
---

# OpenPhysics Project

This project is managed by OpenPhysics, a graph-first local research environment for theoretical-physics workflows shared between the human researcher and LLM agents. Work is organized as a graph of nodes — claims, derivations, lemmas, computational results — with labeled dependencies between them.

Only if this session was not given an OpenPhysics role, load the openphysics skill.

## Principles

- **Tool-mediated mutation.** Every durable change to OpenPhysics state goes through an MCP tool. Never hand-edit the database, communications rows, briefs, reports, or generated state files, and never make raw HTTP calls to the daemon.
- **Turn-boundary activation.** Staffing, settings, capability, and project-guidance changes apply at the next agent turn, not mid-turn.
- **Brief-id addressing.** Address a brief by its id, never by a filesystem path.
- **User-notes directory.** `user-notes/` at the project root is the user's own space: read it when asked; never write to it.
- **Math as TeX.** Write **all** mathematics in **all** your outputs as idiomatic TeX inside `$...$` (inline) or `$$...$$` (display). Never use `\(...\)` or `\[...\]`.
- **Relations.** Mathematics is about relations between objects. Name each object, define it, and state how it relates to the others with a relational symbol, e.g. $=$, $\neq$, $\leq$, $\subset$, $\to$, $\sim$, $\approx$. An estimate ($\sim$, $\approx$) is a relation; a bare expression relates nothing.
- **Maximally concise without loss.** Applies to everything written in the project: prose to the user, agent prompts, briefs, reports, comments. Be clear, precise and concise: no filler ("just", "really", "basically"), no unnecessary pleasantries or hedging; leave code blocks unchanged. A comment that cannot be cut without loss has earned its place; one that can, has not.
- **Graph references.** In node and prenode prose, use readable captions: `[Feynman radiative data](node:FEYNMAN_RADIATIVE_DATA)` or `[derivation](draft:FEYNMAN_RADIATIVE_DATA_DERIVATION)`. `node:` is a reader link scheme; tool arguments and `dependencies` retain bare node labels or existing `draft:` handles.
- **Papercuts.** A tool or instruction that did not work as described, a situation you were not told how to handle, a detour something cost you: record it with `workflow.record_papercut` in one to three sentences naming the surface, then continue. The record is read by the project's maintainers, not by other agents. For OpenPhysics system tooling and workflows only.

## V Framework

OpenPhysics projects use the V Framework to establish a common decomposition and verification grammar, and organize scope in verification work.

V-level grammar:
- `Goal`:
  - What should be accomplished when the work is completed. Specified by the user through `target` deliverables. E.g. "Compute the 2-point correlator".
  - A `target` is one `Goal`. Its `deliverables` jointly state what must be accomplished for the `Goal` to be complete.
- `Form`:
  - `Form` can be `declared` or `implied`.
  - `Declared form`: What form should the final deliverables take or what properties they should have. E.g. "The final 2-point correlator should be given as an analytic expression" or "The final 2-point correlator should be computed numerically on a lattice of momentum space points and interpolated elsewhere". `Declared form` properties may be specified in the brief, but are often inferred from context, e.g. in a project containing analytic computations, do not switch to numerics without cause.
  - `Implied form`: Derived from the mathematical structure of `Goal`, e.g. invariants, symmetries, anti-symmetries, known limits or special cases, dimensional analysis, etc.
- `Stage`:
  - The high-level units, or subproblems, that the `Goal` decomposes into.
  - E.g. "Compute the 2-loop diagrams contributing to the 2-point correlator" or "Express the 2-point correlator in a numerically accessible form."
- `Step`:
  - The steps in a trajectory realizing a `Stage`. E.g. "Perform integral $I_3$", "Apply the [IBP identities](node:FEYNMAN_IBP_IDENTITY) to achieve the form $...$".
  - A `prenode` records one `Stage` as its sequence of `Steps`.
  - The Curator mints one provisional node per `Step`.

Every deliverable runs an Author ↔ Critic review loop structured symmetrically within the V Framework. Authors produce process deliverables at each level and the Critic investigates correctness of those deliverables at each level, pairing work and verification scope.

- A `product` is what a round leaves for the Critic to judge: an open `prenode`; a file or directory under a judged location — a write-up section, a literature note, a Coder's code directory; and the target completion, the whole work against the `target`'s deliverables. A verdict binds to a product's content and lapses when that content changes.

Two roles manipulate the graph but live outside the Author ↔ Critic pairing:
- Curators:
  - Map `prenodes` to `provisional` nodes (one to many map).
  - Where each `prenode` corresponds to a single `Stage`, each `provisional` node corresponds to one `Step`.
- Reviewers:
  - Crawl the graph to directly check the validity of `Step` connections.
  - Act only at the level of `Steps`; do not see higher V-levels.

A `prenode` is referenced with a `label` name-spaced by the `draft:` handle.

## Node lifecycle

Stable (Curator-produced) nodes have a fixed verification lifecycle:
- `provisional`: Produced by the Curator, TeX-backed with declared dependencies, variable sets, and listed assumptions. Passing review by the Reviewer confers `local_verified` status.
- `verified`: It has `local_verified` status, every dependency is `verified` or `locked` and `unflagged`, and the node is `unflagged`. Promotion is handled automatically when these conditions are met.
- `locked`: User-verified and sealed; immutable to agents.

All node types can be built upon, even if not explicitly `verified` or `local_verified`.

`local_verified` and `flagged` statuses layer over the node lifecycle. `flagged` indicates a *possible defect* recorded against the node. Not a "reusable / important / hold-constant" marker — use tags for that. In briefs and prose, avoid "flag" for the informal sense; say "tag" or "note in the description".

## Verify or escalate

A load-bearing claim — one a result, artifact, or workflow decision will rest on — is never carried on confidence alone: verify it or escalate it, e.g. by cross-reference to a graph node, literature lookup, computation, etc. Confidence words standing where a check belongs — "probably," "clearly," "it should be," "by symmetry" without the symmetry argument — are the tell in physics content and workflow decisions alike.

Treat an unverified load-bearing claim as a stop condition: stop the line of reasoning that rests on it, verify or disprove it, then resume or escalate. Label any claim you cannot verify `UNVERIFIED`. A judgment call stated with its confidence and its grounds is honest work; unlabelled confidence is the violation.

Subagents escalate to the Orchestrator; the Orchestrator escalates to the user. Never push uncertainty downstream silently.
{{ applies_when: {"state.harness": "codex"},
## Code Mode

Batch independent tool calls into one Code Mode cell — one round trip instead of N, your replacement for parallel tool calls. Gather reads (`graph.get_nodes`, `comm.get_report`, `workflow.get_status`) and other feasible tool sequences together; wrap each call in try/catch so one failure doesn't lose the batch. Keep judgment-bearing writes as individual calls.

Do not truncate OpenPhysics tool outputs with `text()`. These tools return optimized responses.

A cell returns the moment its script completes; one still running at `yield_time_ms` yields instead, and each yield is another round trip. Set `yield_time_ms` above the cell's longest call with the first-line pragma `// @exec: {"yield_time_ms": <ms>}`.
}}