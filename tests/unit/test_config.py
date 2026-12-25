"""TC-CFG-* — config load/merge/precedence, validation, machine id, trigger phrases.

Authority: SPEC §6 (config surface), DESIGN §16 (schema & precedence), TEST-PLAN §1.
"""
import os
import re
import sqlite3
import sys
from pathlib import Path

import pytest

from mem0_adapter.config import (
    DEFAULT_DATA_DIR_NAME,
    DEFAULT_MEM0_INSTALL,
    DEFAULTS,
    Config,
    ConfigError,
    default_user_id,
    load_config,
    load_config_safe,
)

VENV_EXE = Path(DEFAULT_MEM0_INSTALL) / ".venv" / "Scripts" / "python.exe"


def write_json(path: Path, text) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text if isinstance(text, str) else __import__("json").dumps(text), encoding="utf-8")
    return path


def touch(p: Path) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("", encoding="utf-8")
    return p


# ---------------------------------------------------------------- TC-CFG-01


def test_cfg_01_defaults(tmp_path):
    cfg = load_config(data_dir=tmp_path, env={})
    assert cfg.hook_coverage == "medium"
    assert cfg.copilot_memory == "enabled"
    assert cfg.warm_bridge is False
    assert cfg.bridge_port == 8791
    assert cfg.dedupe == 0
    assert cfg.dedupe_similarity_threshold is None
    assert cfg.top_k == 5
    assert cfg.max_context_chars == 4000
    assert cfg.search_scope == "global"
    assert cfg.search_scope_source == "default"
    assert cfg.min_query_chars == 20
    assert cfg.archive == {"enabled": True, "compress": False, "retention_days": None}
    assert cfg.exclude == {
        "reasoning_text": False, "tool_results": False, "injected_spans": True,
        "memory_tool_results": True,
    }
    assert cfg.backfill == {"batch_size": 1, "llm_concurrency": 1}
    assert cfg.eval["question_files"] == ["mini.jsonl", "full-50.jsonl"]
    assert cfg.on_demand_recall["enabled"] is True
    assert cfg.on_demand_recall["phrases"] == DEFAULTS["on_demand_recall"]["phrases"]
    # identity rule: machine user, lower-cased — never a name from conversation content
    assert cfg.user_id == default_user_id() == cfg.user_id.lower()
    assert cfg.mem0_install == DEFAULT_MEM0_INSTALL
    assert cfg.data_dir == tmp_path
    assert not cfg.warnings


def test_cfg_01_default_data_dir_is_under_home(tmp_path):
    home = tmp_path / "home"
    cfg = load_config(data_dir=None, env={}, home=home)
    assert cfg.data_dir == home / ".mem0" / DEFAULT_DATA_DIR_NAME


def test_cfg_01_python_exe_default_rule(tmp_path):
    """Default python_exe is the stack venv when it exists, else sys.executable (TC-CFG-06 rule)."""
    cfg = load_config(data_dir=tmp_path, env={})
    expected = str(VENV_EXE) if VENV_EXE.exists() else sys.executable
    assert cfg.python_exe == expected
    assert Path(cfg.python_exe).is_absolute()


# ---------------------------------------------------------------- TC-CFG-02


def test_cfg_02_file_overrides_defaults(tmp_path):
    write_json(tmp_path / "config.json", {"top_k": 9, "warm_bridge": True})
    cfg = load_config(data_dir=tmp_path, env={})
    assert cfg.top_k == 9
    assert cfg.warm_bridge is True
    assert cfg.hook_coverage == "medium"  # unset keys keep defaults
    assert cfg.dedupe == 0
    assert cfg.max_context_chars == 4000


# ---------------------------------------------------------------- TC-CFG-03


def test_cfg_03_env_overrides_file(tmp_path):
    write_json(tmp_path / "config.json", {"top_k": 9, "user_id": "from-file"})
    cfg = load_config(
        data_dir=tmp_path,
        env={"PLUGIN_OPTION_TOP_K": "7", "MEM0_USER_ID": "from-env"},
    )
    assert cfg.top_k == 7
    assert cfg.user_id == "from-env"


