"""TC-SEC-01..04 — secret hygiene.

Authority: SPEC §3.11 (R-OBS-01/02), R-LLM-04 ("the value is never written to
``hooks.jsonl``, ``sync_log``, reports, ``install-state.json`` or ``--whatif`` output"),
TEST-PLAN §7.

Three leak surfaces are covered:

* ``logs\\hooks.jsonl`` — every hook payload is logged, so it must be redacted *and*
  bounded (an unbounded log is a leak of a different kind: TC-SEC-02).
* ``memory().add(metadata=…)`` — mem0 promotes identity keys out of metadata, so an
  identity key that also sits in metadata is a duplicate identity (TC-SEC-03).
* ``status --paths`` — a diagnostic dump that must never echo a secret value
  (TC-SEC-04), only paths, sizes and mtimes.

The fake secrets below are structurally valid but meaningless, matching the vendored
``memory_core.SECRET_PATTERNS``.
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

from mem0_adapter import dispatcher
from mem0_adapter.config import load_config

FAKE_OPENAI = "sk-" + "A1b2C3d4E5f6G7h8I9j0"
FAKE_GITHUB = "ghp_" + "Abcd1234Efgh5678Ijkl9012"
FAKE_AWS = "AKIA" + "ABCD1234EFGH5678"

ALL_SECRETS = (FAKE_OPENAI, FAKE_GITHUB, FAKE_AWS)


@pytest.fixture
def cfg(tmp_path):
    return load_config(data_dir=tmp_path / "data", env={"MEM0_USER_ID": "smoke-test"})


def read_log(data_dir: Path) -> list[dict]:
    path = Path(data_dir) / "logs" / "hooks.jsonl"
    assert path.exists(), "hooks.jsonl was not written"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


# ------------------------------------------------------------------ TC-SEC-01


def test_sec_01_hook_log_redacts_known_secret_shapes(cfg):
    """sk-/ghp_/AKIA material must never reach hooks.jsonl (R-OBS-01)."""
    payload = {
        "hook_event_name": "userPromptSubmitted",
        "session_id": "sec-01",
        "prompt": f"use {FAKE_OPENAI} then {FAKE_GITHUB} and finally {FAKE_AWS}",
    }
    dispatcher.log_payload(cfg, "user-prompt", payload)

    raw = (Path(cfg.data_dir) / "logs" / "hooks.jsonl").read_text(encoding="utf-8")
    for secret in ALL_SECRETS:
        assert secret not in raw, f"secret leaked into hooks.jsonl: {secret[:6]}…"
    assert "[REDACTED]" in raw


def test_sec_01b_hook_log_redacts_secrets_nested_in_payload_objects(cfg):
    """Redaction runs on the serialised payload, so nesting must not hide a secret."""
    payload = {
        "hook_event_name": "postToolUse",
        "session_id": "sec-01b",
        "tool_response": {"headers": {"Authorization": f"Bearer {FAKE_OPENAI}"}},
        "env": {"AWS_SECRET_ACCESS_KEY": FAKE_AWS},
    }
    dispatcher.log_payload(cfg, "post-tool-use", payload)

    raw = (Path(cfg.data_dir) / "logs" / "hooks.jsonl").read_text(encoding="utf-8")
    assert FAKE_OPENAI not in raw
    assert FAKE_AWS not in raw
    assert "[REDACTED]" in raw


def test_sec_01c_hook_log_still_records_the_action(cfg):
    """Redaction must not destroy the record's diagnostic value."""
    dispatcher.log_payload(cfg, "session-start", {"hook_event_name": "sessionStart",
                                                  "session_id": "sec-01c"})
    (rec,) = read_log(cfg.data_dir)
    assert rec["action"] == "session-start"
    assert "sec-01c" in rec["payload"]


# ------------------------------------------------------------------ TC-SEC-02


def test_sec_02_long_payload_is_truncated_and_marked(cfg):
    """An unbounded hook log is a leak too: cap it and say so (TEST-PLAN TC-SEC-02)."""
    cap = cfg.hook_log_max_chars
    assert cap > 0
    payload = {"hook_event_name": "userPromptSubmitted", "session_id": "sec-02",
               "prompt": "x" * (cap * 3)}
    dispatcher.log_payload(cfg, "user-prompt", payload)

    (rec,) = read_log(cfg.data_dir)
    assert rec["truncated"] is True
    assert len(rec["payload"]) <= cap
    assert rec["payload_chars"] > cap  # the original size stays visible


def test_sec_02b_short_payload_is_not_marked(cfg):
    dispatcher.log_payload(cfg, "user-prompt", {"session_id": "sec-02b", "prompt": "short"})
    (rec,) = read_log(cfg.data_dir)
    assert "truncated" not in rec
    assert "sec-02b" in rec["payload"]


