"""TC-XPL-01..05 + TC-PYW-01..06 — cross-platform helpers and Windows interpreter choice.

Authority: SPEC §3.10 (R-XPL-01, R-PYW-01..03), DESIGN §6.3 (`platforms.hook_python`),
TEST-PLAN §2 and §3.

TC-PYW-07..10 (render_hooks + pythonw stdio safety) live in
``tests/unit/test_pythonw_stdio.py`` because they exercise the dispatcher, not this module.
"""
import os
import re
from pathlib import Path

import pytest

from mem0_adapter import platforms

ADAPTER_ROOT = Path(platforms.__file__).resolve().parent.parent


# ------------------------------------------------------------------ TC-XPL-01


def test_xpl_01_path_helpers_return_posix_strings_on_linux():
    home = "/home/frank"
    got = [
        platforms.data_dir(home=home, platform="linux"),
        platforms.venv_python("/opt/mem0-install", platform="linux"),
        platforms.hooks_file(home=home, platform="linux"),
        platforms.registry_path(home=home, platform="linux"),
    ]
    for value in got:
        assert isinstance(value, str)
        assert "\\" not in value, value
        assert value.startswith("/"), value


def test_xpl_01b_path_helpers_use_windows_layout_on_win32():
    got = platforms.venv_python(r"C:\git\ad-hoc\mem0-install", platform="win32")
    assert got.lower().endswith("\\scripts\\python.exe"), got
    assert "\\" in got
    assert platforms.data_dir(home=r"C:\Users\someone", platform="win32").startswith("C:")


def test_xpl_01c_path_helpers_use_macos_layout_on_darwin():
    got = platforms.venv_python("/Users/frank/mem0-install", platform="darwin")
    assert got == "/Users/frank/mem0-install/.venv/bin/python"


# ------------------------------------------------------------------ TC-XPL-02


def test_xpl_02_hook_python_unchanged_on_linux():
    exe = "/usr/bin/python3.11"
    assert platforms.hook_python(exe, mode="auto", platform="linux") == exe
    assert platforms.hook_python(exe, mode="pythonw", platform="linux") == exe
    assert platforms.hook_python(exe, mode="python", platform="linux") == exe


def test_xpl_02b_hook_python_unchanged_on_darwin():
    exe = "/usr/local/bin/python3"
    assert platforms.hook_python(exe, mode="auto", platform="darwin") == exe


# ------------------------------------------------------------------ TC-XPL-03


def test_xpl_03_expand_path_expands_tilde_and_host_env(tmp_path, monkeypatch):
    monkeypatch.setenv("MEM0_TEST_ROOT", str(tmp_path))
    assert platforms.expand_path("~").startswith(str(Path.home()))
    assert platforms.expand_path("$MEM0_TEST_ROOT/sub") == str(tmp_path / "sub")
    if os.name == "nt":
        assert platforms.expand_path("%MEM0_TEST_ROOT%\\sub") == str(tmp_path / "sub")
    else:
        # POSIX: %VAR% is not an expansion syntax and must survive untouched.
        assert platforms.expand_path("%MEM0_TEST_ROOT%/sub") == "%MEM0_TEST_ROOT%/sub"


def test_xpl_03b_expand_path_leaves_unknown_var_alone(tmp_path, monkeypatch):
    monkeypatch.delenv("MEM0_TEST_MISSING", raising=False)
    assert platforms.expand_path("$MEM0_TEST_MISSING/x") == os.path.normpath("$MEM0_TEST_MISSING/x")


# ------------------------------------------------------------------ TC-XPL-04


@pytest.mark.parametrize(
    "pattern",
    [r"C:\\Users\\", r"/home/[a-z0-9_.-]+/\.mem0", r"\\Users\\"],
    ids=["win-users", "posix-home-mem0", "users-segment"],
)
def test_xpl_04_no_hardcoded_user_paths_in_adapter(pattern):
    offenders = []
    for py in ADAPTER_ROOT.rglob("*.py"):
        rel = py.relative_to(ADAPTER_ROOT).as_posix()
        if rel.startswith("core/"):
            continue  # vendored tree is audited by sync_core --audit, not here
        text = py.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), 1):
            if re.search(pattern, line, re.IGNORECASE):
                offenders.append(f"{rel}:{lineno}: {line.strip()}")
    assert not offenders, "hardcoded user path(s):\n" + "\n".join(offenders)


