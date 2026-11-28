# Security

## Reporting a vulnerability

Please report security problems privately, through GitHub's "Report a vulnerability" button on this repository (Security tab), rather than in a public issue. We aim to acknowledge reports within 7 days and to publish a fix or a mitigation within 30 days for confirmed issues.

## What the sandbox protects against

Scripts are written by a language model, and the text of your PDFs can contain instructions aimed at that model. The server therefore treats every script as untrusted:

- The script runs in a separate process with no database connection. Every `zotero.*` call goes back to the server over a pipe, and only the public read-only functions are answered, with JSON arguments.
- On macOS, the process runs under `sandbox-exec`: no network, no file writes, no new processes, no reading of your home folder or `/Volumes`. This is the only configuration reported as fully isolated.
- On Linux, the process runs in an empty network namespace. Files and processes are not restricted, so the server refuses to run scripts there unless `ZOTERO_MCP_SANDBOX=relaxed` is set.
- On every platform: CPU time, file size (zero), core dumps, run time (1 to 120 s) and output size are limited; memory is limited on Linux.

Run `code-mode-zotero --check-sandbox` to see what your machine provides. It tries to reach the network, write a file, create a folder, list your home folder, start a process and call a function that does not exist, and reports each result.

## What it does not protect against

- A model that answers you with false information, including information planted in a PDF. Check citations against the page they cite.
- Anything your MCP client itself is allowed to do.
- A compromised Python installation or a malicious dependency. Install from PyPI, where releases are built by GitHub Actions with Trusted Publishing.

## Supported versions

Only the latest release receives fixes during the 0.x series.
