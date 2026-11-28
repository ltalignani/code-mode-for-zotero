"""Read access to the local ``zotero.sqlite``.

:class:`SqliteBackend` serves every read the code-mode API makes, straight
from the database Zotero keeps on disk: no running Zotero, no network, no API
key. Records come back in the shape the Zotero web API uses
(``{"key", "version", "data"}``) so that the rest of the code is independent
of where they were read.

The reader is kept per thread, because a SQLite connection belongs to the
thread that opened it.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Protocol, runtime_checkable

from code_mode_zotero import utils as _utils

logger = logging.getLogger(__name__)


class UnsupportedByBackend(Exception):
    """This backend cannot serve this read faithfully.

    Raised rather than returning a partial or narrowed answer — the same
    principle the global-search path already follows. Callers that have a
    working Zotero API available may catch it and retry that one call
    through :func:`code_mode_zotero.client.get_zotero_client`; callers that do
    not should surface the message, which says what is missing and why.
    """


@runtime_checkable
class LibraryBackend(Protocol):
    """The read surface every tool in this codebase actually needs.

    Plural by default. ``get_children`` takes a list of parents and
    ``get_items`` a list of keys because the single-key versions are what
    made the API-shaped code slow, and a backend that can answer a batch in
    one query should never be asked N times.
    """

    name: str

    # -- items ------------------------------------------------------------
    def get_item(self, key: str) -> dict | None: ...
    def get_items(self, keys: list[str]) -> dict[str, dict]: ...
    def get_children(self, keys: list[str], *, item_type: str | None = None) -> dict[str, list[dict]]: ...
    """Children per parent key.

    A parent with no children maps to an empty list; a parent whose lookup
    *failed* is absent from the mapping entirely. Callers rely on that
    distinction to report a bad key differently from an empty one.
    """

    def find_by_citation_key(self, citekey: str) -> dict | None: ...
    def recent_items(self, *, limit: int = 10, collection_key: str | None = None) -> list[dict]: ...
    def duplicate_scan_items(self, collection_key: str | None = None) -> list[dict] | None:
        """Unbounded local scan, or None to request the caller's bounded API path."""
        ...
    def list_items(
        self,
        item_type: str | None = None,
        *,
        limit: int = 100,
        tag: list[str] | None = None,
    ) -> list[dict]: ...

    # -- collections ------------------------------------------------------
    def list_collections(self, *, include_trashed: bool = False) -> list[dict]: ...
    def get_collection(self, key: str) -> dict | None: ...
    def collection_items(
        self, key: str, *, include_subcollections: bool = False
    ) -> list[dict] | None: ...
    def collection_page(
        self, key: str, *, limit: int, offset: int = 0, include_subcollections: bool = False
    ) -> tuple[list[dict], list[dict], int] | None:
        """One page of a collection's top-level entries (see
        :func:`is_top_level_item`), the child attachments and notes of those
        entries, and the number of entries in all. None for an unknown key."""
        ...

    # -- tags -------------------------------------------------------------
    def list_tags(self, *, limit: int | None = None) -> list[str]: ...

    # -- search -----------------------------------------------------------
    def search_items(
        self,
        query: str,
        *,
        qmode: str = "titleCreatorYear",
        item_type: str = "-attachment",
        tag: list[str] | None = None,
        limit: int = 10,
        collection_keys: list[str] | None = None,
        include_subcollections: bool = False,
    ) -> list[dict]: ...

    # -- files ------------------------------------------------------------
    def attachment_paths(self, key: str) -> list[dict]: ...


def is_standalone_attachment(data: dict) -> bool:
    """True for a file dragged into Zotero with no parent metadata item.

    Such an attachment is itself a top-level item, not a child (#224).
    """
    return data.get("itemType") == "attachment" and not data.get("parentItem")


def is_top_level_item(item: dict) -> bool:
    """Whether an item is listed as a top-level entry of a collection.

    Keeps real parent items and standalone attachments; excludes children
    that hang off a parent. Standalone notes are excluded too — they carry
    no useful title and are out of scope for the collection listing.
    """
    data = item.get("data", {})
    if data.get("itemType", "") not in ("attachment", "note", "annotation"):
        return True
    return is_standalone_attachment(data)


