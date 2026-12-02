# Privacy

Code Mode for Zotero runs on your computer and keeps your library there.

**What it reads.** Your local Zotero database (`zotero.sqlite`), the Better BibTeX database if you have one, and the attachment files in Zotero's storage folder. Only when an MCP client asks it to, through a script the model wrote.

**What it stores.** A passage index and a cache of text extracted from your PDFs, both in your home folder (paths in the README). Delete them at any time; they are rebuilt on demand. Nothing is written to your Zotero library.

**What leaves your computer.**

- To the AI assistant you use (Claude, ChatGPT or another MCP client): whatever the scripts print, which is what the model asked for. That assistant's own privacy policy applies to it.
- To the embeddings endpoint you configure with `ZOTERO_RAG_EMBED_URL`, if any: the text of passages when the index is built, and your search queries. Point it at a server on your own machine or network (LM Studio, Ollama) to keep this local. A hosted API (Perplexity, OpenAI, Albert) receives that text and applies its own privacy policy.
- Nothing else. No telemetry, no analytics, no update checks, no call to Zotero's servers.

**Personal data.** Your library may contain personal data (authors' names, your notes). The server processes it only on your computer and only to answer your requests. It is not intended for use by children.

Contact: open an issue at https://github.com/ltalignani/code-mode-for-zotero/issues
