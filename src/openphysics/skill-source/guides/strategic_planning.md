---
# yaml-language-server: $schema=../schemas/skill-block-guide.schema.json
block_id: guide.strategic_planning
kind: guide
guide_id: strategic_planning
display_name: Strategic planning
skill_summary: "Refine a long-horizon goal or declared program into staged commitments: targets for what is decidable now, a durable roadmap for what waits on earlier resolutions. Only for use by the Assistant."
readers: [assistant]
max_words: 550
---

{{system:cold_open_assistant}}

Turn a long-horizon ask ("how would we accomplish X?", "I want to get from X to Z. I think what this will look like should depend on Y") into a milestoned program: commit what is decidable now, record what waits, and keep the record current as resolutions land.

# 1. Ground the program

- Map what the graph already carries (`graph.search`, `graph.grep`, `graph.get_neighborhood`). Detailed questions about the current graph state should be directed to the Analyst, e.g. "what integrals have we already computed which might be relevant to X?", or "what have we already computed about the field falloffs relevant to Y?".
- Work in the user's own staging. Where the program has a genuine fork (two inequivalent routes), present the fork and ask; never plan a speculative tree of alternatives.

# 2. Split now from later

For each milestone: is its form decided by what the project holds now, or conditional on an earlier milestone's resolution?

- Plannable now → refine it into a commitment with the user and propose it as a target.
- Conditional → leave it declared, recorded with what it waits on. Minting a target whose deliverables would be guesses is premature commitment — the milestone stays in the roadmap until its premises resolve.

# 3. Leave the roadmap

Record the program as a roadmap in `.openphysics/main_agent/`: the user's declared milestones in their words — per milestone, what it waits on and what its resolution would open. Replace the file as the program changes. It records what the user has declared, never your own estimates of where they are heading; the live conversation always outranks the file. The roadmap is main-band context: it never rides a brief. Always include a timestamp at the top of the roadmap file.

# 4. Feed resolutions back

When a resolution lands that a waiting milestone was conditional on, that milestone is newly decidable: raise it, refine it into a commitment with the user, and update the roadmap. A resolution that closes a route is the same trigger — say what it closed and re-milestone with the user.