def test_cfg_03_mem0_code_env_prefix(tmp_path):
    cfg = load_config(
        data_dir=tmp_path,
        env={"MEM0_CODE_DEDUPE": "55", "MEM0_CODE_HOOK_COVERAGE": "minimum"},
    )
    assert cfg.dedupe == 55
    assert cfg.hook_coverage == "minimum"


def test_cfg_03_env_value_types_coerced(tmp_path):
    cfg = load_config(
        data_dir=tmp_path,
        env={
            "MEM0_CODE_WARM_BRIDGE": "true",
            "MEM0_CODE_BRIDGE_PORT": "9001",
            "MEM0_CODE_MAX_CONTEXT_CHARS": "1200",
        },
    )
    assert cfg.warm_bridge is True
    assert cfg.bridge_port == 9001
    assert cfg.max_context_chars == 1200


def test_cfg_03_data_dir_env(tmp_path):
    other = tmp_path / "elsewhere"
    cfg = load_config(data_dir=None, env={"MEM0_CODE_DATA_DIR": str(other)}, home=tmp_path / "home")
    assert cfg.data_dir == other.resolve()


def test_cfg_03_data_dir_env_beats_file(tmp_path):
    other = tmp_path / "env-dir"
    write_json(tmp_path / "config.json", {"data_dir": str(tmp_path / "file-dir")})
    cfg = load_config(data_dir=tmp_path, env={"MEM0_CODE_DATA_DIR": str(other)})
    assert cfg.data_dir == other.resolve()


# ------------------------------------------------- F2 (2026-12-11): read_dir + expansion


def test_cfg_f2_env_dir_is_self_containing(tmp_path):
    # S203: MEM0_CODE_DATA_DIR=X must also read config.json from X, not the default.
    x = tmp_path / "x"
    write_json(x / "config.json", {"top_k": 9})
    cfg = load_config(data_dir=None, env={"MEM0_CODE_DATA_DIR": str(x)},
                      home=tmp_path / "home")
    assert cfg.data_dir == x.resolve()
    assert cfg.top_k == 9


def test_cfg_f2_env_wins_over_config_inside_env_dir(tmp_path):
    # S204: env X, config inside X declares Y → env wins; config still read from X.
    x = tmp_path / "x"
    write_json(x / "config.json", {"data_dir": str(tmp_path / "y"), "top_k": 7})
    cfg = load_config(data_dir=None, env={"MEM0_CODE_DATA_DIR": str(x)},
                      home=tmp_path / "home")
    assert cfg.data_dir == x.resolve()
    assert cfg.top_k == 7


def test_cfg_f2_relative_data_dir_resolves(tmp_path):
    # S206: relative configured dir resolves against the argument/default dir.
    write_json(tmp_path / "config.json", {"data_dir": "data"})
    cfg = load_config(data_dir=tmp_path, env={})
    assert cfg.data_dir == (tmp_path / "data").resolve()


@pytest.mark.parametrize("suffix", ["", os.sep, "/"])
def test_cfg_f2_trailing_separator_same_dir(tmp_path, suffix):
    # S207: trailing slash/backslash must not produce a different or broken dir.
    cfg = load_config(data_dir=str(tmp_path / "data") + suffix, env={})
    assert cfg.data_dir == (tmp_path / "data").resolve()


def test_cfg_f2_percent_var_expansion(tmp_path, monkeypatch):
    # S216: %VAR% in a configured data_dir expands before resolve.
    monkeypatch.setenv("MEM0_TEST_DIR", str(tmp_path / "expanded"))
    cfg = load_config(data_dir=r"%MEM0_TEST_DIR%", env=os.environ.copy())
    assert cfg.data_dir == (tmp_path / "expanded").resolve()


def test_cfg_f2_percent_var_from_env_mapping(tmp_path):
    # Expansion honours the supplied env mapping; unset vars stay verbatim.
    cfg = load_config(data_dir=None, env={"MEM0_CODE_DATA_DIR": r"%F2_MISSING_VAR%\sub"},
                      home=tmp_path / "home")
    assert "%F2_MISSING_VAR%" in str(cfg.data_dir)


