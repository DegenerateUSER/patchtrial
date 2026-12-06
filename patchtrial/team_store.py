"""Independent journal for a single provisioned team (never the demo journal)."""
import json

from .pr_review import ACTIVE_CASES, LINUX_RUN_SCHEMA
from .run_store import RunStore, receipt_text


def _recent_row(run):
    row = {"run_id": run["run_id"], "issue_number": run["source"]["number"],
           "status": run["status"], "started_at": run["started_at"]}
    if run.get("schema") == LINUX_RUN_SCHEMA:
        case = run["case"]["id"]
        candidate = run["review"].get("candidate")
        if case in ACTIVE_CASES and candidate in ("fix", "noop"):
            stale = row["status"] == "HOLD" and (run.get("result") or {}).get("reason") == "STALE_SYNAPSE_CATALOG"
            row.update(case_id=case, control="stale" if stale else candidate)
    return row


class TeamStore(RunStore):
    def __init__(self, directory, team_id, repository, repository_id):
        super().__init__(directory)
        self.identity = (team_id, repository.lower(), repository_id)

    def initialize(self, db):
        super().initialize(db)
        db.execute("""CREATE TABLE IF NOT EXISTS team_identity (
            id INTEGER PRIMARY KEY CHECK (id = 1), team_id TEXT NOT NULL,
            repository TEXT NOT NULL, repository_id INTEGER NOT NULL)""")
        db.execute("INSERT OR IGNORE INTO team_identity VALUES (1, ?, ?, ?)", self.identity)
        if db.execute("SELECT team_id, repository, repository_id FROM team_identity WHERE id = 1").fetchone() != self.identity:
            raise ValueError("Team journal belongs to a different team or repository; select fresh state")
        db.execute("""CREATE TABLE IF NOT EXISTS team_approvals (
            id TEXT PRIMARY KEY NOT NULL, operator TEXT NOT NULL,
            audit TEXT NOT NULL, consumed_run_id TEXT REFERENCES runs(id))""")

    def approve_team(self, approval, source, review):
        audit = {**approval, "source": source, "review": review}
        with self.connect() as db:
            db.execute("INSERT INTO team_approvals (id, operator, audit) VALUES (?, ?, ?)",
                       (approval["approval_id"], approval["operator"], receipt_text(audit)))

    def start_team(self, record):
        approval = record["approval"]
        with self.connect() as db:
            existing = db.execute("SELECT audit FROM team_approvals WHERE id = ? AND operator = ? "
                                  "AND consumed_run_id IS NULL",
                                  (approval["approval_id"], approval["operator"])).fetchone()
            if existing is None or json.loads(existing[0]) != {
                    **approval, "source": record["source"], "review": record["review"]}:
                raise RuntimeError("Team approval is missing, mismatched, or already consumed")
            self._start(db, record)
            db.execute("UPDATE team_approvals SET consumed_run_id = ? WHERE id = ?",
                       (record["run_id"], approval["approval_id"]))

    def team_approvals(self):
        with self.connect() as db:
            rows = db.execute("SELECT audit, consumed_run_id FROM team_approvals ORDER BY rowid DESC LIMIT 20").fetchall()
        return [{**json.loads(audit), "consumed_run_id": run_id} for audit, run_id in rows]

    def recent(self):
        with self.connect() as db:
            rows = db.execute("SELECT receipt FROM runs ORDER BY rowid DESC LIMIT 20").fetchall()
        return [_recent_row(json.loads(raw)) for (raw,) in rows]
