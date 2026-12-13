---
# yaml-language-server: $schema=../../schemas/fragment-deliverable-kind.schema.json
fragment_id: deliverable_kind.digester_prenodes
display_name: "Digester prenodes"
---

One `prenode` per extraction `Stage`: a coherent unit of what the source states — a derivation it presents, a result with its stated scope, limitations, assumptions, etc. `Steps` record the source's statements in order, each carrying its exact citation (`paperKEY:file:line[:eqLabel]`) with the source's qualifications preserved. Extraction, not verification. Obvious errors or incorrect statements should be escalated rather than propagated mechanically. Where the source conventions differ from established project conventions, record the verbatim result of the source, then also convert conventions and state the result within the project's conventions.
