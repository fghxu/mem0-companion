"""TC-DRM-01, TC-DRM-12 and DRM-0.1 .. DRM-0.4 tests (DESIGN-DREAM-003 §5.1-5.2, §16.2).

The ledger is `<shared_dir>/memory-ledger.db`. Schema, PRAGMAs, user scoping and the
encounter arithmetic are pinned here against the exact DDL and formulas of the design.
"""
from __future__ import annotations

import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import ledger_con

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

LEDGER_TABLES = (
    "schema_meta", "memory_state", "memory_encounters", "memory_edges",
    "dream_counters", "dream_runs", "dream_checkpoints", "dream_cluster_cache",
    "dream_cluster_memos", "dream_artifacts", "dream_lineage", "dream_proposals", "dream_journal",
    "dream_open_questions", "dream_topic_pages",
)
USER_TABLES = tuple(t for t in LEDGER_TABLES if t != "schema_meta")

ORIGIN = {"machine_id": "mA", "session_id": "s-origin",
          "session_start": "2026-01-01T00:00:00Z"}

# SPEC-DREAM-002 §6.2 normative defaults.
EXPECTED_DREAM_DEFAULTS = {
    "enabled": False,
    "mode": "plan",
    "commit_mode": "staged_journal",
    "instructions": "",
    "orientation_enabled": True,
    "orientation_max_chars": 1800,
    "orientation_compact_chars": 900,
    "orientation_max_age_days": 30,
    "orientation_pins": {"user_profile": [], "standing_constraints": []},
    "active_project_window_days": 30,
    "schedule_local_time": "02:30",
    "idle_trigger_enabled": True,
    "volume_trigger_count": 40,
    "min_interval_hours": 6,
    "idle_quiet_seconds": 300,
    "scheduled_quiet_seconds": 60,
    "session_cooldown_seconds": 900,
    "slice_tail_chars": 3000,
    "slice_claim_max_chars": 6000,
    "stage_budget_share": {"2B.transcript": 0.30, "2B.recall": 0.10, "7A": 0.10},
    "max_verifications_per_run": 40, "max_recall_verifications_per_run": 20,
    "tight_cosine_threshold": 0.88,
    "theme_cosine_threshold": 0.80,
    "synthesis_min_sources": 3,
    "synthesis_min_sessions": 2,
    "max_cluster_size": 20,
    "max_clusters_per_run": 25,
    "max_cluster_prompt_tokens": 8000,
    "stage_output_tokens": {
        "2B.transcript": 800,
        "2B.recall": 400,
        "2B.triage": 800,
        "2C.reask": 800,
        "3.consolidate": 1000,
        "4.reflect": 1600,
        "5.synthesis": 1000,
        "5.refresh": 1000,
        "6.procedure": 1400,
        "7A.categories": 800,
        "7B.orientation": 1200,
    },
    "max_synthesis_calls_per_run": 10,
    "max_procedure_calls_per_run": 10,
    "max_mutations_per_run": 50,
    "max_decay_mutations_per_run": 500,
    "max_label_mutations_per_run": 200,
    "max_archive_fraction": 0.25,
    "max_dream_to_atomic_char_ratio": 0.65,
    "max_wall_seconds": 10800,
    "max_input_tokens_per_run": 60000,
    "max_output_tokens_per_run": 15000,
    "max_smart_input_tokens_per_run": 40000,
    "min_free_ram_mb": 4096,
    "cpu_threads": 2,
    "inter_call_delay_ms": 250,
    "decay_after_days": 90,
    "decay_floor": 0.40,
    "derivable_decay_days": 14,
    "derivable_archive_days": 30,
    "stale_archive_days": 180,
    "snapshot_retention_count": 5,
    "allow_hard_delete": False,
    "hard_delete_retention_days": 90,
    "wiki_enabled": False,
    "wiki_max_lines_per_page": 600,
}
EXPECTED_REINFORCE = {
    "enabled": True, "cosine": 0.90, "scope": "user", "max_candidates": 10,
    "recall_observed": True, "lock_timeout_seconds": 10,
}
EXPECTED_RECALL_MID_SESSION = {
    "enabled": True, "min_prompt_chars": 25, "min_dense_cosine": 0.78, "top_k": 3,
    "max_chars": 1800, "bridge_timeout_ms": 120, "max_injections_per_session": 8,
    "reinject_orientation_after_compact": True,
    "ack_phrases": [
        "ok", "okay", "k", "yes", "y", "no", "thanks", "thank you", "thx", "ty",
        "continue", "go ahead", "go on", "proceed", "next", "looks good", "lgtm",
        "sounds good", "great", "nice", "sure", "yep", "done", "cool",
    ],
}
LLM_SMART_CORE_KEYS = (
    "provider", "model", "base_url", "base_config", "api_key", "api_key_env",
    "aws_region", "aws_profile", "max_tokens", "temperature", "timeout_ms",
    "max_retries", "concurrency", "redact_home_paths", "allow_cloud_egress",
)


