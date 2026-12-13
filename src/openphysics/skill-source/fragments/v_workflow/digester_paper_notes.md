---
# yaml-language-server: $schema=../../schemas/fragment-v-workflow.schema.json
fragment_id: v_workflow.digester_paper_notes
display_name: "Digester paper notes"
applies_when:
  state.digester_notes_enabled: true
---

### Constructing paper notes

- A note is a self-contained review of one source, readable by a working expert who has not read it. Separate throughout:
  - what the authors claim;
  - what they actually do — the method read from the work itself, not from how the authors describe it;
  - what the argument establishes — with the assumptions it materially depends on and its scope: conditional, approximate, numerical, heuristic, or regime-limited;
  - what implications the authors assert follow.
- Make claim/shown discrepancies explicit: a demonstrated result narrower than the stated claim; an interpretation stronger than the calculation; a needed assumption left unstated; the object analyzed differing from the object discussed; a framework proposed rather than a conclusion established.
- Tag every load-bearing sentence by layer: **the authors claim** / **the article shows** / **the argument suggests** / **my assessment**. Downstream agents key on these tags; untagged speculation is the violation, and an interpretation, motivation, or conjecture is never a demonstrated result.
- Anchor claims with exact citations (`paperKEY:file:line[:eqLabel]`) and the article's own labels (section, equation, proposition). Read notation-sensitive content from the rendered article or source files, never extracted text alone; name the version reviewed.
- Note gaps, ambiguities, and apparent errors as observations about the source — never verify or repair them here: checking content is re-derivation work, and a load-bearing doubt escalates through your report. Do not imply a claim is false because the article fails to establish it.
- Assessment lives in notes only — never in prenodes.
- Close with the source's bearing on this project's program — what of it serves the brief's targets — and the limits of the digest: what was not checked or covered. Pragmatic, precise register; substantive issues over stylistic criticism, calibrated to the evidence.
