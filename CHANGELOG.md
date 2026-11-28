# Changelog

All notable changes are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.0] - 2026-11-28

First release as a standalone project, extracted from a fork of Zotero MCP 0.17.4.

### Added
- MCP server with two tools, `search_api` and `execute`, in code mode.
- Read API for scripts: `search`, `get_item` (Zotero keys, citation keys, Better BibTeX keys, all libraries), `fulltext` and `find` with page numbers, `passages`, `rag_index`, `rag_status`.
- Sandbox for scripts: separate process, allowlisted calls, `sandbox-exec` on macOS (including Homebrew and Xcode Pythons), network namespace on Linux, resource limits, `--check-sandbox`.
- Passage index in SQLite: page-bound passages, reference lists and tables filtered, FTS5 over French and English stems, optional embeddings from any OpenAI-compatible endpoint, reciprocal rank fusion, keyword fallback when the endpoint is down. `--index`, `--index --force`, `--check-embeddings`.

### Removed (compared with Zotero MCP)
- The 38 per-operation tools, write operations, the Zotero web API path, WebDAV, the Zotero browser plugin, ChromaDB semantic search and the online schema refresh. The server reads only local files and makes no network call except to the embeddings endpoint you configure.
