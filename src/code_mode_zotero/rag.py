"""Local retrieval index over Zotero full text.

Three pieces, all small:

* :func:`clean_markdown` and :func:`chunk_pages` turn the per-page Markdown
  that PDF extraction produces into passages. A passage never crosses a page,
  so every hit can be cited as ``citekey, p. N``.
* :class:`RagIndex` stores passages in one SQLite file. Keyword search is
  FTS5 (BM25) over French and English word stems, so plurals and inflected
  forms match. Vectors are stored beside the text when
  an embedder is configured, and searched by brute force: a personal library
  is tens of thousands of passages, which is a few milliseconds of dot
  products, so there is no vector database to run.
* :class:`OpenAICompatEmbedder` talks to any ``/v1/embeddings`` endpoint
  (Ollama, Albert, vLLM, OpenAI). Without ``ZOTERO_RAG_EMBED_URL`` the index
  is keyword-only, and says so.

Results from the two searches are merged with reciprocal rank fusion, which
needs no score calibration between BM25 and cosine similarity.
"""

from __future__ import annotations

import array
import os
import re
import sqlite3
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

SCHEMA_VERSION = 2
RRF_K = 60

# -- text ------------------------------------------------------------------

_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s*", re.MULTILINE)
_EMPHASIS = re.compile(r"(\*\*|__|\*|`)")
_SOFT_HYPHEN = re.compile(r"(\w)-\n(\w)")
_BLANK = re.compile(r"\n\s*\n")
_SPACES = re.compile(r"[ \t ]+")
# A page number, or a column of line numbers from a manuscript ("596 597 598").
_PAGE_NOISE = re.compile(r"^\s*(?:page\s*)?(?:\d{1,4}\s+)*\d{1,4}\s*$", re.IGNORECASE)
_TABLE_RULE = re.compile(r"^\s*\|[\s:|-]+\|\s*$", re.MULTILINE)
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-ZÀ-Ý0-9])")


def clean_markdown(text: str) -> str:
    """Plain paragraphs separated by blank lines.

    Removes image references, link targets, heading and emphasis markers,
    lines that are only a page number, and joins words hyphenated across a
    line break. Single newlines inside a paragraph become spaces.
    """
    text = _IMAGE.sub("", text)
    text = _TABLE_RULE.sub("", text)
    text = text.replace("|", " ")
    text = _LINK.sub(r"\1", text)
    text = _HEADING.sub("", text)
    text = _EMPHASIS.sub("", text)
    text = _SOFT_HYPHEN.sub(r"\1\2", text)
    paragraphs = []
    for block in _BLANK.split(text):
        lines = [ln for ln in (_SPACES.sub(" ", ln).strip() for ln in block.split("\n")) if ln]
        lines = [ln for ln in lines if not _PAGE_NOISE.match(ln)]
        if lines:
            paragraphs.append(" ".join(lines))
    return "\n\n".join(paragraphs)


_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
_CITATION_MARK = re.compile(r"\bet al\b|\bdoi\b|\b\d+\(\d+\)|\b\d{1,4}[–-]\d{1,4}\b", re.IGNORECASE)


def is_noise(text: str) -> bool:
    """Passages that match queries without saying anything.

    Tables and line-numbered supplements (mostly digits and symbols), and
    bibliography entries (years next to page ranges, volume numbers or
    ``et al``) that sit outside a reference-list heading.
    """
    body = "".join(text.split())
    if len(body) < 20:
        return False
    symbols = sum(not c.isalpha() for c in body) / len(body)
    if symbols > 0.55:
        return True
    # Prose that cites ("Smith et al., 2013") stays under 10 % symbols and
    # about 5 citation marks per 1000 characters; a bibliography is above
    # 15 % and 6 marks. Measured on two real PDFs, with a clean gap.
    marks = len(_CITATION_MARK.findall(text)) * 1000 / len(text)
    return len(_YEAR.findall(text)) >= 4 and symbols >= 0.15 and marks >= 5


