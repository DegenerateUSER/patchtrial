"""SQLite-backed team evidence: binding, transaction rollback and restart."""
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from patchtrial.team_store import TeamStore


class TeamJournalTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.store = TeamStore(self.root / "team", "example", "Example/repo", 7)
        self.approval = {"approval_id": "a" * 32, "operator": "alice", "approval_sha256": "b" * 64}
        self.source = {"number": 1}
        self.review = {"case_id": "datasette-1681"}
        self.run = {"run_id": "c" * 32, "status": "RUNNING", "approval": self.approval,
                    "source": self.source, "review": self.review, "started_at": "start", "result": None}

    def test_mismatched_approval_is_not_consumed_and_restart_does_not_replay(self):
        with self.store.open() as journal:
            journal.approve_team(self.approval, self.source, self.review)
            with self.assertRaisesRegex(RuntimeError, "missing, mismatched"):
                journal.start_team({**self.run, "review": {"case_id": "unreviewed"}})
            self.assertEqual(journal.recent(), [])
            self.assertIsNone(journal.team_approvals()[0]["consumed_run_id"])
            journal.start_team(self.run)
            self.assertEqual(journal.team_approvals()[0]["consumed_run_id"], self.run["run_id"])
        with self.store.open() as journal:
            after = journal.get(self.run["run_id"])
            self.assertIsNotNone(after)
            self.assertIn('"status": "INTERRUPTED"', after)
            self.assertIn('"reason": "SERVER_RESTARTED"', after)
            self.assertIn('"result": null', after)
            with self.assertRaises(RuntimeError):
                journal.start_team({**self.run, "run_id": "d" * 32})
        with self.assertRaisesRegex(ValueError, "different team or repository"):
            with TeamStore(self.root / "team", "example", "Example/other", 8).open():
                self.fail("Refused state should not be opened")

    def test_terminal_commit_failure_rolls_back_verification(self):
        with self.store.open() as journal:
            journal.approve_team(self.approval, self.source, self.review)
            journal.start_team(self.run)
            # In SQLite's default rollback journal mode a reader's shared lock
            # allows UPDATE but denies the writer's exclusive lock at COMMIT.
            with closing(sqlite3.connect(journal.database)) as reader:
                reader.execute("BEGIN")
                self.assertEqual(reader.execute("SELECT status FROM runs").fetchone(), ("RUNNING",))
                with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                    journal.finish(self.run, result={"run_id": self.run["run_id"], "status": "VERIFIED"})
                reader.rollback()
            self.assertEqual(journal.recent()[0]["status"], "RUNNING")
            self.assertIn('"result": null', journal.get(self.run["run_id"]))
        with self.store.open() as recovered:
            self.assertEqual(recovered.recent()[0]["status"], "INTERRUPTED")
            self.assertIn('"result": null', recovered.get(self.run["run_id"]))
