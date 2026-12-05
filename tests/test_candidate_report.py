import unittest

from patchtrial.candidate_report import draft_markdown


BASELINE = "0a" * 20
CANDIDATE = "1b" * 20
REVIEW = "2c" * 32
SEED = "3d" * 32
ORIGINAL_BUILD = "4e" * 32
CANDIDATE_BUILD = "5f" * 32


def verified_result():
    def run(build, verdict, status, count, commit, build_sha256):
        return {
            "build": build,
            "verdict": verdict,
            "http_statuses": [status, status],
            "states_after_each_attempt": [
                {"workspace_count": count, "active_count": count, "correct_owner_count": count,
                 "workspaces": [{"workspace_id": "workspace-nova", "status": "active",
                                 "customer_id": "customer-nova"}] if count else []}
                for _ in range(2)
            ],
            "control_passed": True,
            "tool_calls": [{"tool": "activate", "status": code} for code in (status, status, 200)],
            "commit": commit,
            "build_sha256": build_sha256,
            "seed_sha256": SEED,
        }

    return {
        "status": "VERIFIED",
        "case_id": "nova",
        "baseline_commit": BASELINE,
        "candidate_commit": CANDIDATE,
        "review_sha256": REVIEW,
        "changed_path": "activation.py",
        "expected": {"activation_id": "activation-nova", "customer_id": "customer-nova",
                     "workspace_count": 1, "workspace_status": "active"},
        "runs": [run("original", "REPRODUCED", 500, 0, BASELINE, ORIGINAL_BUILD),
                 run("candidate", "PASSED", 200, 1, CANDIDATE, CANDIDATE_BUILD)],
    }


class CandidateReportTest(unittest.TestCase):
    def test_draft_reports_only_scoped_replay_evidence(self):
        result = verified_result()
        result["candidate_text"] = "this raw candidate text must not appear"
        result["runs"][0]["tool_calls"][0]["arguments"] = {"debug": "https://example.invalid/private"}
        draft = draft_markdown(result)

        for identifier in (BASELINE, CANDIDATE, REVIEW, SEED, ORIGINAL_BUILD, CANDIDATE_BUILD,
                           "nova", "activation.py", "activation-nova", "customer-nova"):
            self.assertIn(f"`{identifier}`", draft)
        self.assertIn("| original | REPRODUCED | 500, 500 | 0 / 0 / 0 | 0 / 0 / 0 | Passed | 3 |", draft)
        self.assertIn("| candidate | PASSED | 200, 200 | 1 / 1 / 1 | 1 / 1 / 1 | Passed | 3 |", draft)
        for scope in ("VERIFIED", "one synthetic workspace app fixture", "actual Synapse MCP",
                      "Human review required", "not merge approval", "No GitHub activity"):
            self.assertIn(scope, draft)
        self.assertNotIn(result["candidate_text"], draft)
        self.assertNotIn("example.invalid", draft)

    def test_nonverified_results_cannot_produce_a_draft(self):
        for status in ("HOLD", "REJECTED"):
            with self.subTest(status=status), self.assertRaises(ValueError):
                draft_markdown(dict(verified_result(), status=status))

    def test_runs_require_a_reproduced_baseline_then_a_passing_candidate(self):
        runs = verified_result()["runs"]
        for invalid in (runs[:1], runs[::-1]):
            with self.subTest(builds=[run["build"] for run in invalid]), self.assertRaises(ValueError):
                draft_markdown(dict(verified_result(), runs=invalid))

    def test_incomplete_or_conflicting_run_evidence_cannot_produce_a_draft(self):
        states = verified_result()["runs"][1]["states_after_each_attempt"]
        for field, invalid in (
            ("verdict", "REJECTED"),
            ("http_statuses", [200, 500]),
            ("states_after_each_attempt", states[:1]),
            ("states_after_each_attempt", [dict(states[0], correct_owner_count=0), states[1]]),
            ("control_passed", False),
            ("seed_sha256", "6a" * 32),
            ("tool_calls", []),
        ):
            with self.subTest(field=field, invalid=invalid), self.assertRaises(ValueError):
                result = verified_result()
                result["runs"][1][field] = invalid
                draft_markdown(result)

    def test_matching_but_malformed_commit_ids_are_rejected(self):
        result = verified_result()
        result["candidate_commit"] = result["runs"][1]["commit"] = CANDIDATE.upper()
        with self.assertRaises(ValueError):
            draft_markdown(result)
