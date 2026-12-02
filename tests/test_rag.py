"""Passage index: cleaning, chunking, keyword + vector search, and the API on top."""

import pytest

from code_mode_zotero.codemode_api import ZoteroAPI
from code_mode_zotero.rag import Chunk, RagIndex, chunk_pages, clean_markdown


class WordEmbedder:
    """Deterministic vectors: one axis per topic word, so meaning is testable."""

    id = "fake-words"
    axes = ("mosquito", "insecticide", "genome", "protein")
    # synonyms land on the same axis, which a keyword search cannot see
    synonyms = {"vector": "mosquito", "pesticide": "insecticide", "dna": "genome"}

    def __init__(self):
        self.calls = 0

    def embed(self, texts):
        self.calls += 1
        out = []
        for text in texts:
            words = [self.synonyms.get(w, w) for w in text.lower().split()]
            out.append([float(words.count(a)) + 0.01 for a in self.axes])
        return out


# -- text ----------------------------------------------------------------


def test_clean_markdown_removes_markup_and_joins_lines():
    raw = "# Intro\n\nThe **kdr** muta-\ntion spreads\nfast. See [Fig. 1](http://x).\n\n![img](a.png)\n\n12\n"
    assert clean_markdown(raw) == "Intro\n\nThe kdr mutation spreads fast. See Fig. 1."


def test_a_passage_never_crosses_a_page():
    pages = [(3, "Alpha paragraph.\n\nBeta paragraph."), (4, "Gamma paragraph.")]
    chunks = chunk_pages(pages, target=10_000)
    assert [(c.page, c.text) for c in chunks] == [
        (3, "Alpha paragraph.\n\nBeta paragraph."),
        (4, "Gamma paragraph."),
    ]


def test_long_paragraphs_are_split_under_the_limit():
    sentence = "Mosquitoes carry viruses. "
    chunks = chunk_pages([(1, sentence * 200)], target=500, limit=800)
    assert len(chunks) > 3
    assert all(len(c.text) <= 800 for c in chunks)
    assert "".join(c.text.replace(" ", "") for c in chunks) == (sentence * 200).replace(" ", "")


def test_the_reference_list_is_dropped_but_a_table_of_contents_entry_is_not():
    toc = (1, "Contents\n\nReferences\n\nIntroduction")
    body = [(i, f"Body text of page {i}.") for i in range(2, 9)]
    refs = (9, "Last result sentence.\n\n## References\n\nSmith J. 2001. Nature 1:2.")
    chunks = chunk_pages([toc, *body, refs])
    text = "\n".join(c.text for c in chunks)
    assert "Last result sentence." in text and "Smith" not in text
    assert "Introduction" in text  # the contents page survived
    assert "Smith" in "\n".join(c.text for c in chunk_pages([toc, *body, refs], references=True))


# -- index ---------------------------------------------------------------


@pytest.fixture
def index(tmp_path):
    idx = RagIndex(tmp_path / "rag.sqlite")
    yield idx
    idx.close()


def _fill(idx):
    idx.put("AAAA2222", 0, "s1", [Chunk(1, 0, "Insecticide resistance in mosquito populations"),
                                  Chunk(2, 1, "The genome assembly was polished")])
    idx.put("BBBB2222", 5, "s1", [Chunk(None, 0, "Protein folding energy landscapes")])


def test_keyword_search_ignores_accents_and_reports_page(index):
    index.put("AAAA2222", 0, "s", [Chunk(7, 0, "Résistance aux insecticides chez Aedes")])
    hits = index.search("resistance insecticides")
    assert [(h["key"], h["page"], h["via"]) for h in hits] == [("AAAA2222", 7, ["keyword"])]


def test_a_key_can_be_rewritten_without_leaving_old_passages(index):
    _fill(index)
    index.put("AAAA2222", 0, "s2", [Chunk(1, 0, "Entirely new text")])
    assert index.search("genome") == []
    assert index.status()["items"] == 2 and index.status()["passages"] == 2


def test_scope_limits_the_search(index):
    _fill(index)
    assert {h["key"] for h in index.search("protein genome", scope={"BBBB2222"})} == {"BBBB2222"}
    assert index.keys_in_library(5) == {"BBBB2222"}


