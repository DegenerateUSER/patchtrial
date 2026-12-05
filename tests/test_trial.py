"""Acceptance contract: real app state decides, never the candidate's status."""
import asyncio
from contextlib import closing
import importlib
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


def engine():
    try:
        return importlib.import_module("patchtrial.engine")
    except ModuleNotFoundError as exc:
        raise AssertionError(f"Replay engine is not implemented: {exc}") from None


class TrialContract(unittest.TestCase):
    def test_isolated_process_can_import_from_parent_dependency_overlay(self):
        sandbox = importlib.import_module("patchtrial.sandbox")
        with tempfile.TemporaryDirectory() as tmp:
            overlay = Path(tmp) / "site-packages"
            overlay.mkdir()
            (overlay / "patchtrial_probe.py").write_text("probe = 'works'\n", encoding="utf-8")
            with patch.object(sys, "path", [str(overlay), tmp, "relative/site-packages", str(overlay)]):
                env = sandbox.python_child_environment()
            self.assertEqual(env["PYTHONPATH"], str(overlay.resolve()))
            self.assertEqual(set(env), {"PYTHONPATH", "PYTHONNOUSERSITE", "PYTHONDONTWRITEBYTECODE", "PYTHONUNBUFFERED"})
            process = subprocess.run([sys.executable, "-c", "from patchtrial_probe import probe; print(probe)"],
                                     env=env, cwd=tmp, capture_output=True, text=True, timeout=5, check=True)
            self.assertEqual(process.stdout.strip(), "works")

    def test_three_versions_use_real_mcp_and_same_seed(self):
        trial = engine()
        proposal = trial.propose("nova")
        approved = trial.approve(proposal, proposal.digest)
        result = asyncio.run(trial.run_trial(approved))
        self.assertEqual(result["status"], "VERIFIED", result["notes"])
        original, fake, corrected = result["runs"]
        self.assertEqual([x["verdict"] for x in result["runs"]], ["REPRODUCED", "REJECTED", "PASSED"])
        self.assertEqual(original["http_statuses"], [500, 500])
        self.assertEqual(fake["http_statuses"], [200, 200])
        self.assertEqual(fake["state"]["workspace_count"], 0)
        self.assertEqual(corrected["http_statuses"], [200, 200])
        self.assertEqual(corrected["state"]["workspace_count"], 1)
        self.assertEqual(corrected["state"]["active_count"], 1)
        self.assertEqual(corrected["state"]["correct_owner_count"], 1)
        self.assertTrue(all(x["control_passed"] for x in result["runs"]))
        self.assertEqual(len({x["seed_sha256"] for x in result["runs"]}), 1)
        self.assertEqual(len({x["build_sha256"] for x in result["runs"]}), 3)
        self.assertTrue(all(any(call["tool"] == "activate" for call in run["tool_calls"]) for run in result["runs"]))
        self.assertEqual({j["decision"] for j in result["triage"]},
                         {"LEAVE_ALONE", "CANDIDATE_FOR_RETRY", "NEEDS_REVIEW"})
        self.assertEqual(result["approval_sha256"], approved.digest)

    def test_missing_recovery_job_does_not_erase_a_verified_patch(self):
        trial = engine()
        proposal = trial.propose("nova")
        missing = "job-archive-105"
        write_seed = trial.seed

        def seed_with_stale_job_reference(path):
            write_seed(path)
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("DELETE FROM recovery_jobs WHERE job_id = ?", (missing,))

        # Change only fixture data. The observer, generated MCP, app, and oracle are real.
        with patch.object(trial, "seed", seed_with_stale_job_reference):
            result = asyncio.run(trial.run_trial(trial.approve(proposal, proposal.digest)))

        self.assertEqual(result["status"], "VERIFIED", result["notes"])
        self.assertEqual([run["verdict"] for run in result["runs"]], ["REPRODUCED", "REJECTED", "PASSED"])
        corrected = result["runs"][-1]
        self.assertEqual(corrected["state"]["workspace_count"], 1)
        reads = [call for call in corrected["tool_calls"] if call["tool"] == "get_recovery_job"]
        self.assertEqual([read["status"] for read in reads], [200, 404, 200])
        decisions = {job["job_id"]: job for job in result["triage"]}
        self.assertEqual(decisions[missing]["decision"], "NEEDS_REVIEW")
        self.assertIn("404", decisions[missing]["reason"])
        self.assertEqual(decisions["job-nova-104"]["decision"], "LEAVE_ALONE")
        self.assertEqual(decisions["job-quarry-106"]["decision"], "NEEDS_REVIEW")

    def test_failure_to_reproduce_holds_all_candidates(self):
        trial = engine()
        case = trial.propose("control")
        result = asyncio.run(trial.run_trial(trial.approve(case, case.digest)))
        self.assertEqual(result["status"], "HOLD")
        self.assertEqual(len(result["runs"]), 1, result["notes"])
        self.assertEqual(result["runs"][0]["verdict"], "NOT_REPRODUCED")
        self.assertEqual(result["triage"], [])

    def test_missing_generated_server_is_hold_not_pass(self):
        trial = engine()
        p = trial.propose("nova")
        with tempfile.TemporaryDirectory() as tmp:
            result = asyncio.run(trial.run_trial(trial.approve(p, p.digest), server_file=Path(tmp) / "missing.py"))
        self.assertEqual(result["status"], "HOLD")
        self.assertEqual(result["runs"], [])
        self.assertIn("Synapse", result["notes"][-1])


class ApprovalAndOracle(unittest.TestCase):
    def test_approval_cannot_be_changed_after_review(self):
        trial = engine()
        p = trial.propose("nova")
        other = trial.propose("archive")
        with self.assertRaises(ValueError):
            trial.approve(p, other.digest)
        with self.assertRaises(ValueError):
            trial.propose("not-a-fixture")
        with self.assertRaises(ValueError):
            trial.approve(p, "tampered")

    def test_checker_checks_owner_status_and_duplicates_from_disk(self):
        trial = engine()
        p = trial.propose("nova")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "actual.sqlite"
            trial.seed(path)
            empty = trial.inspect_state(path, p.expected)
            self.assertFalse(trial.state_matches(empty, p.expected))
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("INSERT INTO workspaces VALUES (?, ?, ?, ?, ?)",
                           ("forged-row", p.expected.activation_id, "someone-else", "active", "wrong"))
            wrong_owner = trial.inspect_state(path, p.expected)
            self.assertEqual(wrong_owner["active_count"], 1)
            self.assertFalse(trial.state_matches(wrong_owner, p.expected))
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("UPDATE workspaces SET customer_id = ?, status = 'pending'",
                           (p.expected.customer_id,))
            self.assertFalse(trial.state_matches(trial.inspect_state(path, p.expected), p.expected))
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("UPDATE workspaces SET status = 'active'")
                db.execute("INSERT INTO workspaces VALUES (?, ?, ?, ?, ?)",
                           ("second-row", p.expected.activation_id, p.expected.customer_id, "active", "second"))
            self.assertFalse(trial.state_matches(trial.inspect_state(path, p.expected), p.expected))
