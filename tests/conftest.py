import os
import sys
from pathlib import Path

import pytest

# Always test the source tree next to these tests, not another installed copy.
_SRC = Path(__file__).resolve().parents[1] / "src"
if _SRC.is_dir():
    sys.path.insert(0, str(_SRC))
    for _name in [n for n in sys.modules if n == "code_mode_zotero" or n.startswith("code_mode_zotero.")]:
        del sys.modules[_name]

skip_on_ci = pytest.mark.skipif(
    os.environ.get("CI") == "true", reason="tmp_path fixture unreliable on GitHub Actions"
)
skip_on_windows = pytest.mark.skipif(
    sys.platform == "win32",
    reason="fixture hardcodes POSIX paths; the behaviour under test is not platform-specific",
)


def extracted_doc(text, *, page_count=1, source="pdf", truncated=False):
    """An ExtractedDoc for stubbing the parser seam in attachment tests."""
    from code_mode_zotero.extract import ExtractedDoc

    return ExtractedDoc(
        text=text, pages=(text,), page_numbers=(0,), page_count=page_count,
        source=source, truncated=truncated,
    )


@pytest.fixture(autouse=True)
def _keep_the_developers_machine_out(monkeypatch, tmp_path):
    """No test reads the real Zotero database, index or caches.

    Tests that need a database or an index point at one in tmp_path.
    """
    for var in ("ZOTERO_DB_PATH", "ZOTERO_BBT_DB", "ZOTERO_RAG_DB", "ZOTERO_RAG_EMBED_URL",
                "ZOTERO_RAG_EMBED_MODEL", "ZOTERO_RAG_EMBED_KEY", "ZOTERO_MCP_LIBRARY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("ZOTERO_RAG_DB", str(tmp_path / "rag.sqlite"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    if not os.environ.get("ZOTERO_BACKEND"):
        monkeypatch.setenv("ZOTERO_BACKEND", "sqlite")
