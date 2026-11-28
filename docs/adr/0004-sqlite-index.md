# 4. Passage index in one SQLite file

Date: 2026-11-28 · Status: accepted

**Context.** A personal library is tens of thousands of passages. A vector database is one more service to run.

**Decision.** One SQLite file: FTS5 over French and English stems for keywords, float32 vectors in a BLOB column compared by brute force with numpy, reciprocal rank fusion. Embeddings come from any OpenAI-compatible endpoint the user chooses.

**Consequences.** No extra service, a few milliseconds per query at this scale, index portable as one file. Changing the embedding model means rebuilding the index.
