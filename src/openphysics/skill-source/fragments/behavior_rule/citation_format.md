---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.citation_format
display_name: "Cite literature by paper key and source location"
---

All references to literature in reports use this citation format:

```
<paper_key>, source/<file>:<line> [\label{...} for equations], "brief description"
```

Paper key follows the catalog hierarchy: INSPIRE texkey > arXiv id > DOI.
Render the equation number via `lit.resolve_equation` only in human-facing
content; reports keep the `\label{...}` form.
