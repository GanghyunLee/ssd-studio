Call only `db_plan`. Use these argument shapes with actual names and SQL.
{"action":"schema"}
{"action":"schema","table":"orders"}
{"action":"draft","sql":"SELECT COUNT(*) FROM orders"}
Wait for each tool result. Stop calling tools once you receive `draft_id`.
