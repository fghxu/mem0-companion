"""Check who produced recent Copilot-harness sessions (VS Code vs CLI) and where they live."""
import glob
import json
import os
import collections

files = sorted(
    glob.glob(r"C:\Users\Frank\.copilot\session-state\*\events.jsonl"),
    key=os.path.getmtime,
)

producers = collections.Counter()
rows = []
for path in files:
    start = None
    try:
        with open(path, encoding="utf-8", errors="ignore") as handle:
            for line in handle:
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if event.get("type") == "session.start":
                    start = event.get("data") or {}
                    break
    except OSError:
        continue
    if start is None:
        continue
    producer = start.get("producer", "?")
    if isinstance(producer, dict):
        producer = producer.get("name") or str(producer)
    producers[str(producer)] += 1
    rows.append(
        (
            os.path.getmtime(path),
            os.path.basename(os.path.dirname(path))[:8],
            str(producer),
            (start.get("context") or {}).get("cwd", "?")[:40],
            str(start.get("copilotVersion", ""))[:20],
        )
    )

print("producer counts (all %d sessions with session.start):" % len(rows))
for key, count in producers.most_common():
    print(f"  {key!r}: {count}")
print("\n12 most recent sessions (mtime, id, producer, cwd, copilotVersion):")
for row in sorted(rows)[-12:]:
    import datetime

    when = datetime.datetime.fromtimestamp(row[0]).strftime("%Y-%m-%d %H:%M")
    print(f"  {when}  {row[1]}  {row[2]:<12}  {row[3]:<40}  {row[4]}")

cli = r"C:\Users\Frank\.copilot\session-state\78b4b338-d5cf-497c-997b-27bbad81afe1"
print("\nCLI-created session 78b4b338 has session-state dir?", os.path.isdir(cli))
