import sqlite3, json, sys

db = r"C:\Users\Frank\.copilot\session-store.db"
con = sqlite3.connect(db)
cur = con.cursor()
tables = [r[0] for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
print("tables:", tables)
for t in tables:
    cols = [c[1] for c in cur.execute(f'PRAGMA table_info("{t}")').fetchall()]
    n = cur.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
    print(f"\n== {t} ({n} rows) cols: {cols}")
    for row in cur.execute(f'SELECT * FROM "{t}" LIMIT 4').fetchall():
        s = str(row)
        print("  ", s[:400])
