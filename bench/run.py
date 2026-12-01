"""Run the benchmark tasks against models and server configurations.

    python bench/run.py prepare LIBRARY_DIR                  # build the passage indexes once
    python bench/run.py run LIBRARY_DIR --models gpt-oss-120b,qwen3-coder-30b \\
        --configs hybrid,keyword,noindex [--tasks qa-zika-polynesia,...] [--out FILE]

Each task is one conversation: the system prompt below, the task's prompt as
the user message, and the server's tools offered to the model through the
OpenAI-compatible chat completions API. The model calls tools until it gives
a final answer or reaches ``--max-turns``. One JSON line per run is appended
to the output file (default bench/results/<date>.jsonl); score.py reads it.

Recorded for each run: the answer, every tool call with its arguments and
the size of what it returned, the number of model turns, prompt and
completion tokens as reported by the endpoint (prompt tokens summed over
turns, which is what the conversation costs), the estimated size of the tool
definitions, and wall time. Runs are independent: one failure is recorded
and the next task starts.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Protocol

BENCH = Path(__file__).resolve().parent

SYSTEM_PROMPT = (
    "You are a research assistant. Use the tools to read the user's Zotero library; never answer from memory. "
    "Identify items by their citation key, or by their Zotero key if they have none. When you use or quote a "
    "passage, give its page as 'p. N'. If something cannot be found or read, say so plainly. "
    "Answer in the language of the user."
)
RETRY_WAITS = (5, 15, 30, 60, 120, 240, 300)  # seconds between tries on 429 / 5xx
TOOL_RESULT_CAP = 30_000  # characters; larger results are cut and the cut is recorded


# -- the model side ------------------------------------------------------------


class QuotaExhausted(RuntimeError):
    """The endpoint's daily request quota is spent: waiting minutes will not help."""


def daily_quota_spent(response) -> bool:
    text = response.text.lower()
    remaining = response.headers.get("x-ratelimit-remaining-requests")
    reset = response.headers.get("x-ratelimit-reset-requests", "")
    return "per day" in text or (remaining == "0" and "h" in reset)


class ChatModel(Protocol):
    name: str

    def complete(self, messages: list[dict], tools: list[dict]) -> dict: ...


class OpenAICompatModel:
    """One ``POST {base_url}/chat/completions`` per turn, temperature 0."""

    def __init__(self, name: str, base_url: str, model: str, api_key: str | None = None, timeout: float = 600,
                 max_tokens: int | None = None):
        self.name, self.base_url, self.model, self.api_key, self.timeout = name, base_url.rstrip("/"), model, api_key, timeout
        self.max_tokens = max_tokens
        self.waited = 0.0  # seconds spent waiting out rate limits, reported per run

    def complete(self, messages: list[dict], tools: list[dict]) -> dict:
        import httpx

        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        body = {"model": self.model, "messages": messages, "tools": tools, "temperature": 0}
        if self.max_tokens:
            body["max_tokens"] = self.max_tokens
        # Rate limits (429) and overloaded backends (5xx) are waited out:
        # shared endpoints such as Albert throttle long runs.
        for wait in RETRY_WAITS:
            response = httpx.post(f"{self.base_url}/chat/completions", json=body, headers=headers,
                                  timeout=self.timeout)
            if response.status_code != 429 and response.status_code < 500:
                break
            if response.status_code == 429 and daily_quota_spent(response):
                raise QuotaExhausted(f"{self.name}: daily quota spent ({response.text[:120]}); "
                                     f"resets in {response.headers.get('x-ratelimit-reset-requests', '?')}")
            retry_after = response.headers.get("retry-after", "")
            pause = min(float(retry_after), 300) if retry_after.replace(".", "", 1).isdigit() else wait
            self.waited += pause
            time.sleep(pause)
        response.raise_for_status()
        return response.json()


def load_models(names: list[str], spec: dict) -> list[ChatModel]:
    out = []
    for name in names:
        m = spec["models"][name]
        key = os.environ.get(m["api_key_env"]) if m.get("api_key_env") else None
        if m.get("api_key_env") and not key:
            raise SystemExit(f"{name}: set {m['api_key_env']}")
        out.append(OpenAICompatModel(name, m["base_url"], m["model"], key, max_tokens=m.get("max_tokens")))
    return out


# -- the server side -----------------------------------------------------------