# ---------------------------------------------------------------------------
# SQLite backend
# ---------------------------------------------------------------------------

# One LocalZoteroReader per thread. sqlite3 connections are bound to the
# thread that opened them (`check_same_thread` defaults to True) and MCP tool
# calls arrive on a pool, so a single process-wide reader would raise as soon
# as a second thread touched it. Per-thread also means the database path is
# probed once per thread rather than once per tool call.
_thread_state = threading.local()


def _sqlite_reader():
    """The calling thread's LocalZoteroReader, or None if there is no DB."""
    reader = getattr(_thread_state, "reader", None)
    if reader is None:
        from code_mode_zotero.local_db import get_local_zotero_reader

        reader = get_local_zotero_reader()
        _thread_state.reader = reader
    elif hasattr(reader, "refresh_if_stale"):
        # Kept for the life of the thread, so it has to notice when Zotero
        # has written since it connected.
        reader.refresh_if_stale()
    return reader


def reset_sqlite_reader() -> None:
    """Drop this thread's cached reader (tests, and after a DB path change)."""
    reader = getattr(_thread_state, "reader", None)
    if reader is not None:
        try:
            reader.close()
        except Exception:
            pass
    _thread_state.reader = None


class SqliteBackend:
    """Reads served directly from ``zotero.sqlite``. Never makes an HTTP call."""

    name = "sqlite"

    def __init__(self, reader, group_id: int):
        self._reader = reader
        self._group_id = group_id

    def duplicate_scan_items(self, collection_key: str | None = None) -> list[dict]:
        return self._reader.get_duplicate_scan_items(
            collection_key=collection_key, group_id=self._group_id,
        )

    # -- items ------------------------------------------------------------

    def get_item(self, key: str) -> dict | None:
        return self._reader.get_full_items([key], group_id=self._group_id).get(key)

    def get_items(self, keys: list[str]) -> dict[str, dict]:
        return self._reader.get_full_items(list(keys), group_id=self._group_id)

    def get_children(self, keys: list[str], *, item_type: str | None = None) -> dict[str, list[dict]]:
        return self._reader.get_children_of(
            list(keys), item_type=item_type, group_id=self._group_id
        )

    def find_by_citation_key(self, citekey: str) -> dict | None:
        return self._reader.find_by_citation_key(citekey, group_id=self._group_id)

    def recent_items(self, *, limit: int = 10, collection_key: str | None = None) -> list[dict]:
        result = self._reader.get_recent_items(
            limit=limit, collection_key=collection_key, group_id=self._group_id
        )
        if result is None:
            raise UnsupportedByBackend("that sort order is not available from SQLite")
        return result

    def list_items(
        self,
        item_type: str | None = None,
        *,
        limit: int = 100,
        tag: list[str] | None = None,
    ) -> list[dict]:
        result = self._reader.list_items_of_type(
            item_type, limit=limit, group_id=self._group_id, tag=tag
        )
        if result is None:
            raise UnsupportedByBackend(
                "that itemType or tag filter is not expressible in SQL"
            )
        return result

    # -- collections ------------------------------------------------------

    def list_collections(self, *, include_trashed: bool = False) -> list[dict]:
        return self._reader.list_collections(
            group_id=self._group_id, include_trashed=include_trashed
        )

    def get_collection(self, key: str) -> dict | None:
        return self._reader.get_collection(key, group_id=self._group_id)

    def collection_items(
        self, key: str, *, include_subcollections: bool = False
    ) -> list[dict] | None:
        items = self._reader.get_collection_items(
            key, include_subcollections=include_subcollections, group_id=self._group_id
        )
        if not items:
            return items
        # The API's /collections/<key>/items also returns the child attachments
        # and notes of the items filed there, and callers depend on that:
        # zotero_get_collection_items builds its "PDF / notes" summary from
        # those children. collectionItems only records top-level items, so add
        # the children here, still in a fixed number of queries. Annotations
        # are not part of the API's answer and are left out.
        seen = {item["key"] for item in items}
        parents = [item["key"] for item in items if not item.get("data", {}).get("parentItem")]
        children_by_parent = self._reader.get_children_of(parents, group_id=self._group_id)
        for parent in parents:
            for child in children_by_parent.get(parent, []):
                if child["key"] in seen or child.get("data", {}).get("itemType") == "annotation":
                    continue
                seen.add(child["key"])
                items.append(child)
        return items

    def collection_page(
        self, key: str, *, limit: int, offset: int = 0, include_subcollections: bool = False
    ) -> tuple[list[dict], list[dict], int] | None:
        page = self._reader.get_collection_page(
            key, limit=limit, offset=offset,
            include_subcollections=include_subcollections, group_id=self._group_id,
        )
        if page is None:
            return None
        entries, total = page
        by_parent = self._reader.get_children_of(
            [entry["key"] for entry in entries], group_id=self._group_id
        )
        children = [
            child
            for kids in by_parent.values()
            for child in kids
            if child.get("data", {}).get("itemType") != "annotation"
        ]
        return entries, children, total

    # -- tags -------------------------------------------------------------

    def list_tags(self, *, limit: int | None = None) -> list[str]:
        return self._reader.list_tags(group_id=self._group_id, limit=limit)

    # -- search -----------------------------------------------------------

    def search_items(
        self,
        query: str,
        *,
        qmode: str = "titleCreatorYear",
        item_type: str = "-attachment",
        tag: list[str] | None = None,
        limit: int = 10,
        collection_keys: list[str] | None = None,
        include_subcollections: bool = False,
    ) -> list[dict]:
        result = self._reader.search_items_sql(
            query, qmode=qmode, item_type=item_type, tag=tag,
            limit=limit, group_id=self._group_id, collection_keys=collection_keys,
            include_subcollections=include_subcollections,
        )
        if result is None:
            raise UnsupportedByBackend(
                "the SQLite backend cannot express this query — a wildcard tag "
                "filter, or a boolean itemType expression like 'book || journalArticle'"
            )
        return result

    # -- files ------------------------------------------------------------

    def attachment_paths(self, key: str) -> list[dict]:
        return self._reader.get_attachment_paths(key)