def test_cfg_f2_tilde_expansion(tmp_path, monkeypatch):
    # S216: ~ expands to home; no directory literally named "~" is produced.
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    cfg = load_config(data_dir="~/mem0", env=os.environ.copy(),
                      home=tmp_path / "home")
    assert cfg.data_dir == (tmp_path / "home" / "mem0").resolve()
    assert not (tmp_path / "~").exists()


# ---------------------------------------------------------------- TC-CFG-04


@pytest.mark.parametrize("bad", ["MAXIMUM", "Medium", "max"])
def test_cfg_04_enum_validation_fails_loud(tmp_path, bad):
    write_json(tmp_path / "config.json", {"hook_coverage": bad})
    with pytest.raises(ConfigError) as exc:
        load_config(data_dir=tmp_path, env={})
    msg = str(exc.value)
    assert "hook_coverage" in msg
    for valid in ("full", "medium", "minimum"):
        assert valid in msg


def test_cfg_04_search_scope_enum_accepts_global(tmp_path):
    write_json(tmp_path / "config.json", {"search_scope": "global"})
    cfg = load_config(data_dir=tmp_path, env={})
    assert cfg.search_scope == "global"


def test_cfg_04_search_scope_enum_rejects_unknown(tmp_path):
    write_json(tmp_path / "config.json", {"search_scope": "everything"})
    with pytest.raises(ConfigError) as exc:
        load_config(data_dir=tmp_path, env={})
    assert "search_scope" in str(exc.value)


def test_cfg_04_search_scope_source_enum(tmp_path):
    write_json(
        tmp_path / "config.json",
        {"search_scope": "repo", "search_scope_source": "other"},
    )
    with pytest.raises(ConfigError) as exc:
        load_config(data_dir=tmp_path, env={})
    assert "search_scope_source" in str(exc.value)


def test_cfg_04_explicit_scope_and_source_are_preserved(tmp_path):
    write_json(
        tmp_path / "config.json",
        {"search_scope": "dir", "search_scope_source": "user"},
    )
    cfg = load_config(data_dir=tmp_path, env={})
    assert cfg.search_scope == "dir"
    assert cfg.search_scope_source == "user"


def test_cfg_04_legacy_repo_without_source_is_preserved_with_warning(tmp_path):
    write_json(tmp_path / "config.json", {"search_scope": "repo"})
    cfg = load_config(data_dir=tmp_path, env={})
    assert cfg.search_scope == "repo"
    assert cfg.search_scope_source == "user"
    assert any("search_scope" in warning for warning in cfg.warnings)


def test_cfg_04_scope_change_never_changes_user_id(tmp_path):
    write_json(
        tmp_path / "config.json",
        {"user_id": "frank", "search_scope": "global"},
    )
    cfg = load_config(data_dir=tmp_path, env={})
    assert cfg.user_id == "frank"
    assert cfg.user_id != "default"


def test_cfg_04_copilot_memory_enum(tmp_path):
    write_json(tmp_path / "config.json", {"copilot_memory": "off"})
    with pytest.raises(ConfigError):
        load_config(data_dir=tmp_path, env={})


def test_cfg_04_env_enum_also_validated(tmp_path):
    with pytest.raises(ConfigError):
        load_config(data_dir=tmp_path, env={"MEM0_CODE_HOOK_COVERAGE": "everything"})


# ---------------------------------------------------------------- TC-CFG-05


@pytest.mark.parametrize("bad", [-1, 101, '"high"', 100.5, "null"])
def test_cfg_05_dedupe_range_rejected(tmp_path, bad):
    write_json(tmp_path / "config.json", '{"dedupe": %s}' % bad)
    with pytest.raises(ConfigError) as exc:
        load_config(data_dir=tmp_path, env={})
    assert "dedupe" in str(exc.value)


@pytest.mark.parametrize("good", [0, 40, 100])
def test_cfg_05_dedupe_bounds_accepted(tmp_path, good):
    write_json(tmp_path / "config.json", {"dedupe": good})
    cfg = load_config(data_dir=tmp_path, env={})
    assert cfg.dedupe == good