# ------------------------------------------------------------------ TC-XPL-05


def test_xpl_05_registry_timestamps_are_utc_iso8601(tmp_path):
    from mem0_adapter.provenance import Registry

    reg = Registry(tmp_path / "provenance.db")
    reg.upsert_session(
        "m1",
        "s1",
        {"origin": "live", "source_agent": "copilot", "parser": "copilot-events",
         "parser_version": "1"},
    )
    row = reg.get_session("m1", "s1")
    for field in ("created_at", "updated_at"):
        value = row[field]
        assert value.endswith("Z") or value.endswith("+00:00"), f"{field}={value!r} is not UTC"
        assert re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", value), f"{field}={value!r}"
    reg.close()


def test_xpl_05b_utc_now_iso_is_not_naive_local_time():
    value = platforms.utc_now_iso()
    assert value.endswith("Z") or value.endswith("+00:00"), value


# ------------------------------------------------------------------ TC-PYW-01


def test_pyw_01_auto_prefers_sibling_pythonw(tmp_path):
    (tmp_path / "python.exe").write_text("", encoding="utf-8")
    (tmp_path / "pythonw.exe").write_text("", encoding="utf-8")
    got = platforms.hook_python(str(tmp_path / "python.exe"), mode="auto", platform="win32")
    assert got == str(tmp_path / "pythonw.exe")


# ------------------------------------------------------------------ TC-PYW-02


def test_pyw_02_extension_case_preserved(tmp_path):
    (tmp_path / "Python.EXE").write_text("", encoding="utf-8")
    (tmp_path / "pythonw.EXE").write_text("", encoding="utf-8")
    got = platforms.hook_python(str(tmp_path / "Python.EXE"), mode="auto", platform="win32")
    assert got == str(tmp_path / "pythonw.EXE")


# ------------------------------------------------------------------ TC-PYW-03


def test_pyw_03_missing_sibling_falls_back_and_warns(tmp_path):
    exe = tmp_path / "python.exe"
    exe.write_text("", encoding="utf-8")
    warnings: list[str] = []
    got = platforms.hook_python(
        str(exe), mode="auto", platform="win32", warnings=warnings
    )
    assert got == str(exe)
    assert warnings, "expected a loud warning when pythonw.exe is absent"
    assert any("pythonw" in w for w in warnings), warnings


# ------------------------------------------------------------------ TC-PYW-04


def test_pyw_04_mode_python_never_switches(tmp_path):
    (tmp_path / "python.exe").write_text("", encoding="utf-8")
    (tmp_path / "pythonw.exe").write_text("", encoding="utf-8")
    exe = str(tmp_path / "python.exe")
    assert platforms.hook_python(exe, mode="python", platform="win32") == exe


# ------------------------------------------------------------------ TC-PYW-05


def test_pyw_05_mode_pythonw_honoured_without_the_file(tmp_path):
    exe = tmp_path / "python.exe"
    exe.write_text("", encoding="utf-8")
    got = platforms.hook_python(str(exe), mode="pythonw", platform="win32")
    assert got == str(tmp_path / "pythonw.exe")
    assert not Path(got).exists()  # explicit user choice: no silent downgrade


# ------------------------------------------------------------------ TC-PYW-06


@pytest.mark.parametrize("plat", ["win32", "linux", "darwin"])
@pytest.mark.parametrize("launcher", ["py", "py.exe", "uv"])
def test_pyw_06_launcher_is_never_rewritten(plat, launcher, tmp_path):
    (tmp_path / "pythonw.exe").write_text("", encoding="utf-8")
    exe = str(tmp_path / launcher) if launcher != "py" else launcher
    assert platforms.hook_python(exe, mode="auto", platform=plat) == exe


def test_pyw_06b_invalid_mode_raises():
    with pytest.raises(ValueError):
        platforms.hook_python("python.exe", mode="pypy", platform="win32")
