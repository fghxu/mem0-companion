"""Read-only: what LLM model/URL does the stack actually resolve, and from where?"""
import os
import sys

sys.path.insert(0, r"C:\git\ad-hoc\mem0-install")
import mem0_local  # noqa: E402

cfg = mem0_local.load_config()
llm = cfg["llm"]
print("provider :", llm["provider"])
print("model    :", llm["config"]["model"])
print("base_url :", llm["config"]["openai_base_url"])
print("api_key  : <set, len=%d>" % len(llm["config"]["api_key"] or ""))
print("temp/max :", llm["config"].get("temperature"), "/", llm["config"].get("max_tokens"))
print()
print("raw placeholders in config.json:")
import json
raw = json.loads((mem0_local.CONFIG_PATH).read_text(encoding="utf-8"))
print("  ", json.dumps(raw["llm"]["config"], indent=2).replace("\n", "\n   "))
print()
print("env seen by this process (set by _load_dotenv from .env):")
for k in ("MEM0_LLM_MODEL", "MEM0_LLM_BASE_URL", "MEM0_LLM_API_KEY"):
    v = os.environ.get(k, "")
    print(f"   {k} = {'<redacted>' if 'KEY' in k else v}")
