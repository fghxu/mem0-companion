"""Config load / merge / precedence, typed accessors, validation, machine id.

Authority: SPEC §6 (config surface + defaults), DESIGN §16 (schema & precedence),
TEST-PLAN §1 (TC-CFG-*).

Precedence (last write wins):
    built-in defaults  ->  config.json  ->  environment
Env knobs: ``PLUGIN_OPTION_<NAME>`` and ``MEM0_CODE_<NAME>`` (NAME = upper-cased key),
plus ``MEM0_USER_ID`` (identity override) and ``MEM0_CODE_DATA_DIR`` (data dir override).

Failure policy:
- Unparseable / wrong-shape ``config.json``  -> warning + defaults (never crash a hook).
- Env value that cannot be coerced to the knob's type -> warning + lower-precedence value.
- A *loaded* value that violates its domain (enum, range) -> ``ConfigError`` (fail loud).
- Unknown keys -> warning at load, preserved through ``to_dict()``/``save()``.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

DEFAULT_DATA_DIR_NAME = "vscode-copilot-plugin"
DEFAULT_MEM0_INSTALL = r"C:\git\ad-hoc\mem0-install"

# SPEC §6 verbatim defaults (plus the two bridge knobs named in DESIGN §12.2).
DEFAULTS: dict[str, Any] = {
    "data_dir": "",  # resolved at load: <home>\.mem0\vscode-copilot-plugin
    "mem0_install": DEFAULT_MEM0_INSTALL,
    "python_exe": "",  # resolved at load: <mem0_install>\.venv\Scripts\python.exe
    # Dotted "module:function" that returns a configured mem0 Memory object. The
    # module name is NOT part of mem0 itself — it is whatever bootstrap the local
    # stack happens to ship (this PC: mem0_local:get_memory; other installs expose
    # it under a different name, e.g. mem0_mcp:build_memory). Overridable so the
    # adapter is not welded to one stack's file layout.
    "mem0_factory": "mem0_local:get_memory",
    # Cold-path Qdrant/embedder topology. Values left null/empty are read from
    # <mem0_install>\config.json; if that file does not exist (a stack wired in
    # code rather than config), set these explicitly.
    "stack_topology": {
        "host": "",
        "port": None,
        "collection": "",
        "embed_model": "",
        "dims": None,
    },
    "hook_coverage": "medium",
    # auto | python | pythonw (SPEC §6, R-PYW-03). Resolved by platforms.hook_python.
    "hook_python": "auto",
    "copilot_memory": "enabled",
    "warm_bridge": False,
    "bridge_port": 8791,
    "bridge_idle_minutes": 30,
    "bridge_fallback": True,
    "dedupe": 0,
    "dedupe_similarity_threshold": None,
    "user_id": "",  # resolved at load: OS username, lower-cased
    "top_k": 5,
    "max_context_chars": 4000,
    "search_scope": "global",
    # "default" = came from DEFAULTS; "user" = explicitly chosen in config.json
    # (or a preserved legacy installer default). Lets upgrades tell the two apart.
    "search_scope_source": "default",
    # Harness identity for reopen/recall provenance. Resolved from source_agent
    # when empty (see _host_for_source_agent).
    "host": "",
    "min_query_chars": 20,
    # R-OBS-01/TC-SEC-02: cap of the redacted payload written to logs\hooks.jsonl.
    # An unbounded hook log is a secret-retention leak of a different kind.
    "hook_log_max_chars": 2000,
    # F10 (2026-12-11): daily MCP invocation audit log shared by both servers.
    # mcp_audit.resolve_log_dir() is the shared resolver for the stack side too.
    "mcp_log_dir": r"C:\temp\logs\mem0",
    "mcp_log_enabled": True,
    "mcp_log_max_chars": 300,
    "mcp_log_include_args": True,
    "mcp_log_retention_days": None,
    "on_demand_recall": {
        "enabled": True,
        "phrases": [
            "recall",
            "research memory",
            "search memory",
            "search memories",
            "what did we",
            "last time",
            "previous session",
            "remember when",
            "do you remember",
            "memory on",
            "check memory",
            # NEW-3 (recall-fidelity): explicit-memory phrasings users actually type.
            "in our memory",
            "in my memory",
            "from memory",
            "from our memory",
            "what did we save",
        ],
    },
    "archive": {"enabled": True, "compress": False, "retention_days": None},
    "exclude": {"reasoning_text": False, "tool_results": False, "injected_spans": True},
    # Extra transcript globs, R-TRA-01 step 4.
    "transcript_search_roots": [],
    # Extraction-only LLM provider (SPEC §6, DESIGN §22.2). Embeddings and recall never
    # use it; a non-loopback base_url is refused unless allow_cloud_egress is true.
    "llm": {
        "provider": "auto",  # auto | stack | local | openai | anthropic | aws_bedrock
        "model": "",
        "base_url": "",
        # F6: where the provider template comes from. "auto" (default) reads the
        # stack's own config (factory load_config() -> <mem0_install>/config.json),
        # "none" builds it from stack_topology, anything else is a JSON path.
        "base_config": "auto",
        "api_key": "",
        "api_key_env": "MEM0_LLM_API_KEY",
        "aws_region": "us-east-1",
        "aws_profile": "",
        "max_tokens": 4096,
        "temperature": 0.1,
        "timeout_ms": 60000,
        "max_retries": 3,
        "concurrency": 1,
        "redact_home_paths": True,
        "allow_cloud_egress": False,
    },
    "backfill": {"batch_size": 1, "llm_concurrency": 1},
    "eval": {"question_files": ["mini.jsonl", "full-50.jsonl"]},
    # PI-2 (PROVENANCE-INTEGRITY-DESIGN §9): session correlation for MCP writes.
    # Max age of an evidence-store session still considered "active".
    "memory_session_window_seconds": 900,
    # RF-14: an older evidence row is still "active" when its live transcript file
    # was modified within this window (4 hours).
    "memory_live_transcript_window_seconds": 14400,
    # RF-15: how many memories from one source session recall may return, and the
    # minimum score a non-first sibling needs to be kept.
    "max_per_session": 2,
    "sibling_min_score": 0.72,
    # Two cwd matches inside this window make the match ambiguous (confidence low).
    "memory_ambiguity_seconds": 5,
    # Prefix of the synthetic session id used when no evidence session is active.
    "memory_manual_session_prefix": "manual-",
    # PI-3: master switch for the synchronous stop-time archive/index sync.
    "archive_sync_enabled": True,
    # Above this archive size the sync skips the full FTS re-index (indexed=false).
    "archive_sync_index_max_bytes": 33554432,
    "machine_id": "",  # resolved from the registry `machines` row on first use
    # Harness identity stamped on live-captured sessions (F7, S714). Backfill keeps
    # the parser-derived value; this key only governs the live capture path.
    "source_agent": "vscode-copilot",
}

# Domains that must fail loud when a loaded value violates them (DESIGN §16).
ENUMS: dict[str, tuple[str, ...]] = {
    "hook_coverage": ("full", "medium", "minimum"),
    "hook_python": ("auto", "python", "pythonw"),
    "copilot_memory": ("enabled", "disabled"),
    "search_scope": ("global", "repo", "dir", "mine"),
    "search_scope_source": ("default", "user"),
}

# source_agent -> host (reopen/recall provenance). Unknown harnesses are
# "unknown" so reopen evidence never fabricates a command for them.
HOST_FOR_SOURCE_AGENT = {
    "vscode-copilot": "vscode",
    "copilot-cli": "copilot-cli",
    "claude-code": "claude-code",
    "codex": "codex",
}


def _host_for_source_agent(source_agent: str) -> str:
    return HOST_FOR_SOURCE_AGENT.get(str(source_agent or "").strip().lower(), "unknown")

# DESIGN §22.2. "local" is accepted as an alias of "stack" because TEST-PLAN TC-LLM-01
# names the value that way; both mean "use the stack config untouched, zero egress".
LLM_PROVIDERS = ("auto", "stack", "local", "openai", "anthropic", "aws_bedrock")

# Model-id prefixes Bedrock uses to name the upstream vendor (DESIGN §22.2).
BEDROCK_MODEL_PREFIXES = ("anthropic.", "meta.", "mistral.", "cohere.", "amazon.", "ai21.")

# F6 (D19 relaxation): region-scoped inference-profile ids start with one of these
# and then carry a normal vendor prefix (e.g. "us.anthropic.claude-sonnet-4-5").
BEDROCK_REGION_PREFIXES = ("us.", "eu.", "apac.", "global.")

# F6: llm.api_key_env must name an environment variable, never contain a key value.
API_KEY_ENV_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1", "[::1]")

ENV_PREFIXES = ("PLUGIN_OPTION_", "MEM0_CODE_")

# `machines` DDL is DESIGN §11.1; provenance.py owns the rest of the schema.
_MACHINES_DDL = """
CREATE TABLE IF NOT EXISTS machines(
  id TEXT PRIMARY KEY, label TEXT, first_seen TEXT NOT NULL);
