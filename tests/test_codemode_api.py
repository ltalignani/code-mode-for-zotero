"""The code-mode read API returns small plain records and clamps its inputs."""

import sys

import pytest

from code_mode_zotero.codemode_api import MAX_LIMIT, ZoteroAPI, compact_item


def _item(key="ABCD2345", **data):
    base = {
        "itemType": "journalArticle",
        "title": "Kdr mutations in Aedes aegypti",
        "creators": [
            {"creatorType": "author", "firstName": "Ada", "lastName": "Lovelace"},
            {"creatorType": "author", "name": "WHO Group"},
            {"creatorType": "translator", "firstName": "T", "lastName": "Ranslator"},
        ],
        "date": "2021-03-04",
        "DOI": "10.1000/xyz",
        "publicationTitle": "Parasites & Vectors",
        "tags": [{"tag": "aedes"}, {"tag": "kdr"}],
        "collections": ["COLL0001"],
        "abstractNote": "Long abstract.",
        "extra": "Citation Key: lovelace2021kdr",
    }
    base.update(data)
    return {"key": key, "version": 1, "data": base}


class FakeBackend:
    name = "fake"

    def __init__(self, items=(), children=None):
        self.items = {i["key"]: i for i in items}
        self.children = children or {}
        self.search_kwargs = None

    def search_items(self, query, **kw):
        self.search_kwargs = {"query": query, **kw}
        return list(self.items.values())

    def get_item(self, key):
        return self.items.get(key)

    def find_by_citation_key(self, citekey):
        for item in self.items.values():
            if f"Citation Key: {citekey}" in item["data"].get("extra", ""):
                return item
        return None

    def get_children(self, keys, *, item_type=None):
        return {k: self.children.get(k, []) for k in keys}


def test_summary_record_is_small_and_flat():
    rec = compact_item(_item())
    assert rec == {
        "key": "ABCD2345",
        "itemType": "journalArticle",
        "title": "Kdr mutations in Aedes aegypti",
        "creators": ["Lovelace, Ada", "WHO Group"],  # translator dropped
        "year": 2021,
        "doi": "10.1000/xyz",
        "venue": "Parasites & Vectors",
        "tags": ["aedes", "kdr"],
        "collections": ["COLL0001"],
        "citationKey": "lovelace2021kdr",
    }
    assert "abstractNote" not in rec


def test_long_author_lists_are_truncated_in_summary_but_not_in_full():
    many = [{"creatorType": "author", "firstName": "A", "lastName": f"N{i}"} for i in range(72)]
    rec = compact_item(_item(creators=many))
    assert len(rec["creators"]) == 10 and rec["creatorCount"] == 72
    full = compact_item(_item(creators=many), detail="full")
    assert len(full["creators"]) == 72 and "creatorCount" not in full
    assert "creatorCount" not in compact_item(_item())


def test_full_detail_adds_abstract_and_empty_fields_are_omitted():
    rec = compact_item(_item(url="", tags=[]), detail="full")
    assert rec["abstractNote"] == "Long abstract."
    assert "url" not in rec and "tags" not in rec


def test_year_prefers_parsed_date_then_falls_back_to_text():
    item = _item(date="spring 1999")
    item["meta"] = {"parsedDate": "2001-05-01"}
    assert compact_item(item)["year"] == 2001
    assert compact_item(_item(date="spring 1999"))["year"] == 1999
    assert "year" not in compact_item(_item(date="n.d."))


def test_search_passes_filters_through_and_compacts():
    backend = FakeBackend([_item()])
    out = ZoteroAPI(backend).search(
        "kdr", mode="everything", tags=["aedes"], collection="CQLL2222", limit=5
    )
    assert out[0]["title"].startswith("Kdr")
    assert backend.search_kwargs["qmode"] == "everything"
    assert backend.search_kwargs["tag"] == ["aedes"]
    assert backend.search_kwargs["collection_keys"] == ["CQLL2222"]
    assert backend.search_kwargs["limit"] == 5


@pytest.mark.parametrize("asked, expected", [(0, 1), (-3, 1), (50, 50), (10_000, MAX_LIMIT)])
def test_limit_is_clamped(asked, expected):
    backend = FakeBackend([_item()])
    ZoteroAPI(backend).search("x", limit=asked)
    assert backend.search_kwargs["limit"] == expected


def test_get_item_resolves_zotero_key_and_citation_key():
    api = ZoteroAPI(FakeBackend([_item()]))
    assert api.get_item("ABCD2345")["key"] == "ABCD2345"
    assert api.get_item("lovelace2021kdr")["key"] == "ABCD2345"
    assert api.get_item("ZZZZ9999") is None
    assert api.get_item("nosuchcitekey") is None
    assert api.get_item("  ") is None


