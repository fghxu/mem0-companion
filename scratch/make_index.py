"""Build a Markdown turn index + backup the raw session folder."""
import json, os, shutil, datetime

SRC_DIR = r"C:\Users\Frank\.copilot\session-state\cacfe727-23d1-4f0c-828d-a9eaffd4ba5b"
OUT_DIR = r"C:\temp\mem0-session-recovery"
EV = os.path.join(SRC_DIR, "events.jsonl")

os.makedirs(OUT_DIR, exist_ok=True)

events = []
for line in open(EV, encoding="utf-8", errors="replace"):
    line = line.strip()
    if line:
        try:
            events.append(json.loads(line))
        except Exception:
            pass

meta = next((e["data"] for e in events if e.get("type") == "session.start"), {})
lines = []
lines.append(f"# Recovered session index — `{meta.get('sessionId')}`\n")
lines.append(f"- cwd: `{(meta.get('context') or {}).get('cwd')}`")
lines.append(f"- started: {meta.get('startTime')}  ·  model: `{meta.get('selectedModel')}`")
lines.append(f"- user turns: 21  ·  raw events: `{EV}`\n")
lines.append("| # | time | you asked |")
lines.append("|---|------|-----------|")

turn = 0
for e in events:
    if e.get("type") == "user.message":
        turn += 1
        ts = (e.get("timestamp") or "")[:16].replace("T", " ")
        txt = (e["data"].get("content") or "").strip().replace("\r\n", " ").replace("\n", " ")
        if "Pasted Image" in txt:
            txt = "[screenshot] " + txt.replace("[Pasted Image]", "").strip()
        txt = txt.replace("|", "\\|")[:230]
        lines.append(f"| {turn} | {ts} | {txt} |")

with open(os.path.join(OUT_DIR, "00-INDEX.md"), "w", encoding="utf-8") as f:
    f.write("\n".join(lines) + "\n")

# backup raw
bak = os.path.join(OUT_DIR, "raw-session-backup")
if os.path.exists(bak):
    shutil.rmtree(bak)
shutil.copytree(SRC_DIR, bak)

print("index:", os.path.join(OUT_DIR, "00-INDEX.md"))
total = 0
for root, _, files in os.walk(bak):
    for fn in files:
        total += os.path.getsize(os.path.join(root, fn))
print(f"backup: {bak}  ({total/1024/1024:.1f} MB)")