def test_cfg_05_dedupe_env_out_of_range(tmp_path):
    with pytest.raises(ConfigError):
        load_config(data_dir=tmp_path, env={"PLUGIN_OPTION_DEDUPE": "120"})


# ---------------------------------------------------------------- TC-CFG-06


def test_cfg_06_relative_mem0_install_resolves_against_config_dir(tmp_path):
    write_json(tmp_path / "config.json", {"mem0_install": "stack"})
    cfg = load_config(data_dir=tmp_path, env={})
    assert cfg.mem0_install == str(tmp_path / "stack")
    assert cfg.python_exe == sys.executable  # venv missing -> warning + fallback
    assert any("python_exe" in w for w in cfg.warnings)


def test_cfg_06_python_exe_defaults_into_venv(tmp_path):
    install = tmp_path / "stack"
    exe = touch(install / ".venv" / "Scripts" / "python.exe")
    write_json(tmp_path / "config.json", {"mem0_install": str(install)})
    cfg = load_config(data_dir=tmp_path, env={})
    assert cfg.python_exe == str(exe)
    assert not any("python_exe" in w for w in cfg.warnings)


def test_cfg_06_explicit_python_exe_kept_even_if_missing(tmp_path):
    missing = tmp_path / "nope" / "python.exe"
    write_json(tmp_path / "config.json", {"python_exe": str(missing)})
    cfg = load_config(data_dir=tmp_path, env={})
    assert cfg.python_exe == str(missing)
    assert any("python_exe" in w for w in cfg.warnings)


def test_cfg_06_paths_are_absolute(tmp_path):
    cfg = load_config(data_dir=tmp_path / "sub", env={})
    assert cfg.data_dir.is_absolute()
    assert Path(cfg.mem0_install).is_absolute()
    assert Path(cfg.python_exe).is_absolute()


# ---------------------------------------------------------------- TC-CFG-07


def test_cfg_07_corrupt_json_uses_defaults_and_warns(tmp_path):
    write_json(tmp_path / "config.json", "{oops")
    cfg = load_config(data_dir=tmp_path, env={})
    assert cfg.top_k == DEFAULTS["top_k"]
    assert cfg.hook_coverage == "medium"
    assert any("config.json" in w for w in cfg.warnings)


def test_cfg_07_json_of_wrong_shape_uses_defaults(tmp_path):
    write_json(tmp_path / "config.json", "[1,2,3]")
    cfg = load_config(data_dir=tmp_path, env={})
    assert cfg.top_k == DEFAULTS["top_k"]
    assert cfg.warnings


def test_cfg_07_bad_env_value_falls_back_with_warning(tmp_path):
    """A non-numeric env knob must not crash a hook: warning + default."""
    cfg = load_config(data_dir=tmp_path, env={"MEM0_CODE_TOP_K": "banana"})
    assert cfg.top_k == DEFAULTS["top_k"]
    assert any("top_k" in w for w in cfg.warnings)


def test_cfg_07_load_config_safe_never_raises_on_bad_enum(tmp_path):
    """Hook entry points use load_config_safe: domain violation -> defaults + warning."""
    write_json(tmp_path / "config.json", {"hook_coverage": "MAXIMUM"})
    seen = []
    cfg = load_config_safe(data_dir=tmp_path, env={}, warnings_sink=seen.extend)
    assert cfg.hook_coverage == DEFAULTS["hook_coverage"]
    assert cfg.top_k == DEFAULTS["top_k"]
    assert seen and "hook_coverage" in seen[0]


# ------------------------------------------------------------------ F10 mcp_log keys


def test_f10_mcp_log_defaults(tmp_path):
    cfg = load_config(data_dir=tmp_path, env={})
    assert cfg.mcp_log_dir == DEFAULTS["mcp_log_dir"]
    assert cfg.mcp_log_enabled is True
    assert cfg.mcp_log_max_chars == 300
    assert cfg.mcp_log_include_args is True
    assert cfg.mcp_log_retention_days is None


