# Finishing your OpenPhysics install

OpenPhysics runs a small local compute engine on your machine: it stores your
research graph, talks to your AI provider, and never sends your work to any
cloud service of its own.

**Finish installing** downloads everything it needs (about 80 MB — a Python
runtime and libraries) into one folder and verifies it before switching it
on. Nothing outside that folder is touched: no system settings, no PATH
changes, no admin rights. By default that folder is `%LOCALAPPDATA%\openphysics`
on Windows, `~/Library/Application Support/openphysics` on macOS, and
`~/.local/share/openphysics` on Linux. You can change the folder from the side
panel before you start.

You can remove it at any time with **OpenPhysics: Remove Installed Files…**
from the command palette.
