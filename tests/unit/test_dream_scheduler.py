"""TC-DRM-51 and TC-DRM-52 for Dream locking and scheduler adapters."""
from __future__ import annotations

import plistlib
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def test_tc_drm_51_second_worker_is_skipped_without_ledger_writes(make_cfg):
    """TC-DRM-51 (DRM-8.11): a second worker exits skipped without ledger writes."""
    from mem0_adapter import locks
    from mem0_adapter.dream import runctl

    cfg = make_cfg()
    with locks.dream_lock(cfg):
        result = runctl.run_guard(cfg)
    assert result == "skipped: already-running"


def test_tc_drm_51_sibling_recent_evidence_defers_idle_run(make_cfg, tmp_path):
    """TC-DRM-51: fresh evidence in a sibling harness defers an idle run."""
    from mem0_adapter.dream import quiescence

    cfg = make_cfg()
    sibling = Path(cfg.data_dir).parent / "claude-code-plugin"
    sibling.mkdir(parents=True, exist_ok=True)
    (sibling / "provenance.db").touch()
    import sqlite3
    from datetime import datetime, timezone

    con = sqlite3.connect(sibling / "evidence.sqlite3")
    con.execute("CREATE TABLE events(id INTEGER PRIMARY KEY, session_id TEXT, created_at TEXT)")
    con.execute("INSERT INTO events(session_id,created_at) VALUES('s',?)",
                (datetime.now(timezone.utc).isoformat(),))
    con.commit()
    con.close()
    assert quiescence.check(cfg, "idle", False) == "DEFERRED_BUSY"


def test_tc_drm_52_windows_task_xml_is_deterministic_and_idempotent(make_cfg, monkeypatch):
    """TC-DRM-52: Windows task XML matches the required schedule and commands."""
    from mem0_adapter.dream import scheduler

    cfg = make_cfg(config_json={"dream": {"schedule_local_time": "02:30"}})
    xml = scheduler.windows_task_xml(cfg)
    assert '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">' in xml
    assert "CalendarTrigger" in xml
    assert "02:30:00" in xml
    ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
    root = ET.fromstring(xml.split("?>", 1)[1])
    assert root.find("t:Settings/t:StartWhenAvailable", ns).text == "true"
    assert root.find("t:Triggers/t:CalendarTrigger/t:StartWhenAvailable", ns) is None
    assert root.find("t:Settings/t:ExecutionTimeLimit", ns).text == "PT15M"
    assert "MultipleInstancesPolicy>IgnoreNew" in xml
    assert "Priority>7" in xml
    calls = []
    monkeypatch.setattr(scheduler.subprocess, "run", lambda *a, **k: calls.append((a, k)) or type("R", (), {"returncode": 0})())
    assert scheduler.install(cfg, platform="windows") == "installed"
    assert scheduler.install(cfg, platform="windows") == "installed"
    assert scheduler.status(cfg, platform="windows") == "installed"
    assert scheduler.uninstall(cfg, platform="windows") == "uninstalled"
    assert len(calls) == 4


def test_tc_drm_52_systemd_and_launchd_texts_are_golden_shaped(make_cfg):
    """TC-DRM-52: systemd and launchd texts contain the required schedule fields."""
    from mem0_adapter.dream import scheduler

    cfg = make_cfg(config_json={"dream": {"schedule_local_time": "02:30"}})
    service = scheduler.systemd_service(cfg)
    timer = scheduler.systemd_timer(cfg)
    plist = scheduler.launchd_plist(cfg)
    assert "Nice=10" in service
    assert "ExecStart=" in service
    assert "OnCalendar=*-*-* 02:30:00" in timer
    assert "Persistent=true" in timer
    document = plistlib.loads(plist.encode("utf-8"))
    assert document["StartCalendarInterval"] == {"Hour": 2, "Minute": 30}
    assert document["ProgramArguments"][-2:] == ["--data-dir", str(cfg.data_dir)]


def _result(returncode=0, *, stdout="", stderr=""):
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


