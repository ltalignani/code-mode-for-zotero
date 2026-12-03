# Changelog

All notable changes are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.2.2] - 2026-12-03

### Added
- Claude plugin in `plugin/`: the MCP server launched by `uvx code-mode-for-zotero==0.2.2`, a skill that tells Claude when to use `passages()`, `search()` and the other functions and how to cite pages, and settings for the database path and the embeddings endpoint. `.claude-plugin/marketplace.json` makes it installable from this repository.
- `code-mode-for-zotero` command, the same as `code-mode-zotero`, so `uvx code-mode-for-zotero` works.

### Changed
- numpy is a core dependency; the `embeddings` extra is kept but adds nothing.
- An empty `ZOTERO_*` variable, or one left as `${...}`, counts as unset. An empty `ZOTERO_MCP_LIBRARY` stopped the server before.

## [0.2.1] - 2026-12-02

### Fixed
- Embeddings returned as base64-encoded int8 strings, the only format Perplexity's `/v1/embeddings` offers, are now decoded. Indexing with `pplx-embed-v1-*` failed before.

### Documentation
- README and PRIVACY.md describe using a hosted embeddings API, with Perplexity as the example, and what it receives.

## [0.2.0] - 2026-12-01

### Added
- `get_item` marks an item that is in the trash with `inTrash: true` (searches already leave the trash out).
- `import zotero` works inside scripts and gives the same API object; two of four models tested start scripts that way.
- Benchmark (`bench/`): a reproducible 200-article Zotero library built from CC BY PLOS papers, with hard cases, and 31 tasks with reference answers.

### Added (API)
- `zotero.collections()` (with paths such as "Mosquitoes/Aedes"), `zotero.libraries()` (with item counts) and `zotero.tags()`.
- `search(collection=...)` takes a collection name as well as a key, and raises an error listing the collections when the name is unknown, instead of returning nothing. `search(library=...)` filters by library name or id.

- `ZOTERO_MCP_INDEXING=off` withholds `rag_index` from scripts, so the passage index is built only from the command line.

### Changed
- `search` returns 50 records by default instead of 10, and its documentation says that exactly `limit` records means there may be more. In the benchmark, models took the first 10 hits for the whole answer.
- The `search_api` tool is renamed `api_docs`, and both tool descriptions now say that the `zotero.*` functions are called inside `execute` code. In the first benchmark pass, gpt-oss-120b called `search_api` as if it searched the library (224 calls against 70 to `execute`) and called `passages` and `get_item` as tools, which used up its turns. The definitions grow from about 260 to 350 tokens.

- The `execute` description says when to use `passages()` (what papers say) and when `search()` (finding items), and its example prints passages whole. The earlier example sliced them to 200 characters, models copied it, and answers lay past the cut. Definitions: about 420 tokens.

### Fixed
- The embedder stored in the index is identified by its model name only. It used to include the endpoint URL, so the same model reached at a new address (a laptop moving between networks) made `--index` recompute every vector. Indexes built by 0.1 are recognised.
- The tests of the `zotero.*` API (30) and of PDF extraction (29) were left out of 0.1.0 or skipped; they run again. PyMuPDF and reportlab are test-only dependencies.

## [0.1.0] - 2026-11-28

First release as a standalone project, extracted from a fork of Zotero MCP 0.17.4.

### Added
- MCP server with two tools, `search_api` and `execute`, in code mode.
- Read API for scripts: `search`, `get_item` (Zotero keys, citation keys, Better BibTeX keys, all libraries), `fulltext` and `find` with page numbers, `passages`, `rag_index`, `rag_status`.
- Sandbox for scripts: separate process, allowlisted calls, `sandbox-exec` on macOS (including Homebrew and Xcode Pythons), network namespace on Linux, resource limits, `--check-sandbox`.
- Passage index in SQLite: page-bound passages, reference lists and tables filtered, FTS5 over French and English stems, optional embeddings from any OpenAI-compatible endpoint, reciprocal rank fusion, keyword fallback when the endpoint is down. `--index`, `--index --force`, `--check-embeddings`.

### Removed (compared with Zotero MCP)
- The 38 per-operation tools, write operations, the Zotero web API path, WebDAV, the Zotero browser plugin, ChromaDB semantic search and the online schema refresh. The server reads only local files and makes no network call except to the embeddings endpoint you configure.