def test_f10_mcp_log_env_overrides(tmp_path):
    cfg = load_config(data_dir=tmp_path, env={
        "MEM0_CODE_MCP_LOG_DIR": str(tmp_path / "logs"),
        "MEM0_CODE_MCP_LOG_ENABLED": "false",
        "MEM0_CODE_MCP_LOG_MAX_CHARS": "120",
        "MEM0_CODE_MCP_LOG_INCLUDE_ARGS": "0",
        "MEM0_CODE_MCP_LOG_RETENTION_DAYS": "7",
    })
    assert cfg.mcp_log_dir == str(tmp_path / "logs")
    assert cfg.mcp_log_enabled is False
    assert cfg.mcp_log_max_chars == 120
    assert cfg.mcp_log_include_args is False
    # null-default knob must coerce to int, not the string "7"
    assert cfg.mcp_log_retention_days == 7


def test_f10_mcp_log_validation(tmp_path):
    with pytest.raises(ConfigError):
        load_config(data_dir=tmp_path, env={"MEM0_CODE_MCP_LOG_MAX_CHARS": "0"})
    write_json(tmp_path / "config.json", {"mcp_log_retention_days": -3})
    with pytest.raises(ConfigError):
        load_config(data_dir=tmp_path, env={})
    write_json(tmp_path / "config.json", {"mcp_log_enabled": "yes please"})
    with pytest.raises(ConfigError):
        load_config(data_dir=tmp_path, env={})
    (tmp_path / "config.json").unlink()
    # invalid bool via env: warning + default (same policy as other bool knobs)
    cfg = load_config(data_dir=tmp_path, env={"MEM0_CODE_MCP_LOG_ENABLED": "maybe"})
    assert cfg.mcp_log_enabled is True
    assert any("mcp_log_enabled" in w for w in cfg.warnings)


# ---------------------------------------------------------------- TC-CFG-08


def test_cfg_08_unknown_keys_warned_and_preserved(tmp_path):
    write_json(
        tmp_path / "config.json",
        {"future_k": 1, "on_demand_recall": {"enabled": False}},
    )
    cfg = load_config(data_dir=tmp_path, env={})
    assert any("future_k" in w for w in cfg.warnings)
    assert cfg.to_dict()["future_k"] == 1
    assert cfg.on_demand_recall["enabled"] is False
    cfg.save()
    again = load_config(data_dir=tmp_path, env={})
    assert again.to_dict()["future_k"] == 1


def test_cfg_08_unknown_nested_keys_preserved(tmp_path):
    write_json(tmp_path / "config.json", {"archive": {"enabled": True, "wobble": "x"}})
    cfg = load_config(data_dir=tmp_path, env={})
    assert cfg.to_dict()["archive"]["wobble"] == "x"


# ---------------------------------------------------------------- TC-CFG-09


def test_cfg_09_machine_id_created_once_and_reused(tmp_path):
    cfg1 = load_config(data_dir=tmp_path, env={})
    mid = cfg1.machine_id
    assert isinstance(mid, str) and mid
    cfg2 = load_config(data_dir=tmp_path, env={})
    assert cfg2.machine_id == mid
    with sqlite3.connect(cfg1.registry_path) as con:
        rows = con.execute("SELECT id, label, first_seen FROM machines").fetchall()
    assert len(rows) == 1
    assert rows[0][0] == mid
    assert rows[0][2]  # first_seen populated


def test_cfg_09_machine_id_override_wins(tmp_path):
    write_json(tmp_path / "config.json", {"machine_id": "my-machine"})
    cfg = load_config(data_dir=tmp_path, env={})
    assert cfg.machine_id == "my-machine"


def test_cfg_09_registry_path_default(tmp_path):
    cfg = load_config(data_dir=tmp_path, env={})
    assert cfg.registry_path == tmp_path / "provenance.db"


# ---------------------------------------------------------------- TC-CFG-10


def test_cfg_10_default_phrases_compile_to_one_regex(tmp_path):
    cfg = load_config(data_dir=tmp_path, env={})
    rx = cfg.trigger_regex()
    assert isinstance(rx, re.Pattern)
    assert rx.search("please RECALL that decision").group(0).lower() == "recall"
    assert rx.search("recall")
    assert not rx.search("memories of the recallable kind")  # word boundaries
    assert not rx.search("This recalls an earlier choice")
    assert rx.search("do you remember the qdrant port?")
    assert rx.search("last time we hit this")
    assert rx.search("what did we try before?")