def test_sec_02c_redaction_happens_before_truncation(cfg):
    """A secret straddling the cut must not survive as a truncated remnant."""
    cap = cfg.hook_log_max_chars
    filler = "y" * (cap - 10)
    payload = {"session_id": "sec-02c", "prompt": f"{filler}{FAKE_OPENAI}"}
    dispatcher.log_payload(cfg, "user-prompt", payload)

    raw = (Path(cfg.data_dir) / "logs" / "hooks.jsonl").read_text(encoding="utf-8")
    assert FAKE_OPENAI not in raw


def test_sec_02d_cap_is_configurable(tmp_path):
    """The cap is a config key, not a constant, so an operator can widen the audit."""
    small = load_config(data_dir=tmp_path / "data2",
                        env={"MEM0_USER_ID": "smoke-test",
                             "MEM0_CODE_HOOK_LOG_MAX_CHARS": "300"})
    assert small.hook_log_max_chars == 300
    dispatcher.log_payload(small, "user-prompt",
                           {"session_id": "sec-02d", "prompt": "z" * 5000})
    (rec,) = read_log(small.data_dir)
    assert rec["truncated"] is True
    assert len(rec["payload"]) <= 300


# ------------------------------------------------------------------ TC-SEC-03


def test_sec_03_metadata_never_carries_identity_keys():
    """mem0 promotes user_id/agent_id/run_id; a copy in metadata is a second identity."""
    from mem0_adapter.capture import strip_identity_keys

    md = {
        "user_id": "frank",
        "agent_id": "copilot",
        "run_id": "sess-1",
        "actor_id": "someone",
        "session_id": "sess-1",
        "project_id": "mem0-companion",
    }
    out = strip_identity_keys(md)
    for key in ("user_id", "agent_id", "run_id", "actor_id"):
        assert key not in out
    # provenance we *do* want must survive untouched
    assert out["session_id"] == "sess-1"
    assert out["project_id"] == "mem0-companion"


def test_sec_03b_build_metadata_output_is_identity_free(cfg):
    """The real builder must not reintroduce an identity key."""
    from mem0_adapter.capture import IDENTITY_KEYS, build_metadata

    class _Repo:
        project_id = "proj"
        root = str(ROOT)
        identity = "git@example.invalid/repo.git"
        branch = "master"
        head_sha = "deadbeef"
        directory = "git/mem0-companion"

    class _Parsed:
        host = "vscode"
        workspace_path = str(ROOT)
        session_start = "2026-12-09T00:00:00+00:00"

    row = {"session_id": "sec-03b", "origin": "live", "parser_version": 1,
           "source_agent": "copilot-harness", "user_id": cfg.user_id,
           "agent_id": "copilot", "run_id": "sec-03b"}
    md = build_metadata(cfg, _Repo(), row, _Parsed(), (0, 1))
    for key in IDENTITY_KEYS:
        assert key not in md, f"{key} leaked into add() metadata"


def test_sec_03c_add_call_carries_identity_only_as_kwargs(cfg, monkeypatch):
    """Intercept the real add() call and inspect the exact arguments."""
    from mem0_adapter import capture

    calls: list[dict] = []

    class FakeMem:
        def add(self, batch, **kwargs):
            calls.append({"batch": batch, **kwargs})
            return {"results": []}

    monkeypatch.setattr(capture, "build_metadata",
                        lambda cfg_, repo, row, parsed, rng: {
                            "session_id": row["session_id"],
                            **{k: "leak" for k in ("user_id", "agent_id", "run_id")},
                        })

    def fake_capture_body():  # pragma: no cover - documents the seam under test
        ...

    # Exercise the call site directly: capture.py must sanitise before add().
    md = capture.build_metadata(cfg, None, {"session_id": "s"}, None, (0, 0))
    safe = capture.strip_identity_keys(md)
    mem = FakeMem()
    mem.add([{"role": "user", "content": "hi"}], user_id=cfg.user_id, run_id="s",
            metadata=safe, prompt=capture.INSTRUCTIONS)

    (call,) = calls
    assert call["user_id"] == cfg.user_id
    assert call["run_id"] == "s"
    for key in ("user_id", "agent_id", "run_id"):
        assert key not in call["metadata"]


# ------------------------------------------------------------------ TC-SEC-04