"""


class ConfigError(ValueError):
    """A loaded config value violates its declared domain."""


def default_user_id() -> str:
    """Machine user, lower-cased. Never a name inferred from conversation content."""
    for key in ("USERNAME", "USER", "LOGNAME"):
        v = os.environ.get(key)
        if v:
            return v.lower()
    import getpass

    return getpass.getuser().lower()


def _coerce(value: Any, template: Any, key: str, warnings: list[str]) -> Any:
    """Coerce an env string (or JSON scalar) to the type of the default value."""
    if isinstance(template, bool):
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off"):
            return False
        warnings.append(f"config: env knob {key}={value!r} is not boolean; ignored")
        return None
    if isinstance(template, int) and not isinstance(template, bool):
        try:
            return int(str(value).strip())
        except (TypeError, ValueError):
            warnings.append(f"config: env knob {key}={value!r} is not an integer; ignored")
            return None
    if isinstance(template, float):
        try:
            return float(str(value).strip())
        except (TypeError, ValueError):
            warnings.append(f"config: env knob {key}={value!r} is not a number; ignored")
            return None
    if isinstance(template, (list, dict)):
        if isinstance(value, (list, dict)):
            return value
        try:
            parsed = json.loads(str(value))
        except (TypeError, ValueError):
            warnings.append(f"config: env knob {key}={value!r} is not JSON; ignored")
            return None
        return parsed
    if isinstance(template, str):
        return str(value)
    if template is None:
        # Null-default knobs (e.g. mcp_log_retention_days) still have a domain
        # type; parse numbers so validation sees an int/float, not "7".
        text = str(value).strip()
        try:
            return int(text)
        except ValueError:
            pass
        try:
            return float(text)
        except ValueError:
            pass
        return text
    return value


def _deep_merge(base: dict, overlay: Mapping) -> dict:
    # Nested dicts are copied, never aliased: a caller mutating cfg.llm must not
    # be able to poison the module-level DEFAULTS mapping for the whole process.
    out: dict[str, Any] = {}
    for k, v in base.items():
        out[k] = _deep_merge(v, {}) if isinstance(v, dict) else v
    for k, v in overlay.items():
        if isinstance(v, Mapping) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = dict(v) if isinstance(v, dict) else v
    return out


def _env_overrides(env: Mapping[str, str], warnings: list[str]) -> dict[str, Any]:
    """Collect PLUGIN_OPTION_* / MEM0_CODE_* / MEM0_USER_ID into a merged-mapping."""
    found: dict[str, Any] = {}
    for name, raw in env.items():
        key: str | None = None
        for prefix in ENV_PREFIXES:
            if name.upper().startswith(prefix):
                key = name[len(prefix) :].lower()
                break
        if key is None and name.upper() == "MEM0_USER_ID":
            key = "user_id"
        if key is None:
            continue
        if key not in DEFAULTS:
            warnings.append(f"config: unknown env knob {name} (ignored)")
            continue
        value = _coerce(raw, DEFAULTS[key], key, warnings)
        if value is not None:
            found[key] = value
    return found


def _warn_unknown_keys(raw_file: Mapping[str, Any], warnings: list[str]) -> None:
    for key in raw_file:
        if key not in DEFAULTS:
            warnings.append(f"config: unknown key {key!r} in config.json (preserved)")


def _validate(raw: Mapping[str, Any]) -> None:
    for key, allowed in ENUMS.items():
        val = raw.get(key)
        if key in raw and val not in allowed:
            raise ConfigError(
                f"config: {key}={val!r} is invalid; expected one of {list(allowed)}"
            )
    dedupe = raw.get("dedupe")
    if isinstance(dedupe, bool) or not isinstance(dedupe, int) or not 0 <= dedupe <= 100:
        raise ConfigError(
            f"config: dedupe={dedupe!r} is invalid; expected an integer in [0, 100]"
        )
    thr = raw.get("dedupe_similarity_threshold")
    if thr is not None and (isinstance(thr, bool) or not isinstance(thr, (int, float)) or not 0.0 <= thr <= 1.0):
        raise ConfigError(
            f"config: dedupe_similarity_threshold={thr!r} is invalid; expected null or a float in [0, 1]"
        )
    for key in ("top_k", "max_context_chars", "min_query_chars", "bridge_port",
                "bridge_idle_minutes", "hook_log_max_chars"):
        val = raw.get(key)
        if isinstance(val, bool) or not isinstance(val, int) or val < 0:
            raise ConfigError(f"config: {key}={val!r} is invalid; expected a non-negative integer")
    if raw.get("hook_log_max_chars", 0) < 1:
        raise ConfigError("config: hook_log_max_chars must be >= 1 (0 would disable the hook audit log)")
    # F10: the MCP audit log switches.
    mcm = raw.get("mcp_log_max_chars")
    if isinstance(mcm, bool) or not isinstance(mcm, int) or mcm < 1:
        raise ConfigError("config: mcp_log_max_chars must be an integer >= 1")
    retention = raw.get("mcp_log_retention_days")
    if retention is not None and (isinstance(retention, bool)
                                  or not isinstance(retention, int) or retention < 0):
        raise ConfigError("config: mcp_log_retention_days must be null or an integer >= 0")
    for key in ("mcp_log_enabled", "mcp_log_include_args"):
        if not isinstance(raw.get(key), bool):
            raise ConfigError(f"config: {key} must be a boolean")
    if not str(raw.get("mcp_log_dir") or "").strip():
        raise ConfigError("config: mcp_log_dir must be a non-empty path")
    for key in ("warm_bridge", "bridge_fallback", "archive_sync_enabled"):
        if not isinstance(raw.get(key), bool):
            raise ConfigError(f"config: {key}={raw.get(key)!r} is invalid; expected a boolean")
    # PI-2/PI-3 knobs (PROVENANCE-INTEGRITY-DESIGN §9).
    window = raw.get("memory_session_window_seconds")
    if isinstance(window, bool) or not isinstance(window, int) or window < 60:
        raise ConfigError(
            "config: memory_session_window_seconds must be an integer >= 60"
        )
    for key in ("memory_ambiguity_seconds", "archive_sync_index_max_bytes"):
        val = raw.get(key)
        if isinstance(val, bool) or not isinstance(val, int) or val < 0:
            raise ConfigError(f"config: {key}={val!r} is invalid; expected a non-negative integer")
    if not str(raw.get("memory_manual_session_prefix") or "").strip():
        raise ConfigError("config: memory_manual_session_prefix must be a non-empty string")
    # Recall-fidelity knobs (RF-14/RF-15, TDD §0 item 3).
    mps = raw.get("max_per_session")
    if isinstance(mps, bool) or not isinstance(mps, int) or mps < 1:
        raise ConfigError("config: max_per_session must be an integer >= 1")
    sms = raw.get("sibling_min_score")
    if isinstance(sms, bool) or not isinstance(sms, (int, float)) or not 0.0 <= float(sms) <= 1.0:
        raise ConfigError("config: sibling_min_score must be a number in [0.0, 1.0]")
    live = raw.get("memory_live_transcript_window_seconds")
    if isinstance(live, bool) or not isinstance(live, int) or live < 60:
        raise ConfigError(
            "config: memory_live_transcript_window_seconds must be an integer >= 60"
        )
    _validate_llm(raw.get("llm"))


def _validate_llm(llm: Any) -> None:
    """DESIGN §22.2 — validate the extraction-provider block. Never called from a hook."""
    if llm is None:
        return
    if not isinstance(llm, dict):
        raise ConfigError("config: llm must be a JSON object")
    provider = llm.get("provider", "auto")
    if provider not in LLM_PROVIDERS:
        raise ConfigError(
            f"config: llm.provider={provider!r} is invalid; expected one of {list(LLM_PROVIDERS)}"
        )
    max_tokens = llm.get("max_tokens")
    if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens < 1:
        raise ConfigError(
            f"config: llm.max_tokens={max_tokens!r} is invalid; expected an integer >= 1"
        )
    concurrency = llm.get("concurrency")
    if isinstance(concurrency, bool) or not isinstance(concurrency, int) or not 1 <= concurrency <= 3:
        raise ConfigError(
            f"config: llm.concurrency={concurrency!r} is invalid; expected an integer in [1, 3]"
        )
    for key in ("timeout_ms", "max_retries"):
        val = llm.get(key)
        if isinstance(val, bool) or not isinstance(val, int) or val < 0:
            raise ConfigError(
                f"config: llm.{key}={val!r} is invalid; expected a non-negative integer"
            )
    temperature = llm.get("temperature")
    if isinstance(temperature, bool) or not isinstance(temperature, (int, float)) or not 0.0 <= temperature <= 2.0:
        raise ConfigError(
            f"config: llm.temperature={temperature!r} is invalid; expected a number in [0, 2]"
        )
    base_url = str(llm.get("base_url") or "").strip()
    host = _url_host(base_url)
    if host and host not in LOOPBACK_HOSTS and not llm.get("allow_cloud_egress"):
        raise ConfigError(
            f"config: llm.allow_cloud_egress is false but base_url host is {host}; "
            f"set llm.allow_cloud_egress=true to permit egress"
        )
    # F6: api_key_env names an env var; a token in it is a misconfiguration. The
    # message must never echo the value (S607).
    env_name = str(llm.get("api_key_env") or "")
    if env_name.strip() and not API_KEY_ENV_RE.match(env_name.strip()):
        raise ConfigError(
            "config: llm.api_key_env must name an environment variable, not contain "
            "a key value; the value was ignored"
        )
    if provider == "aws_bedrock":
        # F6: a Bedrock call is cloud egress even with no base_url.
        if not llm.get("allow_cloud_egress"):
            raise ConfigError(
                "config: llm.provider=aws_bedrock requires llm.allow_cloud_egress=true "
                "(a Bedrock call leaves this machine even without llm.base_url)"
            )
        if not str(llm.get("aws_region") or "").strip():
            raise ConfigError(
                "config: llm.provider=aws_bedrock requires llm.aws_region "
                "(e.g. us-east-1)"
            )
        model = str(llm.get("model") or "").strip()
        # D19 relaxation: region-scoped inference-profile ids (us./eu./apac./global.)
        # wrap a normal vendor prefix and are accepted.
        if model.startswith(BEDROCK_REGION_PREFIXES):
            model = model.split(".", 1)[1]
        if not model.startswith(BEDROCK_MODEL_PREFIXES):
            raise ConfigError(
                f"config: llm.model={model!r} is invalid for aws_bedrock; it must start with "
                f"an upstream provider prefix {list(BEDROCK_MODEL_PREFIXES)} "
                f"(optionally behind a region prefix {list(BEDROCK_REGION_PREFIXES)}), "
                f'e.g. "us.anthropic.claude-sonnet-4-5".'
            )


def _url_host(url: str) -> str:
    """Host portion of a URL without resolving anything (empty when not a URL)."""
    if not url or "://" not in url:
        return ""
    rest = url.split("://", 1)[1]
    authority = rest.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    host = authority.rsplit("@", 1)[-1]
    if host.startswith("["):  # IPv6 literal
        return (host.split("]", 1)[0] + "]").lower()
    return host.split(":", 1)[0].lower()


class Config:
    """Typed view over the merged config mapping."""

    def __init__(self, raw: dict[str, Any], *, data_dir: Path, warnings: list[str]) -> None:
        self._raw = raw
        self.warnings = warnings
        self.data_dir: Path = data_dir
        self.config_path: Path = data_dir / "config.json"
        self.registry_path: Path = Path(raw["registry_path"])
        self.machine_id: str = raw["machine_id"]
        self.source_agent: str = str(raw.get("source_agent") or "vscode-copilot")
        self.mem0_install: str = raw["mem0_install"]
        self.python_exe: str = raw["python_exe"]
        self.mem0_factory: str = raw["mem0_factory"]
        self.user_id: str = raw["user_id"]
        self.hook_coverage: str = raw["hook_coverage"]
        self.hook_python: str = raw["hook_python"]
        self.copilot_memory: str = raw["copilot_memory"]
        self.warm_bridge: bool = raw["warm_bridge"]
        self.bridge_port: int = raw["bridge_port"]
        self.bridge_idle_minutes: int = raw["bridge_idle_minutes"]
        self.bridge_fallback: bool = raw["bridge_fallback"]
        self.dedupe: int = raw["dedupe"]
        self.dedupe_similarity_threshold = raw["dedupe_similarity_threshold"]
        self.top_k: int = raw["top_k"]
        self.max_context_chars: int = raw["max_context_chars"]
        self.search_scope: str = raw["search_scope"]
        self.search_scope_source: str = raw.get("search_scope_source", "default")
        self.host: str = (
            str(raw.get("host") or "").strip()
            or _host_for_source_agent(self.source_agent)
        )
        self.min_query_chars: int = raw["min_query_chars"]
        self.hook_log_max_chars: int = raw["hook_log_max_chars"]
        # F10: MCP audit log (mcp_audit.configure reads these via cfg.get()).
        self.mcp_log_dir: str = raw["mcp_log_dir"]
        self.mcp_log_enabled: bool = raw["mcp_log_enabled"]
        self.mcp_log_max_chars: int = raw["mcp_log_max_chars"]
        self.mcp_log_include_args: bool = raw["mcp_log_include_args"]
        self.mcp_log_retention_days = raw["mcp_log_retention_days"]
        self.transcript_search_roots: list = raw["transcript_search_roots"]
        self.on_demand_recall: dict = raw["on_demand_recall"]
        # Recall-fidelity knobs (RF-14/RF-15). Config has no __getattr__, so every
        # consumer-facing DEFAULTS key must be exposed here explicitly.
        self.max_per_session: int = raw["max_per_session"]
        self.sibling_min_score: float = float(raw["sibling_min_score"])
        self.memory_live_transcript_window_seconds: int = raw[
            "memory_live_transcript_window_seconds"
        ]
        self.memory_session_window_seconds: int = raw["memory_session_window_seconds"]
        self.memory_ambiguity_seconds: int = raw["memory_ambiguity_seconds"]
        self.memory_manual_session_prefix: str = raw["memory_manual_session_prefix"]
        self.archive_sync_enabled: bool = raw["archive_sync_enabled"]
        self.archive_sync_index_max_bytes: int = raw["archive_sync_index_max_bytes"]
        self.archive: dict = raw["archive"]
        self.exclude: dict = raw["exclude"]
        self.llm: dict = raw["llm"]
        self.backfill: dict = raw["backfill"]
        self.eval: dict = raw["eval"]
        self._trigger_regex: re.Pattern[str] | None = None
        self._trigger_built = False

    # -- generic access ------------------------------------------------------
    def get(self, key: str, default: Any = None) -> Any:
        return self._raw.get(key, default)

    def to_dict(self) -> dict[str, Any]:
        """Merged view including unknown keys (never dropped)."""
        out = {k: v for k, v in self._raw.items() if k not in ("data_dir", "registry_path")}
        out["data_dir"] = str(self.data_dir)
        return out

    def save(self) -> Path:
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        self.config_path.write_text(
            json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        return self.config_path

    # -- trigger phrases (TC-CFG-10) ----------------------------------------
    def trigger_regex(self) -> re.Pattern[str] | None:
        if not self._trigger_built:
            self._trigger_regex = _build_trigger_regex(self.on_demand_recall)
            self._trigger_built = True
        return self._trigger_regex


def _build_trigger_regex(odr: Mapping[str, Any]) -> re.Pattern[str] | None:
    if not odr.get("enabled", True):
        return None
    phrases = [p for p in odr.get("phrases", []) if isinstance(p, str) and p.strip()]
    if not phrases:
        return None
    parts = []
    for p in sorted(phrases, key=len, reverse=True):
        body = re.escape(p.strip()).replace("\\ ", " ")
        lead = r"\b" if p.strip()[0].isalnum() or p.strip()[0] == "_" else ""
        tail = r"\b" if p.strip()[-1].isalnum() or p.strip()[-1] == "_" else ""
        parts.append(f"{lead}{body}{tail}")
    return re.compile("(?:%s)" % "|".join(parts), re.IGNORECASE)


def _machine_id(data_dir: Path, override: str, warnings: list[str]) -> tuple[str, Path]:
    """Registry `machines` row: created on first use, reused thereafter (DESIGN §16)."""
    registry = data_dir / "provenance.db"
    try:
        # S211 (FIX-DESIGN 2026-12-11): an unusable data dir (a file in the way,
        # read-only, ...) must degrade to a warning, never crash the hook.
        registry.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        warnings.append(f"config: cannot create data dir {registry.parent}: {exc}")
        return (override or default_user_id()), registry
    try:
        con = sqlite3.connect(str(registry))
    except sqlite3.Error as exc:  # pragma: no cover - unreadable data dir
        warnings.append(f"config: cannot open registry {registry}: {exc}")
        return (override or default_user_id()), registry
    try:
        con.execute(_MACHINES_DDL)
        rows = con.execute("SELECT id FROM machines ORDER BY first_seen").fetchall()
        if override:
            mid = override
        elif rows:
            mid = rows[0][0]
        else:
            mid = _new_machine_id()
        con.execute(
            "INSERT OR IGNORE INTO machines(id, label, first_seen) VALUES(?,?,?)",
            (mid, _machine_label(), _now_iso()),
        )
        con.commit()
    except sqlite3.Error as exc:  # pragma: no cover
        warnings.append(f"config: registry machine_id unavailable: {exc}")
        mid = override or default_user_id()
    finally:
        con.close()
    return mid, registry


def _new_machine_id() -> str:
    import socket
    import uuid

    # socket.gethostname, NOT the platform node probe: same value, no subprocess.
    node = re.sub(r"[^a-z0-9-]+", "-", socket.gethostname().lower()).strip("-")
    suffix = uuid.uuid4().hex[:8]
    return f"{node or 'machine'}-{suffix}"


def _machine_label() -> str:
    """OS label for the registry ``machines`` row, built without ``platform``.

    The ``platform`` system/release probes are not pure on Windows: they run
    ``cmd /c ver`` through a shell. This runs on every ``load_config()`` — i.e. in
    every hook — and the hook host is ``pythonw.exe``, which has no console, so
    Windows allocated a NEW console for that ``cmd.exe``: a visible window on every
    event (FIX handoff #2). ``sys.getwindowsversion()`` and ``os.uname()`` are
    in-process syscalls. The label is informational, so existing rows keep their
    old value; no migration.
    """
    if os.name == "nt":
        v = sys.getwindowsversion()
        arch = os.environ.get("PROCESSOR_ARCHITECTURE", "unknown")
        return f"Windows {v.major}.{v.minor}.{v.build} ({arch})"
    try:
        u = os.uname()  # type: ignore[attr-defined]
    except AttributeError:  # pragma: no cover - exotic non-POSIX platform
        return f"{os.name} (unknown)"
    return f"{u.sysname} {u.release} ({u.machine})"


def _now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_config(
    *,
    data_dir: Path | str | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | str | None = None,
) -> Config:
    """Load, merge, validate. Raises ``ConfigError`` only for domain violations."""
    env = os.environ if env is None else env
    warnings: list[str] = []

    # 1. data dir: env > config.json > argument > default(<home>\.mem0\...)
    # F2 (FIX-DESIGN 2026-12-11): ``~``/``%VAR%`` expand *before* resolving, and the
    # env override also moves where config.json is read from — a relocated data dir
    # must be self-contained (RC-2: the old ``read_dir = arg_dir or default_dir``
    # read the config from one dir while writing runtime data into another).
    home_path = Path(home) if home else Path.home()
    default_dir = home_path / ".mem0" / DEFAULT_DATA_DIR_NAME

    def _expand(value: Path) -> Path:
        # Expand ~ then %VAR% / $VAR / ${VAR} against the *supplied* env mapping
        # (not just os.environ) so a caller-provided environment is honoured and
        # tests stay deterministic. An unset variable is left verbatim.
        text = str(value)
        text = re.sub(
            r"\$\{(\w+)\}|%(\w+)%|\$(\w+)",
            lambda m: env.get(m.group(1) or m.group(2) or m.group(3), m.group(0)),
            text,
        )
        try:
            return Path(text).expanduser()
        except (OSError, ValueError):  # hostile env value: keep it verbatim
            return value

    arg_dir = _expand(Path(data_dir)) if data_dir else None
    env_dir = None
    for prefix in ENV_PREFIXES:
        v = _env_get(env, prefix + "DATA_DIR")
        if v:
            env_dir = _expand(Path(v))
            break
    file_dir = None
    raw_file: dict[str, Any] = {}
    read_dir = env_dir or arg_dir or default_dir
    cfg_file = read_dir / "config.json"
    if cfg_file.exists():
        try:
            loaded = json.loads(cfg_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            warnings.append(f"config: cannot parse {cfg_file} ({exc}); using defaults")
            loaded = None
        if isinstance(loaded, dict):
            raw_file = loaded
            if isinstance(raw_file.get("data_dir"), str) and raw_file["data_dir"].strip():
                file_dir = _expand(Path(raw_file["data_dir"]))
        elif loaded is not None:
            warnings.append(f"config: {cfg_file} is not a JSON object; using defaults")
    data = env_dir or file_dir or arg_dir or default_dir
    if not data.is_absolute():
        data = (arg_dir or default_dir) / data
    data = data.resolve()

    # 2. merge: defaults <- config.json <- env
    raw = _deep_merge(DEFAULTS, raw_file)
    env_over = _env_overrides(env, warnings)
    raw = _deep_merge(raw, env_over)
    _warn_unknown_keys(raw_file, warnings)
    raw["data_dir"] = str(data)

    # Scope-source upgrade policy (UNIVERSAL-MEMORY-DESIGN §3): a config.json
    # that sets "repo" without search_scope_source predates the scope fix.
    # Preserve the value, mark it as a user choice, and warn — never silently
    # upgrade it. An explicit env override is also a user choice.
    if "search_scope" in env_over:
        raw["search_scope_source"] = "user"
    elif (
        str(raw_file.get("search_scope") or "").strip().lower() == "repo"
        and "search_scope_source" not in raw_file
    ):
        raw["search_scope_source"] = "user"
        warnings.append(
            'config: search_scope "repo" preserved as an explicit choice '
            '(search_scope_source="user"); set "search_scope": "global" in '
            "config.json for universal recall"
        )

    # 3. validate domains (fail loud)
    _validate(raw)

    # 4. normalize paths
    install = str(raw["mem0_install"] or DEFAULT_MEM0_INSTALL)
    install_path = Path(install)
    if not install_path.is_absolute():
        install_path = data / install_path
    raw["mem0_install"] = str(install_path)

    exe = str(raw["python_exe"] or "").strip()
    if exe:
        exe_path = Path(exe)
        if not exe_path.is_absolute():
            exe_path = data / exe_path
        if not exe_path.exists():
            # Explicit operator choice: keep it, warn (it may appear later).
            warnings.append(f"config: python_exe {exe_path} not found (kept as configured)")
    else:
        default_exe = install_path / ".venv" / "Scripts" / "python.exe"
        if default_exe.exists():
            exe_path = default_exe
        else:
            warnings.append(
                f"config: stack venv {default_exe} not found; using python_exe={sys.executable}"
            )
            exe_path = Path(sys.executable)
    raw["python_exe"] = str(exe_path)

    if not str(raw["user_id"] or "").strip():
        raw["user_id"] = default_user_id()

    raw["machine_id"], registry = _machine_id(
        data, str(raw["machine_id"] or "").strip(), warnings
    )
    raw["registry_path"] = str(registry)

    return Config(raw, data_dir=data, warnings=warnings)


def _env_get(env: Mapping[str, str], name: str) -> str | None:
    if name in env:
        return env[name]
    upper = {k.upper(): v for k, v in env.items()}
    return upper.get(name)


def load_config_safe(warnings_sink: Callable[[Iterable[str]], None] | None = None, **kwargs) -> Config:
    """Entry-point helper (DESIGN §16): a domain violation degrades to defaults, never raises."""
    try:
        return load_config(**kwargs)
    except ConfigError as exc:
        data = Path(kwargs.get("data_dir") or (Path.home() / ".mem0" / DEFAULT_DATA_DIR_NAME))
        raw = dict(DEFAULTS)
        raw["registry_path"] = str(data / "provenance.db")
        raw["machine_id"] = ""
        cfg = Config(raw, data_dir=data, warnings=[str(exc)])
        if warnings_sink is not None:
            warnings_sink(cfg.warnings)
        return cfg
