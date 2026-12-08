import sqlite3

con = sqlite3.connect(r"C:\Users\Frank\.copilot\session-store.db")
cur = con.cursor()

print("== sessions rows matching misc / push / fghxu:")
for row in cur.execute(
    "SELECT id, cwd, repository, branch, substr(summary,1,100), created_at, updated_at "
    "FROM sessions WHERE cwd LIKE '%misc%' OR summary LIKE '%push%' OR repository LIKE '%misc%'"
).fetchall():
    print("  ", row)

print("== turns with user_message LIKE '%push this folder%':")
for row in cur.execute(
    "SELECT session_id, turn_index, substr(user_message,1,150), timestamp "
    "FROM turns WHERE user_message LIKE '%push this folder%'"
).fetchall():
    print("  ", row)

print("== turns mentioning fghxu or 8965534:")
for row in cur.execute(
    "SELECT session_id, turn_index, substr(user_message,1,120) "
    "FROM turns WHERE user_message LIKE '%fghxu%' OR assistant_response LIKE '%8965534%' "
    "OR assistant_response LIKE '%fghxu/misc%'"
).fetchall():
    print("  ", row)

print("== all sessions (id, cwd, updated_at) sorted by updated_at desc:")
for row in cur.execute(
    "SELECT id, cwd, updated_at FROM sessions ORDER BY updated_at DESC LIMIT 25"
).fetchall():
    print("  ", row)
