# 2. Local first, no Zotero web API

Date: 2026-11-28 · Status: accepted

**Context.** The local `zotero.sqlite` holds every library and the PDFs are on disk; the web API needs a key, is paged, and cannot see unsynced files. Anthropic's directory accepts local servers inside a plugin; OpenAI accepts them only for allowlisted partners.

**Decision.** Read only local files. Drop the web API, WebDAV and write operations.

**Consequences.** No API key, works offline, much less code to audit. A hosted edition, if ever needed for OpenAI's public directory, would be a separate product.
