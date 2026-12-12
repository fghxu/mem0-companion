"""TC-INS-10 — ``status --paths`` inventory (plan §25, R-OBS-02).

The plan asks for one thing: a single command that answers "where is everything and
is it there?". So every artefact the adapter owns must appear with
``exists``/``size``/``mtime``, and the two things a support engineer always asks for
first — the hooks file and the *resolved* hook interpreter — must be present too.

Red-first reason: no test asserted the full inventory. Only the ``worker_log`` entry
(batch G) and the secret-masking behaviour (TC-SEC-04) were pinned, so a spec could
be dropped from ``FILE_SPECS`` without anything failing.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from mem0_adapter import status as status_mod  # noqa: E402


# The artefacts named by the plan row, mapped onto the file names the adapter writes.
REQUIRED_LOGS_AND_DBS = {
    "config": "config.json",
    "install_state": "install-state.json",
    "registry": "provenance.db",
    "evidence": "evidence.sqlite3",
    "archive_index": "archive-index.db",
    "hooks_log": "logs/hooks.jsonl",
    "plugin_errors": "logs/plugin-errors.log",
    "bridge_log": "logs/bridge.log",
    "worker_log": "flush-worker.log",
}


def _make_data_dir(tmp_path: Path) -> Path:
    """A data dir holding every artefact, with distinct sizes for a sanity check."""
    data = tmp_path / "data"
    for i, rel in enumerate(REQUIRED_LOGS_AND_DBS.values(), start=1):
        path = data / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * (i * 7))
    return data


def test_ins_10_paths_reports_every_artefact_with_size_and_mtime(tmp_path, monkeypatch):
    data = _make_data_dir(tmp_path)
    hooks = tmp_path / "home" / ".copilot" / "hooks"
    hooks.mkdir(parents=True)
    (hooks / "mem0-adapter.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(data))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))

    report = status_mod.status_report(paths_only=True)

    # 1. the data dir itself
    assert report["data_dir"] == str(data)

    # 2. the resolved hook interpreter (R-PYW-03) — not just the configured mode
    assert report["hook_python_resolved"]

    # 3. every log/db, each with exists + size + mtime
    by_name = {e["name"]: e for e in report["files"]}
    assert set(REQUIRED_LOGS_AND_DBS) <= set(by_name), (
        f"missing artefacts: {sorted(set(REQUIRED_LOGS_AND_DBS) - set(by_name))}"
    )
    for name, rel in REQUIRED_LOGS_AND_DBS.items():
        entry = by_name[name]
        assert entry["exists"] is True, f"{name} should exist"
        assert Path(entry["path"]) == data / rel
        assert entry["size_bytes"] == len((data / rel).read_bytes())
        assert entry["mtime"], f"{name} has no last-write time"

    # 4. the hooks file lives in the same inventory, not in a separate section
    hooks_entry = by_name["hooks_file"]
    assert hooks_entry["exists"] is True
    assert hooks_entry["size_bytes"] == 2


def test_ins_10_paths_missing_files_degrade_to_exists_false(tmp_path, monkeypatch):
    """An empty data dir must still list every artefact (as missing), never raise."""
    data = tmp_path / "empty"
    data.mkdir()
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(data))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))

    report = status_mod.status_report(paths_only=True)
    by_name = {e["name"]: e for e in report["files"]}
    for name in REQUIRED_LOGS_AND_DBS:
        entry = by_name[name]
        if name == "registry":
            # Loading the config ensures the provenance registry exists, so this one
            # is legitimately present even in a fresh data dir. It must still be
            # reported with the full triple.
            assert entry["exists"] is True
            assert entry["size_bytes"] >= 0 and entry["mtime"]
            continue
        assert entry["exists"] is False, f"{name} should be reported as missing"
        assert "size_bytes" not in entry
        assert "mtime" not in entry


def test_ins_10_cli_paths_flag_prints_the_inventory(tmp_path, monkeypatch, capsys):
    """The plan row names the *command*, so pin the CLI surface too."""
    data = _make_data_dir(tmp_path)
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(data))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))

    assert status_mod.main(["--paths"]) == 0

    out = json.loads(capsys.readouterr().out)
    assert out["data_dir"] == str(data)
    assert "hooks_file" in {e["name"] for e in out["files"]}
    # --paths is the cheap mode: no registry scan, no hooks summary.
    assert "registry" not in out
    assert "hooks" not in out


# ------------------------------------------------- F2 (2026-12-11): legacy split dirs


def _make_legacy(tmp_path: Path, name: str, *, running: bool = False) -> Path:
    legacy = tmp_path / "home" / ".mem0" / name / "pending"
    legacy.mkdir(parents=True, exist_ok=True)
    (legacy / "job-1.json").write_text("{}", encoding="utf-8")
    if running:
        (legacy / "job-2.running").write_text("", encoding="utf-8")
    # A SQLite file that must NEVER be moved or merged.
    (legacy.parent / "evidence.sqlite3").write_text("keep", encoding="utf-8")
    return legacy


def test_f2_status_reports_legacy_data_dirs(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    _make_legacy(tmp_path, "mem0-plugin")
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(data))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    report = status_mod.status_report()
    legacy = {Path(e["path"]).name: e for e in report["legacy_data_dirs"]}
    assert "mem0-plugin" in legacy
    assert legacy["mem0-plugin"]["pending"] == 1


def test_f2_quarantine_moves_pending_only(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    legacy = _make_legacy(tmp_path, "copilot-plugin", running=True)
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(data))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    result = status_mod.quarantine_legacy()
    assert result["failed"] == []
    assert len(result["moved"]) == 2  # job-1.json + job-2.running
    target = data / "pending-quarantine"
    assert len(list(target.glob("*.json"))) == 1
    assert len(list(target.glob("*.running"))) == 1
    # the legacy pending dir is now empty; the SQLite file stays put (never merged)
    assert list(legacy.glob("*.json")) == []
    assert (legacy.parent / "evidence.sqlite3").read_text() == "keep"


def test_f2_quarantine_dry_run_moves_nothing(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    legacy = _make_legacy(tmp_path, "mem0-plugin")
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(data))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    result = status_mod.quarantine_legacy(dry_run=True)
    assert len(result["moved"]) == 1
    assert list(legacy.glob("*.json"))  # still there
    assert not (data / "pending-quarantine").exists()
