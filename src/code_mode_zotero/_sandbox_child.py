"""Child process that runs model-written code. Standard library only.

This file is run as a script (``python -I -B _sandbox_child.py IN OUT``) and
must not import anything from ``code_mode_zotero``: the child has no access to the
Zotero database, the library, or the network. Everything it can learn about
the library comes through the ``zotero`` object, whose methods forward each
call to the parent over a pipe and return the parent's JSON answer. The
parent decides which methods exist and checks every call.

Protocol, one JSON object per line:

parent -> child  ``{"init": {"code", "methods", "timeout", "max_output"}}``
child  -> parent ``{"id", "method", "args", "kwargs"}``       a call
parent -> child  ``{"id", "result"}`` or ``{"id", "error"}``  its answer
child  -> parent ``{"done": true, "stdout", "error", "truncated"}``

Nothing here is a security boundary on its own. The boundary is the operating
system sandbox the parent wraps this process in; the limits below only keep a
runaway script from hurting the machine when that sandbox is partial.
"""

from __future__ import annotations

import ast
import contextlib
import json
import linecache
import os
import sys
import traceback

_FILENAME = "<script>"


class ZoteroCallError(Exception):
    """The parent refused or failed a call made through ``zotero``."""


class _Bounded:
    """A text sink that keeps the first ``limit`` characters and counts the rest."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.parts: list[str] = []
        self.size = 0
        self.truncated = False

    def write(self, text: str) -> int:
        room = self.limit - self.size
        if room > 0:
            self.parts.append(text[:room])
            self.size += min(len(text), room)
        if len(text) > room:
            self.truncated = True
        return len(text)

    def flush(self) -> None:
        pass

    def getvalue(self) -> str:
        return "".join(self.parts)


def _apply_limits(cpu_seconds: int) -> None:
    try:
        import resource
    except ImportError:  # not POSIX
        return
    for name, value in (
        ("RLIMIT_CPU", cpu_seconds),
        ("RLIMIT_FSIZE", 0),  # no file can grow: writes fail with EFBIG
        ("RLIMIT_CORE", 0),
        ("RLIMIT_AS", 2 * 1024**3),  # enforced on Linux, ignored on macOS
    ):
        try:
            limit = getattr(resource, name)
            resource.setrlimit(limit, (value, value))
        except (ValueError, OSError):
            pass


class _Channel:
    def __init__(self, read_fd: int, write_fd: int) -> None:
        self._in = os.fdopen(read_fd, "r", encoding="utf-8", newline="\n")
        self._out = os.fdopen(write_fd, "w", encoding="utf-8", newline="\n")
        self._next = 0

    def send(self, message: dict) -> None:
        self._out.write(json.dumps(message, ensure_ascii=False) + "\n")
        self._out.flush()

    def receive(self) -> dict:
        line = self._in.readline()
        if not line:
            raise SystemExit(0)  # the parent went away
        return json.loads(line)

    def call(self, method: str, args: tuple, kwargs: dict):
        self._next += 1
        call_id = self._next
        self.send({"id": call_id, "method": method, "args": list(args), "kwargs": kwargs})
        while True:
            reply = self.receive()
            if reply.get("id") == call_id:
                break
        if "error" in reply:
            raise ZoteroCallError(reply["error"])
        return reply["result"]


class _Zotero:
    """Forwards method calls to the parent. Only listed methods exist."""

    def __init__(self, channel: _Channel, methods: list[str]) -> None:
        self._channel = channel
        self._methods = frozenset(methods)

    def __getattr__(self, name: str):
        if name.startswith("_") or name not in self._methods:
            raise AttributeError(f"zotero has no method {name!r}; available: {sorted(self._methods)}")

        def call(*args, **kwargs):
            return self._channel.call(name, args, kwargs)

        call.__name__ = name
        return call

    def __dir__(self):
        return sorted(self._methods)

    def __repr__(self) -> str:
        return f"<zotero: {', '.join(sorted(self._methods))}>"


def _run(code: str, namespace: dict) -> None:
    """Run ``code`` like a notebook cell: a final bare expression is printed."""
    lines = code.splitlines(keepends=True)
    linecache.cache[_FILENAME] = (len(code), None, lines, _FILENAME)  # so errors can show the line
    tree = ast.parse(code, _FILENAME, "exec")
    last = None
    if tree.body and isinstance(tree.body[-1], ast.Expr):
        last = ast.Expression(tree.body.pop().value)
    exec(compile(tree, _FILENAME, "exec"), namespace)
    if last is not None:
        value = eval(compile(last, _FILENAME, "eval"), namespace)
        if value is not None:
            print(repr(value))


def _format_error(exc: BaseException) -> str:
    """The error as the script's author needs it: their own frames only."""
    if isinstance(exc, SyntaxError):
        where = f"line {exc.lineno}" if exc.lineno else "script"
        return f"SyntaxError ({where}): {exc.msg}"
    own = [f for f in traceback.extract_tb(exc.__traceback__) if f.filename == _FILENAME]
    lines = ["Traceback (most recent call last):\n"] if own else []
    lines += traceback.StackSummary.from_list(own).format()
    lines += traceback.format_exception_only(type(exc), exc)
    return "".join(lines).rstrip()


def main(argv: list[str]) -> int:
    channel = _Channel(int(argv[1]), int(argv[2]))
    init = channel.receive()["init"]
    _apply_limits(int(init.get("timeout", 30)) + 5)

    sink = _Bounded(int(init.get("max_output", 20_000)))
    proxy = _Zotero(channel, init["methods"])
    # Models often begin with "import zotero"; let that give the same object
    # instead of a ModuleNotFoundError that costs them a turn.
    sys.modules["zotero"] = proxy  # type: ignore[assignment]
    namespace = {"__name__": "__main__", "zotero": proxy}
    error = None
    with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
        try:
            _run(init["code"], namespace)
        except SystemExit as exc:
            error = None if exc.code in (None, 0) else f"SystemExit: {exc.code}"
        except BaseException as exc:  # noqa: BLE001 - the script's failure is the result
            error = _format_error(exc)
    channel.send({"done": True, "stdout": sink.getvalue(), "error": error, "truncated": sink.truncated})
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
