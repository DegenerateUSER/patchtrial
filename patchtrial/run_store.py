"""Single-server receipt journal for built-in synthetic trials."""
from contextlib import closing, contextmanager
from datetime import UTC, datetime
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import stat


def utc_now():
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def receipt_text(record):
    return json.dumps(record, indent=2, sort_keys=True, allow_nan=False) + "\n"


class RunStore:
    def __init__(self, directory: Path):
        self.directory = directory
        self.database = directory / "runs.sqlite3"

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.database, timeout=0.25, autocommit=False)) as db, db:
            yield db

    @contextmanager
    def open(self):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = self.directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Use an owned, private state directory (mode 0700, not a symlink)")
        flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
        lock = os.open(self.directory / "server.lock", flags, 0o600)
        try:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError("Another PatchTrial server owns this state directory") from exc
            fd = os.open(self.database, flags, 0o600)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise ValueError("Run database must be a regular file")
            finally:
                os.close(fd)
            with self.connect() as db:
                self.initialize(db)
                for (receipt,) in db.execute("SELECT receipt FROM runs WHERE status = 'RUNNING'").fetchall():
                    self._finish(db, json.loads(receipt), reason="SERVER_RESTARTED")
            yield self
        finally:
            os.close(lock)

    def initialize(self, db):
        db.execute("""CREATE TABLE IF NOT EXISTS runs (
            id TEXT PRIMARY KEY NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('RUNNING', 'VERIFIED', 'HOLD', 'INTERRUPTED')),
            receipt TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS operator_approvals (
            approval_id TEXT PRIMARY KEY NOT NULL,
            operator TEXT NOT NULL,
            approved_at TEXT NOT NULL,
            proposal_sha256 TEXT NOT NULL,
            approval_sha256 TEXT NOT NULL)""")

    def record_approval(self, approval_id, operator, approved_at, proposal_sha256, approval_sha256):
        with self.connect() as db:
            db.execute("INSERT INTO operator_approvals VALUES (?, ?, ?, ?, ?)",
                       (approval_id, operator, approved_at, proposal_sha256, approval_sha256))

    def recent_approvals(self):
        with self.connect() as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("SELECT * FROM operator_approvals ORDER BY rowid DESC LIMIT 20").fetchall()
        return [dict(row) for row in rows]

    def start(self, record):
        with self.connect() as db:
            self._start(db, record)

    @staticmethod
    def _start(db, record):
        db.execute("INSERT INTO runs (id, status, receipt) VALUES (?, 'RUNNING', ?)",
                   (record["run_id"], receipt_text(record)))

    def finish(self, record, *, result=None, reason=None):
        with self.connect() as db:
            self._finish(db, record, result=result, reason=reason)

    @staticmethod
    def _finish(db, record, *, result=None, reason=None):
        status = result["status"] if result is not None else "INTERRUPTED"
        if (status not in {"VERIFIED", "HOLD", "INTERRUPTED"}
                or (result is None) != (reason is not None)
                or (result is not None and (status == "INTERRUPTED" or result.get("run_id") != record["run_id"]))):
            raise ValueError("Invalid terminal run receipt")
        updated = {**record, "status": status, "finished_at": utc_now(), "result": result, "reason": reason}
        changed = db.execute("UPDATE runs SET status = ?, receipt = ? WHERE id = ? AND status = 'RUNNING'",
                             (status, receipt_text(updated), record["run_id"]))
        if changed.rowcount != 1:
            raise RuntimeError("Run receipt is not in progress")

    def get(self, run_id):
        with self.connect() as db:
            row = db.execute("SELECT receipt FROM runs WHERE id = ?", (run_id,)).fetchone()
        return row[0] if row else None

    def recent(self):
        with self.connect() as db:
            rows = db.execute("SELECT receipt FROM runs ORDER BY rowid DESC LIMIT 20").fetchall()
        return [{"run_id": row["run_id"], "case_id": row["case"]["id"], "status": row["status"],
                 "started_at": row["started_at"]} for (raw,) in rows for row in [json.loads(raw)]]
