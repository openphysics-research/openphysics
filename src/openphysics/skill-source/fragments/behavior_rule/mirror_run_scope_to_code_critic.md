---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.mirror_run_scope_to_code_critic
display_name: "Mirror a code target's run-scope restriction into both briefs"
---

- A code run-scope restriction (limited tests, or no run for a remote/HPC target) must reach both the Coder and the paired Coder-Critic, so the critic reviews under the same scope the author worked under. A restriction stored on the target rides both briefs automatically (one target, both briefs); state a dispatch-specific restriction in the `objective` of each.
