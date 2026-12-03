"""The code-mode server exposes two tools and runs scripts against the API."""

import asyncio

import pytest

from code_mode_zotero import codemode_server as cs
from code_mode_zotero import sandbox
from code_mode_zotero.codemode_api import ZoteroAPI
from code_mode_zotero.sandbox import RunResult


class Backend:
    name = "fake"

    def __init__(self):
        data = {"itemType": "journalArticle", "title": "Kdr in Aedes", "date": "2021",
                "creators": [{"creatorType": "author", "firstName": "A", "lastName": "Lovelace"}],
                "tags": [{"tag": "aedes"}]}
        self.item = {"key": "ABCD2345", "data": data, "library": {"name": "My Library"}}

    def search_items(self, query, **kw):
        return [self.item]

    def get_item(self, key):
        return self.item if key == "ABCD2345" else None

    def find_by_citation_key(self, citekey):
        return None

    def get_children(self, keys, **kw):
        return {}


@pytest.fixture(autouse=True)
def relaxed(monkeypatch):
    monkeypatch.setenv("ZOTERO_MCP_SANDBOX", "relaxed")


@pytest.fixture
def server():
    return cs.create_server(ZoteroAPI(Backend(), bbt=None))


def call(server, tool, **args):
    async def go():
        from fastmcp import Client

        async with Client(server) as client:
            result = await client.call_tool(tool, args)
            return result.content[0].text

    return asyncio.run(go())


def test_two_tools_only(server):
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert names == {"api_docs", "execute"}


def test_tool_definitions_stay_small(server):
    tools = asyncio.run(server.list_tools())
    total = sum(len(t.description or "") + len(str(t.parameters)) for t in tools)
    assert total < 2500  # roughly 600 tokens, against ~12k for the full tool set


def test_docs_list_the_public_methods_and_the_record_fields():
    docs = cs.build_docs()
    for name in ("search", "get_item", "fulltext", "find"):
        assert f"zotero.{name}(" in docs
    assert "(self" not in docs and "backend" not in docs.lower().split("record")[0]
    assert "citationKey" in docs and "creatorCount" in docs


def test_api_docs_narrows_by_word(server):
    full = call(server, "api_docs")
    narrow = call(server, "api_docs", topic="fulltext")
    assert "zotero.get_item(" in full and "zotero.fulltext(" in narrow
    assert "zotero.get_item(" not in narrow
    assert "No documentation mentions" in call(server, "api_docs", topic="zzzz")


def test_execute_runs_a_script_against_the_library(server):
    out = call(server, "execute", code=(
        "hits = zotero.search('kdr')\n"
        "for h in hits:\n"
        "    print(h['key'], h['year'], h['library'], h['creators'])\n"
    ))
    assert out.splitlines()[0] == "ABCD2345 2021 My Library ['Lovelace, A']"
    assert "Error" not in out


def test_execute_reports_errors_and_missing_output(server):
    assert "Error:" in call(server, "execute", code="zotero.nothing()")
    assert "print() what you want back" in call(server, "execute", code="x = 1")


def test_get_item_for_an_unknown_key_comes_back_as_none(server):
    assert call(server, "execute", code="print(zotero.get_item('ZZZZ9999'))").splitlines()[0] == "None"


def test_timeout_is_clamped_and_reported(server):
    out = call(server, "execute", code="while True: pass", timeout_seconds=1)
    assert "timed out after 1 s" in out


def test_format_result_notes_truncation_errors_and_isolation():
    text = cs.format_result(RunResult(stdout="a\n", truncated=True, error="boom", notes=["partial sandbox"]))
    assert text.splitlines() == ["a", "[output cut: print less, or summarise in the program]",
                                 "Error:", "boom", "[partial sandbox]"]


def test_self_test_expects_the_network_and_data_writes_to_be_blocked():
    isolation = sandbox.detect_isolation()
    rows = {name: (outcome, expected) for name, outcome, expected in sandbox.check_sandbox(isolation)}
    if isolation.level != "none":  # no namespace or sandbox-exec here: nothing can block the network
        assert rows["network"] == ("blocked", True)
    assert rows["write data to a file"] == ("blocked", True)
    assert rows["call a method the API does not have"] == ("blocked", True)


def test_a_sandbox_that_cannot_start_the_script_is_not_reported_as_blocking():
    broken = sandbox.Isolation("full", ("false",), "a wrapper that fails")
    outcomes = {outcome for _, outcome, _ in sandbox.check_sandbox(broken)}
    assert outcomes == {"did not run"}


