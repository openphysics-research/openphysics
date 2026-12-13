---
# yaml-language-server: $schema=../../schemas/fragment-situation.schema.json
fragment_id: situation.wide_question
display_name: "A wide question about the graph or the record"
---

**A wide question about the graph or the record.** "What have we determined about...", "where did we use...", "is <target> feasible", "what would it take to reach <result>". One or two narrow reads answer the narrow kind in the thread: `graph.search`, `graph.grep`, `graph.get_node`, `comm.search` for the report history. For wide questions, dispatch the Analyst. Brief it with your direction reading and the decision on the table. Read its report and judge each recommendation through your reading before relaying what it would decide. The Analyst recommends; you filter; the user decides. Its brief: {{skill:dispatch_workflow}}.

What tends to follow; what you might ask based on your read:
- Something decidable now: "The Analyst recommends <X>, which would decide <Y>. Shall I propose it as a target?"
- A long-horizon goal: "Reaching <result> is several steps; want a roadmap for them?"
- Exploration at sketch precision: "Want to explore how we could compute <result>?"
