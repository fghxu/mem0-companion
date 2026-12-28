"""Package entry point: ``python -m mem0_adapter <subcommand>`` (DESIGN §15/§17/§18).

Dispatches the documented CLI verbs to their module mains so the exact command forms in
the design docs work verbatim:

  python -m mem0_adapter backfill --source sessions ...
  python -m mem0_adapter eval --questions ... --scope ...
  python -m mem0_adapter install <subcmd> ...
  python -m mem0_adapter bridge            # run the warm bridge in-process
  python -m mem0_adapter conversation-mcp  # run the conversation MCP server

(The module form ``python -m mem0_adapter.backfill`` also works directly.)
"""
from __future__ import annotations

import sys

from mem0_adapter import platforms

_VERBS = {
    "backfill": ("mem0_adapter.backfill", "main"),
    "eval": ("mem0_adapter.eval", "main"),
    "install": ("mem0_adapter.install", "main"),
    "status": ("mem0_adapter.status", "main"),
    "doctor": ("mem0_adapter.llm_provider", "main"),
    "bridge": ("mem0_adapter.bridge", "main"),
    "conversation-mcp": ("mem0_adapter.conversation_mcp", "main"),
    "migrate": ("mem0_adapter.migrate", "main"),
    "dream": ("mem0_adapter.dream.cli", "main"),
}


def main(argv: list[str] | None = None) -> int:
    platforms.disable_mem0_telemetry()
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        platforms.log_stderr("usage: python -m mem0_adapter {" + "|".join(_VERBS) + "} [args...]")
        return 2
    verb, *rest = argv
    if verb not in _VERBS:
        platforms.log_stderr(f"mem0_adapter: unknown subcommand {verb!r}")
        return 2
    import importlib

    mod_name, fn = _VERBS[verb]
    mod = importlib.import_module(mod_name)
    return getattr(mod, fn)(rest)


if __name__ == "__main__":
    raise SystemExit(main())
