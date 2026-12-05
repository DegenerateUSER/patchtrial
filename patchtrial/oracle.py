"""Trusted sample fixture and an oracle outside the candidate source tree."""
from contextlib import closing
import sqlite3

from .fixtures import CASES, RECOVERY


def seed(path):
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE activations (activation_id TEXT PRIMARY KEY, customer_id TEXT NOT NULL, retry_flag INTEGER NOT NULL);
            CREATE TABLE workspaces (workspace_id TEXT PRIMARY KEY, activation_id TEXT NOT NULL,
              customer_id TEXT NOT NULL, status TEXT NOT NULL, provisioned_from TEXT NOT NULL);
            CREATE TABLE recovery_jobs (job_id TEXT PRIMARY KEY, activation_id TEXT NOT NULL,
              customer_id TEXT NOT NULL, evidence_known INTEGER NOT NULL);
        """)
        db.executemany("INSERT INTO activations VALUES (?, ?, ?)",
                       [(c.activation_id, c.customer_id, int(c.id != "control")) for c in CASES.values()])
        db.executemany("INSERT INTO recovery_jobs VALUES (?, ?, ?, ?)", RECOVERY)
        db.execute("INSERT INTO workspaces VALUES (?, ?, ?, ?, ?)",
                   ("workspace-nova-existing", "old-nova-committed", "customer-nova", "active", "prior-receipt"))


def inspect_state(path, expected):
    uri = path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA query_only = ON")
        db.row_factory = sqlite3.Row
        workspaces = [dict(row) for row in db.execute(
            "SELECT workspace_id, customer_id, status FROM workspaces WHERE activation_id = ? ORDER BY workspace_id",
            (expected.activation_id,),
        )]
    return {
        "workspace_count": len(workspaces),
        "active_count": sum(row["status"] == expected.workspace_status for row in workspaces),
        "correct_owner_count": sum(row["customer_id"] == expected.customer_id for row in workspaces),
        "workspaces": workspaces,
    }


def state_matches(state, expected):
    count = expected.workspace_count
    return (state["workspace_count"], state["active_count"], state["correct_owner_count"]) == (count, count, count)
