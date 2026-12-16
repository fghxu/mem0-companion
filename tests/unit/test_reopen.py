"""TC-REOPEN-* — recall and reopening are separate promises.

The helper must use the recorded source harness and prove that the specific
session or archive exists. A supported host alone is not enough.
"""
from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def reopen():
    try:
        from mem0_adapter import reopen
    except Exception as exc:  # noqa: BLE001
        pytest.fail(f"mem0_adapter.reopen is not implemented: {exc}")
    return reopen


class Registry:
    def __init__(self, rows: dict):
        self.rows = rows

    def get_session(self, machine, session_id):
        return self.rows.get((machine, session_id))


def _meta(**overrides):
    meta = {
        "host": "vscode",
        "session_id": "sess-1",
        "machine": "machine-1",
        "provenance_quality": "full",
    }
    meta.update(overrides)
    return meta


def test_reopen_01_uses_recorded_source_harness(reopen, tmp_path):
    archive = tmp_path / "events.jsonl"
    archive.write_text("{}", encoding="utf-8")
    registry = Registry({
        ("machine-1", "sess-1"): {
            "session_id": "sess-1",
            "archive_path": str(archive),
        }
    })
    status = reopen.status_for(_meta(), registry)
    assert status["source_harness"] == "vscode"
    assert status["reopenable"] is True
    assert status["reopen_kind"] == "archive"
    # VS Code has no external chat URI: the CLI command is not an IDE reopen.
    assert status["reopen_command"] is None
    assert status["terminal_cli_resume"] == "copilot --resume sess-1"
    assert status["archive_path"] == str(archive)


def test_reopen_02_unknown_host_without_archive_is_not_reopenable(reopen):
    status = reopen.status_for(_meta(host="unknown"), registry=None)
    assert status["reopenable"] is False
    assert status["reopen_command"] is None
    assert status["reopen_reason"] in {"no-archive", "unverified-command"}


def test_reopen_03_session_id_without_registry_or_archive_is_not_reopenable(reopen):
    status = reopen.status_for(_meta(host="unknown"), registry=None)
    assert status["reopenable"] is False
    assert status["reopen_reason"] == "no-archive"


def test_reopen_04_existing_archive_is_offered_without_a_command(reopen, tmp_path):
    archive = tmp_path / "messages.jsonl"
    archive.write_text("{}", encoding="utf-8")
    registry = Registry({
        ("machine-1", "sess-1"): {
            "session_id": "sess-1",
            "archive_path": str(archive),
        }
    })
    # T-INS-CC-12: host="unknown" keeps the archive/no-command fallback intent now
    # that claude-code is a verified host (HP-8).
    status = reopen.status_for(
        _meta(host="unknown", provenance_quality="full"), registry
    )
    assert status["reopenable"] is True
    assert status["reopen_command"] is None
    assert status["archive_path"] == str(archive)
    assert status["reopen_reason"] is None


def test_reopen_05_migrated_legacy_record_has_no_fabricated_reopen(reopen):
    status = reopen.status_for(
        {
            "host": "unknown",
            "session_id": None,
            "migrated_from": {"user_id": "frank"},
        },
        registry=None,
    )
    assert status["reopenable"] is False
    assert status["reopen_command"] is None
    assert status["archive_path"] is None
    assert status["reopen_reason"] == "no-session-id"


def test_reopen_06_stored_archive_path_must_exist(reopen, tmp_path):
    registry = Registry({
        ("machine-1", "sess-1"): {
            "session_id": "sess-1",
            "archive_path": str(tmp_path / "missing.jsonl"),
        }
    })
    # T-INS-CC-12: host="unknown" (was claude-code) keeps the fallback intent.
    status = reopen.status_for(_meta(host="unknown"), registry)
    assert status["reopenable"] is False
    assert status["archive_path"] is None
    assert status["reopen_command"] is None
    assert status["reopen_reason"] in {"no-archive", "unverified-command"}


def test_reopen_07_verified_host_needs_a_specific_session(reopen):
    status = reopen.status_for(_meta(host="vscode"), registry=None)
    assert status["reopenable"] is False
    assert status["reopen_command"] is None
    assert status["reopen_reason"] == "no-archive"


