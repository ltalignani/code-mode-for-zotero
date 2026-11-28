"""Better BibTeX citation keys, read straight from its database.

Better BibTeX keeps its keys in ``better-bibtex.sqlite`` next to
``zotero.sqlite``, in a ``citationkey`` table, and not in Zotero's own
``citationKey`` field. The JSON-RPC route in ``better_bibtex_client`` needs
Zotero to be running; this one needs only the file, so it works with Zotero
closed and costs one dictionary lookup per key.

The file is Better BibTeX's, not ours: it is opened read-only, and a locked
or mid-write file is read from a private copy instead. Better BibTeX writes
it on its own schedule, so an item added minutes ago may not have a key here
yet. That item simply has no ``citationKey`` until Better BibTeX saves.
"""

from __future__ import annotations

import logging
import os
import shutil
import sqlite3
import tempfile
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

_FILENAME = "better-bibtex.sqlite"


def _read_rows(path: Path) -> list[tuple[str, int, str]]:
    """``(itemKey, libraryID, citationKey)`` for every key, or [] if unreadable."""
    query = "SELECT itemKey, libraryID, citationKey FROM citationkey ORDER BY libraryID, itemKey"
    try:
        with sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2) as con:
            return [tuple(r) for r in con.execute(query)]
    except sqlite3.OperationalError as first:
        # A locked database, or a WAL file we cannot attach to read-only:
        # read a private copy rather than waiting on Better BibTeX.
        logger.debug("reading %s directly failed (%s); trying a copy", path, first)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / _FILENAME
            shutil.copyfile(path, copy)
            for suffix in ("-wal", "-shm"):
                side = Path(f"{path}{suffix}")
                if side.is_file():
                    shutil.copyfile(side, Path(f"{copy}{suffix}"))
            with sqlite3.connect(copy) as con:
                return [tuple(r) for r in con.execute(query)]
    except (sqlite3.Error, OSError) as exc:
        logger.warning("could not read Better BibTeX keys from %s: %s", path, exc)
        return []


class BetterBibTexKeys:
    """Item key <-> citation key, from one ``better-bibtex.sqlite``.

    The table is one row per item, so it is read whole and kept in memory;
    it is read again when the file's size or modification time changes.
    """

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self._stamp: tuple[int, int] | None = None
        self._by_item: dict[str, str] = {}
        self._by_key: dict[str, list[str]] = {}
        self._lock = threading.Lock()

    @classmethod
    def discover(cls, zotero_db_path: str | os.PathLike[str] | None = None) -> BetterBibTexKeys | None:
        """The database named by ``ZOTERO_BBT_DB``, else the one beside ``zotero.sqlite``.

        Returns None when there is none, which is the normal state for
        anyone who does not use Better BibTeX.
        """
        env = os.getenv("ZOTERO_BBT_DB")
        if env:
            path = Path(env).expanduser()
            return cls(path) if path.is_file() else None
        if zotero_db_path:
            beside = Path(zotero_db_path).expanduser().with_name(_FILENAME)
            if beside.is_file():
                return cls(beside)
        return None

    def _refresh(self) -> None:
        try:
            st = self.path.stat()
        except OSError:
            return
        stamp = (st.st_mtime_ns, st.st_size)
        with self._lock:
            if stamp == self._stamp:
                return
            by_item: dict[str, str] = {}
            by_key: dict[str, list[str]] = {}
            for item_key, _library, citekey in _read_rows(self.path):
                if not citekey:
                    continue
                by_item[item_key] = citekey
                by_key.setdefault(citekey, []).append(item_key)
            self._by_item, self._by_key, self._stamp = by_item, by_key, stamp

    def citekeys_for(self, item_keys: list[str]) -> dict[str, str]:
        """Citation key for each item key that has one; the rest are left out."""
        self._refresh()
        return {k: self._by_item[k] for k in item_keys if k in self._by_item}

    def item_keys_for(self, citekey: str) -> list[str]:
        """Item keys carrying ``citekey``, personal library first.

        Better BibTeX keeps keys unique within a library, not across them, so
        a key shared by two libraries gives two item keys.
        """
        self._refresh()
        return list(self._by_key.get(citekey, []))