def _open(cfg):
    from mem0_adapter import ledger

    return ledger.open_ledger(cfg)


def _close(led) -> None:
    close = getattr(led, "close", None)
    if close is not None:
        try:
            close()
        except Exception:  # noqa: BLE001 - best effort close
            pass


# ---------------------------------------------------------------- TC-DRM-01


def test_tc_drm_01_open_ledger_twice_is_idempotent_wal_and_schema(make_cfg):
    """TC-DRM-01 (DRM-0.2 - 0.4): open twice; WAL mode; schema_meta versioned."""
    cfg = make_cfg()
    from mem0_adapter import ledger

    path = Path(cfg.data_dir).parent / "shared" / "memory-ledger.db"
    led1 = ledger.open_ledger(cfg)
    led2 = ledger.open_ledger(cfg)
    try:
        assert path.is_file(), f"ledger not created at {path}"
        with sqlite3.connect(str(path)) as raw:
            assert raw.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
            names = {r[0] for r in raw.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            assert set(LEDGER_TABLES) <= names
            versions = raw.execute(
                "SELECT value FROM schema_meta WHERE key='schema_version'").fetchall()
            assert len(versions) == 1
            assert str(versions[0][0]).strip()
        for led in (led1, led2):
            con = ledger_con(led)
            assert con.execute("PRAGMA foreign_keys").fetchone()[0] == 1
            assert con.execute("PRAGMA busy_timeout").fetchone()[0] == 30000
    finally:
        _close(led1)
        _close(led2)


def test_drm_0_2_reopen_existing_ledger_keeps_rows_and_single_version(make_cfg):
    """DRM-0.2: opening an existing ledger is idempotent and preserves data."""
    cfg = make_cfg()
    led = _open(cfg)
    led.add_encounter("m1", "mA", "s1", seen_at="2026-12-01T00:00:00Z",
                      source="capture_dedupe", counted=True)
    _close(led)
    led2 = _open(cfg)
    try:
        con = ledger_con(led2)
        rows = con.execute(
            "SELECT encounter_source FROM memory_encounters WHERE memory_id='m1'"
        ).fetchall()
        assert [r[0] for r in rows] == ["capture_dedupe"]
        assert con.execute(
            "SELECT COUNT(*) FROM schema_meta WHERE key='schema_version'"
        ).fetchone()[0] == 1
    finally:
        _close(led2)


def test_drm_cost_24_cluster_memos_schema(make_cfg):
    """DRM-COST-24: durable memos have the specified key and run index."""
    from mem0_adapter import ledger

    led = _open(make_cfg())
    try:
        con = ledger_con(led)
        assert ledger.SCHEMA_VERSION == "2"
        assert con.execute(
            "SELECT value FROM schema_meta WHERE key='schema_version'"
        ).fetchone()[0] == "2"
        columns = [row[1] for row in con.execute(
            "PRAGMA table_info(dream_cluster_memos)"
        )]
        assert columns == [
            "user_id", "cluster_key", "memo_index", "memo_id", "run_id", "kind",
            "theme", "statement", "project_id", "supporting_ids_json", "confidence",
            "raw_json", "created_at",
        ]
        primary_key = [row[1] for row in con.execute(
            "PRAGMA table_info(dream_cluster_memos)"
        ) if row[5]]
        assert primary_key == ["user_id", "cluster_key", "memo_index"]
        indexes = {
            row[0]: [info[2] for info in con.execute(f"PRAGMA index_info({row[0]})")]
            for row in con.execute(
                "SELECT name FROM sqlite_master WHERE type='index' "
                "AND tbl_name='dream_cluster_memos'"
            )
        }
        assert indexes["idx_memos_run"] == ["user_id", "run_id"]
    finally:
        _close(led)


def test_drm_0_2_every_memory_table_has_user_id(make_cfg):
    """DRM-0.3: every table that holds memory data carries user_id."""
    cfg = make_cfg()
    led = _open(cfg)
    try:
        con = ledger_con(led)
        for table in USER_TABLES:
            cols = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
            assert "user_id" in cols, f"{table} lacks user_id"
    finally:
        _close(led)


def test_drm_0_4_no_ledger_table_references_an_external_table(make_cfg):
    """DRM-0.4: no FK to a table in another SQLite file; internal FKs are fine."""
    cfg = make_cfg()
    led = _open(cfg)
    try:
        con = ledger_con(led)
        for table in LEDGER_TABLES:
            for fk in con.execute(f"PRAGMA foreign_key_list({table})"):
                referenced = fk[2]
                assert referenced in LEDGER_TABLES, (
                    f"{table} declares a foreign key to external table {referenced!r}"
                )
        assert con.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        _close(led)


def test_drm_0_3_encounters_are_user_scoped(make_cfg):
    """DRM-0.3: every ledger query filters on user_id (alice never sees bob)."""
    cfg_a = make_cfg(env={"MEM0_USER_ID": "alice"})
    cfg_b = make_cfg(env={"MEM0_USER_ID": "bob"})
    led_a = _open(cfg_a)
    led_b = _open(cfg_b)
    try:
        origin_a = {"machine_id": "mA", "session_id": "s0",
                    "session_start": "2026-01-01T00:00:00Z"}
        origin_b = {"machine_id": "mB", "session_id": "s0",
                    "session_start": "2026-01-01T00:00:00Z"}
        led_a.add_encounter("m1", "mA", "s1", seen_at="2026-06-01T00:00:00Z",
                            source="capture_dedupe", counted=True)
        led_b.add_encounter("m1", "mB", "s1", seen_at="2026-07-01T00:00:00Z",
                            source="capture_dedupe", counted=True)
        agg_a = led_a.aggregate("m1", origin=origin_a)
        agg_b = led_b.aggregate("m1", origin=origin_b)
        # if bob's (mB, s1) leaked into alice's aggregate the count would be 3
        assert agg_a.encounter_count == 2
        assert agg_b.encounter_count == 2
        assert agg_a.last_seen_at == "2026-06-01T00:00:00Z"
        assert agg_b.last_seen_at == "2026-07-01T00:00:00Z"
        rows = ledger_con(led_a).execute(
            "SELECT user_id FROM memory_encounters ORDER BY user_id").fetchall()
        assert {r[0] for r in rows} == {"alice", "bob"}
    finally:
        _close(led_a)
        _close(led_b)


def test_drm_0_3_state_row_is_user_scoped(make_cfg):
    """DRM-0.3: memory_state rows are invisible to another user_id."""
    cfg_a = make_cfg(env={"MEM0_USER_ID": "alice"})
    cfg_b = make_cfg(env={"MEM0_USER_ID": "bob"})
    led_a = _open(cfg_a)
    led_b = _open(cfg_b)
    try:
        led_a.upsert_state(
            "m1", kind="atomic", owner_machine_id="mA", origin_session_id="s1",
            origin_session_start="2026-01-01T00:00:00Z",
            first_seen_at="2026-01-01T00:00:00Z",
            last_seen_at="2026-01-01T00:00:00Z", encounter_count=1,
        )
        assert led_b.get_state("m1") is None
        row = dict(led_a.get_state("m1"))
        assert row["user_id"] == "alice"
        assert row["encounter_count"] == 1
        assert row["kind"] == "atomic"
    finally:
        _close(led_a)
        _close(led_b)


def test_upsert_state_preserves_omitted_dream_fields(make_cfg):
    cfg = make_cfg()
    led = _open(cfg)
    try:
        led.upsert_state(
            "m1", kind="atomic", epistemic_status="transcript_verified",
            last_dreamed_hash="h1", last_dream_run_id="run-1",
        )
        led.upsert_state("m1", encounter_count=2)
        state = led.get_state("m1")
        assert state["encounter_count"] == 2
        assert state["epistemic_status"] == "transcript_verified"
        assert state["last_dreamed_hash"] == "h1"
        assert state["last_dream_run_id"] == "run-1"
    finally:
        _close(led)


def test_drm_0_3_edges_primary_key_includes_user_id(make_cfg):
    """DRM-0.3: two users may hold the same edge; each row carries user_id."""
    cfg_a = make_cfg(env={"MEM0_USER_ID": "alice"})
    cfg_b = make_cfg(env={"MEM0_USER_ID": "bob"})
    led_a = _open(cfg_a)
    led_b = _open(cfg_b)
    try:
        led_a.add_edge("n1", "contradicts", "same")
        led_b.add_edge("n1", "contradicts", "same")
        led_a.add_edge("n1", "possible_conflict", "c-only")
        con = ledger_con(led_a)
        rows = con.execute(
            "SELECT user_id, src_memory_id, relation, dst_memory_id FROM memory_edges "
            "WHERE src_memory_id='n1' AND dst_memory_id='same'").fetchall()
        assert {(r[0], r[1], r[2], r[3]) for r in rows} == {
            ("alice", "n1", "contradicts", "same"),
            ("bob", "n1", "contradicts", "same"),
        }
        assert con.execute(
            "SELECT COUNT(*) FROM memory_edges WHERE dst_memory_id='c-only'"
        ).fetchone()[0] == 1
    finally:
        _close(led_a)
        _close(led_b)


def test_drm_4_10_unexamined_sessions_include_missing_and_null_state(make_cfg):
    from mem0_adapter import ledger
    from mem0_adapter.provenance import open_registry

    cfg = make_cfg()
    registry = open_registry(cfg)
    led = _open(cfg)
    try:
        for session_id in ("missing", "null", "examined", "tombstoned"):
            registry.upsert_session(cfg.machine_id, session_id, {
                "origin": "live", "source_agent": "vscode-copilot", "host": "vscode",
                "parser": "copilot-events", "parser_version": "1",
            })
        for memory_id, session_id in (
            ("m-missing", "missing"), ("m-null", "null"),
            ("m-examined", "examined"), ("m-tombstoned", "tombstoned"),
        ):
            registry.link_memory(memory_id, cfg.machine_id, session_id)
        led.upsert_state("m-null", kind="atomic", epistemic_status=None)
        led.upsert_state("m-examined", kind="atomic", epistemic_status="user_asserted")
        registry.tombstone("m-tombstoned", reason="test")

        assert ledger.unexamined_sessions(cfg) == {"missing", "null"}
    finally:
        registry.close()
        _close(led)


# ---------------------------------------------------------------- TC-DRM-12 (DRM-2.9 arithmetic)


def test_tc_drm_12_three_flushes_one_session_one_counted_encounter(make_cfg):
    """TC-DRM-12 (DRM-2.9): repeated flushes of one session are idempotent."""
    cfg = make_cfg()
    led = _open(cfg)
    try:
        for _ in range(3):
            led.add_encounter("m1", "mA", "s-new", seen_at="2026-03-01T00:00:00Z",
                              source="capture_dedupe", counted=True)
        stored = ledger_con(led).execute(
            "SELECT COUNT(*) FROM memory_encounters WHERE memory_id='m1'"
        ).fetchone()[0]
        assert stored == 1
        agg = led.aggregate("m1", origin=ORIGIN)
        assert agg.encounter_count == 2
        assert agg.last_seen_at == "2026-03-01T00:00:00Z"
        assert agg.first_seen_at == "2026-01-01T00:00:00Z"
        fields = agg.payload_fields(reset_decay=True)
        assert fields == {
            "first_seen_at": "2026-01-01T00:00:00Z",
            "last_seen_at": "2026-03-01T00:00:00Z",
            "encounter_count": 2,
            "decay_factor": 1.0,
        }
        keep = agg.payload_fields(reset_decay=False)
        assert keep == {
            "first_seen_at": "2026-01-01T00:00:00Z",
            "last_seen_at": "2026-03-01T00:00:00Z",
            "encounter_count": 2,
        }
    finally:
        _close(led)


def test_tc_drm_12_count_is_distinct_sessions_excluding_origin(make_cfg):
    """TC-DRM-12 (DRM-2.9): count = 1 + distinct (machine,session) counted pairs minus origin."""
    cfg = make_cfg()
    led = _open(cfg)
    try:
        led.add_encounter("m1", "mA", "s-origin", seen_at="2026-06-01T00:00:00Z",
                          source="capture_dedupe", counted=True)
        led.add_encounter("m1", "mA", "s2", seen_at="2026-03-01T00:00:00Z",
                          source="capture_dedupe", counted=True)
        led.add_encounter("m1", "mA", "s2", seen_at="2026-03-02T00:00:00Z",
                          source="recall_observed", counted=True)
        led.add_encounter("m1", "mA", "s3", seen_at="2026-04-01T00:00:00Z",
                          source="capture_dedupe", counted=True)
        led.add_encounter("m1", "mB", "s2", seen_at="2026-02-01T00:00:00Z",
                          source="dream_merge", counted=True)
        led.add_encounter("m1", "mA", "s9", seen_at="2026-12-01T00:00:00Z",
                          source="recall_echo", counted=False)
        agg = led.aggregate("m1", origin=ORIGIN)
        # distinct pairs excluding the origin: (mA,s2), (mA,s3), (mB,s2) -> 1 + 3
        assert agg.encounter_count == 4
        # last_seen_at includes every counted row; the recall_echo row is ignored
        assert agg.last_seen_at == "2026-06-01T00:00:00Z"
        assert agg.first_seen_at == "2026-01-01T00:00:00Z"
        stored = ledger_con(led).execute(
            "SELECT encounter_source, counted FROM memory_encounters "
            "WHERE memory_id='m1' ORDER BY id").fetchall()
        assert len(stored) == 6
        assert ("recall_echo", 0) in {(r[0], r[1]) for r in stored}
    finally:
        _close(led)


def test_drm_2_9_first_seen_is_min_of_origin_payload_and_encounters(make_cfg):
    """DRM-2.9: first_seen_at = min(origin, payload first_seen_at, counted seen_at)."""
    cfg = make_cfg()
    led = _open(cfg)
    try:
        led.add_encounter("m-enc", "mA", "s2", seen_at="2026-02-01T00:00:00Z",
                          source="capture_dedupe", counted=True)
        origin_mar = {"machine_id": "mA", "session_id": "s-origin",
                      "session_start": "2026-03-01T00:00:00Z"}
        agg = led.aggregate("m-enc", origin=origin_mar,
                            payload_first_seen_at="2026-01-15T00:00:00Z")
        assert agg.first_seen_at == "2026-01-15T00:00:00Z"
        assert agg.last_seen_at == "2026-03-01T00:00:00Z"
        assert agg.encounter_count == 2

        # payload first_seen_at later than origin does not move it forward
        agg_plain = led.aggregate("m-plain", origin=origin_mar,
                                  payload_first_seen_at="2026-04-01T00:00:00Z")
        assert agg_plain.first_seen_at == "2026-03-01T00:00:00Z"
        assert agg_plain.last_seen_at == "2026-03-01T00:00:00Z"
        assert agg_plain.encounter_count == 1

        # payload first_seen_at earlier than origin wins when no encounter is earlier
        agg_early = led.aggregate("m-early", origin=origin_mar,
                                  payload_first_seen_at="2026-01-15T00:00:00Z")
        assert agg_early.first_seen_at == "2026-01-15T00:00:00Z"

        # an encounter later than origin moves last_seen_at but not first_seen_at
        led.add_encounter("m-enc", "mA", "s3", seen_at="2026-05-01T00:00:00Z",
                          source="capture_dedupe", counted=True)
        agg2 = led.aggregate("m-enc", origin=origin_mar,
                             payload_first_seen_at="2026-01-15T00:00:00Z")
        assert agg2.first_seen_at == "2026-01-15T00:00:00Z"
        assert agg2.last_seen_at == "2026-05-01T00:00:00Z"
        assert agg2.encounter_count == 3
    finally:
        _close(led)


def test_drm_2_9_recall_echo_never_changes_dates_or_count(make_cfg):
    """DRM-2.9: recall_echo rows are stored but never counted and never change a date."""
    cfg = make_cfg()
    led = _open(cfg)
    try:
        led.add_encounter("m1", "mA", "s2", seen_at="2026-03-01T00:00:00Z",
                          source="capture_dedupe", counted=True)
        before = led.aggregate("m1", origin=ORIGIN)
        led.add_encounter("m1", "mA", "s3", seen_at="2026-12-01T00:00:00Z",
                          source="recall_echo", counted=False)
        after = led.aggregate("m1", origin=ORIGIN)
        assert (after.encounter_count, after.first_seen_at, after.last_seen_at) == (
            before.encounter_count, before.first_seen_at, before.last_seen_at)
        rows = ledger_con(led).execute(
            "SELECT encounter_source, counted, seen_at FROM memory_encounters "
            "WHERE session_id='s3'").fetchall()
        assert rows == [("recall_echo", 0, "2026-12-01T00:00:00Z")]
    finally:
        _close(led)


def test_drm_2_9_same_session_different_sources_are_distinct_rows(make_cfg):
    """DRM-2.9: uniqueness key includes encounter_source."""
    cfg = make_cfg()
    led = _open(cfg)
    try:
        led.add_encounter("m1", "mA", "s2", seen_at="2026-03-01T00:00:00Z",
                          source="capture_dedupe", counted=True)
        led.add_encounter("m1", "mA", "s2", seen_at="2026-03-01T00:00:00Z",
                          source="recall_observed", counted=True)
        led.add_encounter("m1", "mA", "s2", seen_at="2026-03-01T00:00:00Z",
                          source="capture_dedupe", counted=True)  # duplicate ignored
        rows = ledger_con(led).execute(
            "SELECT encounter_source FROM memory_encounters ORDER BY encounter_source"
        ).fetchall()
        assert [r[0] for r in rows] == ["capture_dedupe", "recall_observed"]
        # two sources on one (machine, session) pair still count once for the pair
        assert led.aggregate("m1", origin=ORIGIN).encounter_count == 2
    finally:
        _close(led)


# ---------------------------------------------------------------- DRM-0.1 shared_dir + §6.2 config


def test_drm_0_1_shared_dir_defaults_to_parent_shared(make_cfg, tmp_path):
    """DRM-0.1: empty shared_dir resolves to Path(data_dir).parent / 'shared'."""
    cfg = make_cfg(data_dir=tmp_path / ".mem0" / "vscode-copilot-plugin")
    assert isinstance(cfg.shared_dir, Path)
    assert Path(cfg.shared_dir) == Path(cfg.data_dir).parent / "shared"


def test_drm_0_1_shared_dir_explicit_config_value(tmp_path, make_cfg):
    """DRM-0.1: a non-empty shared_dir config value wins."""
    explicit = tmp_path / "custom-shared"
    cfg = make_cfg(config_json={"shared_dir": str(explicit)})
    assert Path(cfg.shared_dir) == explicit


def test_drm_0_1_blank_shared_dir_falls_back(make_cfg):
    """DRM-0.1: whitespace-only shared_dir counts as empty."""
    cfg = make_cfg(config_json={"shared_dir": "   "})
    assert Path(cfg.shared_dir) == Path(cfg.data_dir).parent / "shared"


def test_drm_0_1_env_override_shared_dir(make_cfg, tmp_path):
    """§6.2: MEM0_CODE_SHARED_DIR overrides the config value."""
    explicit = tmp_path / "env-shared"
    cfg = make_cfg(env={"MEM0_CODE_SHARED_DIR": str(explicit)})
    assert Path(cfg.shared_dir) == explicit


def test_drm_0_1_expands_env_vars_in_shared_dir(tmp_path, make_cfg):
    """DRM-0.1 + §5.7: shared_dir goes through the same env expansion as data_dir."""
    cfg = make_cfg(config_json={"shared_dir": "${SHARED_ROOT}\\sub"},
                   env={"SHARED_ROOT": str(tmp_path)})
    assert Path(cfg.shared_dir) == tmp_path / "sub"


def test_drm_0_1_sibling_harnesses_share_one_shared_dir(sibling_dirs):
    """DRM-0.1: all harness data dirs under the same parent share one directory."""
    assert Path(sibling_dirs.copilot_cfg.shared_dir) == sibling_dirs.shared_dir
    assert Path(sibling_dirs.claude_cfg.shared_dir) == sibling_dirs.shared_dir


def test_drm_0_1_ledger_lives_in_configured_shared_dir(tmp_path, make_cfg):
    """DRM-0.1 + DRM-0.2: the ledger file is <shared_dir>/memory-ledger.db."""
    explicit = tmp_path / "shared-x"
    cfg = make_cfg(config_json={"shared_dir": str(explicit)})
    led = _open(cfg)
    try:
        assert (explicit / "memory-ledger.db").is_file()
    finally:
        _close(led)


def test_spec_6_2_config_exposes_new_defaults_and_attributes(make_cfg):
    """SPEC §6.2: new DEFAULTS keys and Config attributes (no __getattr__)."""
    cfg = make_cfg()
    assert cfg.reinforce == EXPECTED_REINFORCE
    assert cfg.recall_mid_session == EXPECTED_RECALL_MID_SESSION
    assert cfg.dream == EXPECTED_DREAM_DEFAULTS
    assert cfg.bridge_spawn_wait_seconds == 0.0
    assert cfg.bridge_search_timeout_ms == 1500
    assert cfg.exclude["memory_tool_results"] is True
    assert cfg.exclude["tool_results"] is False
    assert cfg.exclude["injected_spans"] is True
    for key in LLM_SMART_CORE_KEYS:
        assert key in cfg.llm_smart, f"llm_smart missing {key}"
        assert cfg.llm_smart[key] is None
    assert cfg.llm_smart["reasoning"] is False
    assert cfg.llm_smart["structured_mode"] == "auto"
    assert cfg.warm_bridge is False  # DRM-7.10: stays false in config.DEFAULTS


def test_spec_6_2_env_json_overrides_for_new_blocks(make_cfg):
    """SPEC §6.2 rule 2: MEM0_CODE_* JSON overrides work once the keys exist."""
    cfg = make_cfg(env={
        "MEM0_CODE_REINFORCE": '{"enabled": true, "cosine": 0.93}',
        "MEM0_CODE_RECALL_MID_SESSION": '{"top_k": 5}',
        "MEM0_CODE_DREAM": '{"mode": "apply"}',
        "MEM0_CODE_LLM_SMART": '{"model": "smart-model"}',
        "MEM0_CODE_BRIDGE_SPAWN_WAIT_SECONDS": "0",
        "MEM0_CODE_BRIDGE_SEARCH_TIMEOUT_MS": "800",
        "MEM0_CODE_EXCLUDE": '{"memory_tool_results": false}',
    })
    assert cfg.reinforce["enabled"] is True
    assert cfg.reinforce["cosine"] == 0.93
    assert cfg.reinforce["max_candidates"] == 10  # untouched keys keep defaults
    assert cfg.recall_mid_session["top_k"] == 5
    assert cfg.recall_mid_session["min_prompt_chars"] == 25
    assert cfg.dream["mode"] == "apply"
    assert cfg.llm_smart["model"] == "smart-model"
    assert cfg.bridge_spawn_wait_seconds == 0.0
    assert cfg.bridge_search_timeout_ms == 800
    assert cfg.exclude["memory_tool_results"] is False


def test_spec_6_2_invalid_json_env_override_warns_and_keeps_default(make_cfg):
    """SPEC §6.2 rule 2: a bad JSON override warns and keeps the default (§_coerce)."""
    cfg = make_cfg(env={"MEM0_CODE_REINFORCE": "{not-json"})
    assert cfg.reinforce == EXPECTED_REINFORCE
    assert any("reinforce" in w.lower() for w in cfg.warnings)


# ---------------------------------------------------------------- NFR-DRM-06 / D-DRM-20


def test_nfr_drm_06_phase_1a_modules_import_without_forbidden_packages():
    """D-DRM-20: stdlib only for the Phase 1A foundation modules."""
    script = (
        "import sys;"
        f"sys.path.insert(0, {str(ROOT / 'adapter')!r});"
        f"sys.path.insert(0, {str(ROOT / 'adapter' / 'core')!r});"
        "import mem0_adapter.categories;"
        "import mem0_adapter.entities;"
        "import mem0_adapter.locks;"
        "import mem0_adapter.qdrant_rest;"
        "import mem0_adapter.payload_ops;"
        "import mem0_adapter.ledger;"
        "import mem0_adapter.orientation;"
        "import mem0_adapter.reinforce;"
        "bad = sorted(m for m in sys.modules if m == 'mem0' or m.startswith('mem0.')"
        " or m == 'fastembed' or m.startswith('fastembed.')"
        " or m == 'scipy' or m.startswith('scipy.')"
        " or m == 'psutil' or m == 'filelock');"
        "print('BAD:' + ','.join(bad) if bad else 'CLEAN')"
    )
    res = subprocess.run([sys.executable, "-c", script],
                         capture_output=True, text=True, timeout=60)
    assert "CLEAN" in res.stdout, f"forbidden import: {res.stdout}{res.stderr}"