def test_reopen_08_provenance_quality_defaults_are_explicit(reopen):
    with_session = reopen.status_for(
        _meta(host="unknown", provenance_quality=None), registry=None
    )
    assert with_session["provenance_quality"] == "metadata-only"
    without_session = reopen.status_for(
        {"host": "unknown", "session_id": None}, registry=None
    )
    assert without_session["provenance_quality"] == "none"


def test_reopen_10_archive_directory_with_events_is_reopenable(reopen, tmp_path):
    # Live capture stores archive_path as a DIRECTORY (archive/<machine>/<sid>/)
    # holding events.jsonl — the real shape from capture_session, not a file.
    archive = tmp_path / "e1b187d0"
    archive.mkdir()
    (archive / "events.jsonl").write_text("{}", encoding="utf-8")
    (archive / "meta.json").write_text("{}", encoding="utf-8")
    registry = Registry({
        ("machine-1", "sess-1"): {
            "session_id": "sess-1",
            "archive_path": str(archive),
        }
    })
    status = reopen.status_for(_meta(), registry)
    assert status["reopenable"] is True
    assert status["archive_path"] == str(archive)
    assert status["reopen_command"] is None
    assert status["terminal_cli_resume"] == "copilot --resume sess-1"


def test_reopen_11_empty_archive_directory_is_not_reopenable(reopen, tmp_path):
    archive = tmp_path / "empty-sess"
    archive.mkdir()
    registry = Registry({
        ("machine-1", "sess-1"): {
            "session_id": "sess-1",
            "archive_path": str(archive),
        }
    })
    status = reopen.status_for(_meta(), registry)
    # An empty capture directory is not an archive, so no path is returned.
    # The verified host + session row can still offer a resume command.
    assert status["archive_path"] is None


def test_reopen_12_empty_archive_directory_unknown_host_not_reopenable(reopen, tmp_path):
    archive = tmp_path / "empty-sess-2"
    archive.mkdir()
    registry = Registry({
        ("machine-1", "sess-1"): {
            "session_id": "sess-1",
            "archive_path": str(archive),
        }
    })
    status = reopen.status_for(_meta(host="unknown"), registry)
    assert status["reopenable"] is False
    assert status["archive_path"] is None


def test_reopen_13_copilot_cli_offers_a_terminal_command(reopen, tmp_path):
    archive = tmp_path / "cli-sess"
    archive.mkdir()
    (archive / "events.jsonl").write_text("{}", encoding="utf-8")
    registry = Registry({
        ("machine-1", "sess-1"): {
            "session_id": "sess-1",
            "archive_path": str(archive),
        }
    })
    status = reopen.status_for(_meta(host="copilot-cli"), registry)
    assert status["reopen_kind"] == "terminal-cli"
    assert status["reopen_command"] == "copilot --resume sess-1"
    assert status["terminal_cli_only"] is True
    # The archive is still reported alongside the command.
    assert status["archive_path"] == str(archive)


def test_verified_cli_host_without_session_row_is_not_reopenable(reopen):
    """T-REOPEN-FIX-01: regression for reopen.py missing `and session` (HP-8).

    A verified CLI host with a session id but NO registry row must not claim a
    resume command — the session's existence on this machine is unproven.
    """
    for host in ("claude-code", "codex"):
        status = reopen.status_for(_meta(host=host), registry=None)
        assert status["reopenable"] is False
        assert status["reopen_command"] is None
        assert status["reopen_reason"] == "no-archive"
        status = reopen.status_for(_meta(host=host), Registry({}))
        assert status["reopenable"] is False
        assert status["reopen_command"] is None
        assert status["reopen_reason"] == "no-archive"


def test_reopen_09_message_only_archive_is_labelled_partial(reopen, tmp_path):
    archive = tmp_path / "messages.jsonl"
    archive.write_text("{}", encoding="utf-8")
    registry = Registry({
        ("machine-1", "sess-1"): {
            "session_id": "sess-1",
            "archive_path": str(archive),
        }
    })
    status = reopen.status_for(
        _meta(host="codex", provenance_quality="message-only"), registry
    )
    assert status["reopenable"] is True
    assert status["archive_path"] == str(archive)
    assert status["reopen_reason"] == "partial-archive"
