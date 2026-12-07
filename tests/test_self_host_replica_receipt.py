"""Offline checks of the exact self-host QA replica journal format."""
from hashlib import sha256
from pathlib import Path
import unittest

from patchtrial.benchmark_verdict import evaluate, loads_evidence_json
from patchtrial.fixtures import digest
from patchtrial.run_store import receipt_text
from patchtrial.self_host_profile import REVIEWED_BASELINE_TREE, REVIEWED_REFERENCE_TREE
from patchtrial.self_host_replica import QAReplica, canonical_archive_hashes, qa_replica_plan
from patchtrial.self_host_replica_receipt import verify_replica_receipt

SCHEMA = "patchtrial-self-host/v1"
REPOSITORY = "degenerateuser/patchtrial-e2e-qa"
REPO_URL = f"https://github.com/{REPOSITORY}"
BASELINE = "a1" * 20
DEVELOPER = "b2" * 20
RECEIPT_ID = "4" * 32
TIME = "2025-01-01T00:00:00.000+00:00"
INCOMPLETE = "The fixed local check did not produce complete, matching evidence."


def _bind(receipt):
    approval, candidate, decision = (receipt[key] for key in ("approval", "candidate", "decision"))
    approval["proposal_sha256"] = digest(approval["proposal"])
    receipt["approval_sha256"] = candidate["approval_sha256"] = decision["approval_sha256"] = digest(approval)
    receipt["candidate_sha256"] = decision["candidate_sha256"] = digest(candidate)
    decision["runtime_comparison_sha256"] = digest(approval["proposal"]["plan"]["runtime_comparison"])
    receipt["decision_sha256"] = digest(decision)
    return receipt


def _hold_receipt(archives=None):
    replica = QAReplica(BASELINE, DEVELOPER)
    repo = {"id": 1482403090, "repository": REPOSITORY, "url": REPO_URL, "default_branch": "main", "private": True}
    baseline = {"kind": "branch", "value": "main", "commit": BASELINE, "tree": REVIEWED_BASELINE_TREE}
    bug = {"kind": "github_issue", "github_id": 6773389717, "number": 1, "repository": REPOSITORY,
           "url": REPO_URL + "/issues/1", "state": "open", "updated_at": "2025-01-01T00:00:00Z"}
    plan = qa_replica_plan(replica, repo, baseline, bug)
    proposal = {"schema": SCHEMA, "id": "1" * 32, "repository": repo, "baseline": baseline, "bug": bug, "plan": plan}
    approval = {"schema": SCHEMA, "id": "2" * 32, "at": TIME, "action": "approve-reviewed-functional-plan",
                "proposal": proposal}
    candidate = {"schema": SCHEMA, "id": "3" * 32, "source": "developer", "candidate": {
        "kind": "github_branch", "branch": "fix/numeric-filters", "snapshot_id": None,
        "commit": DEVELOPER, "tree": REVIEWED_REFERENCE_TREE}}
    decision = {"schema": SCHEMA, "action": "verify-reviewed-developer-source", "receipt_id": RECEIPT_ID,
                "source": "developer", "commit": DEVELOPER, "tree": REVIEWED_REFERENCE_TREE}
    receipt = {"schema": SCHEMA, "receipt_id": RECEIPT_ID, "recorded_at": TIME, "approval": approval,
               "candidate": candidate, "decision": decision, "source_archive_sha256": archives, "model_calls": 0,
               "capture": None, "status": "HOLD", "reason": INCOMPLETE, "observed": None, "mcp_calls": None}
    return _bind(receipt), replica


def _captured_receipt():
    receipt, replica = _hold_receipt(canonical_archive_hashes())
    # The checked-in sample is synthetic. Restore the runner envelope around its saved observations.
    sample = Path(__file__).resolve().parents[1] / "frontend/public/judge-samples/datasette-fixed.json"
    result = loads_evidence_json(sample.read_bytes())["result"]
    evidence = result["evidence"]
    packet = evidence["comparison"]
    baseline, reference = (packet["builds"][role] for role in ("baseline", "reference"))
    receipt.update(capture=evidence | {"schema": "patchtrial-synapse-capture/v2", "verdict": evaluate(packet)},
                   status="VERIFIED", reason="REFERENCE_RESTORED_EXPECTED_OUTCOME", mcp_calls=6,
                   observed={"baseline": baseline["outcome"], "reference": reference["outcome"],
                             "control": reference["control"]})
    return receipt, replica


