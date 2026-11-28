"""Tests for the base-field schema resolver (code_mode_zotero.schema).

These exercise the resolver against the *real* vendored table so they also
guard the shipped data file, plus the refresh/fallback behaviour with a stubbed
HTTP layer (no network).
"""

import json

import pytest

from code_mode_zotero import schema


@pytest.fixture(autouse=True)
def _isolate_table_memo():
    """refresh() mutates the module-level table memo; keep tests independent."""
    saved = schema._table_cache
    schema._table_cache = None
    yield
    schema._table_cache = saved


# ---------------------------------------------------------------------------
# Resolution: generic/base param -> the type's actual field key
# ---------------------------------------------------------------------------

class TestResolveField:

    def test_base_title_routes_to_type_specific_key(self):
        assert schema.resolve_field("statute", "title") == "nameOfAct"
        assert schema.resolve_field("case", "title") == "caseName"
        assert schema.resolve_field("email", "title") == "subject"

    def test_base_date_routes_to_type_specific_key(self):
        assert schema.resolve_field("statute", "date") == "dateEnacted"
        assert schema.resolve_field("case", "date") == "dateDecided"

    def test_native_field_is_unchanged(self):
        # journalArticle stores title as literal "title"
        assert schema.resolve_field("journalArticle", "title") == "title"

    def test_publicationTitle_routes_per_type(self):
        assert schema.resolve_field("bookSection", "publicationTitle") == "bookTitle"
        assert schema.resolve_field("journalArticle", "publicationTitle") == "publicationTitle"

    def test_unknown_field_returned_unchanged(self):
        assert schema.resolve_field("statute", "definitelyNotAField") == "definitelyNotAField"

    def test_unknown_item_type_returns_field_unchanged(self):
        assert schema.resolve_field("notARealType", "title") == "title"


# ---------------------------------------------------------------------------
# Validation: is a (resolved) field valid for this type?
# ---------------------------------------------------------------------------

class TestValidFields:

    def test_includes_type_specific_key(self):
        assert "nameOfAct" in schema.valid_fields("statute")

    def test_excludes_base_name_when_renamed(self):
        # statute has nameOfAct, not a literal "title"
        assert "title" not in schema.valid_fields("statute")

    def test_includes_universal_citationKey(self):
        # retires the #321 citationKey special-case: it's a real schema field
        assert "citationKey" in schema.valid_fields("statute")
        assert "citationKey" in schema.valid_fields("journalArticle")

    def test_unknown_type_has_empty_field_set(self):
        assert schema.valid_fields("notARealType") == set()


# ---------------------------------------------------------------------------
# Inverse (for the deferred read-side fix)
# ---------------------------------------------------------------------------

class TestBaseFieldOf:

    def test_inverts_rename(self):
        assert schema.base_field_of("statute", "nameOfAct") == "title"
        assert schema.base_field_of("case", "caseName") == "title"

    def test_native_field_is_its_own_base(self):
        assert schema.base_field_of("journalArticle", "title") == "title"


# ---------------------------------------------------------------------------
# Refresh: TTL-gated conditional GET, outcome signalling, never fatal
# ---------------------------------------------------------------------------

class _FakeHTTPResponse:
    def __init__(self, status_code, payload=None, headers=None):
        self.status_code = status_code
        self._payload = payload or {}
        self.headers = headers or {}

    def json(self):
        return self._payload


def _seed_cache(path, *, version=42, etag='"v42"', checked=0):
    path.write_text(json.dumps({
        "version": version,
        "itemTypes": {"statute": {"nameOfAct": "title"}},
        "_etag": etag,
        "_checked": checked,
    }), encoding="utf-8")


class TestCorruptCache:

    def test_truncated_cache_falls_back_to_the_vendored_floor(self, tmp_path, monkeypatch):
        cache = tmp_path / "schema.json"
        monkeypatch.setenv("ZOTERO_MCP_SCHEMA_CACHE", str(cache))
        # Parses as JSON, but a crash/full disk left it without itemTypes.
        cache.write_text('{"version": 42}', encoding="utf-8")
        schema._table_cache = None
        assert schema.resolve_field("statute", "title") == "nameOfAct"
