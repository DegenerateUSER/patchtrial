import copy
from hashlib import sha256
import json
import unittest

from benchmarks import kanboard
from patchtrial.synapse_capture import KANBOARD_TOOL, SYNAPSE_VERSION, kanboard_move_arguments
from patchtrial.team_worker import review_case, verify_job


def observation(state):
    return {"raw": json.dumps(state), "state": state}


def role_capture(role, estimate):
    state = kanboard.reviewed_seed()
    state["tasks"][0][2] = 2
    state["tasks"][0][5] = estimate
    state["subtasks"] = [[1, 1, 1, "Automatic timer", 1, 0]]
    state["timers"] = [[1, 1, 1, 1, 1]]
    stdout = json.dumps({"moved": True, "task_id": 1, "column_id": 2, "time_estimated": estimate})
    return {
        "source_archive_sha256": kanboard.ARCHIVES[role],
        "before_sql": observation(kanboard.reviewed_seed()),
        "after_sql": observation(state),
        "calls": [{"step": "move-task", "tool": KANBOARD_TOOL, "bridge_http": 200,
                   "arguments": kanboard_move_arguments(), "duration_ms": 143, "output": json.loads(stdout), "cli": {
            "transport": "local-php-cli", "exit_code": 0, "stdout": stdout,
            "stdout_sha256": sha256(stdout.encode()).hexdigest(),
        }}],
    }


def capture():
    from patchtrial.kanboard_tool_pin import tool_provenance

    roles = {"baseline": role_capture("baseline", 0), "reference": role_capture("reference", 5)}
    entries = {role: (item["calls"][0]["cli"]["stdout"], item["after_sql"]["state"]) for role, item in roles.items()}
    return {
        "schema": kanboard.TYPED_CAPTURE_SCHEMA, "case_id": kanboard.CASE_ID, "fixture_inputs": dict(kanboard.INPUTS),
        "synapse_cli_version": SYNAPSE_VERSION, **tool_provenance(),
        "captures": roles, "comparison": kanboard.comparison("a" * 64, kanboard.reviewed_seed(), **entries),
        "verdict": {"verdict": "VERIFIED"},
    }


class TeamKanboardTests(unittest.TestCase):
    def test_team_requires_the_typed_tool_not_a_relabelled_legacy_capture(self):
        review = review_case("sha256:" + "a" * 64, kanboard.CASE_ID)
        self.assertEqual(review["execution_scope"]["tool"], "move_task_and_capture_estimate")
        self.assertEqual(review["execution_scope"]["arguments"], {"task_id": 1, "column_id": 2})
        envelope = capture()
        envelope["schema"] = "patchtrial-kanboard-cli-capture/v1"
        envelope["captures"]["baseline"]["calls"][0]["tool"] = "run_benchmark_step"
        self.assertEqual(verify_job(envelope, kanboard.CASE_ID)["reason"], "PROVENANCE_MISMATCH")

    def test_proposal_declares_the_same_scoped_tool_and_step_the_capture_checks(self):
        review = review_case("sha256:" + "a" * 64, kanboard.CASE_ID)
        recorded_call, = capture()["captures"]["baseline"]["calls"]
        scope = review["execution_scope"]
        self.assertEqual(scope["tool"], recorded_call["tool"])
        self.assertEqual(scope["steps"], [recorded_call["step"]])
        self.assertIn("Move the seeded task", scope["operation"])
        self.assertIn("once per build", scope["operation"])

    def test_old_and_fixed_saved_estimates_are_reconstructed(self):
        review = review_case("sha256:" + "a" * 64, kanboard.CASE_ID)
        result = verify_job(capture(), kanboard.CASE_ID)
        self.assertEqual(result["status"], "VERIFIED")
        self.assertEqual(result["evidence"]["kanboard"], review["kanboard"])
        self.assertEqual(result["evidence"]["kanboard"]["reference"]["estimate_hours"], 5)
        self.assertTrue(all(result["checks"].values()))

    def test_rejects_claim_of_success_when_reference_erases_estimate(self):
        envelope = capture()
        envelope["captures"]["reference"] = role_capture("reference", 0)
        result = verify_job(envelope, kanboard.CASE_ID)
        self.assertEqual(result["status"], "HOLD")
        self.assertFalse(result["checks"]["reference_matches"])
        self.assertEqual(result["evidence"]["kanboard"]["reference"]["estimate_hours"], 0)

    def test_typed_call_must_match_pinned_arguments_php_stdout_and_read_back(self):
        for field, value in [("arguments", {"task_id": True, "column_id": 2}),
                             ("bridge_http", 200.0), ("duration_ms", -1), ("output", {"time_estimated": 5})]:
            with self.subTest(field=field):
                envelope = capture()
                envelope["captures"]["baseline"]["calls"][0][field] = value
                self.assertEqual(verify_job(envelope, kanboard.CASE_ID)["reason"], "TOOL_CALL_MISMATCH")
        envelope = capture()
        independent = envelope["captures"]["reference"]["after_sql"]
        independent["state"]["tasks"][0][5] = 9
        independent["raw"] = json.dumps(independent["state"])
        self.assertEqual(verify_job(envelope, kanboard.CASE_ID)["reason"], "APP_OBSERVATION_MISMATCH")

    def test_unapproved_case_and_inconsistent_database_are_rejected(self):
        envelope = capture()
        self.assertEqual(verify_job(envelope)["reason"], "PROVENANCE_MISMATCH")
        changed = copy.deepcopy(envelope["captures"]["reference"]["after_sql"]["state"])
        changed["tasks"][0][5] = 0
        envelope["captures"]["reference"]["after_sql"]["state"] = changed
        self.assertEqual(verify_job(envelope, kanboard.CASE_ID)["reason"], "APP_OBSERVATION_MISMATCH")