def _verify(receipt, replica):
    raw = receipt_text(receipt).encode()
    return verify_replica_receipt(raw, sha256(raw).hexdigest(), replica)


def _change(record, path, value):
    for key in path[:-1]:
        record = record[key]
    record[path[-1]] = value


class ReplicaReceiptTests(unittest.TestCase):
    def test_incomplete_evidence_remains_hold(self):
        for archives in (None, canonical_archive_hashes()):
            with self.subTest(archives=archives):
                receipt, replica = _hold_receipt(archives)
                raw = receipt_text(receipt).encode()
                checksum = sha256(raw).hexdigest()
                checked = verify_replica_receipt(raw, checksum, replica)
                self.assertEqual({key: checked[key] for key in ("status", "receipt_id", "receipt_sha256", "mcp_calls")},
                                 {"status": "HOLD", "receipt_id": RECEIPT_ID, "receipt_sha256": checksum, "mcp_calls": None})

    def test_complete_canonical_capture_recomputes_verified(self):
        receipt, replica = _captured_receipt()
        checked = _verify(receipt, replica)
        self.assertEqual((checked["status"], checked["mcp_calls"]), ("VERIFIED", 6))
        self.assertEqual(checked["observed"]["reference"]["above_three_point_five"], [6])

    def test_incomplete_capture_cannot_claim_a_verdict_or_observation(self):
        for key, value in (("status", "VERIFIED"), ("reason", "REJECTED"), ("observed", {}), ("mcp_calls", 0),
                           ("source_archive_sha256", {"baseline": "f" * 64, "reference": "e" * 64})):
            with self.subTest(key=key), self.assertRaises(ValueError):
                receipt, replica = _hold_receipt()
                receipt[key] = value
                _verify(receipt, replica)

    def test_exact_commit_may_be_the_baseline_revision(self):
        receipt, replica = _hold_receipt()
        receipt["approval"]["proposal"]["baseline"].update(kind="commit", value=BASELINE)
        self.assertEqual(_verify(_bind(receipt), replica)["status"], "HOLD")

    def test_complete_capture_can_recompute_hold(self):
        receipt, replica = _captured_receipt()
        capture = receipt["capture"]
        capture["captures"]["reference"]["calls"][1]["app"]["body"]["rows"] = []
        capture["comparison"]["builds"]["reference"]["outcome"]["above_three_point_five"] = []
        capture["verdict"] = evaluate(capture["comparison"])
        receipt.update(status="HOLD", reason="REFERENCE_OUTCOME_MISMATCH")
        checked = _verify(receipt, replica)
        self.assertEqual((checked["status"], checked["reason"], checked["mcp_calls"]),
                         ("HOLD", "REFERENCE_OUTCOME_MISMATCH", 6))

    def test_complete_capture_rejects_archive_observation_and_verdict_mismatches(self):
        changes = (
            (("source_archive_sha256",), None),
            (("capture", "captures", "reference", "source_archive_sha256"), "e" * 64),
            (("capture", "captures", "reference", "calls", 1, "app", "body", "rows"), []),
            (("capture",), {"captures": None}),
            (("status",), "HOLD"),
            (("reason",), "CONTROL_MISMATCH"),
            (("mcp_calls",), 6.0),
            (("observed", "control", "above_two"), [5.0, 6]),
        )
        for path, value in changes:
            with self.subTest(path=path), self.assertRaises(ValueError):
                receipt, replica = _captured_receipt()
                _change(receipt, path, value)
                _verify(receipt, replica)

    def test_expected_digest_covers_raw_bytes_and_has_exact_syntax(self):
        receipt, replica = _hold_receipt()
        raw = receipt_text(receipt).encode()
        checksum = sha256(raw).hexdigest()
        for data, expected in ((raw + b" ", checksum), (raw, "f" * 64), (raw, checksum.upper()), (raw, checksum + "\n")):
            with self.subTest(expected=expected), self.assertRaisesRegex(ValueError, "SHA-256"):
                verify_replica_receipt(data, expected, replica)

    def test_receipt_byte_bound(self):
        receipt, replica = _hold_receipt()
        raw = receipt_text(receipt).encode().ljust(384 * 1024, b" ")
        self.assertEqual(verify_replica_receipt(raw, sha256(raw).hexdigest(), replica)["status"], "HOLD")
        for data in (b"", raw + b" "):
            with self.subTest(length=len(data)), self.assertRaisesRegex(ValueError, "384 KiB"):
                verify_replica_receipt(data, sha256(data).hexdigest(), replica)

    def test_rejects_malformed_json_with_matching_checksum(self):
        receipt, replica = _hold_receipt()
        raw = receipt_text(receipt).encode()
        for needle, replacement in ((b'"model_calls": 0', b'"model_calls": 0, "model_calls": 0'),
                                    (b'"model_calls": 0', b'"model_calls": NaN'),
                                    (b'"model_calls": 0', b'"model_calls": ' + b"[" * 70 + b"0" + b"]" * 70),
                                    (b'"main"', b'"\\ud800"')):
            data = raw.replace(needle, replacement, 1)
            with self.subTest(replacement=replacement), self.assertRaisesRegex(ValueError, "JSON"):
                verify_replica_receipt(data, sha256(data).hexdigest(), replica)

    def test_receipt_cannot_supply_its_own_commit_pins(self):
        receipt, _ = _hold_receipt()
        for baseline, candidate in (("c3" * 20, DEVELOPER), (BASELINE, "c3" * 20)):
            with self.subTest(baseline=baseline, candidate=candidate), self.assertRaises(ValueError):
                _verify(receipt, QAReplica(baseline, candidate))

    def test_rejects_rehashed_enrollment_substitutions(self):
        changes = (
            (("repository", "id"), 1482403091),
            (("repository", "private"), False),
            (("bug", "number"), True),
            (("bug", "github_id"), 6773389718),
            (("bug", "url"), REPO_URL + "/issues/2"),
            (("baseline", "tree"), REVIEWED_REFERENCE_TREE),
            (("plan_assistance",), None),
            (("plan", "profile"), "datasette-1681"),
            (("plan", "expectations", "control", "above_two"), [5.0, 6]),
            (("plan", "runtime_comparison", "reference", "commit"), DEVELOPER),
        )
        for path, value in changes:
            with self.subTest(path=path), self.assertRaises(ValueError):
                receipt, replica = _hold_receipt()
                _change(receipt["approval"]["proposal"], path, value)
                _verify(_bind(receipt), replica)

    def test_rejects_rehashed_candidate_and_model_substitutions(self):
        changes = (
            (("candidate", "source"), "model"),
            (("candidate", "candidate", "kind"), "local_snapshot"),
            (("candidate", "candidate", "snapshot_id"), "folder"),
            (("candidate", "candidate", "branch"), ""),
            (("candidate", "candidate", "branch"), "main"),
            (("candidate", "candidate", "commit"), BASELINE),
            (("candidate", "candidate", "tree"), REVIEWED_BASELINE_TREE),
            (("model_calls",), 1),
            (("model_calls",), False),
        )
        for path, value in changes:
            with self.subTest(path=path), self.assertRaises(ValueError):
                receipt, replica = _hold_receipt()
                _change(receipt, path, value)
                _verify(_bind(receipt), replica)

    def test_rejects_broken_bindings_even_with_a_fresh_byte_digest(self):
        for key in ("approval_sha256", "candidate_sha256", "decision_sha256"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                receipt, replica = _hold_receipt()
                receipt[key] = "e" * 64
                _verify(receipt, replica)
        receipt, replica = _hold_receipt()
        receipt["approval"]["proposal_sha256"] = "e" * 64
        approval_sha = digest(receipt["approval"])
        receipt["approval_sha256"] = receipt["candidate"]["approval_sha256"] = receipt["decision"]["approval_sha256"] = approval_sha
        receipt["candidate_sha256"] = receipt["decision"]["candidate_sha256"] = digest(receipt["candidate"])
        receipt["decision_sha256"] = digest(receipt["decision"])
        with self.assertRaisesRegex(ValueError, "proposal digest"):
            _verify(receipt, replica)

    def test_rejects_rehashed_decision_substitutions(self):
        for key, value in (("receipt_id", "5" * 32), ("commit", BASELINE), ("action", "run-app"),
                           ("runtime_comparison_sha256", "e" * 64)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                receipt, replica = _hold_receipt()
                receipt["decision"][key] = value
                receipt["decision_sha256"] = digest(receipt["decision"])
                _verify(receipt, replica)

    def test_rejects_issue_timestamp_outside_the_recorded_github_format(self):
        receipt, replica = _hold_receipt()
        receipt["approval"]["proposal"]["bug"]["updated_at"] = "2025-01-01T00:00:00+00:00"
        with self.assertRaises(ValueError):
            _verify(_bind(receipt), replica)
