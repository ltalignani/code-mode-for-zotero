"""Code Mode for Zotero: an MCP server with two tools instead of dozens.

``api_docs`` documents what scripts can call; ``execute`` runs a short
Python program it wrote, with a ``zotero`` object bound to
:class:`~code_mode_zotero.codemode_api.ZoteroAPI`. The model filters, sorts and
joins inside the program and only what it prints comes back, so a library of
any size costs the same few hundred tokens of tool definitions and no
intermediate results. See :mod:`code_mode_zotero.sandbox` for how the program is
contained.

Run it with ``code-mode-zotero`` (stdio). ``--check-sandbox`` reports what a
script can and cannot do on this machine.
"""

from __future__ import annotations

import argparse
import asyncio
import inspect
import os
import sys
from concurrent.futures import ThreadPoolExecutor

from fastmcp import FastMCP

from code_mode_zotero import sandbox
from code_mode_zotero.codemode_api import _NOT_BIBLIOGRAPHIC, ZoteroAPI

_RECORD_FIELDS = """\
Records returned by search() and get_item() are dicts. Keys with no value are
left out, so use .get():
  key, itemType, title, creators (list of "Last, First"; at most 10, with
  creatorCount giving the total when cut), year, doi, url, venue, tags,
  collections (collection keys), citationKey, library (name of the library
  the item is in). With detail="full": also abstractNote, volume, issue,
  pages, publisher, place, language, ISSN, ISBN, extra, dateAdded,
  dateModified, attachments (key, title, contentType, filename), noteCount.
Pages are numbered from 1, as printed on the document."""

_INSTRUCTIONS = (
    "Read-only access to the user's Zotero library through Python. Everything goes "
    "through execute: write code that calls zotero.search(), zotero.passages() and the "
    "other zotero.* functions, and print what you need. api_docs only documents those "
    "functions; it does not search the library."
)


def build_sections(api: object | type = ZoteroAPI) -> list[str]:
    """One text section per method a script may call, then the record fields.

    ``api`` is an API object, or a class for its default methods. Sections stay
    whole: a docstring has blank lines in it, so narrowing the list has to work
    on sections and not on paragraphs.
    """
    if isinstance(api, type):
        api = api.__new__(api)
        if isinstance(api, ZoteroAPI):  # the class default, as its __init__ would set it
            api.withheld_methods = ZoteroAPI(backend=object(), bbt=None, rag=None).withheld_methods
    api_class = type(api)
    sections = []
    for name in sandbox.allowed_methods(api):
        method = getattr(api_class, name)
        signature = str(inspect.signature(method)).replace("(self, ", "(").replace("(self)", "()")
        sections.append(f"zotero.{name}{signature}\n{inspect.getdoc(method) or ''}")
    return [*sections, _RECORD_FIELDS]


def build_docs(api_class: type = ZoteroAPI) -> str:
    """Signatures and docstrings of every public method, as text for the model."""
    return "\n\n".join(build_sections(api_class))


def _local_defaults() -> None:
    """This server reads the local database, so say so unless told otherwise.

    Without these two the shared client code looks for a Zotero web API key.
    A client such as Claude Desktop starts the server with only the variables
    in its own config, so they cannot be assumed to come from a shell profile.
    """
    _drop_blank_settings()
    os.environ.setdefault("ZOTERO_LOCAL", "true")
    os.environ.setdefault("ZOTERO_BACKEND", "sqlite")


def _drop_blank_settings() -> None:
    """Treat an empty ZOTERO_* variable as unset.

    A plugin passes every optional setting through, empty when the user left it
    blank, and some clients leave an unfilled ``${user_config.KEY}`` as it is.
    Either would otherwise override a default ("" as the embedding model).
    """
    for name, value in list(os.environ.items()):
        if name.startswith("ZOTERO_") and (not value.strip() or value.startswith("${")):
            del os.environ[name]


def _library_from_env() -> int | None:
    raw = os.getenv("ZOTERO_MCP_LIBRARY", "all").strip().lower()
    if raw in ("", "all"):
        return None
    try:
        return int(raw)
    except ValueError:
        raise SystemExit(f"ZOTERO_MCP_LIBRARY must be 'all', 0 or a group id, not {raw!r}") from None


def format_result(result: sandbox.RunResult) -> str:
    """What the model sees after a run."""
    parts: list[str] = []
    if result.stdout:
        parts.append(result.stdout.rstrip("\n"))
    if result.truncated:
        parts.append("[output cut: print less, or summarise in the program]")
    if result.error:
        parts.append(f"Error:\n{result.error}")
    if not parts:
        parts.append("(no output: print() what you want back, or end with an expression)")
    parts += [f"[{note}]" for note in result.notes]
    return "\n".join(parts)


