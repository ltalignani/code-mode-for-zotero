# Code Mode for Zotero

Lets Claude read the Zotero library on your computer: find references by title, author, tag or collection, open a paper, and find the passages that answer a question, each with its citation key and page number. It reads Zotero's database directly, so Zotero does not need to be running, and it never changes your library.

Code Mode for Zotero is an independent project. It is not made, endorsed or supported by Zotero or the Corporation for Digital Scholarship.

## How it works

The plugin starts a local MCP server with two tools. Instead of one tool per operation, Claude writes a short Python script that calls a `zotero` object (`search`, `get_item`, `fulltext`, `find`, `passages`) and prints what it needs. Scripts run in a separate process, sandboxed on macOS with `sandbox-exec` and on Linux in an empty network namespace, with time, CPU and output limits. Only what a script prints reaches Claude. The plugin also includes a skill that tells Claude when to use each function and how to cite pages.

## Requirements

- macOS or Linux. Windows is not supported: scripts cannot be isolated there.
- [uv](https://docs.astral.sh/uv/), which runs the server: `curl -LsSf https://astral.sh/uv/install.sh | sh`. The plugin starts it with `uvx code-mode-for-zotero==<version>`, which downloads the package and its dependencies from PyPI the first time.
- Zotero 7 with its data on the same computer.

## Install

In Claude Code:

```
/plugin marketplace add ltalignani/code-mode-for-zotero
/plugin install code-mode-for-zotero@code-mode-for-zotero
```

Or from a terminal, in one step: `claude plugin install code-mode-for-zotero --marketplace ltalignani/code-mode-for-zotero`.

To set the options from a terminal:

```bash
echo '{"embed_url":"http://127.0.0.1:1234/v1","embed_model":"text-embedding-bge-m3"}' \
  | claude plugin configure code-mode-for-zotero@code-mode-for-zotero --values-stdin
```

## Settings

When you enable the plugin you are asked for four optional values. Leave them all empty for keyword search on a library in the default place.

- **Zotero database**: path to `zotero.sqlite`, if Zotero's data folder was moved.
- **Embeddings endpoint**, **model** and **API key**: an OpenAI-compatible `/v1/embeddings` server for search by meaning, such as LM Studio at `http://127.0.0.1:1234/v1` with `text-embedding-bge-m3`.

## Build the passage index

Passage search needs an index, built once from a terminal and refreshed when you add papers:

```bash
uvx code-mode-for-zotero==0.2.2 --index
```

Set `ZOTERO_RAG_EMBED_URL` and `ZOTERO_RAG_EMBED_MODEL` in that terminal first if you use embeddings. Without an index Claude can still search metadata and read papers one by one.

## What it runs, reads, writes and sends

- **Runs**: the MCP server through `uvx`, and one sandboxed Python process per script.
- **Reads**: `zotero.sqlite` (read-only), `better-bibtex.sqlite` if present, and the attachment files in Zotero's storage folder.
- **Writes**: the passage index in `~/.local/share/code-mode-for-zotero/` and a cache of extracted text in `~/.cache/code-mode-for-zotero/`. Nothing in your Zotero folder.
- **Sends**: passage text and search queries to the embeddings endpoint you configure, if any, and nowhere else. No telemetry. `uvx` downloads the package from PyPI (`pypi.org`, `files.pythonhosted.org`) on first start.

Details: [privacy policy](https://github.com/ltalignani/code-mode-for-zotero/blob/main/PRIVACY.md), [security policy](https://github.com/ltalignani/code-mode-for-zotero/blob/main/SECURITY.md), [source and full documentation](https://github.com/ltalignani/code-mode-for-zotero).

## Authors

Loïc Talignani and Thierry Valéro. MIT licence. Derived from [Zotero MCP](https://github.com/54yyyu/zotero-mcp) by 54yyyu.