def test_full_detail_lists_attachments_and_counts_notes():
    children = {
        "ABCD2345": [
            {"key": "ATT00001", "data": {"itemType": "attachment", "title": "PDF",
                                         "contentType": "application/pdf", "filename": "a.pdf",
                                         "linkMode": "imported_file"}},
            {"key": "NOTE0001", "data": {"itemType": "note"}},
        ]
    }
    rec = ZoteroAPI(FakeBackend([_item()], children)).get_item("ABCD2345", detail="full")
    assert rec["attachments"] == [
        {"key": "ATT00001", "itemType": "attachment", "title": "PDF",
         "contentType": "application/pdf", "filename": "a.pdf", "linkMode": "imported_file"}
    ]
    assert rec["noteCount"] == 1
    assert "attachments" not in ZoteroAPI(FakeBackend([_item()], children)).get_item("ABCD2345")


def test_module_does_not_pull_in_the_tool_layer():
    import subprocess

    code = (
        "import sys, code_mode_zotero.codemode_api;"
        "bad=[m for m in sys.modules if m.startswith('code_mode_zotero.tools') "
        "or m in ('code_mode_zotero.semantic_search','code_mode_zotero.chroma_client')];"
        "sys.exit(1 if bad else 0)"
    )
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0


# -- Better BibTeX keys and library scope -------------------------------------


class FakeBBT:
    def __init__(self, mapping):
        self.mapping = mapping

    def citekeys_for(self, keys):
        return {k: self.mapping[k] for k in keys if k in self.mapping}

    def item_keys_for(self, citekey):
        return [k for k, v in self.mapping.items() if v == citekey]


def _plain(key, **kw):
    item = _item(key=key, extra="", **kw)
    return item


def test_search_fills_missing_citation_keys_from_better_bibtex():
    backend = FakeBackend([_plain("AAAA1111"), _plain("BBBB2222")])
    out = ZoteroAPI(backend, bbt=FakeBBT({"AAAA1111": "smith2020"})).search("x")
    assert {r["key"]: r.get("citationKey") for r in out} == {"AAAA1111": "smith2020", "BBBB2222": None}


def test_a_key_zotero_already_stores_is_not_overwritten():
    backend = FakeBackend([_item()])  # extra carries "Citation Key: lovelace2021kdr"
    out = ZoteroAPI(backend, bbt=FakeBBT({"ABCD2345": "other"})).search("x")
    assert out[0]["citationKey"] == "lovelace2021kdr"


def test_get_item_resolves_a_better_bibtex_key():
    backend = FakeBackend([_plain("AAAA1111")])
    api = ZoteroAPI(backend, bbt=FakeBBT({"AAAA1111": "smith2020"}))
    rec = api.get_item("smith2020")
    assert rec["key"] == "AAAA1111" and rec["citationKey"] == "smith2020"
    assert api.get_item("unknown2020") is None


def test_a_shared_key_resolves_to_the_first_library_that_has_the_item():
    backend = FakeBackend([_plain("BBBB2222")])  # AAAA1111 is not reachable
    api = ZoteroAPI(backend, bbt=FakeBBT({"AAAA1111": "dup", "BBBB2222": "dup"}))
    assert api.get_item("dup")["key"] == "BBBB2222"


def test_no_better_bibtex_leaves_records_alone():
    out = ZoteroAPI(FakeBackend([_plain("AAAA1111")]), bbt=None).search("x")
    assert "citationKey" not in out[0]


def test_records_name_their_library():
    item = _item()
    item["library"] = {"id": 5927466, "type": "group", "name": "CommTiVi"}
    assert compact_item(item)["library"] == "CommTiVi"
    assert "library" not in compact_item(_item())


@pytest.mark.parametrize("scope", [None, 0, 5927466])
def test_library_scope_reaches_the_sqlite_backend(monkeypatch, scope):
    from code_mode_zotero import library as lib

    monkeypatch.setattr(lib, "_sqlite_reader", lambda: object())
    api = ZoteroAPI(library=scope, bbt=None)
    assert api.backend._group_id == scope


def test_without_a_local_database_the_error_says_how_to_fix_it(monkeypatch):
    from code_mode_zotero import library as lib

    monkeypatch.setattr(lib, "_sqlite_reader", lambda: None)
    with pytest.raises(RuntimeError, match="ZOTERO_DB_PATH"):
        _ = ZoteroAPI(bbt=None).backend


# -- full text ----------------------------------------------------------------