@dataclass(frozen=True)
class Chunk:
    page: int | None  # 1-based; None for item metadata
    order: int
    text: str


def _split_long(paragraph: str, limit: int) -> list[str]:
    """Break an oversized paragraph at sentence ends, then at spaces."""
    pieces, current = [], ""
    for sentence in _SENTENCE.split(paragraph):
        while len(sentence) > limit:
            cut = sentence.rfind(" ", 0, limit)
            if cut <= 0:
                cut = limit
            if current:
                pieces.append(current)
                current = ""
            pieces.append(sentence[:cut].strip())
            sentence = sentence[cut:].strip()
        if current and len(current) + 1 + len(sentence) > limit:
            pieces.append(current)
            current = sentence
        else:
            current = f"{current} {sentence}".strip()
    if current:
        pieces.append(current)
    return pieces


_REFERENCES = re.compile(
    r"^[ \t]{0,3}(?:#{1,6}[ \t]*)?(?:\*\*)?(?:\d+\.?[ \t]+)?"
    r"(?:references|bibliography|references cited|literature cited|works cited|bibliographie|r[ée]f[ée]rences)"
    r"(?:\*\*)?[ \t]*:?[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)


def _without_references(pages: list[tuple[int, str]]) -> list[tuple[int, str]]:
    """Cut the document at its reference list.

    Bibliographies are dense in names, years and journal titles, so they win
    keyword searches without answering anything. A heading in the first 40 %
    of the document is a table of contents, not a reference list, and is kept.
    """
    for index, (page, text) in enumerate(pages):
        if index < len(pages) * 0.4:
            continue
        match = _REFERENCES.search(text)
        if match:
            return [*pages[:index], (page, text[: match.start()])]
    return pages


def chunk_pages(
    pages: list[tuple[int, str]], *, target: int = 900, limit: int = 1500, references: bool = False
) -> list[Chunk]:
    """Passages of about ``target`` characters, never more than ``limit``.

    ``pages`` is ``[(page_number, markdown), ...]``. Paragraphs are packed
    together until the target is reached; a passage stays inside one page.
    The reference list is dropped unless ``references`` is true.
    """
    chunks: list[Chunk] = []
    for page, markdown in pages if references else _without_references(pages):
        current = ""
        for paragraph in clean_markdown(markdown).split("\n\n"):
            if not paragraph:
                continue
            for piece in _split_long(paragraph, limit) if len(paragraph) > limit else [paragraph]:
                if current and len(current) + 2 + len(piece) > limit:
                    chunks.append(Chunk(page, len(chunks), current))
                    current = piece
                else:
                    current = f"{current}\n\n{piece}" if current else piece
                if len(current) >= target:
                    chunks.append(Chunk(page, len(chunks), current))
                    current = ""
        if current:
            chunks.append(Chunk(page, len(chunks), current))
    return [c for c in chunks if not is_noise(c.text)]


def fold(text: str) -> str:
    """Lower case without accents, for matching."""
    return "".join(
        c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c)
    )


# -- embeddings ------------------------------------------------------------


class Embedder(Protocol):
    id: str

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class OpenAICompatEmbedder:
    """Client for an OpenAI-style ``POST {base_url}/embeddings`` endpoint."""

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str | None = None,
        *,
        batch_size: int = 32,
        timeout: float = 120.0,
        max_chars: int = 6000,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.batch_size = batch_size
        self.timeout = timeout
        self.max_chars = max_chars
        # The model name alone: the same model reached at another address (the
        # laptop's IP changes between home and work) gives the same vectors.
        self.id = model

    @classmethod
    def from_env(cls) -> OpenAICompatEmbedder | None:
        url = os.environ.get("ZOTERO_RAG_EMBED_URL", "").strip()
        if not url:
            return None
        return cls(
            url,
            os.environ.get("ZOTERO_RAG_EMBED_MODEL", "nomic-embed-text"),
            os.environ.get("ZOTERO_RAG_EMBED_KEY") or None,
        )

    def embed(self, texts: list[str]) -> list[list[float]]:
        import httpx

        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        out: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            batch = [t[: self.max_chars] for t in texts[start : start + self.batch_size]]
            response = httpx.post(
                f"{self.base_url}/embeddings",
                json={"model": self.model, "input": batch},
                headers=headers,
                timeout=self.timeout,
            )
            response.raise_for_status()
            rows = sorted(response.json()["data"], key=lambda r: r.get("index", 0))
            if len(rows) != len(batch):
                raise ValueError(f"asked for {len(batch)} embeddings, got {len(rows)}")
            out.extend(_as_floats(r["embedding"]) for r in rows)
        return out


