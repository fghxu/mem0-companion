"""Config surface added by the 2026-12-09 handoff: ``hook_python``,
``transcript_search_roots`` and the ``llm`` block (SPEC §6, DESIGN §16 + §22.2).

These are the validation gates the LLM provider work depends on: a non-loopback
``llm.base_url`` must be a hard ``ConfigError`` unless the operator opted into egress.
"""
import pytest

from mem0_adapter.config import DEFAULTS, ConfigError, load_config

LOOPBACK = "http://127.0.0.1:9999/v1"
CLOUD = "https://bedrock-runtime.us-east-1.amazonaws.com/anthropic"


def write_json(path, obj):
    import json

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(obj if isinstance(obj, str) else json.dumps(obj), encoding="utf-8")
    return path


# ------------------------------------------------------------------ hook_python


def test_hook_python_defaults_to_auto(tmp_path):
    cfg = load_config(data_dir=tmp_path, env={})
    assert cfg.hook_python == "auto"


@pytest.mark.parametrize("mode", ["auto", "python", "pythonw"])
def test_hook_python_accepts_the_three_modes(tmp_path, mode):
    write_json(tmp_path / "config.json", {"hook_python": mode})
    assert load_config(data_dir=tmp_path, env={}).hook_python == mode


def test_hook_python_rejects_unknown_mode(tmp_path):
    write_json(tmp_path / "config.json", {"hook_python": "conda"})
    with pytest.raises(ConfigError) as exc:
        load_config(data_dir=tmp_path, env={})
    msg = str(exc.value)
    assert "hook_python" in msg
    for valid in ("auto", "python", "pythonw"):
        assert valid in msg


def test_hook_python_env_knob(tmp_path):
    cfg = load_config(data_dir=tmp_path, env={"MEM0_CODE_HOOK_PYTHON": "python"})
    assert cfg.hook_python == "python"


# ------------------------------------------------- transcript_search_roots (R-TRA-01)


def test_transcript_search_roots_defaults_empty_and_preserved(tmp_path):
    assert DEFAULTS["transcript_search_roots"] == []
    write_json(tmp_path / "config.json", {"transcript_search_roots": [r"D:\chats\*.jsonl"]})
    cfg = load_config(data_dir=tmp_path, env={})
    assert cfg.get("transcript_search_roots") == [r"D:\chats\*.jsonl"]


# ------------------------------------------------------------------ llm block


def test_llm_defaults_match_spec(tmp_path):
    cfg = load_config(data_dir=tmp_path, env={})
    llm = cfg.llm
    assert llm["provider"] == "auto"
    assert llm["base_url"] == ""
    assert llm["api_key_env"] == "MEM0_LLM_API_KEY"
    assert llm["aws_region"] == "us-east-1"
    assert llm["max_tokens"] == 4096
    assert llm["temperature"] == 0.1
    assert llm["timeout_ms"] == 60000
    assert llm["max_retries"] == 3
    assert llm["concurrency"] == 1
    assert llm["redact_home_paths"] is True
    assert llm["allow_cloud_egress"] is False


def test_llm_partial_file_deep_merges_over_defaults(tmp_path):
    write_json(tmp_path / "config.json", {"llm": {"provider": "anthropic", "model": "claude-x"}})
    llm = load_config(data_dir=tmp_path, env={}).llm
    assert llm["provider"] == "anthropic"
    assert llm["model"] == "claude-x"
    assert llm["max_tokens"] == 4096  # untouched default survives


@pytest.mark.parametrize("bad", ["gemini", "Auto", "openai-chat"])
def test_llm_provider_enum(tmp_path, bad):
    write_json(tmp_path / "config.json", {"llm": {"provider": bad}})
    with pytest.raises(ConfigError) as exc:
        load_config(data_dir=tmp_path, env={})
    assert "llm.provider" in str(exc.value)


def test_llm_provider_local_is_an_alias_for_stack(tmp_path):
    # TEST-PLAN TC-LLM-01 says provider="local"; DESIGN §22.2 names the value "stack".
    # The test plan is authoritative, so "local" is accepted as an alias.
    write_json(tmp_path / "config.json", {"llm": {"provider": "local"}})
    cfg = load_config(data_dir=tmp_path, env={})
    assert cfg.llm["provider"] == "local"


# ------------------------------------------- TC-LLM-03 / TC-LLM-04 (loopback guard)


def test_llm_non_loopback_base_url_requires_egress_flag(tmp_path):
    write_json(tmp_path / "config.json", {"llm": {"base_url": CLOUD}})
    with pytest.raises(ConfigError) as exc:
        load_config(data_dir=tmp_path, env={})
    msg = str(exc.value)
    assert "llm.allow_cloud_egress is false" in msg
    assert "bedrock-runtime.us-east-1.amazonaws.com" in msg


