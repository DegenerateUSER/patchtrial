"""Offline checks reject incorrect receipt bytes/claims without running either app."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from patchtrial.fixtures import digest
from patchtrial.run_store import receipt_text
from patchtrial.team_worker import review_case, verify_job
from test_team_kanboard import capture as kanboard_envelope, role_capture as kanboard_role
from test_team_worker import sample_envelope as datasette_envelope


KANBOARD, DATASETTE = "kanboard-5376", "datasette-1681"
STATES = {KANBOARD: kanboard_envelope, DATASETTE: datasette_envelope}
LOCAL_ONLY = ("internal-sandbox/private-tracker", "internal-reviewer", "private case title [redacted]", "1" * 32, "2" * 32, "3" * 32, "sha256:" + "c" * 64)
STAMP = "2026-12-05T02:00:00.001+00:00"


def rebind(receipt):
    approval = {key: value for key, value in receipt["approval"].items() if key != "approval_sha256"}
    approval["proposal_sha256"] = digest({"schema": "patchtrial-team-proposal/v1", "proposal_id": approval["proposal_id"],
                                           "operator": approval["operator"], "source": receipt["source"], "review": receipt["review"]})
    approval["approval_sha256"] = digest(approval)
    receipt["approval"] = approval


def sample_receipt(case, envelope=None):
    repository, actor, title, proposal_id, approval_id, run_id, image_id = LOCAL_ONLY
    receipt = {"schema": "patchtrial-team-run/v1", "scope": "team-curated-functional", "case": {"id": case}, "run_id": run_id,
               "source": {"kind": "github-issue", "team_id": "private-team", "repository": repository, "repository_id": 427525,
                          "number": 17, "github_id": 11133777, "title": title, "state": "closed", "updated_at": STAMP,
                          "fetched_at": STAMP, "url": f"https://github.com/{repository}/issues/17"},
               "review": review_case(image_id, case), "started_at": STAMP, "finished_at": STAMP, "reason": None,
               "approval": {"kind": "team-operator", "approval_id": approval_id, "operator": actor,
                            "approved_at": STAMP, "proposal_id": proposal_id}}
    verdict = verify_job(STATES[case]() if envelope is None else envelope, case)
    receipt["status"] = verdict["status"]
    receipt["result"] = {**verdict, "run_id": run_id}
    rebind(receipt)
    return receipt


def wire(receipt):
    return receipt_text(receipt).encode("utf-8")


def verified(data):
    from patchtrial.offline_receipt import verify_receipt
    return verify_receipt(data, sha256(data).hexdigest())


class OfflineReceiptTests(unittest.TestCase):
    def test_recomputes_both_supported_cases_and_only_formats_public_fields(self):
        for case, outcomes in ((KANBOARD, ("| Saved estimate | 0 h | 5 h |", "| Task moved | Yes | Yes |")),
                               (DATASETTE, ("| Greater than 3.5 | No rows | 6 |", "| Greater than 2 | 5, 6 | 5, 6 |"))):
            with self.subTest(case=case):
                receipt = sample_receipt(case)
                data = wire(receipt)
                # The checker may use the built-in SQLite oracle, never remote I/O or child execution.
                with patch("socket.socket", side_effect=AssertionError("Network is not allowed")), \
                     patch("subprocess.Popen", side_effect=AssertionError("Replay is not allowed")):
                    checked = verified(data)
                self.assertEqual(checked.receipt_sha256, sha256(data).hexdigest())
                self.assertEqual(checked.verdict, "VERIFIED")
                self.assertEqual(checked.checks, receipt["result"]["checks"])
                self.assertEqual(len(checked.checks), 7)
                for value in (*outcomes, receipt["review"]["baseline_commit"], receipt["review"]["reference_commit"],
                              "Not a new execution"):
                    self.assertIn(value, checked.markdown)
                for private in (*LOCAL_ONLY, "private-team", "11133777", STAMP):
                    self.assertNotIn(private, checked.markdown)

    def test_terminal_hold_only_when_full_capture_recomputes_to_hold(self):
        envelope = kanboard_envelope()
        envelope["captures"]["reference"] = kanboard_role("reference", 0)
        checked = verified(wire(sample_receipt(KANBOARD, envelope)))
        self.assertEqual(checked.verdict, "HOLD")
        self.assertIs(checked.checks["reference_matches"], False)
        self.assertIn("| Saved estimate | 0 h | 0 h |", checked.markdown)

    def test_consistent_hold_formats_large_integer_without_a_float_conversion(self):
        estimate = 10**310
        envelope = kanboard_envelope()
        envelope["captures"]["reference"] = kanboard_role("reference", estimate)
        checked = verified(wire(sample_receipt(KANBOARD, envelope)))
        self.assertEqual(checked.verdict, "HOLD")
        self.assertIn(f"| Saved estimate | 0 h | {estimate} h |", checked.markdown)

    def test_rejects_non_integer_kanboard_bridge_status(self):
        from patchtrial.offline_receipt import ReceiptCheckError
        receipt = sample_receipt(KANBOARD)
        receipt["result"]["evidence"]["captures"]["baseline"]["calls"][0]["bridge_http"] = 200.0
        with self.assertRaises(ReceiptCheckError):
            verified(wire(receipt))

    def test_rejects_a_receipt_decimal_that_would_round_to_the_original(self):
        from patchtrial.offline_receipt import ReceiptCheckError
        envelope = kanboard_envelope()
        envelope["captures"]["reference"] = kanboard_role("reference", 4.5)
        raw = wire(sample_receipt(KANBOARD, envelope))
        exact = b'"estimate_hours": 4.5'
        self.assertEqual(raw.count(exact), 1)
        self.assertEqual(verified(raw).verdict, "HOLD")
        with self.assertRaisesRegex(ReceiptCheckError, "Malformed receipt JSON"):
            verified(raw.replace(exact, b'"estimate_hours": 4.500000000000000001'))

    def test_rejects_lossy_decimals_in_saved_php_and_sqlite_observations(self):
        from patchtrial.offline_receipt import ReceiptCheckError
        envelope = kanboard_envelope()
        envelope["captures"]["reference"] = kanboard_role("reference", 4.5)
        receipt = sample_receipt(KANBOARD, envelope)
        for origin in ("php", "sqlite"):
            with self.subTest(origin=origin):
                changed = deepcopy(receipt)
                reference = changed["result"]["evidence"]["captures"]["reference"]
                if origin == "php":
                    cli = reference["calls"][0]["cli"]
                    cli["stdout"] = cli["stdout"].replace("4.5", "4.500000000000000001")
                    cli["stdout_sha256"] = sha256(cli["stdout"].encode()).hexdigest()
                else:
                    sqlite = reference["after_sql"]
                    sqlite["raw"] = sqlite["raw"].replace("4.5", "4.500000000000000001")
                with self.assertRaises(ReceiptCheckError):
                    verified(wire(changed))

    def test_rejects_wrong_hash_or_malformed_input_without_producing_a_summary(self):
        from patchtrial.offline_receipt import ReceiptCheckError, verify_receipt
        data = wire(sample_receipt(DATASETTE))
        for expected in ("f" * 64, sha256(data).hexdigest() + "\n", sha256(data).hexdigest().upper(), "sha256:abc"):
            with self.subTest(expected=expected), self.assertRaises(ReceiptCheckError):
                verify_receipt(data, expected)
        for malformed in (b"not json", b"[]", b'{"key":1,"key":2}', b'{"key":1e999}', b'{"key":"\xff"}',
                          b"[" * 1500 + b"]" * 1500, b" " * (1024 * 1024 + 1)):
            with self.subTest(malformed=malformed[:25]), self.assertRaises(ReceiptCheckError):
                verified(malformed)

    def test_rejects_rehashed_but_inconsistent_approval_scope_and_derived_evidence(self):
        from patchtrial.offline_receipt import ReceiptCheckError
        good = sample_receipt(KANBOARD)
        for change in ("approval", "proposal", "pinned_scope", "integer_argument", "recorded_hours", "derived_check",
                       "sql_state", "verdict", "run_id", "unsupported", "incomplete"):
            broken = deepcopy(good)
            if change == "approval":
                broken["approval"]["operator"] = "other-reviewer"
            elif change == "proposal":
                broken["source"]["title"] = "altered title"
            elif change == "pinned_scope":
                broken["review"]["execution_scope"]["arguments"]["task_id"] = 99
                rebind(broken)
            elif change == "integer_argument":
                broken["result"]["evidence"]["captures"]["baseline"]["calls"][0]["arguments"]["task_id"] = True
            elif change == "recorded_hours":
                broken["result"]["evidence"]["kanboard"]["reference"]["estimate_hours"] = 42
            elif change == "derived_check":
                broken["result"]["checks"]["reference_matches"] = 1
            elif change == "sql_state":
                broken["result"]["evidence"]["captures"]["reference"]["after_sql"]["state"]["tasks"][0][5] = 0
            elif change == "verdict":
                broken["status"] = "HOLD"
            elif change == "run_id":
                broken["result"]["run_id"] = "a" * 32
            elif change == "unsupported":
                broken["result"]["evidence"].pop("synapse_type_binding")
            else:
                broken["result"]["evidence"] = {}
            with self.subTest(change=change), self.assertRaises(ReceiptCheckError):
                verified(wire(broken))

    def test_cli_outputs_markdown_for_correct_download_bytes_and_refuses_a_byte_change(self):
        with TemporaryDirectory() as root:
            path = Path(root) / "saved-receipt.json"
            data = wire(sample_receipt(DATASETTE))
            path.write_bytes(data)
            argv = [sys.executable, "-m", "patchtrial", "verify-receipt", str(path), "--sha256", sha256(data).hexdigest(),
                    "--format", "markdown"]
            completed = subprocess.run(argv, capture_output=True, text=True, timeout=10)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertIn("Greater than 3.5", completed.stdout)
            path.write_bytes(data + b"\n")
            failed = subprocess.run(argv, capture_output=True, text=True, timeout=10)
            self.assertNotEqual(failed.returncode, 0)
            self.assertEqual(failed.stdout, "")
            self.assertIn("SHA-256 does not match", failed.stderr)
            self.assertNotIn(LOCAL_ONLY[1], failed.stderr)