@pytest.fixture
def pdf_api(tmp_path, monkeypatch):
    """An API whose one item has a real three-page PDF, written with reportlab."""
    canvas_mod = pytest.importorskip("reportlab.pdfgen.canvas")
    pdf = tmp_path / "paper.pdf"
    texts = [
        "Introduction\n\nKdr mutations were surveyed in Aedes aegypti.\n\nWe sampled 40 sites.",
        "Methods\n\nGenotyping used a TaqMan assay on 1,200 mosquitoes.\n\nÉtude de terrain at night.",
        "Results\n\nThe F1534C allele was common in the study area.",
    ]
    doc = canvas_mod.Canvas(str(pdf))
    for text in texts:
        y = 780
        for line in text.split("\n"):
            if line:
                doc.drawString(60, y, line)
            y -= 28  # a blank line leaves a gap the extractor reads as a paragraph break
        doc.showPage()
    doc.save()

    api = ZoteroAPI(FakeBackend([_plain("AAAA2222")]), bbt=None)
    files = [{"key": "ATT00001", "path": pdf, "contentType": "application/pdf"}]
    monkeypatch.setattr(api, "_attachment_files", lambda key: files if key == "AAAA2222" else [])
    return api


def test_fulltext_returns_every_page_with_one_based_numbers(pdf_api):
    out = pdf_api.fulltext("AAAA2222")
    assert out["pageCount"] == 3 and out["source"] == "pdf"
    assert [p["page"] for p in out["pages"]] == [1, 2, 3]
    assert "Kdr mutations" in out["pages"][0]["text"]
    assert out["attachment"] == {"key": "ATT00001", "filename": "paper.pdf",
                                 "contentType": "application/pdf"}


def test_fulltext_page_range_is_inclusive_and_open_ended_ranges_work(pdf_api):
    assert [p["page"] for p in pdf_api.fulltext("AAAA2222", first=2, last=3)["pages"]] == [2, 3]
    assert [p["page"] for p in pdf_api.fulltext("AAAA2222", first=3)["pages"]] == [3]
    assert [p["page"] for p in pdf_api.fulltext("AAAA2222", first=2, last=2)["pages"]] == [2]
    with pytest.raises(ValueError):
        pdf_api.fulltext("AAAA2222", first=0)
    with pytest.raises(ValueError):
        pdf_api.fulltext("AAAA2222", first=3, last=2)


def test_find_cites_page_and_paragraph_and_ignores_case_and_accents(pdf_api):
    hit = pdf_api.find("AAAA2222", "ETUDE terrain")
    assert [(m["page"], "tude" in m["text"]) for m in hit["matches"]] == [(2, True)]
    both = pdf_api.find("AAAA2222", "kdr aedes")["matches"]
    assert [m["page"] for m in both] == [1]
    assert pdf_api.find("AAAA2222", "absent word")["matches"] == []


def test_find_stops_at_the_limit_and_says_so(pdf_api):
    out = pdf_api.find("AAAA2222", "the", limit=1)
    assert len(out["matches"]) == 1 and out["truncated"] is True


def test_unknown_item_and_item_without_a_file(pdf_api):
    assert pdf_api.fulltext("ZZZZ9999") is None
    assert pdf_api.find("ZZZZ9999", "x") is None
    other = ZoteroAPI(FakeBackend([_plain("BBBB2222")]), bbt=None)
    other._attachment_files = lambda key: []
    assert other.fulltext("BBBB2222") == {"key": "BBBB2222",
                                          "error": "no readable attachment on this computer"}


def test_a_named_attachment_is_chosen_and_an_unknown_one_reads_nothing(pdf_api):
    assert pdf_api.fulltext("AAAA2222", attachment="ATT00001")["pageCount"] == 3
    assert "error" in pdf_api.fulltext("AAAA2222", attachment="NOPE0000")


def test_an_empty_query_is_refused(pdf_api):
    with pytest.raises(ValueError):
        pdf_api.find("AAAA2222", "   ")


def test_an_item_in_the_trash_is_marked_when_asked_for_by_key():
    from code_mode_zotero.codemode_api import compact_item

    item = {"key": "AAAA2222", "data": {"itemType": "journalArticle", "title": "Gone", "deleted": 1}}
    assert compact_item(item)["inTrash"] is True
    assert "inTrash" not in compact_item({"key": "BBBB2222", "data": {"itemType": "book", "title": "Here"}})


class _CollectionBackend(FakeBackend):
    def list_collections(self, include_trashed=False):
        return [{"key": "COLL2222", "data": {"key": "COLL2222", "name": "Mosquitoes", "parentCollection": False}},
                {"key": "COLL3333", "data": {"key": "COLL3333", "name": "Aedes", "parentCollection": "COLL2222"}}]


def test_collections_have_paths_and_search_takes_a_name():
    backend = _CollectionBackend([_plain("AAAA2222")])
    api = ZoteroAPI(backend, bbt=None)
    assert [c["path"] for c in api.collections()] == ["Mosquitoes", "Mosquitoes/Aedes"]
    assert api._collection_key("aedes") == "COLL3333"
    assert api._collection_key("COLL2222") == "COLL2222"
    with pytest.raises(ValueError, match="collections: Mosquitoes, Mosquitoes/Aedes"):
        api._collection_key("Culex")
