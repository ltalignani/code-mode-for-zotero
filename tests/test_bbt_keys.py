"""Better BibTeX keys are read from its database, read-only and cached."""

import os
import sqlite3
import time

import pytest

from code_mode_zotero.bbt_keys import BetterBibTexKeys


def _make_db(path, rows):
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE citationkey (itemID INTEGER, itemKey TEXT, libraryID INTEGER,"
        " citationKey TEXT, pinned INTEGER, lastPinned TEXT)"
    )
    con.executemany(
        "INSERT INTO citationkey (itemID, itemKey, libraryID, citationKey, pinned) VALUES (?,?,?,?,0)",
        [(i, k, lib, ck) for i, (k, lib, ck) in enumerate(rows)],
    )
    con.commit()
    con.close()


@pytest.fixture
def keys(tmp_path):
    db = tmp_path / "better-bibtex.sqlite"
    _make_db(db, [("AAAA1111", 1, "smith2020"), ("BBBB2222", 2, "smith2020"), ("CCCC3333", 1, "doe2019")])
    return BetterBibTexKeys(db)


def test_lookup_both_ways(keys):
    assert keys.citekeys_for(["AAAA1111", "ZZZZ9999", "CCCC3333"]) == {
        "AAAA1111": "smith2020",
        "CCCC3333": "doe2019",
    }
    assert keys.item_keys_for("doe2019") == ["CCCC3333"]
    assert keys.item_keys_for("nope") == []


def test_a_key_shared_by_two_libraries_lists_the_personal_one_first(keys):
    assert keys.item_keys_for("smith2020") == ["AAAA1111", "BBBB2222"]


def test_file_is_reread_when_it_changes(tmp_path):
    db = tmp_path / "better-bibtex.sqlite"
    _make_db(db, [("AAAA1111", 1, "old2020")])
    k = BetterBibTexKeys(db)
    assert k.item_keys_for("old2020") == ["AAAA1111"]
    con = sqlite3.connect(db)
    con.execute("UPDATE citationkey SET citationKey='new2020' WHERE itemKey='AAAA1111'")
    con.commit()
    con.close()
    later = time.time() + 5
    os.utime(db, (later, later))
    assert k.item_keys_for("old2020") == []
    assert k.item_keys_for("new2020") == ["AAAA1111"]


def test_missing_file_and_missing_table_give_no_keys(tmp_path):
    assert BetterBibTexKeys(tmp_path / "absent.sqlite").citekeys_for(["AAAA1111"]) == {}
    empty = tmp_path / "other.sqlite"
    sqlite3.connect(empty).close()
    assert BetterBibTexKeys(empty).item_keys_for("x") == []


def test_database_is_opened_read_only(keys):
    before = keys.path.stat().st_mtime_ns
    keys.item_keys_for("doe2019")
    assert keys.path.stat().st_mtime_ns == before


def test_discover_prefers_env_then_the_file_beside_zotero(tmp_path, monkeypatch):
    zdb = tmp_path / "zotero.sqlite"
    zdb.touch()
    monkeypatch.delenv("ZOTERO_BBT_DB", raising=False)
    assert BetterBibTexKeys.discover(zdb) is None  # not a Better BibTeX user
    beside = tmp_path / "better-bibtex.sqlite"
    _make_db(beside, [("AAAA1111", 1, "a")])
    assert BetterBibTexKeys.discover(zdb).path == beside
    other = tmp_path / "elsewhere.sqlite"
    _make_db(other, [("BBBB2222", 1, "b")])
    monkeypatch.setenv("ZOTERO_BBT_DB", str(other))
    assert BetterBibTexKeys.discover(zdb).path == other
    monkeypatch.setenv("ZOTERO_BBT_DB", str(tmp_path / "missing.sqlite"))
    assert BetterBibTexKeys.discover(zdb) is None