# ---------------------------------------------------------------------------
# Selection
# ---------------------------------------------------------------------------


def configured_backend() -> str:
    """``"sqlite"`` or ``"api"``, from configuration alone.

    ``ZOTERO_BACKEND`` is the setting; ``ZOTERO_SEARCH_BACKEND`` is honoured
    as an alias because it selected the SQLite path back when only search
    used it, and existing deployments still set it. Neither one asserts the
    database is actually readable — :func:`get_library_backend` checks that.
    """
    return _utils.get_search_backend()


def get_library_backend(library: int | None = None) -> LibraryBackend:
    """A backend over the local ``zotero.sqlite``.

    ``library`` is the scope: ``None`` for every library in the database,
    ``0`` for the personal library, or a group id. Raises when no database
    can be found, with the setting that fixes it.
    """
    reader = _sqlite_reader()
    if reader is None:
        raise RuntimeError(
            "No zotero.sqlite found. Set ZOTERO_DB_PATH to the file, "
            "usually ~/Zotero/zotero.sqlite."
        )
    return SqliteBackend(reader, library)


def attachment_path_for(key: str, *, own_only: bool = False) -> Path | None:
    """Best local path for an attachment key, or None.

    Reads ``zotero.sqlite`` directly regardless of the configured backend:
    the file lives on this machine either way, and resolving it locally is
    both faster than downloading and the only option with Zotero closed.
    A parent item's key gives its first attachment on disk, unless
    ``own_only``, for a caller that has not checked ``key`` is an attachment.
    """
    reader = _sqlite_reader()
    if reader is None:
        return None
    # Both callers pass the attachment's own key. get_attachment_paths() only
    # lists a *parent's* attachments, so on its own this always returned None
    # for them and every outline read copied or downloaded a file that was
    # already on disk.
    path = reader.resolve_attachment_file(key)
    if path is not None or own_only:
        return Path(path) if path is not None else None
    for entry in reader.get_attachment_paths(key):
        resolved = entry.get("resolved_path")
        if resolved and entry.get("exists"):
            return Path(resolved)
    return None
