"""Model-written code runs in a separate process that can only call the API."""

import sys
import time

import pytest

from code_mode_zotero import sandbox
from code_mode_zotero.sandbox import Isolation, macos_profile, run_script


class Api:
    """Stands in for ZoteroAPI: public methods are callable, the rest is not."""

    def hello(self, name="world"):
        return {"greeting": f"hi {name}", "numbers": [1, 2, 3]}

    def boom(self):
        raise ValueError("nope")

    def big(self, n):
        return "x" * n

    @property
    def secret(self):
        return "not callable"

    def _private(self):
        return "hidden"


def run(code, **kw):
    kw.setdefault("relaxed", True)
    return run_script(code, Api(), **kw)


def test_script_calls_the_api_and_prints():
    out = run("r = zotero.hello('Loïc')\nprint(r['greeting'])")
    assert out.error is None and out.stdout == "hi Loïc\n"


def test_a_final_expression_is_printed_like_a_notebook_cell():
    assert run("x = 41\nx + 1").stdout == "42\n"
    assert run("print('a')\nNone").stdout == "a\n"


def test_errors_show_the_scripts_own_lines_only():
    out = run("x = 1\nzotero.boom()\n")
    assert 'File "<script>", line 2' in out.error and "zotero.boom()" in out.error
    assert "_sandbox_child" not in out.error
    assert out.error.endswith("ZoteroCallError: ValueError: nope")


def test_an_api_error_can_be_caught_by_the_script():
    out = run("try:\n    zotero.boom()\nexcept Exception as e:\n    print('caught', e)")
    assert out.stdout == "caught ValueError: nope\n" and out.error is None


def test_syntax_errors_are_reported_with_the_line():
    assert run("def f(:\n  pass").error.startswith("SyntaxError (line 1)")


@pytest.mark.parametrize("name", ["_private", "secret", "backend", "nothing", "__class__x"])
def test_only_public_methods_exist(name):
    out = run(f"zotero.{name}()")
    assert "AttributeError" in out.error and "hello" in out.error


def test_the_parent_refuses_calls_the_script_forges():
    api = Api()
    methods = sandbox.allowed_methods(api)
    assert methods == ["big", "boom", "hello"]
    bad = sandbox._answer(api, methods, {"id": 1, "method": "_private", "args": [], "kwargs": {}}, lambda f: f())
    assert "error" in bad and "result" not in bad
    worse = sandbox._answer(api, methods, {"id": 2, "method": "hello", "args": "x", "kwargs": {}}, lambda f: f())
    assert "error" in worse
    good = sandbox._answer(api, methods, {"id": 3, "method": "hello", "args": ["a"], "kwargs": {}}, lambda f: f())
    assert good["result"]["greeting"] == "hi a"


def test_an_endless_loop_is_killed_at_the_timeout():
    start = time.monotonic()
    out = run("while True: pass", timeout=2)
    assert out.error == "timed out after 2 s" and time.monotonic() - start < 8


def test_output_is_cut_and_says_so():
    out = run("print('y' * 5000)", max_output=100)
    assert out.truncated and len(out.stdout) == 100


def test_large_results_cross_the_pipe_both_ways():
    out = run("print(len(zotero.big(400_000)))")
    assert out.stdout == "400000\n"


def test_calls_go_through_the_callers_dispatcher():
    seen = []

    def dispatch(fn):
        seen.append(fn)
        return fn()

    run("zotero.hello()\nzotero.hello()", call=dispatch)
    assert len(seen) == 2


def test_a_script_cannot_write_data_to_disk(tmp_path):
    target = tmp_path / "out.txt"
    out = run(f"with open({str(target)!r}, 'w') as f:\n    f.write('x')")
    # Linux: the zero file-size limit raises OSError on write. macOS with
    # full isolation: sandbox-exec refuses the open, a PermissionError.
    assert "OSError" in out.error or "PermissionError" in out.error
    assert not target.exists() or target.stat().st_size == 0


@pytest.mark.skipif(sandbox.detect_isolation().level == "none", reason="no OS sandbox here")
def test_the_network_is_unreachable():
    out = run("import socket\nsocket.create_connection(('93.184.216.34', 80), timeout=2)")
    assert out.error and "Error" in out.error


def test_strict_mode_refuses_anything_short_of_full_isolation():
    partial = Isolation("partial", (), "test")
    refused = run_script("print(1)", Api(), isolation=partial, relaxed=False)
    assert refused.stdout == "" and "Refusing to run" in refused.error
    allowed = run_script("print(1)", Api(), isolation=partial, relaxed=True)
    assert allowed.stdout == "1\n" and allowed.notes and "partial" in allowed.notes[0]


def test_the_environment_variable_selects_the_mode(monkeypatch):
    partial = Isolation("partial", (), "test")
    monkeypatch.delenv("ZOTERO_MCP_SANDBOX", raising=False)
    assert "Refusing" in run_script("print(1)", Api(), isolation=partial).error
    monkeypatch.setenv("ZOTERO_MCP_SANDBOX", "relaxed")
    assert run_script("print(1)", Api(), isolation=partial).stdout == "1\n"


def test_macos_profile_denies_first_and_allows_python_after():
    profile = macos_profile("/opt/py/bin/python3", ["/opt/py", "/x/src"], "/Users/someone")
    lines = profile.splitlines()
    for rule in ("(deny network*)", "(deny file-write*)", "(deny process-fork)", "(deny process-exec*)"):
        assert rule in lines
    deny_home = lines.index('(deny file-read* (subpath "/Users/someone"))')
    allow_py = lines.index('(allow file-read* (subpath "/opt/py"))')
    assert deny_home < allow_py  # later rules win in a sandbox profile
    assert '(allow process-exec (literal "/opt/py/bin/python3"))' in lines


def test_macos_profile_lets_a_framework_python_start_its_real_binary():
    app = "/opt/homebrew/Cellar/python@3/Frameworks/Python.framework/Versions/3/Resources/Python.app/Contents/MacOS/Python"
    lines = macos_profile("/opt/py/bin/python3", ["/opt/py"], "/Users/x", (app,)).splitlines()
    assert f'(allow process-exec (literal "{app}"))' in lines
    assert '(allow process-exec (literal "/opt/py/bin/python3"))' in lines
    assert not any("/bin/echo" in line for line in lines)  # nothing else may be started


def test_macos_profile_quotes_awkward_paths():
    profile = macos_profile('/a "b"/python', [], "/Users/o'brien\\x")
    assert r'(literal "/a \"b\"/python")' in profile
    assert r'"/Users/o\'brien\\x"'.replace("\\'", "'") in profile


def test_macos_uses_sandbox_exec_when_present(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(sandbox.shutil, "which", lambda name: "/usr/bin/sandbox-exec")
    iso = sandbox.detect_isolation()
    assert iso.level == "full" and iso.prefix[:2] == ("sandbox-exec", "-p")
    assert "(deny network*)" in iso.prefix[2]


def test_no_sandbox_tool_means_no_isolation(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    assert sandbox.detect_isolation().level == "none"


def test_import_zotero_gives_the_same_api_object():
    result = run("import zotero\nimport zotero as z\nprint(z.hello('you')['greeting'])")
    assert result.error is None and result.stdout == "hi you\n"