@pytest.mark.parametrize("host,expected", [("win32", "windows"), ("darwin", "macos"), ("linux", "linux")])
def test_scheduler_defaults_to_the_host_platform(make_cfg, monkeypatch, host, expected):
    from mem0_adapter.dream import scheduler

    monkeypatch.setattr(scheduler.sys, "platform", host)
    assert scheduler._platform(None) == expected
    assert scheduler._platform("windows") == "windows"


def test_scheduler_command_failures_are_returned_without_raising(make_cfg, monkeypatch):
    from mem0_adapter.dream import scheduler

    cfg = make_cfg()
    monkeypatch.setattr(scheduler, "_run", lambda *args, **kwargs: _result(1, stderr="denied"))
    for operation in (scheduler.install, scheduler.status, scheduler.uninstall):
        result = operation(cfg, platform="windows")
        assert result["status"] == "error"
        assert result["error"] == "denied"
    monkeypatch.setattr(scheduler, "_run", lambda *args, **kwargs: FileNotFoundError("missing"))
    assert scheduler.status(cfg, platform="windows")["status"] == "error"


def test_scheduler_missing_tasks_are_not_installed_and_uninstall_is_idempotent(make_cfg, monkeypatch):
    from mem0_adapter.dream import scheduler

    cfg = make_cfg()
    missing = _result(1, stderr="ERROR: The system cannot find the file specified.")
    monkeypatch.setattr(scheduler, "_run", lambda *args, **kwargs: missing)
    assert scheduler.status(cfg, platform="windows") == "not-installed"
    assert scheduler.uninstall(cfg, platform="windows") == "uninstalled"
    assert scheduler.uninstall(cfg, platform="windows") == "uninstalled"


def test_launchd_install_replaces_only_an_already_loaded_service(make_cfg, monkeypatch, tmp_path):
    from mem0_adapter.dream import scheduler

    cfg = make_cfg()
    calls = []
    responses = iter([
        _result(1, stderr="Bootstrap failed: service already loaded"),
        _result(0, stderr="Could not find service"),
        _result(0),
    ])

    def run(command, **kwargs):
        calls.append(command)
        return next(responses)

    monkeypatch.setattr(scheduler, "_run", run)
    monkeypatch.setattr(scheduler, "_domain", lambda: "gui/42")
    assert scheduler.install(cfg, platform="macos", home=tmp_path) == "installed"
    assert [call[1] for call in calls] == ["bootstrap", "bootout", "bootstrap"]
    assert (tmp_path / "Library" / "LaunchAgents" / f"{scheduler.LAUNCHD_LABEL}.plist").is_file()


def test_launchd_bootstrap_io_error_without_already_loaded_is_not_retried(make_cfg, monkeypatch, tmp_path):
    from mem0_adapter.dream import scheduler

    cfg = make_cfg()
    calls = []
    monkeypatch.setattr(scheduler, "_run", lambda command, **kwargs: calls.append(command) or _result(1, stderr="Input/output error"))
    result = scheduler.install(cfg, platform="macos", home=tmp_path)
    assert result["status"] == "error"
    assert len(calls) == 1


def test_launchd_bootstrap_io_error_is_not_treated_as_already_loaded(make_cfg, monkeypatch, tmp_path):
    from mem0_adapter.dream import scheduler

    cfg = make_cfg()
    calls = []
    monkeypatch.setattr(
        scheduler, "_run",
        lambda command, **kwargs: calls.append(command) or _result(1, stderr="Bootstrap failed: 5: Input/output error"),
    )
    result = scheduler.install(cfg, platform="macos", home=tmp_path)
    assert result["status"] == "error"
    assert len(calls) == 1


def test_launchd_install_does_not_retry_unrelated_bootstrap_failure(make_cfg, monkeypatch, tmp_path):
    from mem0_adapter.dream import scheduler

    cfg = make_cfg()
    monkeypatch.setattr(scheduler, "_run", lambda *args, **kwargs: _result(1, stderr="permission denied"))
    result = scheduler.install(cfg, platform="macos", home=tmp_path)
    assert result["status"] == "error"
    assert result["error"] == "permission denied"


