"""Memory + LLM selection for the adapter (DESIGN §22).

One code path serves every LLM backend. Only the ``base_url`` decides the wire
dialect, exactly like the reference client ``C:\\git\\cc\\pretoolhook\\src\\LlmReview.ps1``:
a URL ending in ``/anthropic`` (or ``/v1/messages``) is Anthropic Messages, anything
else is OpenAI-compatible chat-completions. ``provider: auto`` is the default; an
explicit ``llm.provider`` overrides the URL.

Embeddings, the vector store and recall never come through here — they stay on the
local stack (SPEC R-LLM-01). This module is the only place allowed to build a
non-local LLM client.

Heavy clients (``mem0``, ``anthropic``, ``openai``, ``boto3``) and ``keyring`` are
imported lazily inside functions so importing this module stays free of network
libraries (TC-NET-04).
"""

from __future__ import annotations

import copy
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable

from mem0_adapter import local_swap
from mem0_adapter.platforms import log_stderr

from mem0_adapter.config import API_KEY_ENV_RE, Config, LLM_PROVIDERS

#: Vendored flat-import modules (``memory_core``), added to sys.path on demand by
#: :func:`_redact_secrets` rather than at import time — see gap G3.
_CORE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "core")

LLM_KEYS = tuple(__import__("mem0_adapter.config", fromlist=["DEFAULTS"]).DEFAULTS["llm"].keys())
ENDPOINT_KEYS = (
    "provider", "base_url", "base_config", "api_key", "api_key_env",
    "aws_region", "aws_profile",
)


def resolve_section(cfg, name: str = "llm") -> dict:
    """Resolve one tier field-by-field without widening endpoint or egress scope."""
    from mem0_adapter import config

    base = dict(cfg.llm)
    if name == "llm":
        return base
    smart = dict(getattr(cfg, "llm_smart", None) or {})
    own_endpoint = smart.get("provider") is not None or smart.get("base_url") is not None
    resolved = {}
    for key in LLM_KEYS:
        value = smart.get(key)
        if value is not None:
            resolved[key] = value
        elif key in ENDPOINT_KEYS and own_endpoint:
            resolved[key] = config.DEFAULTS["llm"][key]
        else:
            resolved[key] = base.get(key)
    resolved["reasoning"] = bool(smart.get("reasoning", False))
    resolved["structured_mode"] = smart.get("structured_mode") or "auto"
    return resolved


class SectionView:
    def __init__(self, cfg, name: str):
        self._cfg = cfg
        self.section_name = name
        self.llm = resolve_section(cfg, name)
        self.keyring_users = ("llm_smart", "llm") if name == "llm_smart" else ("llm",)

    def __getattr__(self, item):
        return getattr(self._cfg, item)


def section_view(cfg, name: str = "llm") -> SectionView:
    return SectionView(cfg, name)


__all__ = [
    "ANTHROPIC_VERSION",
    "DIALECT_RULES",
    "LLMProviderError",
    "build_llm",
    "build_mem0_config",
    "doctor",
    "format_doctor",
    "map_error",
    "memory",
    "normalize_base_url",
    "redact_before_egress",
    "resolve_key",
    "reset_memory_factory_for_tests",
    "select_dialect",
    "select_provider",
    "section_view",
    "resolve_section",
    "stack_endpoint_info",
    "set_memory_factory_for_tests",
]

# --------------------------------------------------------------------------- dialect

#: Ordered dialect routes, first match wins (DESIGN §22.4). The table is the single
#: switch: adding a backend means adding a row, not editing an if-chain. The
#: patterns are copied from ``LlmReview.ps1`` and are anchored at the end of the
#: trimmed URL, because Bedrock serves both dialects from one hostname — only the
#: route may decide, and a substring match would send ``/openai/v1`` to Anthropic.
DIALECT_RULES: tuple[tuple[str, str], ...] = (
    ("/v1/messages", "anthropic"),
    ("/anthropic", "anthropic"),
    ("/anthropic/v1", "anthropic"),
)

#: Hostnames whose bare form is the vendor's own Anthropic endpoint (§22.4 row 4).
ANTHROPIC_HOSTS: tuple[str, ...] = ("api.anthropic.com",)

#: Fallback when no route matches — the bare ``http://host:port`` / ``/v1`` form the
#: local server and every OpenAI-compatible gateway answer on.
DEFAULT_DIALECT = "openai"

#: Providers that need an API key on the wire. Bedrock signs with the AWS chain.
_KEYED_PROVIDERS = ("anthropic", "openai")

#: §22.9: a missing SDK is reported with the exact install command.
MISSING_DEPS = {
    "anthropic": "pip install anthropic",
    "openai": "pip install openai",
    "aws_bedrock": "pip install boto3",
}


class LLMProviderError(RuntimeError):
    """Configuration or provider error. Carries a §22.9 reason code."""

    def __init__(self, message: str, *, reason: str = "llm-unavailable") -> None:
        super().__init__(message)
        self.reason = reason


def select_dialect(base_url: str) -> str:
    """Return the wire dialect for ``base_url`` ("anthropic" or "openai").

    Mirrors the reference detection: the path decides, never the host, because AWS
    Bedrock serves both dialects from the same hostname.
    """
    url = (base_url or "").strip().lower().rstrip("/")
    if not url:
        return DEFAULT_DIALECT
    for needle, dialect in DIALECT_RULES:
        if url.endswith(needle):
            return dialect
    host = _host_of(url).lower()
    if host in ANTHROPIC_HOSTS or host.startswith("api.anthropic.com:"):
        return "anthropic"
    return DEFAULT_DIALECT