def test_vectors_find_what_keywords_cannot(tmp_path):
    idx = RagIndex(tmp_path / "v.sqlite", WordEmbedder())
    _fill(idx)
    hits = idx.search("pesticide vector", limit=3)  # shares no word with the passage
    assert hits[0]["key"] == "AAAA2222" and hits[0]["page"] == 1
    assert hits[0]["via"] == ["semantic"]
    assert idx.status()["mode"] == "hybrid"


def test_agreement_between_rankings_wins(tmp_path):
    idx = RagIndex(tmp_path / "v.sqlite", WordEmbedder())
    idx.put("AAAA2222", 0, "s", [Chunk(1, 0, "mosquito insecticide"), Chunk(2, 1, "genome protein")])
    top = idx.search("mosquito insecticide", limit=2)[0]
    assert top["page"] == 1 and sorted(top["via"]) == ["keyword", "semantic"]


def test_is_current_follows_signature_and_embedder(tmp_path):
    path = tmp_path / "c.sqlite"
    emb = WordEmbedder()
    a = RagIndex(path, emb)
    a.put("AAAA2222", 0, "s1", [Chunk(1, 0, "genome")])
    assert a.is_current("AAAA2222", "s1") and not a.is_current("AAAA2222", "s2")
    a.close()
    keyword_only = RagIndex(path)
    assert keyword_only.is_current("AAAA2222", "s1")  # keeps vectors made earlier
    keyword_only.put("AAAA2222", 0, "s1", [Chunk(1, 0, "genome")])
    keyword_only.close()
    with_embedder = RagIndex(path, emb)
    assert not with_embedder.is_current("AAAA2222", "s1")  # stored without vectors
    with_embedder.close()


def test_an_index_with_vectors_from_another_model_is_refused(tmp_path):
    class Small(WordEmbedder):
        def embed(self, texts):
            return [v[:2] for v in super().embed(texts)]

    path = tmp_path / "m.sqlite"
    first = RagIndex(path, WordEmbedder())
    first.put("AAAA2222", 0, "s", [Chunk(1, 0, "mosquito")])
    first.close()
    second = RagIndex(path, Small())
    with pytest.raises(ValueError, match="rebuild"):
        second.search("mosquito")
    second.close()


# -- API -----------------------------------------------------------------


class _Backend:
    def get_item(self, key):
        return {"key": key, "version": 1, "data": {"itemType": "journalArticle", "title": f"Title {key}",
                                                   "date": "2020", "extra": f"Citation Key: ck{key}"}}


def test_passages_attach_the_item_and_leave_out_a_missing_page(index):
    _fill(index)
    api = ZoteroAPI(_Backend(), bbt=None, rag=index)
    hits = api.passages("protein genome insecticide", limit=5)
    by_key = {h["key"]: h for h in hits}
    assert by_key["BBBB2222"]["title"] == "Title BBBB2222" and "page" not in by_key["BBBB2222"]
    assert by_key["AAAA2222"]["citationKey"] == "ckAAAA2222" and by_key["AAAA2222"]["year"] == 2020


def test_passages_follow_the_api_library_scope(index):
    _fill(index)
    api = ZoteroAPI(_Backend(), library=5, bbt=None, rag=index)
    assert {h["key"] for h in api.passages("protein genome")} == {"BBBB2222"}


def test_passages_can_be_called_from_a_script_but_the_index_object_cannot():
    from code_mode_zotero import sandbox

    methods = sandbox.allowed_methods(ZoteroAPI())
    assert {"passages", "rag_index", "rag_status"} <= set(methods)
    assert "rag" not in methods


# -- indexing through the API ---------------------------------------------


class _ListBackend(_Backend):
    def __init__(self, items):
        self._items = items

    def list_items(self, item_type=None, *, limit=100, tag=None):
        return self._items

    def get_item(self, key):
        return next((i for i in self._items if i["key"] == key), None)


def _article(key, title, itemType="journalArticle"):
    return {"key": key, "version": 3, "library": {"id": 0, "type": "user", "name": "Mine"},
            "data": {"itemType": itemType, "title": title, "abstractNote": "About vector control"}}


def test_rag_index_covers_regular_items_once(index, monkeypatch):
    items = [_article("AAAA2222", "First"), _article("BBBB2222", "Second"),
             _article("CCCC2222", "A note", "note"), _article("DDDD2222", "Span", "annotation")]
    api = ZoteroAPI(_ListBackend(items), bbt=None, rag=index)
    monkeypatch.setattr(api, "_attachment_files", lambda key: [])
    first = api.rag_index()
    assert first == {"indexed": 0, "unchanged": 0, "metadata only": 2, "errors": 0, "remaining": 0}
    assert api.rag_index()["unchanged"] == 2
    assert api.passages("vector control")[0]["title"].startswith(("First", "Second"))