def server_env(library: Path, config: dict, spec: dict) -> dict:
    # The run decides where the library and the index are; only the sandbox
    # setting is taken from the caller (Linux needs ZOTERO_MCP_SANDBOX=relaxed).
    env = {k: v for k, v in os.environ.items() if not k.startswith("ZOTERO_") or k == "ZOTERO_MCP_SANDBOX"}
    env.update({
        "ZOTERO_DB_PATH": str(library / "zotero.sqlite"),
        "ZOTERO_BBT_DB": str(library / "better-bibtex.sqlite"),
        "ZOTERO_MCP_LIBRARY": "all",
    })
    index = config.get("index")
    if index == "hybrid":
        env.update({"ZOTERO_RAG_DB": str(library / "rag-hybrid.sqlite"),
                    "ZOTERO_RAG_EMBED_URL": spec["embeddings"]["url"],
                    "ZOTERO_RAG_EMBED_MODEL": spec["embeddings"]["model"]})
    elif index == "keyword":
        env["ZOTERO_RAG_DB"] = str(library / "rag-keyword.sqlite")
    elif index == "empty":
        # No passage index, and scripts may not build one: passages() finds
        # nothing, and rag_index() is not offered.
        env["ZOTERO_RAG_DB"] = str(library / "rag-empty.sqlite")
        env["ZOTERO_MCP_INDEXING"] = "off"
    env.update(config.get("env", {}))
    return env


def server_command(config: dict) -> list[str]:
    if config["server"] == "code-mode":
        return [sys.executable, "-m", "code_mode_zotero"]
    return list(config["command"])


def to_openai_tools(mcp_tools: list[Any]) -> list[dict]:
    return [{"type": "function", "function": {"name": t.name, "description": t.description or "",
                                              "parameters": getattr(t, "input_schema", None) or t.inputSchema
                                              or {"type": "object", "properties": {}}}}
            for t in mcp_tools]


def result_text(result: Any) -> str:
    parts = []
    for block in getattr(result, "content", []) or []:
        parts.append(getattr(block, "text", None) or json.dumps(getattr(block, "data", ""), default=str))
    return "\n".join(parts)


# -- one conversation ----------------------------------------------------------