def test_systemd_install_writes_units_and_cron_fallback_is_idempotent(make_cfg, monkeypatch, tmp_path):
    from mem0_adapter.dream import scheduler

    cfg = make_cfg(config_json={"dream": {"schedule_local_time": "02:30"}})
    calls = []
    cron = {"text": "0 1 * * * /bin/true\n"}

    def run(command, **kwargs):
        calls.append((command, kwargs))
        if command[0] == "systemctl":
            return FileNotFoundError("systemctl")
        if command == ["crontab", "-l"]:
            return _result(0 if cron["text"] else 1, stdout=cron["text"], stderr="no crontab for user")
        if command == ["crontab", "-"]:
            cron["text"] = kwargs["input_text"]
            return _result(0)
        raise AssertionError(command)

    monkeypatch.setattr(scheduler, "_run", run)
    assert scheduler.install(cfg, platform="linux", home=tmp_path) == "installed"
    assert "30 2 * * *" in cron["text"]
    assert cron["text"].count(scheduler.CRON_MARKER) == 1
    assert not (tmp_path / ".config" / "systemd" / "user" / f"{scheduler.SYSTEMD_NAME}.service").exists()
    assert not (tmp_path / ".config" / "systemd" / "user" / f"{scheduler.SYSTEMD_NAME}.timer").exists()
    assert scheduler.install(cfg, platform="linux", home=tmp_path) == "installed"
    assert cron["text"].count(scheduler.CRON_MARKER) == 1
    assert scheduler.status(cfg, platform="linux") == "installed"
    assert scheduler.uninstall(cfg, platform="linux", home=tmp_path) == "uninstalled"
    assert scheduler.CRON_MARKER not in cron["text"]
    assert scheduler.uninstall(cfg, platform="linux", home=tmp_path) == "uninstalled"


def test_scheduler_rejects_invalid_schedule_without_running_commands(make_cfg, monkeypatch):
    from mem0_adapter.dream import scheduler

    cfg = make_cfg(config_json={"dream": {"schedule_local_time": "25:90"}})
    monkeypatch.setattr(scheduler, "_run", lambda *args, **kwargs: pytest.fail("command must not run"))
    for operation in (scheduler.install, scheduler.status, scheduler.uninstall):
        result = operation(cfg, platform="macos")
        assert result["status"] == "error"
        assert "HH:MM" in result["error"]


def test_tc_drm_57_shadow_alias_is_opt_in_and_swap_preserves_live_changes(make_cfg):
    """TC-DRM-57 (DRM-12.6): shadow_alias is opt-in and the swap replays live changes."""
    from mem0_adapter.dream import committer

    cfg = make_cfg(config_json={"dream": {"commit_mode": "staged_journal"}})
    assert cfg.dream["commit_mode"] != "shadow_alias"
    cfg.dream["commit_mode"] = "shadow_alias"
    result = committer.shadow_alias_swap(cfg, copy_start="2026-12-25T00:00:00Z", live_points=[
        {"id": "live-1", "payload": {"data": "live", "created_at": "2026-12-25T00:00:01Z"}}
    ])
    assert result["barrier_removed"] is True
    assert result["replayed"] == ["live-1"]
    assert result["alias"] == "mem0_active"