def select_provider(cfg: Config) -> str:
    """Resolve the effective provider: explicit override, else URL, else the stack."""
    llm = cfg.llm
    explicit = str(llm.get("provider") or "auto").strip().lower()
    if explicit and explicit != "auto":
        if explicit == "local":
            # `local` is an alias of `stack` (deviation D18): the local stack's own LLM.
            return "stack"
        return explicit
    base_url = str(llm.get("base_url") or "").strip()
    if not base_url:
        return "stack"
    if not base_url.lower().startswith(("http://", "https://")):
        raise LLMProviderError(
            f"llm.base_url must be an http(s) URL, got {base_url!r}",
            reason="llm-config",
        )
    return select_dialect(base_url)


def normalize_base_url(url: str, dialect: str | None = None) -> str:
    """Trim the URL to the form its client wants (DESIGN §22.5/§22.6).

    Anthropic's SDK appends ``/v1/messages``, so the route is stripped. The OpenAI
    SDK appends ``/chat/completions`` but not ``/v1``, so a bare origin gets ``/v1``.
    ``dialect`` is inferred from the URL when not given — the reference client does
    the same, which is why one function can serve both.
    """
    text = (url or "").strip().rstrip("/")
    if not text:
        return ""
    if dialect is None:
        dialect = select_dialect(text)
    if dialect == "anthropic":
        # §22.4: the SDK appends /v1/messages itself, so a full endpoint URL must be
        # trimmed back to the route root, otherwise it becomes /v1/messages/v1/messages.
        for needle in ("/v1/messages", "/v1"):
            if text.lower().endswith(needle):
                text = text[: len(text) - len(needle)].rstrip("/")
                break
        return text
    if text.lower().endswith("/chat/completions"):
        text = text[: -len("/chat/completions")].rstrip("/")
    if text.lower().endswith("/v1") or text.lower().endswith("/openai"):
        return text
    # Bare scheme://host:port -> the local server's OpenAI root.
    return f"{text}/v1"


# --------------------------------------------------------------------------- key

#: §22.3: the keyring is addressed by this fixed service/user pair.
KEYRING_SERVICE = "mem0-companion"
KEYRING_USER = "llm"

#: §22.5: "the stack accepts any sentinel". The SDKs refuse to build a client
#: without *some* key, so an unresolved key becomes this rather than an error.
KEY_SENTINEL = "not-needed"


def _keyring_key() -> str:
    """Look the key up in the OS keyring. Seam for tests; never raises."""
    try:
        import keyring  # noqa: PLC0415 - optional dependency, lazy by design
    except ImportError:
        return ""
    try:
        return keyring.get_password(KEYRING_SERVICE, KEYRING_USER) or ""
    except Exception:  # noqa: BLE001 - a broken keyring must not break capture
        return ""


def resolve_key(cfg: Config) -> str:
    """Resolve the LLM API key: literal > env var > keyring > empty (DESIGN §22.3).

    Never raises and never logs the key. An empty result means no key was found
    anywhere; callers substitute the sentinel and :func:`doctor` reports "no key".
    """
    llm = cfg.llm
    literal = str(llm.get("api_key") or "").strip()
    if literal:
        return literal
    env_name = str(llm.get("api_key_env") or "").strip()
    if env_name and not API_KEY_ENV_RE.match(env_name):
        # F6/S607: the config holds something shaped like a key, not a variable
        # name. Ignore it; never echo the value anywhere.
        log_stderr(
            "mem0-companion: llm.api_key_env must name an environment variable; "
            "the configured value was ignored (it looks like a key, not a name)."
        )
        env_name = ""
    if env_name:
        value = (os.environ.get(env_name) or "").strip()
        if value:
            return value
    try:
        stored = _keyring_key()
    except Exception:  # noqa: BLE001 - a broken keyring backend is not fatal
        stored = ""
    if stored:
        return stored
    if env_name:
        # §22.2: no key anywhere is a warning, not a hard failure — the local server
        # accepts a sentinel, and a remote request fails later with a mapped llm-auth.
        log_stderr(
            f"mem0-companion: no LLM API key found; set the {env_name} environment "
            f"variable or store it in the keyring service {KEYRING_SERVICE!r}."
        )
    return ""


# --------------------------------------------------------------------------- config

def _sampling(cfg: Config) -> dict[str, Any]:
    out: dict[str, Any] = {"max_tokens": int(cfg.llm.get("max_tokens", 2048))}
    temperature = cfg.llm.get("temperature")
    if temperature is not None:
        out["temperature"] = float(temperature)
    return out


def _stack_base(cfg: Config | None = None) -> dict[str, Any]:
    """The provider template, resolved by ``llm.base_config`` (F6, RC-6).

    Never hardcodes the stack module: ``stack_config`` resolves factory ->
    ``<mem0_install>/config.json`` -> ``stack_topology`` (or an explicit path),
    catching every stack-loader failure so a broken stack cannot block a
    Bedrock/Anthropic/OpenAI build. Raises ``LLMProviderError`` only when no
    source can produce a template.
    """
    from mem0_adapter import stack_config  # noqa: PLC0415 - lazy: it imports us

    if cfg is None:
        cfg = _default_cfg()
    return stack_config.resolve_base_config(cfg)


