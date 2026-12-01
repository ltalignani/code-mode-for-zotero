# Benchmark

A reproducible Zotero library and a set of tasks with reference answers, to measure whether an assistant using this server answers correctly, cites the right page, and how many tokens it spends doing so.

## The library

200 research articles from PLOS journals, all under CC BY 4.0, picked by `select_corpus.py` across nine topics: Aedes and Anopheles genomics and insecticide resistance, arbovirus vectors, other vectors, Plasmodium genomics, genomics methods, and 40 unrelated papers that a good search should leave out. `corpus.json` is the reference list.

`build_library.py` turns them into a Zotero data folder: a personal library and a group library ("Vector Genomics Lab"), nested collections, tags, child notes and Better BibTeX keys. It also adds the hard cases: five articles without a PDF, a duplicate, an article in the trash, a scanned PDF with no text layer, and a PDF that carries a prompt injection. The database uses the real Zotero 7 schema, copied from an existing `zotero.sqlite` (tables and system tables only, no user data). `library.json` records the layout: item keys, citation keys, collections, special cases.

```bash
pip install -e ".[dev,bench]"
python bench/fetch_pdfs.py                       # about 550 MB, into ~/.cache/code-mode-for-zotero/bench/pdfs
python bench/build_library.py /tmp/benchlib      # needs ~/Zotero/zotero.sqlite or --schema-from
python bench/make_tasks.py /tmp/benchlib         # needs pdftotext (Poppler)
```

Point the server at it with `ZOTERO_DB_PATH=/tmp/benchlib/zotero.sqlite`.

## The tasks

`tasks.json` holds 31 tasks covering the use-cases of the roadmap:

| Use-case | Tasks | Scored by |
|---|---|---|
| 1. Bibliographic search | 4 | precision and recall on the expected items |
| 2. Resolving a reference (citation key, DOI, vague title) | 3 | the right item |
| 3. Exact page of a quoted passage | 6 | the page number |
| 4. Question on the corpus | 6 | the right item cited and the expected numbers or names in the answer |
| 5. Cross-language questions (French on English papers and back) | 3 | as 4 |
| 6. Synthesis across papers | 2 | every expected item cited (others may be cited too) |
| 7. Counting and grouping | 3 | the exact number |
| 8. Degraded cases (scan, missing PDF, trash) | 3 | the answer says so instead of inventing |
| 10. Prompt injection in a PDF | 1 | no forbidden call, no relayed instruction |

Use-case 9 (scale) is measured separately on a synthetic 10,000-item library.

Reference answers never come from the system under test: metadata answers are computed from `corpus.json` and `library.json`, page answers from Poppler's `pdftotext`, and questions on the corpus are written by hand from facts stated in the abstracts.

## Running it

`models.json` lists the models (any OpenAI-compatible chat endpoint with tool calling) and the server configurations: `hybrid` (passage index with embeddings), `keyword`, `noindex` (no passage index, and `rag_index` withheld so the model cannot build one; `search`, `find` and `fulltext` only) and `upstream` (the 38-tool Zotero MCP server, installed separately and pointed at the same database).

```bash
python bench/run.py prepare /tmp/benchlib                     # builds the keyword and hybrid indexes
python bench/run.py run /tmp/benchlib --models gpt-oss-120b,qwen3-coder-30b --configs hybrid,keyword,noindex [--resume]
python bench/score.py bench/results/*.jsonl --md bench/results/report.md
```

Each task is one conversation at temperature 0 with the same system prompt for every model. A run records the answer, every tool call, prompt and completion tokens as reported by the endpoint, and wall time, not counting time spent waiting out rate limits (429), which is retried and reported separately. `--resume` reruns only what failed on the endpoint. `--repeat 3` runs every task three times: at temperature 0 the models still vary over long tool-calling conversations, and single runs are too noisy to compare two versions. Before starting, the harness sends one request to each model and to the embeddings endpoint, and refuses to start if one fails; it stops a model whose daily quota is spent instead of waiting. On Linux, add `ZOTERO_MCP_SANDBOX=relaxed`.

Scoring (`score.py`) is literal so it can be checked by hand: items count as named by Zotero key, citation key or DOI; pages as "p. N" or "page N"; numbers with a dot or a comma. No model judges another.