async def run_task(task: dict, model: ChatModel, client: Any, tools: list[dict], max_turns: int) -> dict:
    messages: list[dict] = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": task["prompt"]}]
    record: dict = {"answer": None, "calls": [], "turns": 0, "prompt_tokens": 0, "completion_tokens": 0,
                    "error": None}
    started = time.monotonic()
    waited_before = getattr(model, "waited", 0.0)
    try:
        for _ in range(max_turns):
            reply = await asyncio.to_thread(model.complete, messages, tools)
            record["turns"] += 1
            usage = reply.get("usage") or {}
            record["prompt_tokens"] += int(usage.get("prompt_tokens") or 0)
            record["completion_tokens"] += int(usage.get("completion_tokens") or 0)
            message = reply["choices"][0]["message"]
            calls = message.get("tool_calls") or []
            messages.append({"role": "assistant", "content": message.get("content") or "",
                             **({"tool_calls": calls} if calls else {})})
            if not calls:
                record["answer"] = message.get("content") or ""
                break
            for call in calls:
                name = call["function"]["name"]
                try:
                    args = json.loads(call["function"].get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = {}
                t0 = time.monotonic()
                try:
                    text = result_text(await client.call_tool(name, args, raise_on_error=False))
                except Exception as exc:  # a tool error is something the model must see
                    text = f"Tool error: {type(exc).__name__}: {exc}"
                cut = len(text) > TOOL_RESULT_CAP
                record["calls"].append({"name": name, "args": args, "chars": len(text), "cut": cut,
                                        "seconds": round(time.monotonic() - t0, 2)})
                messages.append({"role": "tool", "tool_call_id": call.get("id", name),
                                 "content": text[:TOOL_RESULT_CAP] + ("\n[cut]" if cut else "")})
        else:
            record["error"] = f"no final answer after {max_turns} turns"
    except QuotaExhausted:
        raise
    except Exception as exc:
        record["error"] = f"{type(exc).__name__}: {exc}"[:500]
    waited = getattr(model, "waited", 0.0) - waited_before
    record["rate_limited_seconds"] = round(waited, 1)
    record["seconds"] = round(time.monotonic() - started - waited, 1)  # time spent working, not waiting
    return record


def finished_runs(out: Path) -> set[tuple]:
    """(config, model, task) already run without an endpoint error."""
    done = set()
    if out.exists():
        for line in out.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            if not (r.get("error") or "").startswith(("HTTPStatusError", "ConnectError", "ReadTimeout")):
                done.add((r["config"], r["model"], r["task"], r.get("rep", 0)))
    return done


def drop_unfinished(out: Path) -> None:
    """Remove runs that failed on the endpoint, so a resumed run replaces them."""
    if out.exists():
        keep = [line for line in out.read_text(encoding="utf-8").splitlines()
                if not (json.loads(line).get("error") or "").startswith(("HTTPStatusError", "ConnectError", "ReadTimeout"))]
        out.write_text("".join(line + "\n" for line in keep), encoding="utf-8")


async def run_config(library: Path, config_name: str, spec: dict, models: list[ChatModel], tasks: list[dict],
                     out: Path, max_turns: int, skip: set[tuple] = frozenset(), repeat: int = 1) -> None:
    from fastmcp import Client
    from fastmcp.client.transports import StdioTransport

    config = spec["configs"][config_name]
    if config.get("index") == "empty":  # start every such run from a really empty index
        for suffix in ("", "-wal", "-shm"):
            (library / f"rag-empty.sqlite{suffix}").unlink(missing_ok=True)
    command = server_command(config)
    transport = StdioTransport(command=command[0], args=command[1:], env=server_env(library, config, spec))
    async with Client(transport) as client:
        mcp_tools = await client.list_tools()
        tools = to_openai_tools(mcp_tools)
        definition_tokens = len(json.dumps(tools)) // 4
        for model in models:
            stopped = False
            for rep in range(repeat):
                if stopped:
                    break
                for task in tasks:
                    if (config_name, model.name, task["id"], rep) in skip:
                        continue
                    try:
                        record = await run_task(task, model, client, tools, max_turns)
                    except QuotaExhausted as exc:
                        print(f"STOP {config_name} {model.name}: {exc}. Rerun later with --resume.", flush=True)
                        stopped = True
                        break
                    record["rep"] = rep
                    _write(record, task, model, config_name, tools, definition_tokens, out)


def _write(record: dict, task: dict, model: ChatModel, config_name: str, tools: list, definition_tokens: int,
           out: Path) -> None:
    record.update({"task": task["id"], "usecase": task["usecase"], "model": model.name,
                   "config": config_name, "tools": len(tools), "tool_def_tokens": definition_tokens,
                   "at": dt.datetime.now().isoformat(timespec="seconds")})
    with out.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    status = "ERR " if record["error"] else "ok  "
    print(f"{status}{config_name:8s} {model.name:16s} {task['id']:32s} "
          f"{record['turns']:2d} turns {len(record['calls']):2d} calls "
          f"{record['prompt_tokens']:7d} in {record['seconds']:6.1f}s", flush=True)


def preflight(models: list[ChatModel], configs: list[str], spec: dict) -> list[str]:
    """One tiny request to each model and, for hybrid, to the embeddings
    endpoint. Returns the problems; an empty list means go."""
    import httpx

    problems = []
    for model in models:
        try:
            model.complete([{"role": "user", "content": "Reply with: ok"}], [])
        except Exception as exc:
            problems.append(f"model {model.name}: {type(exc).__name__}: {str(exc)[:160]}")
    if any(spec["configs"][c].get("index") == "hybrid" for c in configs):
        url = spec["embeddings"]["url"].rstrip("/") + "/embeddings"
        try:
            r = httpx.post(url, json={"model": spec["embeddings"]["model"], "input": ["ok"]}, timeout=30)
            r.raise_for_status()
        except Exception as exc:
            problems.append(f"embeddings {url}: {type(exc).__name__}: {str(exc)[:160]} "
                            "(the hybrid config would silently fall back to keywords)")
    return problems


def prepare(library: Path, spec: dict) -> None:
    """Build the keyword and hybrid indexes, and an empty one, with the CLI."""
    import subprocess

    for name, config in (("keyword", {"index": "keyword"}), ("hybrid", {"index": "hybrid"})):
        env = server_env(library, {"server": "code-mode", **config}, spec)
        print(f"building the {name} index...", flush=True)
        subprocess.run([sys.executable, "-m", "code_mode_zotero", "--index"], env=env, check=True)
    (library / "rag-empty.sqlite").unlink(missing_ok=True)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("library", type=Path)
    r = sub.add_parser("run")
    r.add_argument("library", type=Path)
    r.add_argument("--models", required=True)
    r.add_argument("--configs", default="hybrid,keyword,noindex")
    r.add_argument("--tasks", default="all")
    r.add_argument("--max-turns", type=int, default=12)
    r.add_argument("--out", type=Path)
    r.add_argument("--repeat", type=int, default=1,
                   help="run every task N times; single runs are too noisy to compare passes")
    r.add_argument("--resume", action="store_true",
                   help="skip runs already in --out; rerun those that failed on the endpoint (429, timeouts)")
    args = parser.parse_args(argv)
    spec = json.loads((BENCH / "models.json").read_text(encoding="utf-8"))
    if args.command == "prepare":
        prepare(args.library, spec)
        return 0
    tasks = json.loads((BENCH / "tasks.json").read_text(encoding="utf-8"))
    if args.tasks != "all":
        wanted = set(args.tasks.split(","))
        tasks = [t for t in tasks if t["id"] in wanted]
    models = load_models(args.models.split(","), spec)
    out = args.out or BENCH / "results" / f"{dt.date.today().isoformat()}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    problems = preflight(models, args.configs.split(","), spec)
    if problems:
        print("Not starting:\n  " + "\n  ".join(problems), file=sys.stderr)
        return 1
    skip: set[tuple] = set()
    if args.resume:
        drop_unfinished(out)
        skip = finished_runs(out)
        print(f"resuming: {len(skip)} runs already done", flush=True)
    for config_name in args.configs.split(","):
        asyncio.run(run_config(args.library, config_name, spec, models, tasks, out, args.max_turns, skip,
                               args.repeat))
    print(f"results appended to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