def build_mem0_config(base: dict[str, Any], cfg: Config) -> dict[str, Any]:
    """Copy ``base`` and replace **only** the ``llm`` section (DESIGN §22.3).

    Everything else — embedder, vector store, history DB, reranker — is inherited
    unchanged, which is what keeps embeddings and recall local no matter which LLM
    does the extraction (SPEC R-LLM-01).
    """
    out = copy.deepcopy(base)
    provider = select_provider(cfg)
    if provider == "stack":
        return out

    llm_section = cfg.llm
    model = str(llm_section.get("model") or "").strip()
    sampling = _sampling(cfg)

    if provider in ("anthropic", "openai"):
        raw = str(llm_section.get("base_url") or "").strip()
        key = resolve_key(cfg) or KEY_SENTINEL
        url_key = ("anthropic_base_url" if provider == "anthropic" else "openai_base_url")
        config: dict[str, Any] = {"model": model, "api_key": key, **sampling}
        if raw:
            config[url_key] = normalize_base_url(raw, provider)
    elif provider == "aws_bedrock":
        # No API key: the AWS credential chain signs the request (§22.7).
        config = {
            "model": model,
            "aws_region": str(llm_section.get("aws_region") or "").strip(),
            **sampling,
        }
        profile = str(llm_section.get("aws_profile") or "").strip()
        if profile:
            config["aws_profile"] = profile
    else:
        raise LLMProviderError(
            f"unsupported llm.provider {provider!r} "
            f"(known: {', '.join(sorted(LLM_PROVIDERS))})",
            reason="llm-config",
        )

    out["llm"] = {"provider": provider, "config": config}
    return out


# --------------------------------------------------------------------------- privacy

def _home_dir() -> str:
    """The user's home directory, for the ``redact_home_paths`` substitution."""
    try:
        return os.path.expanduser("~")
    except Exception:  # noqa: BLE001 - unexpandable HOME just means no substitution
        return ""


def _redact_secrets(content: str) -> str:
    """Vendored secret scrubber, imported lazily.

    ``memory_core`` lives in ``adapter\\core`` and uses flat imports, so it is only
    importable when that directory is on ``sys.path``. Importing it at module level
    made ``python -m mem0_adapter doctor --llm`` die with ModuleNotFoundError in a
    plain shell (patch doc gap G3) — every other adapter module either bootstraps
    the path (dispatcher.py) or reaches the vendored code through a function.
    """
    try:
        from memory_core import redact
    except ImportError:
        if str(_CORE_DIR) not in sys.path:
            sys.path.insert(0, str(_CORE_DIR))
        from memory_core import redact
    return redact(content)


def redact_before_egress(messages: list[dict], cfg: Config) -> list[dict]:
    """Redact secrets (always) and home paths (per config) before sending (§22.10)."""
    redact_home = bool(cfg.llm.get("redact_home_paths", True))
    home = _home_dir()
    out: list[dict] = []
    for message in messages:
        copy_ = dict(message)
        content = copy_.get("content")
        if isinstance(content, str):
            if redact_home and home:
                content = content.replace(home, "~")
            copy_["content"] = _redact_secrets(content)
        out.append(copy_)
    return out


# --------------------------------------------------------------------------- memory

_MEMORY_FACTORY: Callable[[], Any] | None = None


def set_memory_factory_for_tests(factory: Callable[[], Any] | None) -> None:
    """Install a fake Memory for tests (DESIGN §22.12)."""
    global _MEMORY_FACTORY
    _MEMORY_FACTORY = factory


def reset_memory_factory_for_tests() -> None:
    """Drop the test factory and any cached client."""
    global _MEMORY_FACTORY
    _MEMORY_FACTORY = None


def memory(cfg: Config | None = None):
    """Return the Memory instance for the configured provider.

    ``stack`` delegates to :mod:`mem0_adapter.local_swap` so the byte-identical
    local path is preserved; every other provider builds a mem0 ``Memory`` whose
    ``llm`` section comes from :func:`build_mem0_config`.
    """
    if _MEMORY_FACTORY is not None:
        return _MEMORY_FACTORY()
    cfg = cfg or _default_cfg()
    if select_provider(cfg) == "stack":
        # No cfg argument on purpose: this is the unchanged local path, and its
        # singleton (and the tests' seam) is the zero-arg ``local_swap.memory()``.
        return local_swap.memory()
    return _build_memory(cfg)


_MEM0_MEMORY_CACHE: dict[str, Any] = {}


def _default_cfg() -> Config:
    from mem0_adapter.config import load_config_safe

    return load_config_safe()


def _build_memory(cfg: Config):
    provider = select_provider(cfg)
    key = f"{provider}|{cfg.llm.get('model')}|{cfg.llm.get('base_url')}|{cfg.llm.get('aws_region')}"
    cached = _MEM0_MEMORY_CACHE.get(key)
    if cached is not None:
        return cached
    base = _stack_base(cfg)
    target = build_mem0_config(base, cfg)
    try:
        from mem0 import Memory  # noqa: PLC0415 - heavy, lazy by design
    except ImportError as exc:  # pragma: no cover - depends on the host venv
        raise LLMProviderError(
            f"mem0 is required for provider {provider!r}: {exc}",
            reason="llm-provider-missing",
        ) from exc
    if provider == "aws_bedrock":
        _suppress_bedrock_test_connection(cfg)
    try:
        instance = Memory.from_config(target)
    except ImportError as exc:
        raise LLMProviderError(_missing_message(provider, exc),
                               reason="llm-provider-missing") from exc
    _pin_llm(getattr(instance, "llm", None), cfg, provider)
    _MEM0_MEMORY_CACHE[key] = instance
    return instance