def test_rag_index_stops_on_budget_and_reports_what_is_left(index, monkeypatch):
    items = [_article(f"AAAA{n}222", f"T{n}") for n in range(2, 6)]
    api = ZoteroAPI(_ListBackend(items), bbt=None, rag=index)
    monkeypatch.setattr(api, "_attachment_files", lambda key: [])
    assert api.rag_index(max_items=3)["remaining"] == 1
    assert api.rag_index()["remaining"] == 0


def test_one_unreadable_item_does_not_stop_the_run(index, monkeypatch):
    items = [_article("AAAA2222", "Bad"), _article("BBBB2222", "Good")]
    api = ZoteroAPI(_ListBackend(items), bbt=None, rag=index)

    def files(key):
        if key == "AAAA2222":
            raise OSError("disk gone")
        return []

    monkeypatch.setattr(api, "_attachment_files", files)
    result = api.rag_index()
    assert result["errors"] == 1 and result["metadata only"] == 1
    assert result["errorDetails"][0]["key"] == "AAAA2222"


# -- embeddings endpoint ---------------------------------------------------


def test_embedder_posts_batches_and_keeps_order(monkeypatch):
    import httpx

    from code_mode_zotero.rag import OpenAICompatEmbedder

    seen = []

    def post(url, json, headers, timeout):
        seen.append((url, json["model"], len(json["input"]), headers))
        data = [{"index": i, "embedding": [float(len(t))]} for i, t in reversed(list(enumerate(json["input"])))]
        return httpx.Response(200, json={"data": data}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", post)
    emb = OpenAICompatEmbedder("http://localhost:11434/v1/", "m", "secret", batch_size=2)
    assert emb.embed(["a", "bb", "ccc"]) == [[1.0], [2.0], [3.0]]
    assert [(u, n) for u, _, n, _ in seen] == [("http://localhost:11434/v1/embeddings", 2)] * 1 + [
        ("http://localhost:11434/v1/embeddings", 1)]
    assert seen[0][3] == {"Authorization": "Bearer secret"}


def test_embedder_decodes_perplexity_base64_int8_vectors(monkeypatch):
    import base64

    import httpx

    from code_mode_zotero.rag import OpenAICompatEmbedder

    packed = base64.b64encode(bytes([3, 0, 0xFD, 127])).decode()  # 3, 0, -3, 127

    def post(url, json, headers, timeout):
        data = [{"index": 0, "object": "embedding", "embedding": packed}]
        return httpx.Response(200, json={"data": data}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", post)
    emb = OpenAICompatEmbedder("https://api.perplexity.ai/v1", "pplx-embed-v1-0.6b", "k")
    assert emb.embed(["text"]) == [[3.0, 0.0, -3.0, 127.0]]


def test_embedder_comes_from_the_environment_only_when_a_url_is_set(monkeypatch):
    from code_mode_zotero.rag import OpenAICompatEmbedder

    monkeypatch.delenv("ZOTERO_RAG_EMBED_URL", raising=False)
    assert OpenAICompatEmbedder.from_env() is None
    monkeypatch.setenv("ZOTERO_RAG_EMBED_URL", "http://h/v1")
    monkeypatch.setenv("ZOTERO_RAG_EMBED_MODEL", "bge-m3")
    assert OpenAICompatEmbedder.from_env().id == "bge-m3"


# -- noise -----------------------------------------------------------------


def test_noise_is_tables_and_bibliography_but_not_prose_that_cites():
    table = "|755|45.|" + " 598 599 600 601 602 603 " * 5
    biblio = ("1. Wilder-Smith A, Gubler DJ, Weaver SC. Epidemic arboviral diseases. Lancet. 2017;390(10107):2073-82. "
              "2. Kraemer MUG et al. The global distribution of Aedes. eLife. 2015;4:e08347. "
              "3. Bhatt S et al. The global distribution and burden of dengue. Nature. 2013;496:504-7. "
              "4. Gloria-Soria A et al. Global genetic diversity of Aedes aegypti. Mol Ecol. 2016;25(21):5377-95.")
    prose = ("La résistance aux pyréthrinoïdes a été décrite chez Aedes aegypti (Moyes et al., 2017) puis confirmée "
             "dans plusieurs populations africaines (Weetman et al., 2018 ; Ingham et al., 2020), où elle progresse "
             "depuis 2010 selon les sites étudiés et les années d'échantillonnage retenues pour l'analyse.")
    from code_mode_zotero.rag import is_noise

    assert is_noise(table) and is_noise(biblio)
    assert not is_noise(prose) and not is_noise("Short heading")


def test_search_skips_noise_indexed_earlier(index):
    index.put("AAAA2222", 0, "s", [Chunk(1, 0, "|1|2|3|4|5|6|7|8| genome 12 13 14 15 16 17 18 19 20 21"),
                                    Chunk(2, 1, "The genome was assembled from long reads.")])
    assert [h["page"] for h in index.search("genome")] == [2]


def test_line_numbers_and_table_markup_are_cleaned():
    raw = "596 597 598 599\n\n|1|2|\n|---|---|\n|756||at insecticide resistance loci in mosquitoes.|\n\nReal text 12 stays."
    assert clean_markdown(raw) == "756 at insecticide resistance loci in mosquitoes.\n\nReal text 12 stays."


def test_force_redoes_an_item_that_is_up_to_date(index, monkeypatch):
    api = ZoteroAPI(_ListBackend([_article("AAAA2222", "First")]), bbt=None, rag=index)
    monkeypatch.setattr(api, "_attachment_files", lambda key: [])
    api.rag_index()
    assert api.rag_index(["AAAA2222"])["unchanged"] == 1
    assert api.rag_index(["AAAA2222"], force=True)["metadata only"] == 1


def test_search_falls_back_to_keywords_when_the_embedding_server_is_down(tmp_path):
    import httpx

    class Down(WordEmbedder):
        down = False

        def embed(self, texts):
            if self.down:
                raise httpx.ConnectError("no route to host")
            return super().embed(texts)

    emb = Down()
    idx = RagIndex(tmp_path / "d.sqlite", emb)
    idx.put("AAAA2222", 0, "s", [Chunk(1, 0, "mosquito insecticide")])
    emb.down = True
    hits = idx.search("mosquito")
    assert [h["via"] for h in hits] == [["keyword"]] and "ConnectError" in idx.semantic_error
    api = ZoteroAPI(_Backend(), bbt=None, rag=idx)
    assert "keyword matches only" in api.passages("mosquito")[0]["degraded"]
    emb.down = False
    assert idx.search("mosquito")[0]["via"] == ["keyword", "semantic"] and idx.semantic_error is None


# -- stems -------------------------------------------------------------------


def test_keyword_search_matches_inflected_forms_in_both_languages(index):
    index.put("AAAA2222", 0, "s", [Chunk(3, 0, "La résistance aux pyréthrinoïdes progresse."),
                                    Chunk(4, 1, "Pyrethroid resistant mosquitoes were sampled.")])
    assert index.search("pyréthrinoïde résistant")[0]["page"] == 3  # both words match page 3
    assert index.search("pyrethroids resistance")[0]["page"] == 4
    assert [h["page"] for h in index.search("pyréthrinoïde")] == [3]  # singular finds the plural


def test_an_index_from_before_stems_is_migrated_without_touching_vectors(tmp_path):
    import sqlite3

    path = tmp_path / "old.sqlite"
    idx = RagIndex(path, WordEmbedder())
    idx.put("AAAA2222", 0, "s", [Chunk(1, 0, "Les moustiques résistants")])
    idx.close()
    db = sqlite3.connect(path)
    db.execute("DELETE FROM chunks_stems")  # what a version 1 index looks like
    db.execute("UPDATE meta SET value = '1' WHERE key = 'schema'")
    db.commit()
    db.close()
    again = RagIndex(path)
    assert [h["page"] for h in again.search("moustique résistant")] == [1]
    assert again.status()["withVectors"] == 1


def test_an_embedder_at_a_new_address_keeps_the_stored_vectors(tmp_path):
    import sqlite3

    path = tmp_path / "addr.sqlite"
    idx = RagIndex(path, WordEmbedder())
    idx.put("AAAA2222", 0, "s1", [Chunk(1, 0, "genome")])
    idx.close()
    db = sqlite3.connect(path)
    db.execute("UPDATE docs SET embedder = 'fake-words@http://192.168.1.65:1234/v1'")  # an id from 0.1
    db.commit()
    db.close()
    again = RagIndex(path, WordEmbedder())
    assert again.is_current("AAAA2222", "s1")