def test_shadow_alias_swap_replays_changes_deletions_and_catch_up(make_cfg, monkeypatch):
    from mem0_adapter.dream import committer

    cfg = make_cfg(config_json={"dream": {"commit_mode": "shadow_alias"}})
    events = []

    class Client:
        def __init__(self, base="http://localhost", collection="mem0"):
            self.base = base
            self.collection = collection
            self.records = []

        def scroll_all_with_vectors(self):
            events.append(("scroll", self.collection))
            return [dict(point) for point in self.records]

        def collection_params(self):
            return {"size": 1, "distance": "Cosine"}

        def create(self, params):
            events.append(("create", self.collection))

        def upsert(self, points):
            events.append(("upsert", self.collection, [point["id"] for point in points]))
            by_id = {point["id"]: point for point in self.records}
            by_id.update({point["id"]: point for point in points})
            self.records = list(by_id.values())

        def delete(self, ids):
            events.append(("delete", self.collection, list(ids)))
            self.records = [point for point in self.records if point["id"] not in ids]

        def set_alias(self, alias, shadow):
            events.append(("alias", alias, shadow))

    client = Client()
    client.records = [
        {"id": "same", "payload": {"data": "same", "created_at": "2026-01-01"}, "vector": [1]},
        {"id": "changed", "payload": {"data": "old", "created_at": "2026-01-01"}, "vector": [1]},
        {"id": "deleted", "payload": {"data": "delete", "created_at": "2026-01-01"}, "vector": [1]},
    ]
    shadow = Client(collection="mem0_dream_run")
    clients = {"mem0": client, "mem0_dream_run": shadow}

    def factory(base, collection):
        return clients[collection]

    monkeypatch.setattr(Client, "__new__", lambda cls, base="http://localhost", collection="mem0": factory(base, collection))
    original_scroll = client.scroll_all_with_vectors
    scans = 0

    def scroll():
        nonlocal scans
        scans += 1
        if scans == 2:
            client.records = [
                {"id": "same", "payload": {"data": "same", "created_at": "2026-01-01"}, "vector": [1]},
                {"id": "changed", "payload": {"data": "new", "created_at": "2026-01-02"}, "vector": [2]},
                {"id": "new", "payload": {"data": "new", "created_at": "2026-01-02"}, "vector": [1]},
            ]
        if scans == 3:
            client.records.append(
                {"id": "late", "payload": {"data": "late", "created_at": "2026-01-03"}, "vector": [1]}
            )
        return original_scroll()

    monkeypatch.setattr(client, "scroll_all_with_vectors", scroll)
    monkeypatch.setattr(committer, "_alias_topology", lambda cfg, alias: events.append(("topology", alias)))
    result = committer.shadow_alias_swap(
        cfg, copy_start="2026-01-01T00:00:00Z", live_points=[], qdrant=client, run_id="run"
    )
    assert result["replayed"] == ["changed", "new", "deleted"]
    assert result["catch_up"] == ["late"]
    assert ("alias", "mem0_active", "mem0_dream_run") in events
    assert ("delete", "mem0_dream_run", ["deleted"]) in events
    assert ("upsert", "mem0_dream_run", ["late"]) in events
    assert events[-1] == ("topology", "mem0_active")
    assert not (Path(cfg.shared_dir) / "locks" / "alias-swap.barrier").exists()


def test_shadow_alias_swap_drains_sibling_harness_inserts(make_cfg, monkeypatch):
    from mem0_adapter.dream import committer

    cfg = make_cfg(config_json={"dream": {"commit_mode": "shadow_alias"}})
    sibling = Path(cfg.data_dir).parent / "claude-code-plugin"
    sibling.mkdir(parents=True, exist_ok=True)
    (sibling / "provenance.db").touch()
    pending = sibling / "pending"
    pending.mkdir(parents=True, exist_ok=True)
    marker = pending / "alias-sibling.running"
    marker.write_text("running", encoding="utf-8")
    import time

    real_monotonic = time.monotonic
    clock = iter([0, 61])

    def monotonic():
        try:
            return next(clock)
        except StopIteration:
            return real_monotonic()

    monkeypatch.setattr(time, "monotonic", monotonic)
    monkeypatch.setattr(time, "sleep", lambda _: None)

    class Client:
        def __init__(self, base="http://localhost", collection="mem0"):
            self.base = base
            self.collection = collection

        def scroll_all_with_vectors(self):
            return []

        def collection_params(self):
            return {}

        def create(self, params):
            pass

        def upsert(self, points):
            pass

        def set_alias(self, alias, shadow):
            pass

    with pytest.raises(TimeoutError, match="in-flight inserts"):
        committer.shadow_alias_swap(
            cfg, copy_start="2026-01-01T00:00:00Z", live_points=[], qdrant=Client(), run_id="run"
        )
    assert not (Path(cfg.shared_dir) / "locks" / "alias-swap.barrier").exists()
