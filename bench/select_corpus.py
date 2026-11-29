"""Pick the articles of the test library from PLOS and write bench/corpus.json.

Every PLOS article is published under CC BY 4.0, so the PDFs can be
downloaded and the library shared with reviewers. Topics follow the
use-cases: vector genomics and insecticide resistance (the core), close
neighbours that compete for the same queries, and unrelated papers that a
good search must leave out.

    python bench/select_corpus.py            # writes bench/corpus.json

The selection is deterministic for a given PLOS index: queries, sort order
and counts are fixed below. Re-running months later may give other papers;
the committed corpus.json is the reference.
"""

from __future__ import annotations

import html
import json
import re
import sys
import time
from pathlib import Path

import httpx

API = "https://api.plos.org/search"
FIELDS = "id,title_display,author_display,journal,publication_date,abstract,volume,issue,eissn"

# (topic, query, how many). Order matters: a paper found by an earlier topic
# is not counted again.
TOPICS = [
    ("aedes-genomics", 'title:("Aedes aegypti" OR "Aedes albopictus") AND (genome OR genomic OR "population genetics" OR transcriptome)', 30),
    ("aedes-resistance", 'title:(Aedes) AND title:(insecticide OR pyrethroid OR kdr OR resistance)', 15),
    ("anopheles-genomics", 'title:(Anopheles) AND (genome OR genomic OR "population structure" OR "gene flow")', 25),
    ("anopheles-resistance", 'title:(Anopheles) AND title:(insecticide OR pyrethroid OR kdr OR resistance OR "bed nets")', 20),
    ("arbovirus-vector", 'title:(dengue OR Zika OR chikungunya) AND title:(mosquito OR vector OR competence OR transmission)', 20),
    ("other-vectors", 'title:(Culex OR "sand fly" OR sandfly OR tick OR Glossina OR triatomine) AND (genome OR population OR resistance)', 20),
    ("plasmodium-genomics", 'title:(Plasmodium) AND title:(genome OR genomic OR "drug resistance" OR population)', 15),
    ("methods", 'title:("genome assembly" OR "variant calling" OR "long reads" OR "Hi-C" OR "population genomics") AND NOT title:(mosquito OR Aedes OR Anopheles)', 15),
    ("distractor", 'title:(Arabidopsis OR neurons OR "coral reef" OR "deep learning" OR "climate change" OR economics)', 40),
]

MAX_YEAR, MIN_YEAR = 2025, 2012


def clean(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", text or ""))).strip()


def search(query: str, rows: int) -> list[dict]:
    params = {
        "q": query,
        "fq": f'doc_type:full AND article_type:"Research Article" AND publication_date:[{MIN_YEAR}-01-01T00:00:00Z TO {MAX_YEAR}-12-31T23:59:59Z]',
        "fl": FIELDS,
        "rows": rows,
        "sort": "counter_total_all desc",  # most viewed first: stable and on-topic
        "wt": "json",
    }
    response = httpx.get(API, params=params, timeout=60)
    response.raise_for_status()
    return response.json()["response"]["docs"]


def main() -> int:
    seen: set[str] = set()
    corpus = []
    for topic, query, count in TOPICS:
        docs = search(query, count * 3)
        taken = 0
        for doc in docs:
            doi = doc["id"]
            if doi in seen or "/annotation/" in doi or not doc.get("abstract") or not doc.get("journal"):
                continue
            seen.add(doi)
            corpus.append({
                "doi": doi,
                "topic": topic,
                "title": clean(doc["title_display"]),
                "authors": [clean(a) for a in doc.get("author_display", [])],
                "journal": clean(doc["journal"]),
                "date": doc["publication_date"][:10],
                "volume": doc.get("volume"),
                "issue": doc.get("issue"),
                "abstract": clean(" ".join(doc["abstract"])),
                "license": "CC BY 4.0",
                "pdf_url": f"https://journals.plos.org/{journal_slug(doi)}/article/file?id={doi}&type=printable",
            })
            taken += 1
            if taken == count:
                break
        print(f"{topic:22s} {taken:3d}/{count}", file=sys.stderr)
        time.sleep(1)  # the PLOS API asks for no more than one request per second or so
    out = Path(__file__).with_name("corpus.json")
    out.write_text(json.dumps(corpus, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"{len(corpus)} articles -> {out}", file=sys.stderr)
    return 0


def journal_slug(doi: str) -> str:
    code = doi.split("journal.")[1].split(".")[0]
    return {"pntd": "plosntds", "pone": "plosone", "ppat": "plospathogens", "pgen": "plosgenetics",
            "pbio": "plosbiology", "pcbi": "ploscompbiol", "pmed": "plosmedicine",
            "pclm": "climate", "pgph": "globalpublichealth", "pwat": "water", "pdig": "digitalhealth",
            "pstr": "sustainabilitytransformation", "pcsy": "complexsystems", "pmen": "mentalhealth"}.get(code, "plosone")


if __name__ == "__main__":
    sys.exit(main())
