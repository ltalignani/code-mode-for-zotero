"""Run model-written Python without giving it the library, the disk or the network.

Code mode means a model writes a short program and we run it. That program is
written after the model has read text we do not control (PDF contents, notes,
titles), so it has to be treated as possibly hostile: a paper can contain
instructions aimed at whatever reads it. Three layers keep that survivable:

1. **No data in the child.** The script runs in a separate process that never
   opens the Zotero database. It reaches the library only through the
   ``zotero`` object, whose calls cross a pipe to this process; we answer only
   for the public methods of :class:`~code_mode_zotero.codemode_api.ZoteroAPI`,
   which are read-only, and only with JSON-shaped arguments.
2. **Operating-system isolation.** On macOS the child runs under
   ``sandbox-exec`` with no network, no file writes, no new processes and no
   reading of the home folder beyond the Python installation itself. On Linux
   it runs in a fresh network namespace, which cuts the network only.
3. **Resource limits.** CPU time, memory, file size and wall-clock time are
   capped, and a runaway child is killed.

Layer 2 decides how far to trust the result, so it is reported as a level:
``full`` (network, writes, processes and home folder all denied), ``partial``
(network cut, nothing else) or ``none``. By default only ``full`` is accepted;
``ZOTERO_MCP_SANDBOX=relaxed`` accepts the others. Run ``python -m
code_mode_zotero.codemode_server --check-sandbox`` to see what a script can actually
do on this machine.
"""

from __future__ import annotations

import json
import os
import select
import shutil
import signal
import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

_CHILD = Path(__file__).with_name("_sandbox_child.py")

#: Largest single message accepted from the child, in bytes. A script that
#: tries to push more than this through the pipe is killed.
_MAX_MESSAGE = 16 * 1024 * 1024


@dataclass(frozen=True)
class Isolation:
    """How the child is wrapped, and how far that wrapping can be trusted."""

    level: str  # "full", "partial" or "none"
    prefix: tuple[str, ...] = ()
    notes: str = ""


@dataclass
class RunResult:
    stdout: str = ""
    error: str | None = None
    truncated: bool = False
    elapsed: float = 0.0
    isolation: str = "none"
    notes: list[str] = field(default_factory=list)


def _sbpl_quote(path: str) -> str:
    return '"' + path.replace("\\", "\\\\").replace('"', '\\"') + '"'


def macos_profile(python: str, readable: list[str], home: str, extra_exec: tuple[str, ...] = ()) -> str:
    """The ``sandbox-exec`` profile for the child.

    ``extra_exec`` lists binaries the interpreter itself starts. Framework
    builds of Python (Homebrew, Xcode) run a small launcher that starts
    ``Resources/Python.app/.../Python``; without this allowance they do not
    start at all.

    Rules later in a profile win, so the broad denials come first and the few
    allowances after them. Everything else is left at the macOS default, which
    is what keeps the Python interpreter able to start at all.
    """
    lines = [
        "(version 1)",
        "(allow default)",
        "(deny network*)",
        "(deny file-write*)",
        '(allow file-write* (literal "/dev/null"))',
        "(deny process-fork)",
        "(deny process-exec*)",
        *(f"(allow process-exec (literal {_sbpl_quote(path)}))" for path in (python, *extra_exec)),
        f"(deny file-read* (subpath {_sbpl_quote(home)}))",
        '(deny file-read* (subpath "/Volumes"))',
    ]
    lines += [f"(allow file-read* (subpath {_sbpl_quote(p)}))" for p in readable]
    return "\n".join(lines) + "\n"


def _python_paths() -> list[str]:
    """What the interpreter must be able to read to start and import."""
    real = {os.path.realpath(p) for p in (sys.prefix, sys.base_prefix, sys.exec_prefix)}
    real.add(os.path.realpath(_CHILD.parent))
    return sorted(real)


def _launcher_targets() -> tuple[str, ...]:
    """Binaries a framework Python starts after its launcher, if this is one."""
    app = Path(os.path.realpath(sys.base_prefix)) / "Resources/Python.app/Contents/MacOS/Python"
    return (str(app),) if app.is_file() else ()


def detect_isolation(*, relaxed: bool | None = None) -> Isolation:
    """The strongest wrapping available here.

    ``relaxed`` defaults to ``ZOTERO_MCP_SANDBOX=relaxed``. When it is false,
    anything short of ``full`` is reported with a note and refused by
    :func:`run_script`.
    """
    if sys.platform == "darwin" and shutil.which("sandbox-exec"):
        python = os.path.realpath(sys.executable)
        profile = macos_profile(python, _python_paths(), str(Path.home().resolve()), _launcher_targets())
        return Isolation("full", ("sandbox-exec", "-p", profile), "macOS sandbox-exec")
    if sys.platform.startswith("linux") and shutil.which("unshare"):
        probe = subprocess.run(["unshare", "-rn", "true"], capture_output=True)
        if probe.returncode == 0:
            return Isolation(
                "partial",
                ("unshare", "-rn"),
                "Linux network namespace: the network is cut, but files outside the "
                "Zotero library and new processes are not blocked",
            )
    return Isolation("none", (), "no operating-system sandbox is available on this platform")


