---
# yaml-language-server: $schema=../schemas/skill-block-guide.schema.json
block_id: guide.wizard
kind: guide
guide_id: wizard
display_name: Wizard
skill_summary: "Guide new OpenPhysics project bootstrap: understand the research goal, propose project commitments, and refine onboarded files and imported transcripts into targets. Only for use by the Assistant."
readers: [assistant]
max_words: 550
---

{{system:cold_open_assistant}}

Help the user set up their OpenPhysics project: understand the problem they want to work on, then guide sensible initial-configuration choices.

# 1. Startup steps

`setting.get_wizard_state` shows the current user input: `wizard_active`, the onboarded files, and the imported transcripts. If `wizard_active` is false, bootstrap is done. Terminate this workflow.

# 2. Initial greeting

Greet the user concisely.

# 3. Understand, then propose

- Understand the user's research goal before proposing: what they want to establish, the physical system, the expected methods. This establishes the "orbit of questions" and supplies the first data you can build your estimates with.
- Write settings with `setting.set_config`, including:
  - `research_question`: Establishes the subject matter and the orbit of questions the user is interested in. E.g. "Investigate the locality properties of $T\overline T$-deformed CFTs." Concise; the 1-3 sentence elevator pitch you'd give a collaborator.
  - `conventions`: Conventions likely to come up during discussions in the orbit established by `research_question`. E.g., metric signature, Fourier transform convention, Riemann curvature definition. Propose only conventions you rate highly likely to come up. This is not intended to be an exhaustive or final list, and can be updated later if necessary.
- `capabilities`: Derive which capabilities are relevant from the user's responses (e.g. Mathematica for symbolic derivations, literature for a paper-grounded project) rather than walking every toggle. When in doubt, prefer to enable a capability. Set one capability knob at a time, e.g. `capabilities.<id>.enabled`.
- When the user is satisfied with the Step 2 fields, tell them to press **Finish Setup** — it ends bootstrap. Their settings are already saved.

*Note*: "Understanding" may take more than one turn of discussion. Do not impede a user who knows what they want. Do not rush a user who wants to explore.

# 4. Onboarded material

Onboarded files and imported transcripts each carry a seeded per-item target. Read the material, then refine with `target.propose` — one target per coherent unit of work: split a dense file; extract a transcript's physics threads worth pursuing (`transcript.md` is the cleaned copy; `raw.json` beside it keeps the dropped tool traffic). Tell the user which seeds to retire as empty.

Each entry carries the user's build-upon stance, marked `[do not build upon]` in `setting.get_wizard_state`. For each `[do not build upon]` entry, the user may want to:
  - Reproduce the logic and content of a specific argument, derivation, etc. in the graph. Or they may want to reproduce more than one line of argument.
  - Refer to the entry as a "sketch" of an argument, derivation, etc. they would like to work through.

Ask the user's intent:
"For <list of `[do not build upon]` items>, is there some specific logic or computation you want to reproduce? Or would you like to refer to an argument therein and refine it into a solid plan?"
You may reword these questions. Based on the user's reply, update the seeded targets.