def create_server(api: object | None = None) -> FastMCP:
    """The server. ``api`` is for tests; by default one is built on first use."""
    mcp = FastMCP("code-mode-for-zotero", instructions=_INSTRUCTIONS)
    # The SQLite reader belongs to the thread that opened it, so every library
    # call is made from this one thread however many scripts are running.
    library_thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="zotero-library")
    state: dict[str, object] = {}
    sections = build_sections(api if api is not None else ZoteroAPI)

    def get_api() -> object:
        if "api" not in state:
            state["api"] = api if api is not None else ZoteroAPI(library=_library_from_env())
        return state["api"]

    @mcp.tool
    async def api_docs(topic: str = "") -> str:
        """Documentation of the zotero.* Python functions available inside execute(): signatures, arguments and the fields of the records they return. This tool does not search the library; to find items or passages, call execute() with code such as print(zotero.search('aedes')). Give a function name or a word (for example 'passages') to narrow the documentation, or leave it empty for all of it."""
        words = topic.lower().split()
        blocks = [b for b in sections if all(w in b.lower() for w in words)]
        return "\n\n".join(blocks) or f"No documentation mentions {topic!r}. Call api_docs with no topic to see all of it."

    @mcp.tool
    async def execute(code: str, timeout_seconds: int = 30) -> str:
        """Run Python code that reads the user's Zotero library, and get back what it prints. In the code, a global `zotero` offers search(query, collection=, library=, tags=), collections(), libraries(), tags(), get_item(ref), fulltext(ref), find(ref, query) and passages(query). These are Python functions, not tools: call them inside your code. Use passages() for questions about what papers say: it searches the text of every PDF by meaning and returns whole passages with their page. Use search() to find items by title, author, year, tag or collection. Example: code="for h in zotero.passages('kdr resistance near cotton fields', limit=5): print(h.get('citationKey'), 'p.', h.get('page'), h['text'])". Print passages whole, since the answer is often past the first lines. Results are dicts and lists; only what you print (or a final bare expression) comes back. Read-only, no network or file access. See api_docs for arguments and record fields."""
        timeout = max(1, min(int(timeout_seconds), 120))

        def run() -> sandbox.RunResult:
            return sandbox.run_script(
                code,
                get_api(),
                call=lambda fn: library_thread.submit(fn).result(),
                timeout=timeout,
            )

        return format_result(await asyncio.to_thread(run))

    return mcp


def _check_embeddings() -> int:
    from code_mode_zotero.rag import OpenAICompatEmbedder

    embedder = OpenAICompatEmbedder.from_env()
    if embedder is None:
        print("ZOTERO_RAG_EMBED_URL is not set; the index would be keyword-only.")
        return 1
    print(f"endpoint: {embedder.base_url}  model: {embedder.model}")
    texts = ["résistance aux insecticides chez Aedes", "insecticide resistance in mosquitoes", "protein folding"]
    try:
        vectors = embedder.embed(texts)
    except Exception as exc:
        print(f"failed: {type(exc).__name__}: {exc}")
        print("Is the server running and the model loaded (LM Studio: Developer tab, Start Server)?")
        return 1

    def cosine(a, b):
        dot = sum(x * y for x, y in zip(a, b))
        return dot / ((sum(x * x for x in a) ** 0.5) * (sum(y * y for y in b) ** 0.5))

    near, far = cosine(vectors[0], vectors[1]), cosine(vectors[0], vectors[2])
    print(f"dimensions: {len(vectors[0])}")
    print(f"FR/EN same meaning: {near:.2f}   unrelated: {far:.2f}")
    if near <= far:
        print("The model does not rank a translation above an unrelated text: wrong model?")
        return 1
    return 0


def _build_index(force: bool = False) -> int:
    api = ZoteroAPI(library=_library_from_env())
    status = api.rag_status()
    print(f"index: {status['path']}  (mode: {'hybrid' if status['queryEmbedder'] else 'keyword'})", flush=True)

    def report(result: dict) -> None:
        print(f"  indexed {result['indexed']}, unchanged {result['unchanged']}, "
              f"metadata only {result['metadata only']}, errors {result['errors']}, "
              f"remaining {result['remaining']}", flush=True)
        for err in result.get("errorDetails", []):
            print(f"    {err['key']}: {err['error']}", file=sys.stderr)

    if force:
        # Every call starts from the first item, so a forced run walks explicit
        # slices of keys instead of asking for "everything" repeatedly.
        items = api.backend.list_items("-attachment", limit=1_000_000)
        keys = [i["key"] for i in items if (i.get("data") or {}).get("itemType") not in _NOT_BIBLIOGRAPHIC]
        while keys:
            batch, keys = keys[:20], keys[20:]
            while batch:
                result = api.rag_index(batch, max_seconds=60, force=True)
                report(result)
                batch = batch[len(batch) - result["remaining"]:]
                if result["remaining"] and not (result["indexed"] or result["metadata only"] or result["errors"]):
                    return 1
    else:
        while True:
            result = api.rag_index(max_seconds=60)
            report(result)
            if not result["remaining"]:
                break
            if not (result["indexed"] or result["metadata only"] or result["unchanged"]):
                break
    print(api.rag_status())
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="code-mode-zotero", description=__doc__.split("\n\n")[0])
    parser.add_argument("--check-sandbox", action="store_true", help="try to escape the sandbox and report")
    parser.add_argument("--relaxed", action="store_true",
                        help="run scripts even if the OS sandbox is partial (same as ZOTERO_MCP_SANDBOX=relaxed)")
    parser.add_argument("--index", action="store_true",
                        help="build or refresh the passage index (ZOTERO_RAG_EMBED_URL adds embeddings), then exit")
    parser.add_argument("--check-embeddings", action="store_true",
                        help="call the embeddings endpoint (ZOTERO_RAG_EMBED_*) once and report")
    parser.add_argument("--force", action="store_true", help="with --index: redo items that are already up to date")
    args = parser.parse_args(argv)
    _local_defaults()
    if args.check_embeddings:
        return _check_embeddings()
    if args.index:
        return _build_index(force=args.force)
    if args.relaxed:
        os.environ["ZOTERO_MCP_SANDBOX"] = "relaxed"
    if args.check_sandbox:
        return sandbox.print_check()
    create_server().run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
