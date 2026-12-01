"""Structured read API meant to be called from model-written code.

Tool-per-operation MCP servers return markdown meant to be read by a
model, which is the right shape when every call result goes through the
context window. Code mode inverts that: the model writes a short program,
the program calls this module, and only what the program prints comes back.
For that, results have to be plain dicts and lists with a small, stable set
of keys, so a script can filter, sort and join them without parsing text.

This module is a thin layer over :class:`code_mode_zotero.library.LibraryBackend`
over the local ``zotero.sqlite``. It adds no query logic of
its own: what it does is shrink pyzotero-shaped items into compact records and
resolve citation keys.

Nothing here writes to the library.
"""

from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path
from typing import Any

#: Zotero item keys: 8 characters from this alphabet. Anything else is
#: treated as a citation key.
_ITEM_KEY = re.compile(r"^[23456789ABCDEFGHIJKLMNPQRSTUVWXYZ]{8}$")
_YEAR = re.compile(r"(?<!\d)(\d{4})(?!\d)")

#: Creators kept per record. Consortium papers on this library carry 70+
#: authors, which would dominate the output of any listing; the record says
#: how many were dropped instead (``creatorCount``).
MAX_CREATORS = 10

#: Largest page a script can ask for in one call. A runaway ``limit`` would
#: just move the context-window problem from the tool list to the output.
MAX_LIMIT = 200

_VENUE_FIELDS = (
    "publicationTitle",
    "proceedingsTitle",
    "bookTitle",
    "websiteTitle",
    "blogTitle",
    "journalAbbreviation",
    "publisher",
    "university",
)

_FULL_EXTRA_FIELDS = (
    "abstractNote",
    "volume",
    "issue",
    "pages",
    "publisher",
    "place",
    "language",
    "ISSN",
    "ISBN",
    "extra",
    "dateAdded",
    "dateModified",
)


def _creator_name(creator: dict) -> str:
    if creator.get("name"):
        return str(creator["name"])
    last = creator.get("lastName", "")
    first = creator.get("firstName", "")
    return f"{last}, {first}".strip(", ") if first else last


def _year(data: dict, meta: dict) -> int | None:
    parsed = meta.get("parsedDate") if isinstance(meta, dict) else None
    for text in (parsed, data.get("date")):
        if text:
            match = _YEAR.search(str(text))
            if match:
                return int(match.group(1))
    return None


def _citation_key(data: dict) -> str | None:
    if data.get("citationKey"):
        return str(data["citationKey"])
    for line in str(data.get("extra", "")).splitlines():
        lower = line.lower().strip()
        if lower.startswith(("citation key:", "citationkey:")):
            return line.split(":", 1)[1].strip() or None
    return None


def compact_item(item: dict, *, detail: str = "summary") -> dict:
    """Shrink one pyzotero-shaped item (``{"key", "data", ...}``) to a record.

    ``detail="summary"`` keeps what a script needs to list, rank and select
    items. ``detail="full"`` adds the abstract and bibliographic fields. Keys
    that carry no value are left out rather than set to ``None``, so a record
    printed as JSON stays short.
    """
    data = item.get("data") or {}
    creators = [
        _creator_name(c)
        for c in data.get("creators", [])
        if c.get("creatorType") in (None, "author", "editor", "contributor")
        or c.get("name")
    ]
    record: dict[str, Any] = {
        "key": item.get("key") or data.get("key"),
        "itemType": data.get("itemType"),
        "title": data.get("title") or data.get("caseName") or data.get("subject") or "",
        "creators": creators[:MAX_CREATORS] if detail != "full" else creators,
        "creatorCount": len(creators) if len(creators) > MAX_CREATORS and detail != "full" else None,
        "year": _year(data, item.get("meta") or {}),
        "doi": data.get("DOI") or None,
        "url": data.get("url") or None,
        "venue": next((data[f] for f in _VENUE_FIELDS if data.get(f)), None),
        "tags": [t.get("tag") for t in data.get("tags", []) if t.get("tag")],
        "collections": list(data.get("collections", [])),
        "citationKey": _citation_key(data),
        "library": (item.get("library") or {}).get("name"),
    }
    if detail == "full":
        for field in _FULL_EXTRA_FIELDS:
            if data.get(field):
                record[field] = data[field]
    if data.get("deleted"):
        # Only reachable by asking for the key: searches leave the trash out.
        record["inTrash"] = True
    return {k: v for k, v in record.items() if v not in (None, "", [])}


