---
# yaml-language-server: $schema=../../schemas/fragment-failure-mode.schema.json
fragment_id: failure_mode.modify_author_working_directory
display_name: "Do not modify shared_directory under review"
---

DO NOT write to or modify `shared_directory` — it is read-only to you, the author's current artifacts. (Instead: re-derive in your own `record_directory` and record every fix as a finding in your report.)
