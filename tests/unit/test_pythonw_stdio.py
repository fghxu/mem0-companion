"""TC-PYW-08/09/10 + TC-DIS-07 — pythonw stdio safety and unknown-action tolerance.

Authority: SPEC §3.10 (R-PYW-04/05), DESIGN §6.4 (stdio safety), §6.5 (dispatcher
routing), §6.8 (installer self-test), TEST-PLAN §3 and §15.

``pythonw.exe`` allocates no console: when the parent supplies no handles, CPython sets
``sys.stdin``/``stdout``/``stderr`` to ``None``. Every hook path must survive that, and a
hook must never exit non-zero (DESIGN §19) — including for an action we do not know.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from mem0_adapter import dispatcher, install

DISPATCHER = ROOT / "adapter" / "mem0_adapter" / "dispatcher.py"


@pytest.fixture
def isolated_data(tmp_path, monkeypatch):
    """Point every config lookup at a throwaway data dir."""
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(data))
    return data


def payload() -> dict:
    return {
        "hook_event_name": "sessionStart",
        "session_id": "pyw-stdio-test",
        "cwd": str(Path.cwd()),
        "prompt": "",
    }


# ------------------------------------------------------------------ TC-PYW-08


def test_pyw_08_self_test_with_bogus_interpreter_reports_not_ok(tmp_path):
    res = install.self_test_hook(
        str(tmp_path / "definitely-not-python.exe"), DISPATCHER, timeout=10
    )
    assert res["ok"] is False
    assert res["exit"] != 0 or res["error"]


def test_pyw_08b_self_test_installer_aborts_on_failure(tmp_path):
    """The installer must not write hooks for an interpreter that cannot run them."""
    res = install.self_test_hook(
        str(tmp_path / "nope.exe"), DISPATCHER, timeout=10
    )
    assert res["ok"] is False
    # The verdict is a dict, never an exception — the installer turns it into exit != 0.
    assert install.install_gate_ok([("hook self-test", res["ok"])]) is False


def test_pyw_08c_self_test_passes_with_the_real_interpreter():
    res = install.self_test_hook(sys.executable, DISPATCHER, timeout=60)
    assert res["ok"] is True, res
    assert res["exit"] == 0


def test_pyw_08d_self_test_accepts_empty_or_json_stdout():
    """stdout must be empty or exactly one JSON object (DESIGN §6.4/§6.8)."""
    assert install._parses_as_json_object("") is False
    assert install._parses_as_json_object('{"a": 1}') is True
    assert install._parses_as_json_object("not json") is False
    assert install._parses_as_json_object('[1, 2]') is False


# ------------------------------------------------------------------ TC-PYW-09


def test_pyw_09_dispatcher_survives_none_stdout(isolated_data, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", None)
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    rc = dispatcher.main(["session-start"])
    assert rc == 0
    assert "no-stdout" in (isolated_data / "plugin-errors.log").read_text(encoding="utf-8")


def test_pyw_09b_no_stdout_marker_appears_once(isolated_data, monkeypatch):
    monkeypatch.setattr(sys, "stdin", None)
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    assert dispatcher.main(["session-start"]) == 0
    text = (isolated_data / "plugin-errors.log").read_text(encoding="utf-8")
    assert text.count("no-stdout") == 1


def test_pyw_09c_empty_payload_routes_as_unknown_and_exits_zero(isolated_data, monkeypatch):
    """stdin present but empty (pythonw with a closed pipe) must not crash (§6.4)."""

    class EmptyStdin:
        @staticmethod
        def read():
            return ""

    monkeypatch.setattr(sys, "stdin", EmptyStdin())
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    assert dispatcher.main(["session-start"]) == 0


def test_pyw_09e_real_subprocess_with_closed_stdio_exits_zero(isolated_data):
    """Proves the contract the way the harness does: a child with no stdio handles."""
    code = (
        "import sys; sys.stdin=None; sys.stdout=None; sys.stderr=None; "
        "sys.path.insert(0, r'{root}'); sys.path.insert(0, r'{core}'); "
        "from mem0_adapter import dispatcher; "
        "raise SystemExit(dispatcher.main(['session-start']))"
    ).format(root=ROOT / "adapter", core=ROOT / "adapter" / "core")
    import os

    env = dict(os.environ)
    env["MEM0_CODE_DATA_DIR"] = str(isolated_data)
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        timeout=120,
        env=env,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    assert b"Traceback" not in proc.stderr


# ------------------------------------------------------------------ TC-PYW-10


def test_pyw_10c_no_module_writes_directly_to_sys_stderr():
    """Static R-PYW-04 guard: diagnostics go through ``platforms.log_stderr`` only.

    A bare ``print(msg, file=sys.stderr)`` raises ``AttributeError`` under pythonw when
    stderr is None, and a bare ``print(msg)`` corrupts the single JSON object stdout is
    allowed to carry. Centralising the write is what makes both impossible.
    """
    import re

    pkg = ROOT / "adapter" / "mem0_adapter"
    offenders: list[str] = []
    for py in sorted(pkg.rglob("*.py")):
        rel = py.relative_to(ROOT).as_posix()
        if rel.endswith("mem0_adapter/platforms.py"):
            continue  # the one place allowed to touch stderr
        for lineno, line in enumerate(py.read_text(encoding="utf-8").splitlines(), 1):
            if "file=sys.stderr" in line or "file=sys.stdout" in line:
                offenders.append(f"{rel}:{lineno}: {line.strip()}")
    assert not offenders, "unguarded stdio write(s):\n" + "\n".join(offenders)


@pytest.mark.parametrize(
    "module_name",
    [
        "mem0_adapter.capture",
        "mem0_adapter.local_swap",
        "mem0_adapter.install",
        "mem0_adapter.archive_index",
        "mem0_adapter.dedupe",
        "mem0_adapter.backfill",
        "mem0_adapter.eval",
    ],
)
def test_pyw_10_log_helpers_survive_none_stderr(module_name, monkeypatch, capsys):
    """No exception, and nothing leaks to stdout either.

    ``print(msg, file=None)`` silently targets sys.stdout, so a naive None-guard would
    "pass" while corrupting the one JSON object stdout is allowed to carry (DESIGN §6.4).
    """
    import importlib

    module = importlib.import_module(module_name)
    monkeypatch.setattr(sys, "stderr", None)
    module._log("diagnostic that must not raise")  # must not raise
    assert capsys.readouterr().out == ""


def test_pyw_10b_log_failure_survives_none_stderr(isolated_data, monkeypatch):
    monkeypatch.setattr(sys, "stderr", None)
    dispatcher._log_failure(_Cfg(isolated_data), RuntimeError("boom"))
    text = (isolated_data / "plugin-errors.log").read_text(encoding="utf-8")
    assert "boom" in text


class _Cfg:
    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir


# ------------------------------------------------------------------ TC-DIS-07


def test_dis_07_unknown_action_exits_zero_and_logs(isolated_data, monkeypatch):
    monkeypatch.setattr(
        sys, "stdin", _Stdin(json.dumps({"hook_event_name": "sessionStart", "session_id": "s"}))
    )
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    assert dispatcher.main(["totally-unknown-action"]) == 0
    text = (isolated_data / "plugin-errors.log").read_text(encoding="utf-8")
    assert "totally-unknown-action" in text


def test_dis_07b_missing_action_exits_zero(isolated_data, monkeypatch):
    monkeypatch.setattr(sys, "stdin", _Stdin(""))
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    assert dispatcher.main([]) == 0


class _Stdin:
    def __init__(self, text: str) -> None:
        self._text = text

    def read(self) -> str:
        return self._text