def build_llm(cfg: Config):
    """Build just the mem0 LLM instance for ``cfg``, pinned to the §22.5/§22.6 contract.

    Used by the tests that assert on the wire (no vector store involved) and handy
    for probing. ``stack`` has no standalone LLM to build and raises.
    """
    provider = select_provider(cfg)
    if provider == "stack":
        raise LLMProviderError(
            "the stack provider has no standalone LLM; use local_swap.memory()",
            reason="llm-config",
        )
    section = build_mem0_config({}, cfg)["llm"]
    local_swap._inject_stack_path(cfg)  # noqa: SLF001 - documented stack seam
    try:
        from mem0.utils.factory import LlmFactory  # noqa: PLC0415 - lazy by design
    except ImportError as exc:
        raise LLMProviderError(
            f"mem0 is required for provider {provider!r}: {exc}",
            reason="llm-provider-missing",
        ) from exc
    if provider == "aws_bedrock":
        _suppress_bedrock_test_connection(cfg)
    try:
        llm = LlmFactory.create(section["provider"], section["config"])
    except ImportError as exc:
        raise LLMProviderError(_missing_message(provider, exc),
                               reason="llm-provider-missing") from exc
    _pin_llm(llm, cfg, provider)
    return llm


def _wrap_generate_response_messages(llm: Any) -> None:
    """Normalize the message list mem0 sends to an Anthropic-family backend (LLM-1).

    mem0 emits ``role: "developer"`` messages and can emit several ``role: "system"``
    messages (its own preamble plus the caller's). The Messages API — and the gateway
    that fronts it — accepts only a single leading system turn and rejects
    ``developer``, so extraction fails with a 400 before any memory is written. This
    wrapper rewrites every ``developer`` turn to ``system`` and coalesces all system
    turns into one leading system message joined by two newlines in encounter order,
    leaving every other message (and every keyword argument) untouched. It handles
    both positional and ``messages=`` keyword calls and forwards the return value.
    """
    original = getattr(llm, "generate_response", None)
    if original is None or getattr(original, "_mem0_companion_wrapped", False):
        return
    if getattr(llm, "config", None) is not None and \
            getattr(llm.config, "_mem0_companion_msg_wrapped", False):
        return

    def generate_response(messages=None, **kwargs):
        if messages:
            normalized: list[Any] = []
            system_parts: list[str] = []
            for msg in messages:
                if not isinstance(msg, dict):
                    normalized.append(msg)
                    continue
                role = msg.get("role")
                if role in ("system", "developer"):
                    content = msg.get("content")
                    system_parts.append(content if isinstance(content, str)
                                        else str(content if content is not None else ""))
                    continue
                normalized.append(msg)
            if system_parts:
                normalized.insert(0, {"role": "system", "content": "\n\n".join(system_parts)})
            messages = normalized
        return original(messages, **kwargs)

    generate_response._mem0_companion_wrapped = True  # type: ignore[attr-defined]
    llm.generate_response = generate_response
    config = getattr(llm, "config", None)
    if config is not None:
        try:
            config._mem0_companion_msg_wrapped = True  # type: ignore[attr-defined]
        except Exception:  # pragma: no cover - frozen config object
            pass


def _suppress_bedrock_test_connection(cfg: Config) -> None:
    """Skip AWSBedrockLLM's eager connectivity probe unless explicitly asked for it.

    Upstream ``AWSBedrockLLM.__init__`` calls ``self._test_connection()``
    unconditionally, which makes a live Bedrock ``invoke_model`` at construction time.
    That probe is not what we want on every memory build — it is slow, it needs
    credentials before the first real call, and it fails the whole build when the
    network is cold. Suppress it by default; ``llm.verify_connection: true`` keeps it.
    """
    try:
        from mem0.llms.aws_bedrock import AWSBedrockLLM  # noqa: PLC0415 - lazy by design
    except Exception:  # pragma: no cover - mem0 not importable in this env
        return
    # EC-3: save the original probe once so a later verify_connection=True
    # build in the same process can restore it (the suppression is class-level).
    if not hasattr(AWSBedrockLLM, "_orig_test_connection"):
        AWSBedrockLLM._orig_test_connection = AWSBedrockLLM._test_connection  # type: ignore[attr-defined]
    if cfg.llm.get("verify_connection") is True:
        AWSBedrockLLM._test_connection = AWSBedrockLLM._orig_test_connection  # type: ignore[attr-defined]
        return
    if getattr(AWSBedrockLLM._test_connection, "_mem0_companion_suppressed", False):
        return

    def _noop(self):  # noqa: ANN001 - mirrors the upstream no-arg method
        return None

    _noop._mem0_companion_suppressed = True  # type: ignore[attr-defined]
    AWSBedrockLLM._test_connection = _noop


