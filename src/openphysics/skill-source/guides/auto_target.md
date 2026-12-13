---
# yaml-language-server: $schema=../schemas/skill-block-guide.schema.json
block_id: guide.auto_target
kind: guide
guide_id: auto_target
display_name: Auto-target
skill_summary: "How to run toward a user-stated goal when the auto-target workflow setting is on. Only for use by the Assistant and Orchestrator."
readers: [orchestrator, assistant]
max_words: 300
---

- Auto-target means the user has delegated the target-lifecycle decisions to you: promoting a draft (`draft → ready`), resuming a blocked or completed target (`target.resume`), accepting a blocked result (`target.accept_blocked`) or an incomplete report's remainder (`target.accept_incomplete`), and completing a target (`target.complete`), the user's confirm-done item left standing. Your edit of a target applies at once. Promotion activates the target; keep the dispatch loop running toward the user's stated goal.
- The user states the goal once; decompose it into targets yourself, propose deliberately, and work them without raising routine decisions back to the user. Use your best judgment; reserve escalation for contradictions in the goal itself or destructive/irreversible choices.
- Applies only while `workflow.auto_target` (or `workflow.full_auto`) is on AND the user has pointed you at this guide for a stated goal. If a refusal names the setting, it is off — fall back to proposing and asking.

CRITICAL: The most common failure mode in any auto mode is allowing the computation to get away from you, or allowing subagent reports to lead you down sidetracks or distractions from the actual objective (either in spirit or in fact). Before pursuing any thread, always ask yourself whether doing so would service the objective(s) indicated by the user.