def _fold(text: str) -> str:
    """Lowercase and strip accents, so a search for ``etude`` finds ``étude``."""
    return "".join(
        c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c)
    )


_NOT_BIBLIOGRAPHIC = {"note", "annotation", "attachment"}
_PARAGRAPH_BREAK = re.compile(r"\n\s*\n")


def _compact_child(child: dict) -> dict:
    data = child.get("data") or {}
    out = {
        "key": child.get("key") or data.get("key"),
        "itemType": data.get("itemType"),
        "title": data.get("title") or "",
        "contentType": data.get("contentType"),
        "filename": data.get("filename"),
        "linkMode": data.get("linkMode"),
    }
    return {k: v for k, v in out.items() if v not in (None, "")}


class ZoteroAPI:
    """Read-only access to Zotero libraries, shaped for scripts.

    ``library`` is the scope of every call: ``None`` (the default) covers
    every user and group library in the local database, ``0`` only the
    personal library, any other number that group. Tools in this server are
    scoped to one active library; a script usually wants to search all of
    them, and each record says which one it came from (``library``). The
    scope only applies when reading from the local database; reading
    through the Zotero API covers the active library alone.

    ``backend`` defaults to a SQLite backend over the local database,
    resolved on first use so that building the object never touches it.
    Tests and callers that already hold a backend pass it in, and then
    ``library`` is not used.

    ``bbt`` supplies Better BibTeX citation keys. ``"auto"`` looks for
    ``better-bibtex.sqlite`` beside the Zotero database; pass a
    :class:`~code_mode_zotero.bbt_keys.BetterBibTexKeys` to use another, or
    ``None`` to leave citation keys to what Zotero itself stores.
    """

    def __init__(
        self, backend: Any = None, *, library: int | None = None, bbt: Any = "auto", rag: Any = "auto"
    ) -> None:
        self._backend = backend
        self._library = library
        self._bbt = bbt
        self._rag = rag
        # ZOTERO_MCP_INDEXING=off keeps scripts from building or refreshing the
        # passage index (rag_index); it is then built only from the command line.
        self.withheld_methods = (
            ("rag_index",) if os.environ.get("ZOTERO_MCP_INDEXING", "").strip().lower() in {"off", "0", "false", "no"}
            else ()
        )

    @property
    def backend(self) -> Any:
        if self._backend is None:
            from code_mode_zotero import library as _library

            self._backend = _library.get_library_backend(self._library)
        return self._backend

    @property
    def bbt(self) -> Any:
        if self._bbt == "auto":
            from code_mode_zotero.bbt_keys import BetterBibTexKeys

            db_path = getattr(getattr(self.backend, "_reader", None), "db_path", None)
            self._bbt = BetterBibTexKeys.discover(db_path)
        return self._bbt

    def _with_citekeys(self, records: list[dict]) -> list[dict]:
        """Fill ``citationKey`` from Better BibTeX where Zotero stores none."""
        bbt = self.bbt
        missing = [r["key"] for r in records if r.get("key") and "citationKey" not in r]
        if bbt is None or not missing:
            return records
        found = bbt.citekeys_for(missing)
        for r in records:
            if r.get("key") in found:
                r["citationKey"] = found[r["key"]]
        return records

    # -- search ------------------------------------------------------------
    def search(
        self,
        query: str = "",
        *,
        mode: str = "titleCreatorYear",
        item_type: str = "-attachment",
        tags: list[str] | None = None,
        collection: str | None = None,
        include_subcollections: bool = False,
        library: str | int | None = None,
        limit: int = 50,
        detail: str = "summary",
    ) -> list[dict]:
        """Search the library and return compact records, at most ``limit``.

        ``query`` matches titles, creators and years (``mode="everything"``
        also searches all fields and notes); an empty query lists everything
        that passes the other filters. ``tags`` keeps items carrying every
        listed tag. ``collection`` is a collection name or key (see
        :meth:`collections`). ``library`` is a library name or id (see
        :meth:`libraries`). ``limit`` defaults to 50 and is capped at 200:
        if you get exactly ``limit`` records there may be more.
        """
        limit = max(1, min(int(limit), MAX_LIMIT))
        key = self._collection_key(collection) if collection else None
        items = self.backend.search_items(
            query,
            qmode=mode,
            item_type=item_type,
            tag=tags,
            limit=MAX_LIMIT if library is not None else limit,
            collection_keys=[key] if key else None,
            include_subcollections=include_subcollections,
        )
        records = self._with_citekeys([compact_item(i, detail=detail) for i in items])
        if library is not None:
            wanted = self._library_name(library)
            records = [r for r in records if r.get("library") == wanted]
        return records[:limit]

    def collections(self) -> list[dict]:
        """Every collection: ``key``, ``name``, ``parent`` (the parent's name)
        and ``path`` ("Mosquitoes/Aedes"). Pass a name or key to
        ``search(collection=...)``; ``include_subcollections=True`` adds the
        items of nested collections."""
        raw = [c.get("data", c) for c in self.backend.list_collections()]
        by_key = {c["key"]: c for c in raw}

        def path(c: dict) -> str:
            parts, seen = [c["name"]], {c["key"]}
            while c.get("parentCollection") and c["parentCollection"] in by_key and c["parentCollection"] not in seen:
                c = by_key[c["parentCollection"]]
                seen.add(c["key"])
                parts.append(c["name"])
            return "/".join(reversed(parts))

        out = []
        for c in raw:
            parent = by_key.get(c.get("parentCollection") or "")
            out.append({k: v for k, v in {"key": c["key"], "name": c["name"],
                                          "parent": parent["name"] if parent else None, "path": path(c)}.items() if v})
        return sorted(out, key=lambda c: c["path"].casefold())

    def tags(self) -> list[str]:
        """Every tag used in the library, sorted."""
        return sorted(self.backend.list_tags(), key=str.casefold)

    def libraries(self) -> list[dict]:
        """The libraries in scope (personal and groups): ``name``, ``id``
        (0 for the personal library, else the group id) and ``items``, the
        number of regular items. Pass a name or id to ``search(library=...)``."""
        reader = getattr(self.backend, "_reader", None)
        counts: dict[str, int] = {}
        for item in self.backend.list_items("-attachment", limit=1_000_000):
            if (item.get("data") or {}).get("itemType") in _NOT_BIBLIOGRAPHIC:
                continue
            name = (item.get("library") or {}).get("name") or "My Library"
            counts[name] = counts.get(name, 0) + 1
        ids = {}
        if reader is not None and hasattr(reader, "_get_connection"):
            try:
                conn = reader._get_connection()
                ids = dict(conn.execute("SELECT name, groupID FROM groups").fetchall())
            except Exception:
                ids = {}
        return [{"name": name, "id": ids.get(name, 0), "items": n} for name, n in sorted(counts.items())]

    def _collection_key(self, ref: str) -> str:
        if _ITEM_KEY.fullmatch(ref):  # already a key: no lookup
            return ref
        options = self.collections()
        if any(c["key"] == ref for c in options):
            return ref
        folded = ref.strip().casefold()
        matches = [c for c in options if folded in (c["name"].casefold(), c["path"].casefold())]
        if len(matches) == 1:
            return matches[0]["key"]
        names = ", ".join(c["path"] for c in options) or "none"
        problem = "several collections are called" if matches else "no collection is called"
        raise ValueError(f"{problem} {ref!r}; collections: {names}")

    def _library_name(self, ref: str | int) -> str:
        libs = self.libraries()
        for lib in libs:
            if str(ref).casefold() in (lib["name"].casefold(), str(lib["id"])):
                return lib["name"]
        raise ValueError(f"no library {ref!r}; libraries: {', '.join(lib['name'] for lib in libs)}")

    # -- items -------------------------------------------------------------
    def get_item(self, ref: str, *, detail: str = "summary") -> dict | None:
        """One item by Zotero key or citation key, or ``None`` if unknown.

        A citation key is looked for in Zotero's own field, then in Better
        BibTeX's database. If two libraries share one, the personal library wins.

        With ``detail="full"`` the record also carries ``attachments`` (child
        attachments with their file names) and ``noteCount``.
        """
        ref = (ref or "").strip()
        if not ref:
            return None
        item = self.backend.get_item(ref) if _ITEM_KEY.match(ref) else None
        if item is None:
            # Zotero's own citationKey field, or a pinned "Citation Key:" line.
            item = self.backend.find_by_citation_key(ref)
        if item is None and self.bbt is not None:
            for item_key in self.bbt.item_keys_for(ref):
                item = self.backend.get_item(item_key)
                if item is not None:
                    break
        if item is None:
            return None
        record = self._with_citekeys([compact_item(item, detail=detail)])[0]
        if detail == "full":
            key = record.get("key")
            children = (self.backend.get_children([key]) or {}).get(key, []) if key else []
            attachments = [
                _compact_child(c)
                for c in children
                if (c.get("data") or {}).get("itemType") == "attachment"
            ]
            if attachments:
                record["attachments"] = attachments
            notes = sum(1 for c in children if (c.get("data") or {}).get("itemType") == "note")
            if notes:
                record["noteCount"] = notes
        return record

    # -- full text ---------------------------------------------------------
    def _attachment_files(self, item_key: str) -> list[dict]:
        """Readable files for one item, PDFs first.

        Each entry: ``key``, ``path``, ``contentType``. Files that are listed
        in the database but not on this disk are left out.
        """
        from code_mode_zotero.library import _sqlite_reader

        reader = _sqlite_reader()
        if reader is None:
            return []
        files = [
            {"key": e["key"], "path": Path(e["resolved_path"]), "contentType": e.get("content_type")}
            for e in reader.get_attachment_paths(item_key)
            if e.get("resolved_path") and e.get("exists")
        ]
        files.sort(key=lambda f: f["contentType"] != "application/pdf")
        return files

    def _read_attachment(
        self, ref: str, attachment: str | None, pages: list[int] | None
    ) -> tuple[dict, Any] | dict | None:
        """The extracted document for ``ref``, or an error record.

        Returns ``(info, doc)`` on success, ``None`` for an unknown item, and
        a dict with ``error`` when the item exists but has nothing readable.
        """
        from code_mode_zotero import extract

        item = self.get_item(ref)
        if item is None:
            return None
        key = item["key"]
        files = self._attachment_files(key)
        if attachment:
            files = [f for f in files if f["key"] == attachment]
        base = {"key": key}
        if not files:
            return {**base, "error": "no readable attachment on this computer"}
        chosen = files[0]
        path = chosen["path"]
        if path.suffix.lower() == ".pdf":
            try:
                doc = extract.extract_pdf(path, pages=pages, reuse=True)
            except (ValueError, ImportError) as exc:
                return {**base, "error": f"could not read {path.name}: {exc}"}
        else:
            doc = extract.extract_file(path, chosen["contentType"])
        if doc is None:
            return {**base, "error": f"could not read {path.name}"}
        info = {
            **base,
            "attachment": {"key": chosen["key"], "filename": path.name,
                           "contentType": chosen["contentType"]},
            "source": doc.source,
            "pageCount": doc.page_count,
        }
        if doc.needs_ocr:
            info["needsOcr"] = [p + 1 for p in doc.needs_ocr]
        return info, doc

    @staticmethod
    def _numbered(doc: Any) -> list[tuple[int, str]]:
        """``(page, text)`` with 1-based page numbers."""
        numbers = doc.page_numbers or tuple(range(len(doc.pages)))
        return [(n + 1, text) for n, text in zip(numbers, doc.pages)]

    def fulltext(
        self,
        ref: str,
        *,
        first: int = 1,
        last: int | None = None,
        attachment: str | None = None,
    ) -> dict | None:
        """Text of an item's best attachment, one entry per page.

        ``first`` and ``last`` are 1-based and inclusive; the default is the
        whole document. ``attachment`` names one attachment by key when the
        item has several; otherwise a PDF is preferred. Page numbers in the
        result are the document's own, 1-based.

        Returns ``None`` for an unknown item. An item with nothing readable
        comes back as ``{"key": ..., "error": "..."}`` so a script can skip
        it. ``needsOcr`` lists pages with no text layer.
        """
        if first < 1 or (last is not None and last < first):
            raise ValueError("pages are 1-based and last must not be before first")
        # An open-ended range reads the whole document and trims below; the
        # parser costs about the same for one page as for all of them.
        wanted = None if last is None else list(range(first - 1, last))
        got = self._read_attachment(ref, attachment, wanted)
        if got is None or isinstance(got, dict):
            return got
        info, doc = got
        pages = [{"page": n, "text": t} for n, t in self._numbered(doc) if n >= first]
        return {**info, "pages": pages}

    def find(
        self,
        ref: str,
        query: str,
        *,
        limit: int = 20,
        attachment: str | None = None,
    ) -> dict | None:
        """Paragraphs of one item's text that contain every word of ``query``.

        Matching ignores case and accents. Each match carries its 1-based
        ``page`` and a ``paragraph`` index within that page, which is enough
        to cite it. Same ``None`` and ``error`` conventions as :meth:`fulltext`.
        """
        words = [w for w in _fold(query).split() if w]
        if not words:
            raise ValueError("query has no words")
        got = self._read_attachment(ref, attachment, None)
        if got is None or isinstance(got, dict):
            return got
        info, doc = got
        limit = max(1, min(int(limit), MAX_LIMIT))
        matches: list[dict] = []
        for page, text in self._numbered(doc):
            for index, paragraph in enumerate(_PARAGRAPH_BREAK.split(text), start=1):
                folded = _fold(paragraph)
                if all(w in folded for w in words):
                    matches.append({"page": page, "paragraph": index, "text": paragraph.strip()})
                    if len(matches) >= limit:
                        return {**info, "query": query, "matches": matches, "truncated": True}
        return {**info, "query": query, "matches": matches}

    # -- passage search ----------------------------------------------------
    @property
    def rag(self) -> Any:
        if self._rag == "auto":
            from code_mode_zotero.rag import OpenAICompatEmbedder, RagIndex

            self._rag = RagIndex(embedder=OpenAICompatEmbedder.from_env())
        return self._rag

    def rag_status(self) -> dict:
        """What the passage index holds and how it is searched.

        ``mode`` is ``"keyword"`` (BM25 only) or ``"hybrid"`` (BM25 plus
        embeddings). ``items`` and ``passages`` count what is indexed; an
        empty index means :meth:`rag_index` has not been run.
        """
        return self.rag.status()

    def _metadata_text(self, record: dict) -> str:
        parts = [record.get("title", ""), ", ".join(record.get("creators", [])),
                 str(record.get("year") or ""), record.get("venue", ""),
                 record.get("abstractNote", ""), " ".join(record.get("tags", []))]
        return "\n\n".join(p for p in parts if p)

    def _index_one(self, item: dict, force: bool = False) -> str:
        """Index one item; returns ``"indexed"``, ``"unchanged"`` or ``"metadata only"``."""
        from code_mode_zotero import extract
        from code_mode_zotero.rag import Chunk, chunk_pages

        key = item["key"]
        record = compact_item(item, detail="full")
        library = (item.get("library") or {}).get("id")
        files = self._attachment_files(key)
        file_sig = ""
        if files:
            stat = files[0]["path"].stat()
            file_sig = f"{files[0]['path'].name}|{stat.st_size}|{stat.st_mtime_ns}"
        signature = f"v{item.get('version')}|{file_sig}"
        if not force and self.rag.is_current(key, signature):
            return "unchanged"
        chunks = []
        meta = self._metadata_text(record)
        if meta:
            chunks.append(Chunk(None, 0, meta))
        pages: list[tuple[int, str]] = []
        if files and files[0]["path"].suffix.lower() == ".pdf":
            try:
                doc = extract.extract_pdf(files[0]["path"], reuse=True)
                pages = self._numbered(doc) if doc else []
            except (ValueError, ImportError):
                pages = []
        body = chunk_pages(pages)
        chunks += [Chunk(c.page, len(chunks) + i, c.text) for i, c in enumerate(body)]
        self.rag.put(key, library, signature, chunks)
        return "indexed" if body else "metadata only"

    def rag_index(self, refs: list[str] | None = None, *, max_items: int | None = None,
                  max_seconds: float = 25.0, force: bool = False) -> dict:
        """Add or refresh items in the passage index.

        ``refs`` are Zotero keys or citation keys; by default every regular
        item in scope. Items whose file and version are unchanged are skipped,
        so a second run only does what is new; ``force=True`` redoes them
        (after a change of embedding model or cleaning rules). Work stops after ``max_items``
        items or ``max_seconds`` (at most 60), and ``remaining`` says how many
        are left: call again to continue. Long runs belong in
        ``code-mode-zotero --index`` instead.
        """
        import time

        deadline = time.monotonic() + max(1.0, min(float(max_seconds), 60.0))
        if refs is None:
            items = self.backend.list_items("-attachment", limit=1_000_000)
            items = [i for i in items if (i.get("data") or {}).get("itemType") not in _NOT_BIBLIOGRAPHIC]
        else:
            items = [i for i in (self._raw_item(r) for r in refs) if i]
        counts = {"indexed": 0, "unchanged": 0, "metadata only": 0, "errors": 0}
        errors: list[dict] = []
        done = 0
        for item in items:
            if (max_items is not None and done >= max_items) or time.monotonic() > deadline:
                break
            try:
                counts[self._index_one(item, force)] += 1
            except Exception as exc:  # one bad file must not stop the run
                counts["errors"] += 1
                errors.append({"key": item.get("key"), "error": f"{type(exc).__name__}: {exc}"[:200]})
            done += 1
        result = {**counts, "remaining": len(items) - done}
        if errors:
            result["errorDetails"] = errors[:10]
        return result

    def _raw_item(self, ref: str) -> dict | None:
        found = self.get_item(ref)
        return self.backend.get_item(found["key"]) if found else None

    def passages(self, query: str, *, limit: int = 10, keys: list[str] | None = None) -> list[dict]:
        """Passages most relevant to ``query``, across the indexed library.

        Ranks by BM25 and, when embeddings are configured, by meaning; the
        two are merged. ``keys`` limits the search to those Zotero item keys.
        Each hit has the item's ``key``, ``citationKey``, ``title``,
        ``year``, the 1-based ``page`` (left out for the title and abstract),
        ``text``, a ``score`` and ``via`` (which rankings found it). If the
        embeddings server cannot be reached the search falls back to
        keywords and each hit says so in ``degraded``. Only
        indexed items are searched; see :meth:`rag_status`.
        """
        limit = max(1, min(int(limit), MAX_LIMIT))
        scope = set(keys) if keys else None
        if scope is None and self._library is not None:
            scope = self.rag.keys_in_library(self._library)
        hits = self.rag.search(query, limit=limit, scope=scope)
        info = {}
        for key in {h["key"] for h in hits}:
            item = self.backend.get_item(key)
            if item:
                info[key] = compact_item(item)
        self._with_citekeys(list(info.values()))
        out = []
        for h in hits:
            meta = info.get(h["key"], {})
            out.append({
                "key": h["key"], "citationKey": meta.get("citationKey"), "title": meta.get("title"),
                "year": meta.get("year"), "page": h["page"], "text": h["text"],
                "score": h["score"], "via": h["via"],
            })
        if getattr(self.rag, "semantic_error", None):
            for r in out:
                r["degraded"] = f"embeddings unreachable, keyword matches only ({self.rag.semantic_error})"
        return [{k: v for k, v in r.items() if v is not None} for r in out]