def _pin_llm(llm: Any, cfg: Config, provider: str) -> None:
    """Pin the SDK client to the design contract and the configured retry budget.

    The installed Anthropic SDK defaults to ``Authorization: Bearer`` and its own
    ``anthropic-version``, which the Messages route (and the fake server that models
    it) rejects; §22.6 requires ``x-api-key`` + ``anthropic-version: 2023-06-01`` and
    no Bearer header. mem0 gives no way to pass headers, so the client is rebuilt.
    """
    if provider in ("anthropic", "aws_bedrock"):
        # LLM-1: normalize developer/system messages before anything else, so the
        # rewrite applies even when there is no SDK client to rebuild.
        _wrap_generate_response_messages(llm)
    client = getattr(llm, "client", None)
    if provider == "anthropic":
        _pin_anthropic_sampling(llm)
    if client is None:
        return
    timeout = _timeout_sec(cfg)
    max_retries = int(cfg.llm.get("max_retries", 3))
    if provider != "anthropic":
        client.max_retries = max_retries
        client.timeout = timeout
        return
    try:
        from anthropic import Anthropic, Omit  # noqa: PLC0415 - lazy by design
    except ImportError as exc:
        raise LLMProviderError(_missing_message("anthropic", exc),
                               reason="llm-provider-missing") from exc
    key = resolve_key(cfg) or KEY_SENTINEL
    base_url = str((getattr(llm, "config", None) and
                    getattr(llm.config, "anthropic_base_url", "")) or "").strip()
    kwargs: dict[str, Any] = {
        "api_key": key,
        "max_retries": max_retries,
        "timeout": timeout,
        "default_headers": {
            "anthropic-version": ANTHROPIC_VERSION,
            "x-api-key": key,
            "Authorization": Omit(),
        },
    }
    if base_url:
        kwargs["base_url"] = base_url
    llm.client = Anthropic(**kwargs)


#: §22.6: the Messages API version the adapter speaks, pinned rather than inherited
#: from whatever the installed SDK happens to default to.
ANTHROPIC_VERSION = "2023-06-01"


def _pin_anthropic_sampling(llm: Any) -> None:
    """Stop mem0 sending a sampling parameter the installed SDK cannot carry.

    §22.6 lists ``temperature`` in the body, and mem0 adds it for model families it
    considers sampling-capable. Recent Anthropic SDKs dropped the top-level
    ``temperature`` argument from ``messages.create`` (it moved into
    ``output_config``), so passing it is a ``TypeError`` before the request is even
    built. When the installed SDK has no such parameter the adapter turns mem0's
    sampling flag off; the request stays valid and simply uses the model default.
    """
    config = getattr(llm, "config", None)
    if config is None or getattr(config, "enable_sampling_parameters", None) is False:
        return
    create = getattr(getattr(llm, "client", None), "messages", None)
    create = getattr(create, "create", None)
    if create is None:
        return
    try:
        import inspect

        params = inspect.signature(create).parameters
    except (TypeError, ValueError):  # pragma: no cover - exotic client
        return
    if "temperature" not in params:
        config.enable_sampling_parameters = False


def _missing_message(provider: str, exc: BaseException) -> str:
    return (
        f"the LLM provider {provider!r} is missing its client library ({exc}). "
        f"Install it with: {MISSING_DEPS.get(provider, 'pip install mem0ai')}"
    )


# --------------------------------------------------------------------------- errors

#: Substrings that identify a failure class in a mem0/SDK exception. Checked in
#: order; the first match wins (§22.9).
ERROR_SIGNATURES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("llm-provider-missing", (
        "library is required", "no module named", "not installed",
        "pip install anthropic", "pip install openai", "pip install boto3",
    )),
    ("llm-auth", (
        "invalid api key", "incorrect api key", "unauthorized", "forbidden",
        "authentication", "authenticationerror", "401", "403",
    )),
    ("llm-throttled", (
        "rate limit", "ratelimit", "too many requests", "429", "overloaded",
        "throttl",
    )),
    ("llm-timeout", (
        "timed out", "timeout", "timeouterror",
    )),
    ("llm-unavailable", (
        "connection error", "connection refused", "connectionerror",
        "unreachable", "unavailable", "apiconnectionerror",
    )),
)


def map_error(exc: BaseException) -> str:
    """Classify an extraction failure into a §22.9 reason code."""
    text = f"{type(exc).__name__}: {exc}".lower()
    for reason, needles in ERROR_SIGNATURES:
        if any(needle in text for needle in needles):
            return reason
    return "llm-unavailable"


# --------------------------------------------------------------------------- doctor

def _host_of(url: str) -> str:
    try:
        from urllib.parse import urlsplit

        parts = urlsplit(url)
        return parts.netloc or parts.path
    except Exception:  # noqa: BLE001 - doctor must not raise
        return "?"


#: §22.11: the raw error classes the doctor prints, keyed by §22.9 reason code.
ERROR_CLASSES = {
    "llm-provider-missing": "missing-sdk",
    "llm-auth": "auth",
    "llm-throttled": "throttle",
    "llm-timeout": "timeout",
    "llm-unavailable": "network",
    "llm-config": "bad-request",
}

#: §22.9: what the operator should do about each class. Never contains a key.
REMEDIATION = {
    "missing-sdk": "install the client library: {install}",
    "auth": "check the key in the keyring service 'mem0-companion' or the env var named "
            "by llm.api_key_env; the request was not retried",
    "throttle": "the provider is rate limiting; the queue keeps the payload and retries "
                "with backoff up to llm.max_retries",
    "timeout": "raise llm.timeout_ms or check that the endpoint is up",
    "network": "the endpoint is unreachable; check llm.base_url and that the server listens",
    "bad-request": "the provider rejected the request; check llm.model and llm.base_url",
}