def _as_floats(value: list[float] | str) -> list[float]:
    """Perplexity sends each vector as base64-encoded signed int8, not floats.

    Its default ``encoding_format`` is ``base64_int8`` and it offers no float
    option. Vectors are normalised before storage, so the int8 scale does not
    matter for cosine similarity.
    """
    if isinstance(value, str):
        import base64
        from array import array

        return [float(x) for x in array("b", base64.b64decode(value))]
    return value


def httpx_errors() -> type[Exception]:
    import httpx

    return httpx.HTTPError


def _same_model(stored: str | None, current: str) -> bool:
    """Stored ids from before 0.2 carry "@<url>" after the model name."""
    return bool(stored) and stored.split("@", 1)[0] == current.split("@", 1)[0]


def _normalized(vector: list[float]) -> bytes:
    norm = sum(x * x for x in vector) ** 0.5 or 1.0
    return array.array("f", (x / norm for x in vector)).tobytes()


# -- index -----------------------------------------------------------------


def default_path() -> Path:
    env = os.environ.get("ZOTERO_RAG_DB")
    if env:
        return Path(env).expanduser()
    base = os.environ.get("XDG_DATA_HOME") or "~/.local/share"
    return Path(base).expanduser() / "code-mode-for-zotero" / "rag.sqlite"


_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS docs (
    item_key TEXT PRIMARY KEY,
    library INTEGER,
    signature TEXT NOT NULL,
    embedder TEXT,
    chunk_count INTEGER NOT NULL,
    indexed_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY,
    item_key TEXT NOT NULL REFERENCES docs(item_key) ON DELETE CASCADE,
    page INTEGER,
    ord INTEGER NOT NULL,
    text TEXT NOT NULL,
    vec BLOB
);
CREATE INDEX IF NOT EXISTS chunks_item ON chunks(item_key);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    text, content='chunks', content_rowid='id', tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
    INSERT INTO chunks_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
    INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES ('delete', old.id, old.text);
END;
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_stems USING fts5(stems, tokenize='unicode61');
CREATE TRIGGER IF NOT EXISTS chunks_stems_ad AFTER DELETE ON chunks BEGIN
    DELETE FROM chunks_stems WHERE rowid = old.id;
