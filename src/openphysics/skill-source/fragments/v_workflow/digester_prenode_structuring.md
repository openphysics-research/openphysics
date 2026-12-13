---
# yaml-language-server: $schema=../../schemas/fragment-v-workflow.schema.json
fragment_id: v_workflow.digester_prenode_structuring
display_name: "Digester prenode structuring"
---

### Output `prenode` structuring

One `prenode` per extraction `Stage`; its contents record the `Steps` — the source's statements in order, each with its citation inline.

- `Label`: the `Stage`'s subject slugged IN_SNAKE_CASE, e.g. `HEAVY_QUARK_OPE_MATCHING_SECTION_3`.
- `Description`: one sentence of what the source establishes in this unit, readable without opening the contents.
- `Contents`: the `Steps` in source order, each opening with its citation. E.g.
```
S1) [Smirnov 2012, eq. (4.12)](Smirnov2012:smirnov.pdf:88:eq-4.12) The master integral $I_3$ evaluates to
$$
I_3 = ...
$$
valid in the source's expansion regime $\epsilon < ...$.

S2) [Smirnov 2012, eq. (4.19)](Smirnov2012:smirnov.pdf:91:eq-4.19) Substituting into the factorized form, the source obtains
$$
M = ...
$$
up to power corrections the source states it does not control.
```

- `paper_references`: every citation the `Steps` carry, using the raw link destination, e.g. `Smirnov2012:smirnov.pdf:88:eq-4.12`.
- `dependencies`: the earlier digested prenodes or graph nodes whose content this unit's statements rest on within the source's own argument.

Emission mechanics:

- Emit with `graph.store_prenode` or (preferred when several are ready) `graph.store_prenodes_batch`, at natural stopping points — after digesting a coherent unit, not mid-passage. Boundary bookkeeping never blocks reading: decide `Stage` boundaries when preparing to emit.
- A prenode you later judge mistaken or redundant, whichever round emitted it: prune with `graph.delete_prenode`. Review the target's open prenodes with `graph.get_my_prenodes`; re-emit on the text-identical label to overwrite.
