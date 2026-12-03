"""The Claude plugin in plugin/ must launch the version this repository builds."""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugin"


def _version() -> str:
    # tomllib is 3.11+, and CI still runs 3.10.
    return re.search(r'^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text(), re.M).group(1)


def test_manifest_version_matches_the_package():
    manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())
    assert manifest["version"] == _version()


def test_launcher_is_pinned_to_the_package_version():
    server = json.loads((PLUGIN / ".mcp.json").read_text())["mcpServers"]["zotero"]
    assert server["command"] == "uvx"
    assert server["args"] == [f"code-mode-for-zotero=={_version()}"]


def test_every_user_config_reference_is_declared():
    manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())
    used = set(re.findall(r"\$\{user_config\.(\w+)\}", (PLUGIN / ".mcp.json").read_text()))
    assert used <= set(manifest["userConfig"])


def test_docs_in_the_plugin_name_the_same_version():
    for path in (PLUGIN / "README.md", PLUGIN / "skills" / "zotero-library" / "SKILL.md"):
        pins = set(re.findall(r"code-mode-for-zotero==([\d.]+)", path.read_text()))
        assert pins <= {_version()}, path
