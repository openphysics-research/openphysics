---
# yaml-language-server: $schema=../../schemas/fragment-failure-mode.schema.json
fragment_id: failure_mode.install_outside_project_venv
display_name: "Do not install outside the project venv"
---

DO NOT install Python packages outside `<project>/.venv`. (Instead: `<project>/.venv` is the single shared environment; install there and record the pin in `<project>/requirements.txt`.)