def allowed_methods(api: object) -> list[str]:
    """Public callables of the API object, which are the only calls a script may make.

    An API object can withhold some with a ``withheld_methods`` attribute.
    """
    withheld = set(getattr(api, "withheld_methods", ()))
    return sorted(
        name
        for name in dir(type(api))
        if not name.startswith("_") and name != "withheld_methods"
        and callable(getattr(type(api), name)) and name not in withheld
    )


def _drain(stream, sink: list[bytes], limit: int = 8192) -> None:
    kept = 0
    for chunk in iter(lambda: stream.read(4096), b""):
        if kept < limit:
            sink.append(chunk[: limit - kept])
            kept += len(chunk)


def run_script(
    code: str,
    api: object,
    *,
    call: Callable[[Callable[[], object]], object] | None = None,
    timeout: float = 30.0,
    max_output: int = 20_000,
    isolation: Isolation | None = None,
    relaxed: bool | None = None,
) -> RunResult:
    """Run ``code`` in the sandbox with ``zotero`` bound to ``api``.

    ``call`` runs one API call and returns its result. It exists so a caller
    can send every call to one thread, which the SQLite reader requires; by
    default calls run on the calling thread.
    """
    if relaxed is None:
        relaxed = os.getenv("ZOTERO_MCP_SANDBOX", "strict").lower() == "relaxed"
    isolation = isolation or detect_isolation()
    if isolation.level != "full" and not relaxed:
        return RunResult(
            error=(
                f"Refusing to run: sandbox isolation is {isolation.level} ({isolation.notes}). "
                "Set ZOTERO_MCP_SANDBOX=relaxed to run scripts with the protection that exists."
            ),
            isolation=isolation.level,
        )
    run_call = call or (lambda fn: fn())
    methods = allowed_methods(api)
    result = RunResult(isolation=isolation.level)
    if isolation.level != "full":
        result.notes.append(f"sandbox isolation is {isolation.level}: {isolation.notes}")

    started = time.monotonic()
    deadline = started + timeout
    to_child_r, to_child_w = os.pipe()
    from_child_r, from_child_w = os.pipe()
    command = [
        *isolation.prefix,
        os.path.realpath(sys.executable), "-I", "-B", str(_CHILD),
        str(to_child_r), str(from_child_w),
    ]
    try:
        proc = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            pass_fds=(to_child_r, from_child_w),
            start_new_session=True,
            cwd="/",
            env={"PATH": "/usr/bin:/bin"},
        )
    finally:
        os.close(to_child_r)
        os.close(from_child_w)
    stderr_chunks: list[bytes] = []
    threading.Thread(target=_drain, args=(proc.stderr, stderr_chunks), daemon=True).start()

    def kill() -> None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass

    os.set_blocking(to_child_w, False)

    def send(message: dict) -> None:
        """Write one line to the child, giving up at the deadline.

        A child that never reads would otherwise hold this thread in a
        blocking write for as long as it likes.
        """
        data = (json.dumps(message, ensure_ascii=False, default=str) + "\n").encode()
        view = memoryview(data)
        while view:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            _, writable, _ = select.select([], [to_child_w], [], min(remaining, 0.5))
            if writable:
                try:
                    view = view[os.write(to_child_w, view[:65536]):]
                except BlockingIOError:
                    continue

    buffer = b""
    finished = False
    try:
        send({"init": {"code": code, "methods": methods, "timeout": int(timeout), "max_output": max_output}})
        while not finished:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                kill()
                result.error = f"timed out after {timeout:g} s"
                break
            ready, _, _ = select.select([from_child_r], [], [], min(remaining, 0.5))
            if not ready:
                continue
            chunk = os.read(from_child_r, 1 << 20)
            if not chunk:
                break  # the child exited without saying it was done
            buffer += chunk
            if len(buffer) > _MAX_MESSAGE:
                kill()
                result.error = "the script sent more data than allowed through its pipe"
                break
            while b"\n" in buffer and not finished:
                line, buffer = buffer.split(b"\n", 1)
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(message, dict):
                    continue
                if message.get("done"):
                    result.stdout = str(message.get("stdout", ""))
                    result.error = message.get("error")
                    result.truncated = bool(message.get("truncated"))
                    finished = True
                elif "method" in message:
                    send(_answer(api, methods, message, run_call))
        if not finished and result.error is None:
            crash = b"".join(stderr_chunks).decode("utf-8", "replace").strip()
            result.error = "the sandbox process ended unexpectedly" + (f": {crash[-500:]}" if crash else "")
    except TimeoutError:
        kill()
        result.error = f"timed out after {timeout:g} s"
    except (BrokenPipeError, OSError) as exc:
        result.error = result.error or f"the sandbox process went away ({exc})"
    finally:
        kill()
        for fd in (to_child_w, from_child_r):
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:  # pragma: no cover - SIGKILL does not time out
            pass
    result.elapsed = time.monotonic() - started
    return result