def _timeout_sec(cfg: Config) -> float:
    """llm.timeout_ms is the configured budget (§22.2); the SDKs want seconds."""
    try:
        return max(float(cfg.llm.get("timeout_ms", 60000)), 1.0) / 1000.0
    except (TypeError, ValueError):
        return 60.0


def _hook_actions(hooks_file: Path) -> list[str]:
    """Action tokens the live hooks file would invoke ("" for malformed entries)."""
    try:
        obj = json.loads(hooks_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    hooks = obj.get("hooks") if isinstance(obj, dict) else None
    if not isinstance(hooks, dict):
        return []
    actions: list[str] = []
    for entries in hooks.values():
        if not isinstance(entries, list):
            actions.append("")
            continue
        for entry in entries:
            inner = entry.get("hooks") if isinstance(entry, dict) else None
            if not isinstance(inner, list):
                actions.append("")
                continue
            for handler in inner:
                cmd = handler.get("command") if isinstance(handler, dict) else None
                token = ""
                if isinstance(cmd, str):
                    # Rendered form: <exe> "<dispatcher>" <action> --harness ...
                    # Keep quoted parts (the split group) so the dispatcher path
                    # remains a token; strip its quotes.
                    parts = re.split(r'("[^"]*")|\s+', cmd.strip())
                    tokens = [p.strip('"') for p in parts if p]
                    for i, tok in enumerate(tokens):
                        if tok.endswith("dispatcher.py") and i + 1 < len(tokens):
                            token = tokens[i + 1].split(" ", 1)[0]
                            break
                actions.append(token)
    return actions


def _worker_log_tail(data_dir: Path, lines: int = 5) -> list[str]:
    """Last ``lines`` lines of flush-worker.log, secret-scrubbed."""
    try:
        raw = (data_dir / "flush-worker.log").read_text("utf-8", "replace")
    except OSError:
        return []
    tail = [line for line in raw.splitlines() if line.strip()][-lines:]
    out: list[str] = []
    for line in tail:
        try:
            out.append(_redact_secrets(line))
        except Exception:  # noqa: BLE001 - scrubber unavailable: mask the whole line
            out.append("***")
    return out


def _ops_checks(cfg: Config) -> dict[str, Any]:
    """F8/S805 operational checks attached to the doctor report.

    Never raises and never includes a key value: hooks actions ⊆ dispatcher
    actions, data-dir coherence, the last worker-log lines, config warnings.
    """
    checks: dict[str, Any] = {}
    try:
        from mem0_adapter import dispatcher as _dispatcher
        from mem0_adapter import platforms as _platforms

        hooks_file = Path(_platforms.hooks_file())
        if hooks_file.is_file():
            actions = _hook_actions(hooks_file)
            unknown = sorted({a for a in actions if a not in _dispatcher.ACTIONS})
            checks["hooks_actions_ok"] = not unknown
            if unknown:
                checks["hooks_actions_unknown"] = unknown
        else:
            checks["hooks_actions_ok"] = None
            checks["hooks_file"] = "missing"
    except Exception as exc:  # noqa: BLE001 - diagnostics must never break doctor
        checks["hooks_actions_ok"] = None
        checks["hooks_actions_error"] = str(exc)[:200]
    try:
        from mem0_adapter import status as _status

        core_dir, env_driven = _status._core_data_dir(cfg)
        if core_dir:
            coherent = Path(core_dir).resolve() == Path(cfg.data_dir).resolve()
            checks["data_dir_coherent"] = coherent or not env_driven
            if not coherent:
                checks["core_data_dir"] = core_dir
    except Exception as exc:  # noqa: BLE001
        checks["data_dir_error"] = str(exc)[:200]
    try:
        checks["worker_log_tail"] = _worker_log_tail(Path(cfg.data_dir))
    except Exception as exc:  # noqa: BLE001
        checks["worker_log_error"] = str(exc)[:200]
    try:
        checks["config_warnings"] = [
            _redact_secrets(str(w))[:300] for w in (getattr(cfg, "warnings", []) or [])
        ]
    except Exception:  # noqa: BLE001
        checks["config_warnings"] = ["***"]
    try:
        # HP-5: surface a competing claude-mem plugin if ~/.claude/settings.json
        # exists. Read-only, never raises, warnings carry no secrets by shape.
        from mem0_adapter import install as _install

        claude_settings = Path.home() / ".claude" / "settings.json"
        if claude_settings.is_file():
            data = json.loads(claude_settings.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                conflicts = [_redact_secrets(w)[:300]
                             for w in _install.detect_claude_conflicts(data)]
                if conflicts:
                    checks["claude_conflicts"] = conflicts
    except Exception as exc:  # noqa: BLE001 - diagnostics must never break doctor
        checks["claude_conflicts_error"] = str(exc)[:200]
    return checks


def doctor(cfg: Config | None = None) -> dict[str, Any]:
    """Probe the configured LLM without touching the vector store (§22.11).

    Returns the report dict; never raises and never includes the key.
    """
    cfg = cfg or _default_cfg()
    report: dict[str, Any] = {
        "provider": "stack",
        "dialect": "-",
        "model": "-",
        "host": "-",
        "auth": "stack default",
        "egress": "loopback",
        "latency_ms": None,
        "usage": {},
        "reply": "",
        "result": "ok",
        "error_class": "",
        "remediation": "",
    }
    # F8/S805: every return path below hands back this same dict, so the
    # operational checks are attached once, up front.
    report["checks"] = _ops_checks(cfg)
    try:
        provider = select_provider(cfg)
    except LLMProviderError as exc:
        report.update(result="error", error_class="bad-request", reply=str(exc),
                      remediation=REMEDIATION["bad-request"])
        return report
    report["provider"] = provider

    if provider == "stack":
        # The stack's own endpoint is whatever mem0_local was configured with; read it
        # from the stack config so the doctor describes the real target.
        base_url, model = _stack_endpoint(cfg)
        report["model"] = model or "-"
        report["host"] = _host_of(base_url) or "-"
        report["dialect"] = _DIALECT_LABELS[select_dialect(base_url)] if base_url else "-"
        if not base_url:
            report["reply"] = "stack endpoint unknown; not probed"
            report["result"] = "warn"
            return report
        return _probe(report, cfg, base_url, key="", model=model)

    base_url = str(cfg.llm.get("base_url") or "")
    model = str(cfg.llm.get("model") or "")
    report["dialect"] = _DIALECT_LABELS[select_dialect(base_url)]
    report["model"] = model or "-"
    report["host"] = _host_of(base_url) or "-"
    report["egress"] = "ALLOWED" if cfg.llm.get("allow_cloud_egress") else "loopback"
    key = "" if provider == "aws_bedrock" else resolve_key(cfg)
    report["auth"] = {"anthropic": "x-api-key", "openai": "bearer",
                      "aws_bedrock": "aws-sigv4"}[provider]
    if not key and provider != "aws_bedrock":
        report["auth"] += " (no key resolved)"
    if provider == "aws_bedrock":
        return _bedrock_report(report, cfg)
    if not base_url:
        report.update(result="error", error_class="bad-request",
                      reply="llm.base_url is empty",
                      remediation=REMEDIATION["bad-request"])
        return report
    return _probe(report, cfg, base_url, key=key, model=model)


#: §22.11 prints these labels, not the mem0 provider names.
_DIALECT_LABELS = {"anthropic": "anthropic-messages", "openai": "openai-chat"}


def _bedrock_report(report: dict[str, Any], cfg: Config) -> dict[str, Any]:
    """F6/S615: describe the Bedrock prerequisites without sending a request.

    Reports boto3 availability, the credential chain and the region. Never
    raises — any import or SDK failure degrades to a warn line.
    """
    region = str(cfg.llm.get("aws_region") or "").strip()
    report["region"] = region or "-"
    try:
        import boto3  # noqa: PLC0415 - optional dependency, lazy by design
    except BaseException as exc:  # noqa: BLE001 - a broken boto3 must not crash
        report["boto3"] = f"missing ({type(exc).__name__})"
        report["credentials"] = "unknown"
        report["result"] = "warn"
        report["reply"] = ("boto3 is not importable; install it with "
                           "'pip install boto3' in the stack venv")
        report["remediation"] = MISSING_DEPS["aws_bedrock"]
        return report
    report["boto3"] = getattr(boto3, "__version__", "present")
    try:
        import botocore.session  # noqa: PLC0415

        profile = str(cfg.llm.get("aws_profile") or "").strip() or None
        session = (boto3.session.Session(profile_name=profile) if profile
                   else boto3.session.Session())
        creds = session.get_credentials()
        resolved = creds.get_frozen_credentials() if creds else None
        report["credentials"] = ("present" if resolved and resolved.access_key
                                 else "not found")
    except BaseException as exc:  # noqa: BLE001 - doctor reports, never raises
        report["credentials"] = f"unknown ({type(exc).__name__})"
    report["result"] = "warn"
    report["reply"] = ("no request sent; check boto3 + the AWS credential chain "
                       "(use the /anthropic or /openai route to probe the wire)")
    return report


def stack_endpoint_info(cfg) -> tuple[str, str, str]:
    """Return ``(provider, base_url, model)`` from the selected stack template."""
    try:
        base = _stack_base(cfg)
    except Exception:
        return "", "", ""
    section = base.get("llm") or {}
    conf = section.get("config") or {}
    provider = str(section.get("provider") or "")
    key = "openai_base_url" if provider == "openai" else "anthropic_base_url"
    return provider, str(conf.get(key) or ""), str(conf.get("model") or "")


def _stack_endpoint(cfg: Config) -> tuple[str, str]:
    """``(base_url, model)`` of the stack's own LLM, or ``("", "")`` if unknown."""
    provider, base_url, model = stack_endpoint_info(cfg)
    return base_url, model


def _probe(report: dict[str, Any], cfg: Config, base_url: str, *, key: str,
           model: str) -> dict[str, Any]:
    """Send one minimal request and record the outcome in ``report``."""
    started = time.monotonic()
    try:
        text, usage = _raw_completion(cfg, base_url=base_url, key=key, model=model)
    except LLMProviderError as exc:
        report.update(result="error", reply=str(exc),
                      error_class=ERROR_CLASSES.get(exc.reason, "network"),
                      remediation=_remediation(exc.reason, report["provider"]))
        return report
    except Exception as exc:  # noqa: BLE001 - doctor reports, never raises
        reason = map_error(exc)
        report.update(result="error", reply=str(exc),
                      error_class=ERROR_CLASSES.get(reason, "network"),
                      remediation=_remediation(reason, report["provider"]))
        return report
    report["latency_ms"] = int((time.monotonic() - started) * 1000)
    report["reply"] = (text or "")[:80]
    report["usage"] = usage
    if (text or "").strip():
        report["result"] = "ok"
    else:
        report.update(result="error", error_class="bad-request",
                      reply="empty reply", remediation=REMEDIATION["bad-request"])
    return report


def _remediation(reason: str, provider: str) -> str:
    text = REMEDIATION.get(ERROR_CLASSES.get(reason, "network"), "")
    return text.format(install=MISSING_DEPS.get(provider, "pip install anthropic"))


def _raw_completion(cfg: Config, *, base_url: str, key: str,
                    model: str) -> tuple[str, dict[str, Any]]:
    """Minimal loopback-friendly completion using the SDK for the dialect."""
    dialect = select_dialect(base_url)
    probe = redact_before_egress(
        [{"role": "user", "content": "Reply with exactly: ok"}], cfg)
    prompt = probe[0]["content"]
    timeout = _timeout_sec(cfg)
    trimmed = normalize_base_url(base_url, dialect)
    if dialect == "anthropic":
        try:
            from anthropic import Anthropic, Omit  # noqa: PLC0415 - lazy by design
        except ImportError as exc:
            raise LLMProviderError(_missing_message("anthropic", exc),
                                   reason="llm-provider-missing") from exc
        probe_key = key or KEY_SENTINEL
        client = Anthropic(api_key=probe_key, base_url=trimmed, max_retries=0,
                           timeout=timeout,
                           default_headers={
                               "anthropic-version": ANTHROPIC_VERSION,
                               "x-api-key": probe_key,
                               "Authorization": Omit(),
                           })
        resp = client.messages.create(
            model=model, max_tokens=64, system="You are a connectivity probe.",
            messages=[{"role": "user", "content": prompt}], timeout=timeout,
        )
        text = "".join(getattr(b, "text", "") or ""
                       for b in (getattr(resp, "content", None) or [])
                       if getattr(b, "type", "") == "text")
        return text, _usage_dict(getattr(resp, "usage", None))

    try:
        from openai import OpenAI  # noqa: PLC0415 - lazy by design
    except ImportError as exc:
        raise LLMProviderError(_missing_message("openai", exc),
                               reason="llm-provider-missing") from exc
    client = OpenAI(api_key=key or KEY_SENTINEL, base_url=trimmed, max_retries=0,
                    timeout=timeout)
    resp = client.chat.completions.create(
        model=model, max_tokens=64,
        messages=[{"role": "user", "content": prompt}], timeout=timeout,
    )
    choices = getattr(resp, "choices", None) or []
    message = getattr(choices[0], "message", None) if choices else None
    text = getattr(message, "content", "") or ""
    return text, _usage_dict(getattr(resp, "usage", None))


def _usage_dict(usage: Any) -> dict[str, Any]:
    """Normalise both envelopes to ``{input, output}`` as §22.11 prints them."""
    if usage is None:
        return {}
    out: dict[str, Any] = {}
    for out_key, names in (("input", ("input_tokens", "prompt_tokens")),
                           ("output", ("output_tokens", "completion_tokens"))):
        for name in names:
            value = getattr(usage, name, None)
            if value is not None:
                out[out_key] = value
                break
    return out


def format_doctor(report: dict[str, Any]) -> str:
    """Render the §22.11 text block. Never contains the key."""
    lines = [
        f"provider: {report.get('provider')}  dialect: {report.get('dialect')}  "
        f"model: {report.get('model')}",
        f"host: {report.get('host')}  auth: {report.get('auth')}  "
        f"egress: {report.get('egress')}",
        f"latency_ms: {report.get('latency_ms')}  usage: {_fmt_usage(report.get('usage'))}  "
        f"result: {report.get('result')}",
    ]
    if report.get("error_class"):
        lines.append(f"error_class: {report['error_class']}")
    if report.get("reply"):
        lines.append(f"detail: {report['reply']}")
    if report.get("remediation"):
        lines.append(f"remediation: {report['remediation']}")
    return "\n".join(lines)


def _fmt_usage(usage: Any) -> str:
    if not usage:
        return "{}"
    return "{input: " + str(usage.get("input", "-")) + ", output: " + \
        str(usage.get("output", "-")) + "}"


# --------------------------------------------------------------------------- CLI


def main(argv: list[str] | None = None) -> int:
    """``python -m mem0_adapter doctor --llm`` (SPEC R-LLM-08). Exit code never fails."""
    import argparse

    parser = argparse.ArgumentParser(prog="mem0_adapter doctor",
                                     description="Probe the configured providers.")
    parser.add_argument("--llm", action="store_true",
                        help="run one minimal round-trip through the extraction LLM")
    parser.add_argument("--quarantine-legacy", action="store_true",
                        help="move legacy split-dir pending handoff jobs into "
                             "<data>/pending-quarantine (never merges SQLite)")
    parser.add_argument("--dry-run", action="store_true",
                        help="with --quarantine-legacy: report, don't move")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    args = parser.parse_args(argv)
    if args.quarantine_legacy:
        import json

        from mem0_adapter import status as status_mod

        result = status_mod.quarantine_legacy(dry_run=bool(args.dry_run))
        print(json.dumps(result, ensure_ascii=False))
        return 0 if not result.get("failed") else 1
    if not args.llm:
        parser.print_help()
        return 2
    from mem0_adapter.config import load_config_safe

    report = doctor(load_config_safe())
    if args.json:
        import json

        print(json.dumps(report, ensure_ascii=False))
    else:
        print(format_doctor(report))
    return 0 if report.get("result") == "ok" else 1
