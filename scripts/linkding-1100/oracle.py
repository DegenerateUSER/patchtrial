"""Independent read-only SQLite oracle; never imports Django or the API."""
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


def snapshot(path: Path, username: str) -> dict:
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        user = db.execute("SELECT id FROM auth_user WHERE username = ?", (username,)).fetchone()
        if user is None:
            raise ValueError("Missing synthetic fixture owner")
        fields = 'id, name, search, any_tags, all_tags, excluded_tags, "order", date_created, date_modified'
        by_id = db.execute(f"SELECT id, \"order\" FROM bookmarks_bookmarkbundle WHERE owner_id = ? ORDER BY id", user)
        insertion_orders = [row["order"] for row in by_id]
        ordered = db.execute(f'SELECT {fields} FROM bookmarks_bookmarkbundle WHERE owner_id = ? ORDER BY "order" ASC', user)
        results = [dict(row) for row in ordered]
    orders = [row["order"] for row in results]
    if len(results) < 2 or len(orders) != len(set(orders)) or insertion_orders == orders:
        raise ValueError("Fixture does not distinguish insertion order from list order")
    for row in results:
        for key in ("date_created", "date_modified"):
            row[key] = datetime.fromisoformat(row[key]).replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")
    return {"insertion_orders": insertion_orders, "response": {
        "count": len(results), "next": None, "previous": None, "results": results,
    }}