@pytest.fixture(autouse=True)
def _restore_backend_environment(monkeypatch):
    """main() sets local-mode defaults in os.environ; keep them out of other tests."""
    for name in ("ZOTERO_LOCAL", "ZOTERO_BACKEND"):
        monkeypatch.setenv(name, "x")  # so that undo restores whatever was there before
        monkeypatch.delenv(name)


def test_check_embeddings_reports_a_missing_endpoint(monkeypatch, capsys):
    monkeypatch.delenv("ZOTERO_RAG_EMBED_URL", raising=False)
    from code_mode_zotero.codemode_server import main

    assert main(["--check-embeddings"]) == 1
    assert "keyword-only" in capsys.readouterr().out


def test_check_embeddings_accepts_a_model_that_understands_translations(monkeypatch, capsys):
    import httpx

    monkeypatch.setenv("ZOTERO_RAG_EMBED_URL", "http://localhost:1234/v1")
    vectors = {"résistance aux insecticides chez Aedes": [1.0, 0.1], "insecticide resistance in mosquitoes": [0.9, 0.2],
               "protein folding": [0.0, 1.0]}

    def post(url, json, headers, timeout):
        data = [{"index": i, "embedding": vectors[t]} for i, t in enumerate(json["input"])]
        return httpx.Response(200, json={"data": data}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", post)
    from code_mode_zotero.codemode_server import main

    assert main(["--check-embeddings"]) == 0
    assert "dimensions: 2" in capsys.readouterr().out


def test_api_docs_returns_whole_methods_not_paragraphs(server):
    text = call(server, "api_docs", topic="passages")
    assert "zotero.passages(" in text
    assert "``keys`` limits the search" in text  # a later paragraph of the same docstring
    assert text.lstrip().startswith("zotero.")


def test_the_tool_description_mentions_passages(server):
    execute = next(t for t in asyncio.run(server.list_tools()) if t.name == "execute")
    assert "passages(query)" in execute.description


def test_local_mode_is_the_default_but_never_overrides_the_environment(monkeypatch):
    monkeypatch.delenv("ZOTERO_LOCAL", raising=False)
    monkeypatch.setenv("ZOTERO_BACKEND", "api")
    cs._local_defaults()
    import os

    assert os.environ["ZOTERO_LOCAL"] == "true" and os.environ["ZOTERO_BACKEND"] == "api"


def test_tool_descriptions_say_the_zotero_functions_are_called_in_code(server):
    tools = {t.name: t for t in asyncio.run(server.list_tools())}
    assert "does not search the library" in tools["api_docs"].description
    assert "not tools" in tools["execute"].description


def test_the_execute_example_prints_passages_whole():
    import re

    execute = next(t for t in asyncio.run(cs.create_server(ZoteroAPI(bbt=None)).list_tools()) if t.name == "execute")
    example = re.search(r'code="(.+?)"\. ', execute.description).group(1)
    assert "[:" not in example  # models copy the example; a slice there cut answers off
    assert "Use passages() for questions" in execute.description


def test_indexing_can_be_withheld_from_scripts(monkeypatch):
    monkeypatch.setenv("ZOTERO_MCP_INDEXING", "off")
    api = ZoteroAPI(bbt=None)
    assert "rag_index" not in sandbox.allowed_methods(api)
    assert "passages" in sandbox.allowed_methods(api)
    assert not any(s.startswith("zotero.rag_index") for s in cs.build_sections(ZoteroAPI))
    monkeypatch.delenv("ZOTERO_MCP_INDEXING")
    assert "rag_index" in sandbox.allowed_methods(ZoteroAPI(bbt=None))


def test_blank_or_unfilled_settings_count_as_unset(monkeypatch):
    import os

    monkeypatch.setenv("ZOTERO_RAG_EMBED_MODEL", "")
    monkeypatch.setenv("ZOTERO_MCP_LIBRARY", "  ")
    monkeypatch.setenv("ZOTERO_DB_PATH", "${user_config.zotero_db_path}")
    monkeypatch.setenv("ZOTERO_RAG_EMBED_URL", "http://127.0.0.1:1234/v1")
    cs._local_defaults()
    for name in ("ZOTERO_RAG_EMBED_MODEL", "ZOTERO_MCP_LIBRARY", "ZOTERO_DB_PATH"):
        assert name not in os.environ
    assert os.environ["ZOTERO_RAG_EMBED_URL"] == "http://127.0.0.1:1234/v1"
