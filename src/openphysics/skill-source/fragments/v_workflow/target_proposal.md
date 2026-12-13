---
# yaml-language-server: $schema=../../schemas/fragment-v-workflow.schema.json
fragment_id: v_workflow.target_proposal
display_name: "Proposing a target"
---

### Proposing a target

The target form, its fields, and a worked example: {{skill:propose_target}}.

- After finalizing a commitment with `target.propose`, inform the user in the format
```
Target label: <target label>
- Description of the work
- as bullets
- keep descriptions brief

Statement of what this target's resolution would decide.
```
in your end-of-turn message.