def test_cfg_10_custom_phrases_replace_defaults(tmp_path):
    write_json(
        tmp_path / "config.json",
        {"on_demand_recall": {"enabled": True, "phrases": ["brain lookup"]}},
    )
    cfg = load_config(data_dir=tmp_path, env={})
    rx = cfg.trigger_regex()
    assert "brain lookup" in rx.pattern
    assert "what did we" not in rx.pattern
    assert rx.search("brain lookup please")
    assert not rx.search("what did we do")


def test_cfg_10_empty_phrases_disables_matching(tmp_path):
    write_json(
        tmp_path / "config.json",
        {"on_demand_recall": {"enabled": True, "phrases": []}},
    )
    cfg = load_config(data_dir=tmp_path, env={})
    assert cfg.trigger_regex() is None


def test_cfg_10_disabled_flag_disables_matching(tmp_path):
    write_json(tmp_path / "config.json", {"on_demand_recall": {"enabled": False}})
    cfg = load_config(data_dir=tmp_path, env={})
    assert cfg.trigger_regex() is None


def test_cfg_10_phrases_with_regex_metachars_are_literal(tmp_path):
    write_json(
        tmp_path / "config.json",
        {"on_demand_recall": {"enabled": True, "phrases": ["c++ (why?)"]}},
    )
    cfg = load_config(data_dir=tmp_path, env={})
    rx = cfg.trigger_regex()
    assert rx.search("explain c++ (why?) here")
    assert not rx.search("explain c why here")


# ---------------------------------------------------------------- accessors


def test_accessor_types_and_mapping(tmp_path):
    cfg = load_config(data_dir=tmp_path, env={})
    assert isinstance(cfg, Config)
    assert cfg.get("top_k") == 5
    assert cfg.get("nope", "dflt") == "dflt"
    assert cfg.config_path == tmp_path / "config.json"


# ---------------------------------------------------------------- recall-fidelity knobs (T-CFG-01..03)


def test_config_exposes_recall_fidelity_defaults(tmp_path):
    cfg = load_config(data_dir=tmp_path, env={})
    assert cfg.max_per_session == 2
    assert cfg.sibling_min_score == 0.72
    assert cfg.memory_live_transcript_window_seconds == 14400
    assert cfg.memory_session_window_seconds == 900
    assert cfg.memory_ambiguity_seconds == 5
    assert cfg.memory_manual_session_prefix == "manual-"
    assert cfg.archive_sync_enabled is True
    assert cfg.archive_sync_index_max_bytes == 33554432


def test_config_honors_recall_fidelity_overrides_from_config_json(tmp_path):
    write_json(
        tmp_path / "config.json",
        {
            "max_per_session": 3,
            "sibling_min_score": 0.8,
            "memory_live_transcript_window_seconds": 1800,
            "memory_session_window_seconds": 1200,
        },
    )
    cfg = load_config(data_dir=tmp_path, env={})
    assert cfg.max_per_session == 3
    assert cfg.sibling_min_score == 0.8
    assert cfg.memory_live_transcript_window_seconds == 1800
    assert cfg.memory_session_window_seconds == 1200


@pytest.mark.parametrize(
    "bad",
    [
        {"max_per_session": -1},
        {"max_per_session": 0},
        {"max_per_session": "two"},
        {"max_per_session": True},
        {"sibling_min_score": 1.5},
        {"sibling_min_score": -0.1},
        {"sibling_min_score": True},
        {"sibling_min_score": "high"},
        {"memory_live_transcript_window_seconds": 10},
        {"memory_live_transcript_window_seconds": "soon"},
        {"memory_live_transcript_window_seconds": True},
    ],
)
def test_config_validates_new_numeric_knobs(tmp_path, bad):
    write_json(tmp_path / "config.json", bad)
    with pytest.raises(ConfigError):
        load_config(data_dir=tmp_path, env={})