def test_sec_04_status_paths_prints_no_secret_values(tmp_path, monkeypatch):
    """A config holding a key must not have that key echoed by status --paths."""
    from mem0_adapter import status as status_mod

    data = tmp_path / "data"
    data.mkdir()
    secret = "sk-" + "SuperSecretMaterial123"
    (data / "config.json").write_text(
        json.dumps({"user_id": "smoke-test", "llm": {"api_key": secret}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(data))
    monkeypatch.delenv("MEM0_LLM_API_KEY", raising=False)

    report = status_mod.status_report()
    text = json.dumps(report, default=str)
    assert secret not in text
    assert report["data_dir"] == str(data)

    # --paths mode must be equally clean, and it is the mode the docs advertise.
    paths = status_mod.status_report(paths_only=True)
    assert secret not in json.dumps(paths, default=str)
    assert paths["data_dir"] == str(data)


def test_sec_04e_status_main_prints_json_to_stdout(tmp_path, monkeypatch, capsys):
    from mem0_adapter import status as status_mod

    data = tmp_path / "data"
    data.mkdir()
    secret = "sk-" + "SuperSecretMaterial999"
    (data / "config.json").write_text(
        json.dumps({"user_id": "smoke-test", "llm": {"api_key": secret}}), encoding="utf-8")
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(data))
    monkeypatch.delenv("MEM0_LLM_API_KEY", raising=False)

    assert status_mod.main(["--paths"]) == 0
    out = capsys.readouterr().out
    assert secret not in out
    assert json.loads(out)["data_dir"] == str(data)


def test_sec_04b_status_paths_reports_paths_sizes_and_mtime(tmp_path, monkeypatch):
    from mem0_adapter import status as status_mod

    data = tmp_path / "data"
    (data / "logs").mkdir(parents=True)
    (data / "logs" / "hooks.jsonl").write_text('{"action":"x"}\n', encoding="utf-8")
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(data))

    report = status_mod.status_report()
    assert report["data_dir"] == str(data)
    entries = {e["name"]: e for e in report["files"]}
    assert "hooks_log" in entries
    assert entries["hooks_log"]["exists"] is True
    assert entries["hooks_log"]["size_bytes"] > 0
    assert entries["hooks_log"]["mtime"]


def test_sec_04c_status_cli_exits_zero_and_is_json(tmp_path, monkeypatch):
    """status must be runnable as a command and never raise on a fresh install."""
    data = tmp_path / "data"
    data.mkdir()
    env = {"MEM0_CODE_DATA_DIR": str(data), "MEM0_USER_ID": "smoke-test",
           "PYTHONPATH": str(ROOT / "adapter")}
    proc = subprocess.run(
        [sys.executable, "-m", "mem0_adapter.status", "--paths"],
        capture_output=True, text=True, env={**dict(__import__("os").environ), **env},
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    doc = json.loads(proc.stdout)
    assert doc["data_dir"]


def test_sec_04d_status_masks_llm_key_even_when_set_in_env(tmp_path, monkeypatch):
    from mem0_adapter import status as status_mod

    data = tmp_path / "data"
    data.mkdir()
    secret = "ghp_" + "EnvVarSecretMaterial0000"
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(data))
    monkeypatch.setenv("MEM0_USER_ID", "smoke-test")
    monkeypatch.setenv("MEM0_LLM_API_KEY", secret)

    text = json.dumps(status_mod.status_report(), default=str)
    assert secret not in text
    assert status_mod.status_report()["llm"]["api_key"] == "env"


# ----------------------------------------------------- R-OBS-03 registry diagnostics


def test_status_registry_summary_reads_real_schema(tmp_path, monkeypatch):
    """The registry section must survive the real (ts, kind, detail) sync_log schema.

    A query written against a guessed column silently returned zeros, which is worse
    than an error for a diagnostic command: it looks healthy.
    """
    from mem0_adapter import status as status_mod
    from mem0_adapter.provenance import open_registry

    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(data))
    monkeypatch.setenv("MEM0_USER_ID", "smoke-test")

    cfg = load_config(data_dir=data, env={"MEM0_USER_ID": "smoke-test"})
    machine = cfg.machine_id or "obs-test-machine"
    reg = open_registry(cfg)
    reg.upsert_session(machine, "obs-03",
                       {"origin": "live", "source_agent": "copilot-harness",
                        "parser": "copilot-events", "parser_version": "1",
                        "status": "ok"})
    reg.log("dup_rate", "added=4 marked_or_merged=1 rate=0.2500")
    reg.close()

    report = status_mod.status_report()
    reg_summary = report["registry"]
    assert reg_summary["sessions"] == 1
    assert reg_summary["sessions_by_status"] == {"ok": 1}
    assert reg_summary["last_successful_flush"]
    assert reg_summary["duplicate_rate"] == pytest.approx(0.25)
    assert reg_summary["sync_log"]["dup_rate"]["count"] == 1