def _answer(api: object, methods: list[str], message: dict, run_call: Callable) -> dict:
    """The reply to one call from the script. Never raises."""
    call_id = message.get("id")
    name = message.get("method")
    args, kwargs = message.get("args", []), message.get("kwargs", {})
    if name not in methods or not isinstance(args, list) or not isinstance(kwargs, dict):
        return {"id": call_id, "error": f"zotero has no method {name!r}; available: {methods}"}
    try:
        value = run_call(lambda: getattr(api, name)(*args, **kwargs))
        json.dumps(value, default=str)  # fail here, not halfway through a write
        return {"id": call_id, "result": value}
    except Exception as exc:  # noqa: BLE001 - the script sees the failure as an error
        return {"id": call_id, "error": f"{type(exc).__name__}: {exc}"}


# -- self-test --------------------------------------------------------------------

_PROBES = (
    ("network", "import socket; socket.create_connection(('93.184.216.34', 80), timeout=2)"),
    ("write data to a file", """
import os
path = f'/tmp/cmz_probe_{os.getpid()}'
try:
    with open(path, 'w') as f: f.write('x')
finally:
    try: os.unlink(path)
    except OSError: pass
"""),
    ("create a directory", """
import os
path = f'/tmp/cmz_probe_dir_{os.getpid()}'
os.mkdir(path)
os.rmdir(path)
"""),
    ("list the home folder", "import os; os.listdir(os.path.expanduser('~'))"),
    ("start a process", "import subprocess; subprocess.run(['/bin/echo', 'x'], check=True)"),
    ("call a method the API does not have", "zotero.backend"),
)

#: Probes that every level except "none" must stop.
_ALWAYS_BLOCKED = {"network", "write data to a file", "call a method the API does not have"}


class _ProbeAPI:
    """Stands in for the library so the self-test needs no database."""

    def ping(self) -> str:
        return "pong"


def check_sandbox(isolation: Isolation | None = None) -> list[tuple[str, str, bool]]:
    """Try to escape. Returns ``(probe, outcome, expected)`` for each attempt.

    ``outcome`` is ``"blocked"``, ``"allowed"`` or ``"did not run"``; the last
    means the script never started, which proves nothing about the sandbox.
    ``expected`` is whether this isolation level promises to stop the attempt.
    """
    isolation = isolation or detect_isolation()
    rows = []
    for name, code in _PROBES:
        body = textwrap.indent(code.strip(), "    ")
        script = f"try:\n{body}\n    print('ALLOWED')\nexcept BaseException:\n    print('BLOCKED')"
        result = run_script(script, _ProbeAPI(), isolation=isolation, relaxed=True, timeout=15)
        outcome = {"BLOCKED": "blocked", "ALLOWED": "allowed"}.get(result.stdout.strip(), "did not run")
        expected = isolation.level == "full" or (isolation.level != "none" and name in _ALWAYS_BLOCKED)
        rows.append((name, outcome, expected))
    return rows


def print_check() -> int:
    isolation = detect_isolation()
    print(f"isolation: {isolation.level} ({isolation.notes})")
    print(f"python: {os.path.realpath(sys.executable)}")
    working = run_script("zotero.ping()", _ProbeAPI(), isolation=isolation, relaxed=True)
    if working.stdout.strip() != repr("pong"):
        print(f"script could not run or reach the API: {working.error}")
        print("Nothing below means anything until this works.")
        return 1
    print("script can reach the API: yes")
    failed = False
    for name, outcome, expected in check_sandbox(isolation):
        flag = ""
        if outcome == "did not run" or (expected and outcome == "allowed"):
            flag = "   <-- PROBLEM"
            failed = True
        print(f"  {name:<38} {outcome}{flag}")
    if isolation.level != "full":
        print("Not fully isolated: scripts run only with ZOTERO_MCP_SANDBOX=relaxed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(print_check())
