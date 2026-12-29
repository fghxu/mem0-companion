"""TC-DRM-26, DRM-7.10, DRM-11.4 tests (DESIGN-DREAM-003 §13, §15.2.17).

Covers the `status` ledger/dream/auto_recall sections and the installer's new
config defaults (warm_bridge, bridge_spawn_wait_seconds, per-harness bridge_port)
plus the topic-trigger sentence in the managed instruction block.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from conftest import ledger_con, utc_iso

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

LEDGER_TABLES = (
    "memory_state", "memory_encounters", "memory_edges", "dream_counters",
    "dream_runs", "dream_checkpoints", "dream_cluster_cache", "dream_cluster_memos", "dream_artifacts",
    "dream_lineage", "dream_proposals", "dream_journal", "dream_open_questions",
    "dream_topic_pages",
)


def _status_env(tmp_path, monkeypatch, config_json=None):
    base = tmp_path / ".mem0"
    data = base / "vscode-copilot-plugin"
    data.mkdir(parents=True, exist_ok=True)
    if config_json is not None:
        (data / "config.json").write_text(json.dumps(config_json), encoding="utf-8")
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(data))
    monkeypatch.setenv("MEM0_USER_ID", "status-user")
    return data


def _cfg(data_dir):
    from mem0_adapter.config import load_config

    return load_config(data_dir=data_dir,
                       env={"MEM0_USER_ID": "status-user",
                            "MEM0_CODE_DATA_DIR": str(data_dir)})


def _close_ledger(led):
    close = getattr(led, "close", None)
    if close:
        close()
    else:
        ledger_con(led).close()


def _seed_ledger(cfg):
    from mem0_adapter import ledger

    led = ledger.open_ledger(cfg)
    stamp = utc_iso()
    try:
        led.add_encounter("m1", cfg.machine_id, "s1", seen_at=stamp,
                          source="capture_dedupe", counted=True)
        led.add_encounter("m1", cfg.machine_id, "s2", seen_at=stamp,
                          source="recall_observed", counted=True)
        led.add_encounter("m1", cfg.machine_id, "s3", seen_at=stamp,
                          source="recall_echo", counted=False)
        for mid in ("m1", "m2"):
            led.upsert_state(
                mid, kind="atomic", owner_machine_id=cfg.machine_id,
                origin_session_id="s-origin",
                origin_session_start="2026-12-01T00:00:00Z",
                first_seen_at="2026-12-01T00:00:00Z",
                last_seen_at=stamp, encounter_count=1)
        con = ledger_con(led)
        con.execute(
            "UPDATE memory_state SET archived=1, dream_state='deduped' "
            "WHERE memory_id='m2' AND user_id=?", (cfg.user_id,))
        con.commit()
    finally:
        _close_ledger(led)


# ================================================================ TC-DRM-26 auto_recall state


@pytest.mark.parametrize("config_json,expected", [
    (None, "inactive (warm_bridge=false)"),
    ({"warm_bridge": False}, "inactive (warm_bridge=false)"),
    ({"warm_bridge": True}, "active"),
    ({"warm_bridge": True, "recall_mid_session": {"enabled": True}}, "active"),
    ({"warm_bridge": True, "recall_mid_session": {"enabled": False}},
     "inactive (disabled)"),
])
def test_tc_drm_26_status_auto_recall_state(tmp_path, monkeypatch, config_json, expected):
    """TC-DRM-26 (DRM-7.10): status reports the exact automatic-recall state."""
    _status_env(tmp_path, monkeypatch, config_json)
    from mem0_adapter import status

    report = status.status_report()
    assert report["auto_recall"] == expected
    assert "ledger" in report
    assert "dream" in report


def test_explicit_status_data_dir_overrides_environment_without_mutating_it(tmp_path, monkeypatch):
    from mem0_adapter import status

    selected = tmp_path / "selected"
    other = tmp_path / "other"
    selected.mkdir()
    other.mkdir()
    (selected / "config.json").write_text(json.dumps({"warm_bridge": True}), encoding="utf-8")
    (other / "config.json").write_text(json.dumps({"warm_bridge": False}), encoding="utf-8")
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(other))
    monkeypatch.setenv("plugin_option_data_dir", str(other))
    monkeypatch.setenv("MEM0_USER_ID", "status-user")
    report = status.status_report(data_dir=selected)
    assert report["data_dir"] == str(selected.resolve())
    assert report["auto_recall"] == "active"
    assert os.environ["MEM0_CODE_DATA_DIR"] == str(other)
    assert os.environ["plugin_option_data_dir"] == str(other)


def test_dream_cli_status_uses_explicit_data_dir_and_scheduler_errors_set_exit_code(tmp_path, monkeypatch, capsys):
    from mem0_adapter.dream import cli

    selected = tmp_path / "selected"
    other = tmp_path / "other"
    selected.mkdir()
    other.mkdir()
    (selected / "config.json").write_text(json.dumps({"warm_bridge": True}), encoding="utf-8")
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(other))
    monkeypatch.setenv("MEM0_USER_ID", "status-user")
    from mem0_adapter.dream import scheduler
    monkeypatch.setattr(scheduler, "status", lambda cfg: "installed")
    assert cli.main(["status", "--data-dir", str(selected), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["auto_recall"] == "active"
    assert report["dream"]["schedule"] == "installed"
    assert os.environ["MEM0_CODE_DATA_DIR"] == str(other)

    monkeypatch.setattr(scheduler, "status", lambda cfg: {"status": "error", "error": "denied"})
    assert cli.main(["schedule", "--status", "--data-dir", str(selected), "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["error"] == "denied"


def test_tc_drm_26_status_report_never_creates_shared_dir_or_ledger(tmp_path, monkeypatch):
    """DRM-11.4: status opens SQLite read-only and must not create files."""
    data = _status_env(tmp_path, monkeypatch)
    from mem0_adapter import status

    report = status.status_report()
    assert "ledger" in report
    shared = data.parent / "shared"
    assert not (shared / "memory-ledger.db").exists()
    assert not shared.exists()
    assert report["auto_recall"] == "inactive (warm_bridge=false)"


def test_tc_drm_26_status_corrupt_ledger_degrades_without_raising(tmp_path, monkeypatch):
    """DRM-11.4: a corrupt ledger must not break status."""
    data = _status_env(tmp_path, monkeypatch)
    shared = data.parent / "shared"
    shared.mkdir(parents=True, exist_ok=True)
    (shared / "memory-ledger.db").write_bytes(b"not a sqlite database at all" * 10)
    from mem0_adapter import status

    report = status.status_report()
    assert isinstance(report, dict)
    assert "ledger" in report
    assert report["auto_recall"] == "inactive (warm_bridge=false)"
    assert report["data_dir"] == str(data)


# ================================================================ DRM-11.4 ledger + dream summary


def test_tc_drm_26_status_ledger_summary_counts(tmp_path, monkeypatch):
    """DRM-11.4 / §13.2: ledger section has table counts, archived states, sources."""
    data = _status_env(tmp_path, monkeypatch)
    cfg = _cfg(data)
    _seed_ledger(cfg)
    from mem0_adapter import status

    report = status.status_report()
    summary = report["ledger"]
    assert isinstance(summary, dict)
    tables = summary["tables"]
    assert isinstance(tables, dict)
    for name in LEDGER_TABLES:
        assert name in tables, name
    assert tables["memory_state"] == 2
    assert tables["memory_encounters"] == 3
    assert tables["memory_edges"] == 0
    assert tables["dream_runs"] == 0
    assert summary["archived_by_dream_state"] == {"deduped": 1}
    assert summary["encounters_by_source"] == {
        "capture_dedupe": 1, "recall_observed": 1, "recall_echo": 1}


def test_tc_drm_26_status_ledger_summary_empty_ledger(tmp_path, monkeypatch):
    """§13.2: a present but empty ledger reports zero counts for every table."""
    data = _status_env(tmp_path, monkeypatch)
    cfg = _cfg(data)
    from mem0_adapter import ledger

    led = ledger.open_ledger(cfg)
    _close_ledger(led)
    from mem0_adapter import status

    report = status.status_report()
    tables = report["ledger"]["tables"]
    for name in LEDGER_TABLES:
        assert tables[name] == 0, name
    assert report["ledger"]["archived_by_dream_state"] == {}
    assert report["ledger"]["encounters_by_source"] == {}


def _insert_run(con, cfg, run_id, status, started_at, completed_at=None):
    con.execute(
        "INSERT INTO dream_runs(run_id, user_id, trigger, mode, pipeline_version, "
        "prompt_version, status, data_dir, started_at, heartbeat_at, completed_at) "
        "VALUES (?, ?, 'cli', 'plan', '3.0.0', '1', ?, ?, ?, ?, ?)",
        (run_id, cfg.user_id, status, str(cfg.data_dir), started_at, started_at,
         completed_at))
    con.commit()


def test_tc_drm_26_status_dream_section_reports_latest_run_and_index(tmp_path, monkeypatch):
    """§13.2: dream section carries enabled, mode, latest run, index age and generator."""
    data = _status_env(tmp_path, monkeypatch)
    cfg = _cfg(data)
    from mem0_adapter import ledger

    led = ledger.open_ledger(cfg)
    try:
        con = ledger_con(led)
        _insert_run(con, cfg, "dream-old", "FAILED",
                    "2026-12-20T07:30:00Z", "2026-12-20T07:31:00Z")
        _insert_run(con, cfg, "dream-new", "COMPLETED",
                    "2026-12-24T07:30:00Z", "2026-12-24T07:35:00Z")
    finally:
        _close_ledger(led)

    shared = Path(cfg.shared_dir)
    index_path = shared / "dream" / f"dream-index.{cfg.user_id}.json"
    index_path.parent.mkdir(parents=True, exist_ok=True)
    generated = (datetime.now(timezone.utc) - timedelta(days=5)).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
    index_path.write_text(json.dumps({
        "schema_version": 2, "user_id": cfg.user_id,
        "generated_at": generated, "generator": "dream",
    }), encoding="utf-8")
    from mem0_adapter import status

    report = status.status_report()
    dream = report["dream"]
    assert isinstance(dream, dict)
    assert dream["enabled"] == cfg.dream["enabled"]
    assert dream["enabled"] is False
    assert dream["mode"] == cfg.dream["mode"]
    assert dream["last_run_id"] == "dream-new"
    assert dream["last_run_status"] == "COMPLETED"
    assert dream["last_run_at"] in ("2026-12-24T07:30:00Z", "2026-12-24T07:35:00Z")
    assert 4.0 <= float(dream["index_age_days"]) <= 6.0
    assert dream["index_generator"] == "dream"
    assert ("schedule" in dream) or ("schedule_status" in dream)


def test_tc_drm_26_status_dream_section_empty_state(tmp_path, monkeypatch):
    """§13.2: no runs and no index -> dream fields are None, status still works."""
    data = _status_env(tmp_path, monkeypatch)
    from mem0_adapter import status

    report = status.status_report()
    dream = report["dream"]
    assert dream["enabled"] is False
    assert dream["mode"] == "plan"
    assert dream["last_run_id"] is None
    assert dream["last_run_status"] is None
    assert dream["last_run_at"] is None
    assert dream["index_age_days"] is None
    assert dream["index_generator"] is None


# ================================================================ DRM-7.10 installer defaults


@pytest.mark.parametrize("dirname,port", [
    ("vscode-copilot-plugin", 8791),
    ("claude-code-plugin", 8792),
    ("codex-plugin", 8793),
])
def test_drm_7_10_write_config_sets_warm_bridge_defaults_for_harness_dirs(
        tmp_path, dirname, port):
    """DRM-7.10: new harness configs get warm_bridge=true, spawn wait 0, own bridge_port."""
    from mem0_adapter import install

    target = tmp_path / ".mem0" / dirname
    res = install.write_config(target, {"host": dirname})
    assert res["status"] == "written"
    cfg = json.loads((target / "config.json").read_text(encoding="utf-8"))
    assert cfg["warm_bridge"] is True
    assert cfg["bridge_spawn_wait_seconds"] == 0
    assert cfg["bridge_port"] == port
    assert cfg["host"] == dirname


def test_drm_7_10_write_config_preserves_existing_bridge_values(tmp_path):
    """DRM-7.10: defaults apply to newly created configs only; explicit values survive."""
    from mem0_adapter import install

    target = tmp_path / ".mem0" / "vscode-copilot-plugin"
    target.mkdir(parents=True, exist_ok=True)
    (target / "config.json").write_text(json.dumps({
        "warm_bridge": False, "bridge_port": 9000, "top_k": 7,
    }), encoding="utf-8")
    install.write_config(target, {"host": "vscode"})
    cfg = json.loads((target / "config.json").read_text(encoding="utf-8"))
    assert cfg["warm_bridge"] is False
    assert cfg["bridge_port"] == 9000
    assert cfg["top_k"] == 7
    assert cfg["host"] == "vscode"


def test_drm_7_9_instruction_block_gains_topic_trigger_sentence():
    """§8.7.2: the managed instruction block tells the agent to search by topic tags + cwd."""
    from mem0_adapter import install

    def has_topic_guidance(text: str) -> bool:
        collapsed = " ".join(text.lower().split())
        for bullet in collapsed.split("- "):
            if ("topic" in bullet and "memory_search" in bullet
                    and "tags" in bullet and "cwd" in bullet
                    and ("tool output" in bullet or "appear" in bullet)):
                return True
        return False

    assert has_topic_guidance(install.INSTRUCTION_BLOCK)
    for rel in ("docs/design-and-specs/templates/copilot-instructions-memory.md",
                ".github/copilot-instructions.md"):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert has_topic_guidance(text), rel
