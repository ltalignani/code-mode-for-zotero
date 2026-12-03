# 5. The Claude plugin lives in this repository and launches the PyPI package

Date: 2026-12-03 · Status: accepted

**Context.** Anthropic's plugin directory installs only the plugin folder and does not accept compiled files or bundles, so the server and its binary dependencies (pdf-inspector, numpy) cannot ship inside the plugin. The directory follows a branch or tag of a GitHub repository.

**Decision.** Keep the plugin in `plugin/` of this repository, with `.claude-plugin/marketplace.json` at the root so it can be installed before it is listed. Its `.mcp.json` runs `uvx code-mode-for-zotero==X.Y.Z`, pinned to the exact version of the package released from the same commit; a test fails when the two differ. Settings come from `userConfig`, passed to the server as environment variables, and the server treats an empty or unfilled value as unset.

**Consequences.** Every release bumps `pyproject.toml`, `plugin.json` and the pin together. Users need uv installed, and the first start downloads the package from PyPI. A pinned launcher is always held for a human reviewer, as the directory's checklist says.
