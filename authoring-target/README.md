OpenPhysics authoring fixture target
================================

A minimal OpenPhysics project used by the Workshop when the OpenPhysics VSCode
extension is running in authoring mode (i.e. the workspace is the OpenPhysics
source repo itself). The Workshop renders rendered-bundle previews, diffs,
and reference views against this fixture rather than the developer's
arbitrary project, so authoring-mode previews are deterministic and don't
depend on whatever project the developer last opened.

This directory is committed deliberately empty (only `.openphysics/` exists);
the daemon initializes the rest on first request via `initialize_project`.

Workshop endpoints take a `project_root` query parameter. When the extension
is in authoring mode, `SkillWorkshopPanel` passes the absolute path to this
directory as the `project_root` so the daemon serves Workshop responses from
this scope.
