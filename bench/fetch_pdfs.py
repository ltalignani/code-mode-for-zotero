"""Download the PDFs listed in bench/corpus.json into a cache folder.

    python bench/fetch_pdfs.py [CACHE_DIR]     # default: ~/.cache/code-mode-for-zotero/bench/pdfs

Files already present are skipped, so the script can be re-run after an
interruption. PDFs are not committed: they weigh several hundred megabytes.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import httpx

DEFAULT_CACHE = Path.home() / ".cache" / "code-mode-for-zotero" / "bench" / "pdfs"


def pdf_name(doi: str) -> str:
    return doi.replace("/", "_") + ".pdf"


def main(argv: list[str]) -> int:
    cache = Path(argv[0]) if argv else DEFAULT_CACHE
    cache.mkdir(parents=True, exist_ok=True)
    corpus = json.loads(Path(__file__).with_name("corpus.json").read_text(encoding="utf-8"))
    failed = []
    with httpx.Client(timeout=120, follow_redirects=True,
                      headers={"User-Agent": "code-mode-for-zotero benchmark (+https://github.com/ltalignani/code-mode-for-zotero)"}) as client:
        for n, article in enumerate(corpus, 1):
            target = cache / pdf_name(article["doi"])
            if target.exists() and target.stat().st_size > 10_000:
                continue
            try:
                response = client.get(article["pdf_url"])
                response.raise_for_status()
                if not response.content.startswith(b"%PDF"):
                    raise ValueError(f"not a PDF ({response.headers.get('content-type')})")
                target.write_bytes(response.content)
            except Exception as exc:
                failed.append((article["doi"], f"{type(exc).__name__}: {exc}"[:120]))
            if n % 20 == 0:
                print(f"{n}/{len(corpus)}", file=sys.stderr, flush=True)
            time.sleep(1)
    for doi, error in failed:
        print(f"FAILED {doi}: {error}", file=sys.stderr)
    print(f"{len(corpus) - len(failed)} PDFs in {cache}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
