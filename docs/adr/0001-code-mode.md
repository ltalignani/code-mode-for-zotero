# 1. Two tools and model-written scripts

Date: 2026-11-28 · Status: accepted

**Context.** Tool-per-operation Zotero servers put about 7,500 tokens of definitions in every conversation (38 tools) and route every intermediate result through the model.

**Decision.** Expose `search_api` and `execute`. The model reads the API on demand and writes a short Python script; only what the script prints comes back.

**Consequences.** About 230 tokens of definitions. Filtering and joining happen in code. Scripts must be contained (ADR 3), and the API must return small stable records rather than prose.
