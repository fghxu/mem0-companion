"""Export a VS Code agent-host session (events.jsonl) to readable Markdown."""
import json
import os
import sys

SRC = sys.argv[1] if len(sys.argv) > 1 else r"C:\Users\Frank\.copilot\session-state\cacfe727-23d1-4f0c-828d-a9eaffd4ba5b"
OUT = sys.argv[2] if len(sys.argv) > 2 else r"C:\temp\recovered-session.md"
INCLUDE_REASONING = "--reasoning" in sys.argv
INCLUDE_TOOLS = "--tools" in sys.argv

events = []
for line in open(os.path.join(SRC, "events.jsonl"), encoding="utf-8", errors="replace"):
    line = line.strip()
    if line:
        try:
            events.append(json.loads(line))
        except Exception:
            pass

# map toolCallId -> (name, args) from assistant.message toolRequests
tool_info = {}
for e in events:
    if e.get("type") == "assistant.message":
        for tr in e["data"].get("toolRequests") or []:
            tool_info[tr.get("toolCallId")] = tr

def short_args(name, args):
    if not isinstance(args, dict):
        return str(args)[:200]
    for k in ("path", "filePath", "command", "query", "pattern", "url", "description"):
        if k in args:
            v = str(args[k]).replace("\n", " ")
            return f"{k}={v[:160]}"
    keys = ", ".join(list(args.keys())[:6])
    return f"({keys})"

out = []
meta = {}
for e in events:
    if e.get("type") == "session.start":
        meta = e["data"]

out.append(f"# Recovered chat session - {meta.get('sessionId','')}\n")
out.append(f"- **cwd**: `{(meta.get('context') or {}).get('cwd')}`")
out.append(f"- **started**: {meta.get('startTime')}")
out.append(f"- **model**: {meta.get('selectedModel')}")
out.append(f"- **recovered from**: `{os.path.join(SRC,'events.jsonl')}`\n")
out.append("---\n")

turn_no = 0
for e in events:
    t = e.get("type")
    d = e.get("data") or {}
    ts = (e.get("timestamp") or "")[:19].replace("T", " ")
    if t == "user.message":
        turn_no += 1
        out.append(f"\n## 👤 User  · turn {turn_no}  · {ts}\n")
        out.append((d.get("content") or "").strip() + "\n")
    elif t == "assistant.message":
        text = (d.get("content") or "").strip()
        reason = (d.get("reasoningText") or "").strip()
        if INCLUDE_REASONING and reason:
            out.append(f"\n> **thinking:** " + reason.replace("\n", "\n> ") + "\n")
        if text:
            out.append(f"\n### 🤖 Assistant  · {ts}\n")
            out.append(text + "\n")
        if INCLUDE_TOOLS:
            for tr in d.get("toolRequests") or []:
                out.append(f"- 🔧 `{tr.get('name')}` {short_args(tr.get('name'), tr.get('arguments'))}")
    elif t == "session.task_complete":
        s = (d.get("summary") or "").strip()
        if s:
            out.append(f"\n#### ✅ Turn summary  · {ts}\n")
            out.append(s + "\n")

os.makedirs(os.path.dirname(OUT) or ".", exist_ok=True)
with open(OUT, "w", encoding="utf-8") as f:
    f.write("\n".join(out))

print(f"wrote {OUT}  ({os.path.getsize(OUT):,} bytes)")
print(f"user turns: {turn_no}")