def test_llm_non_loopback_base_url_accepted_with_egress_flag(tmp_path):
    write_json(
        tmp_path / "config.json",
        {"llm": {"base_url": CLOUD, "allow_cloud_egress": True}},
    )
    cfg = load_config(data_dir=tmp_path, env={})
    assert cfg.llm["base_url"] == CLOUD


@pytest.mark.parametrize(
    "url",
    [
        LOOPBACK,
        "http://localhost:3030/v1",
        "http://[::1]:3030/v1",
        "",
    ],
)
def test_llm_loopback_base_url_accepted_without_egress(tmp_path, url):
    write_json(tmp_path / "config.json", {"llm": {"base_url": url}})
    cfg = load_config(data_dir=tmp_path, env={})
    assert cfg.llm["base_url"] == url


# ------------------------------------------- numeric domains (DESIGN §22.2)


@pytest.mark.parametrize("bad", [0, -1, '"4096"'])
def test_llm_max_tokens_must_be_positive(tmp_path, bad):
    write_json(tmp_path / "config.json", '{"llm": {"max_tokens": %s}}' % bad)
    with pytest.raises(ConfigError) as exc:
        load_config(data_dir=tmp_path, env={})
    assert "llm.max_tokens" in str(exc.value)


@pytest.mark.parametrize("bad", [0, 4, -1])
def test_llm_concurrency_must_be_one_to_three(tmp_path, bad):
    write_json(tmp_path / "config.json", {"llm": {"concurrency": bad}})
    with pytest.raises(ConfigError) as exc:
        load_config(data_dir=tmp_path, env={})
    assert "llm.concurrency" in str(exc.value)


# ------------------------------------------- TC-LLM-12 (aws_bedrock preconditions)


def test_llm_aws_bedrock_requires_region(tmp_path):
    write_json(
        tmp_path / "config.json",
        {"llm": {"provider": "aws_bedrock", "model": "anthropic.claude-v2",
                 "aws_region": "", "allow_cloud_egress": True}},
    )
    with pytest.raises(ConfigError) as exc:
        load_config(data_dir=tmp_path, env={})
    assert "llm.aws_region" in str(exc.value)


@pytest.mark.parametrize(
    "model",
    ["", "claude-v2", "us.foo.bar", "META.llama-3", "us."],
)
def test_llm_aws_bedrock_model_needs_upstream_prefix(tmp_path, model):
    write_json(
        tmp_path / "config.json",
        {"llm": {"provider": "aws_bedrock", "model": model, "aws_region": "us-east-1",
                 "allow_cloud_egress": True}},
    )
    with pytest.raises(ConfigError) as exc:
        load_config(data_dir=tmp_path, env={})
    assert "llm.model" in str(exc.value)


@pytest.mark.parametrize(
    "model",
    [
        "anthropic.claude-v2",
        "meta.llama3-70b-instruct-v1:0",
        "mistral.mistral-large-2402-v1:0",
        "cohere.command-r-plus-v1:0",
        "amazon.titan-text-premier-v1:0",
        "ai21.j2-ultra-v1",
        # F6 (D19 relaxation): region-scoped inference-profile ids.
        "us.anthropic.claude-sonnet-4-5",
        "eu.anthropic.claude-v2",
        "apac.meta.llama3-70b-instruct-v1:0",
        "global.anthropic.claude-v2",
    ],
)
def test_llm_aws_bedrock_accepts_prefixed_models(tmp_path, model):
    write_json(
        tmp_path / "config.json",
        {"llm": {"provider": "aws_bedrock", "model": model, "aws_region": "us-east-1",
                 "allow_cloud_egress": True}},
    )
    cfg = load_config(data_dir=tmp_path, env={})
    assert cfg.llm["model"] == model


def test_llm_aws_bedrock_requires_cloud_egress(tmp_path):
    # F6/S612: a Bedrock call is cloud egress even with no base_url.
    write_json(
        tmp_path / "config.json",
        {"llm": {"provider": "aws_bedrock", "model": "anthropic.claude-v2",
                 "aws_region": "us-east-1"}},
    )
    with pytest.raises(ConfigError) as exc:
        load_config(data_dir=tmp_path, env={})
    assert "allow_cloud_egress" in str(exc.value)


def test_llm_validation_does_not_run_for_other_providers(tmp_path):
    # aws_bedrock-only rules must not fire for the anthropic/openai dialects.
    write_json(tmp_path / "config.json", {"llm": {"provider": "anthropic", "model": "claude-x"}})
    load_config(data_dir=tmp_path, env={})


def test_llm_bad_config_degrades_to_defaults_in_safe_load(tmp_path):
    from mem0_adapter.config import load_config_safe

    write_json(tmp_path / "config.json", {"llm": {"base_url": CLOUD}})
    sink: list[str] = []
    cfg = load_config_safe(warnings_sink=sink.extend, data_dir=tmp_path, env={})
    assert cfg.llm["provider"] == "auto"
    assert sink, "expected the domain violation to be reported as a warning"