END;
"""

_WORD = re.compile(r"\w+", re.UNICODE)


class _Stemmer:
    """French and English Snowball stems of each word, accents removed.

    The library mixes both languages and a passage does not say which one it
    is in, so every word gets both stems: "pyréthrinoïdes" and
    "pyréthrinoïde" meet on "pyrethrinoid", "resistance" and "resistant" on
    "resist". Without the ``snowballstemmer`` package words are only folded.
    """

    def __init__(self) -> None:
        try:
            import snowballstemmer
        except ImportError:
            self._stemmers = []
        else:
            self._stemmers = [snowballstemmer.stemmer("french"), snowballstemmer.stemmer("english")]
        self._cache: dict[str, tuple[str, ...]] = {}

    def word(self, word: str) -> tuple[str, ...]:
        word = word.casefold()
        cached = self._cache.get(word)
        if cached is None:
            stems = {fold(s.stemWord(word)) for s in self._stemmers} or {fold(word)}
            cached = tuple(sorted(stems))
            if len(self._cache) < 200_000:
                self._cache[word] = cached
        return cached

    def text(self, text: str) -> str:
        return " ".join(stem for w in _WORD.findall(text) for stem in self.word(w))


_STEMMER = _Stemmer()


class RagIndex:
    """One SQLite file of passages. Use from a single thread."""

    def __init__(self, path: str | Path | None = None, embedder: Embedder | None = None) -> None:
        self.path = Path(path) if path else default_path()
        self.embedder = embedder
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path)
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.execute("PRAGMA journal_mode = WAL")
        self._db.executescript(_SCHEMA)
        self._fill_stems()
        self._db.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema', ?)", (str(SCHEMA_VERSION),)
        )
        self._db.commit()
        self._matrix: tuple[Any, list[int], int] | None = None
        self.semantic_error: str | None = None

    def close(self) -> None:
        self._db.close()

    def _fill_stems(self) -> None:
        """Stem passages that have none: an index built before version 2.

        Only the text is read; vectors are kept as they are.
        """
        missing = self._db.execute(
            "SELECT id, text FROM chunks WHERE id NOT IN (SELECT rowid FROM chunks_stems)"
        ).fetchall()
        if missing:
            with self._db:
                self._db.executemany(
                    "INSERT INTO chunks_stems(rowid, stems) VALUES (?, ?)",
                    [(cid, _STEMMER.text(text)) for cid, text in missing],
                )

    # -- writing ------------------------------------------------------------
    def is_current(self, item_key: str, signature: str) -> bool:
        row = self._db.execute(
            "SELECT signature, embedder FROM docs WHERE item_key = ?", (item_key,)
        ).fetchone()
        if row is None or row[0] != signature:
            return False
        # A keyword-only run keeps vectors made earlier; a run with an
        # embedder redoes items that were stored with another one (or none).
        return self.embedder is None or _same_model(row[1], self.embedder.id)

    def put(self, item_key: str, library: int | None, signature: str, chunks: list[Chunk]) -> None:
        """Replace everything stored for one item."""
        vectors: list[bytes | None] = [None] * len(chunks)
        if self.embedder and chunks:
            vectors = [_normalized(v) for v in self.embedder.embed([c.text for c in chunks])]
        with self._db:
            self._db.execute("DELETE FROM docs WHERE item_key = ?", (item_key,))
            self._db.execute(
                "INSERT INTO docs(item_key, library, signature, embedder, chunk_count, indexed_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (item_key, library, signature, self.embedder.id if self.embedder else None,
                 len(chunks), time.time()),
            )
            for c, v in zip(chunks, vectors):
                cid = self._db.execute(
                    "INSERT INTO chunks(item_key, page, ord, text, vec) VALUES (?, ?, ?, ?, ?)",
                    (item_key, c.page, c.order, c.text, v),
                ).lastrowid
                self._db.execute(
                    "INSERT INTO chunks_stems(rowid, stems) VALUES (?, ?)", (cid, _STEMMER.text(c.text))
                )
        self._matrix = None

    def remove(self, item_key: str) -> None:
        with self._db:
            self._db.execute("DELETE FROM docs WHERE item_key = ?", (item_key,))
        self._matrix = None

    def keys_in_library(self, library: int) -> set[str]:
        return {r[0] for r in self._db.execute("SELECT item_key FROM docs WHERE library = ?", (library,))}

    def keys(self) -> set[str]:
        return {r[0] for r in self._db.execute("SELECT item_key FROM docs")}

    # -- reading ------------------------------------------------------------
    def status(self) -> dict:
        docs, chunks = self._db.execute(
            "SELECT COUNT(*), COALESCE(SUM(chunk_count), 0) FROM docs"
        ).fetchone()
        vectors = self._db.execute("SELECT COUNT(*) FROM chunks WHERE vec IS NOT NULL").fetchone()[0]
        embedders = [r[0] for r in self._db.execute("SELECT DISTINCT embedder FROM docs") if r[0]]
        return {
            "path": str(self.path),
            "items": docs,
            "passages": chunks,
            "withVectors": vectors,
            "storedEmbedders": embedders,
            "queryEmbedder": self.embedder.id if self.embedder else None,
            "mode": "hybrid" if self.embedder and vectors else "keyword",
        }

    def _keyword(self, query: str, limit: int, scope: set[str] | None) -> list[int]:
        stems = sorted({st for w in _WORD.findall(query) if len(w) > 1 for st in _STEMMER.word(w)})
        if not stems:
            return []
        match = " OR ".join(f'"{st}"' for st in stems)
        sql = "SELECT rowid FROM chunks_stems WHERE chunks_stems MATCH ? ORDER BY bm25(chunks_stems)"
        ids = []
        for (cid,) in self._db.execute(sql, (match,)):
            if scope is None or self._item_of(cid) in scope:
                ids.append(cid)
                if len(ids) >= limit:
                    break
        return ids

    def _item_of(self, chunk_id: int) -> str:
        return self._db.execute("SELECT item_key FROM chunks WHERE id = ?", (chunk_id,)).fetchone()[0]

    def _load_matrix(self):
        import numpy as np

        count = self._db.execute("SELECT COUNT(*) FROM chunks WHERE vec IS NOT NULL").fetchone()[0]
        if self._matrix and self._matrix[2] == count:
            return self._matrix
        rows = self._db.execute("SELECT id, vec FROM chunks WHERE vec IS NOT NULL ORDER BY id").fetchall()
        dims = {len(v) for _, v in rows}
        if len(dims) > 1:
            raise ValueError("the index mixes embedding sizes: rebuild it with one model")
        matrix = (
            np.frombuffer(b"".join(v for _, v in rows), dtype="float32").reshape(len(rows), -1)
            if rows else np.zeros((0, 0), dtype="float32")
        )
        self._matrix = (matrix, [i for i, _ in rows], count)
        return self._matrix

    def _semantic(self, query: str, limit: int, scope: set[str] | None) -> list[int]:
        if not self.embedder:
            return []
        matrix, ids, _ = self._load_matrix()
        if not ids:
            return []
        import numpy as np

        q = np.frombuffer(_normalized(self.embedder.embed([query])[0]), dtype="float32")
        if q.shape[0] != matrix.shape[1]:
            raise ValueError("query embedding size differs from the stored one: rebuild the index")
        scores = matrix @ q
        order = np.argsort(-scores)
        out: list[int] = []
        for pos in order:
            cid = ids[int(pos)]
            if scope is None or self._item_of(cid) in scope:
                out.append(cid)
                if len(out) >= limit:
                    break
        return out

    def search(
        self, query: str, *, limit: int = 10, scope: set[str] | None = None, depth: int = 50
    ) -> list[dict]:
        """Best passages for ``query``, fused from keyword and vector rankings.

        ``scope`` restricts the search to those item keys.
        """
        self.semantic_error = None
        try:
            semantic = self._semantic(query, depth, scope)
        except (OSError, httpx_errors()) as exc:  # server off, wrong network: keep working on keywords
            semantic = []
            self.semantic_error = f"{type(exc).__name__}: {exc}"[:160]
        rankings = {"keyword": self._keyword(query, depth, scope), "semantic": semantic}
        fused: dict[int, float] = {}
        via: dict[int, list[str]] = {}
        for name, ids in rankings.items():
            for rank, cid in enumerate(ids):
                fused[cid] = fused.get(cid, 0.0) + 1.0 / (RRF_K + rank + 1)
                via.setdefault(cid, []).append(name)
        hits = []
        for cid in sorted(fused, key=fused.get, reverse=True):
            item_key, page, text = self._db.execute(
                "SELECT item_key, page, text FROM chunks WHERE id = ?", (cid,)
            ).fetchone()
            if is_noise(text):  # also covers passages indexed before the filter existed
                continue
            hits.append({"key": item_key, "page": page, "text": text,
                         "score": round(fused[cid], 4), "via": via[cid]})
            if len(hits) >= max(1, limit):
                break
        return hits
