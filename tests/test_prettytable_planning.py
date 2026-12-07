import unittest

from patchtrial import prettytable_variants as variants


class PrettyTablePlanningTests(unittest.TestCase):
    def test_supplied_reproduction_keeps_existing_tests_and_derives_variants(self):
        plan = variants.prepare_reproduction(["Name", "Score", "Status"], ["Name", "Points", "Stage"], "provided")
        for group, expected in variants.PLAN.items():
            self.assertEqual(plan["expected"][group], expected)
        self.assertEqual(len(plan["inputs"]), 4)
        expected = plan["expected"]["additional"]["supplied-reproduction"]
        self.assertEqual(expected["align"], {"Name": "l", "Points": "r", "Stage": "c"})
        self.assertEqual(expected["valign"], {"Name": "t", "Points": "b", "Stage": "m"})
        self.assertEqual(expected["rows"], [["Cell 1", "Cell 2", "Cell 3"]])

    def test_generated_swap_is_omitted_when_it_duplicates_the_report(self):
        plan = variants.prepare_reproduction(["Name", "Score"], ["Score", "Name"], "codex")
        self.assertNotIn("swap-first-two-columns", plan["inputs"])
        self.assertIn("supplied-reproduction", plan["inputs"])

    def test_baseline_must_reproduce_the_new_example_and_keep_controls_passing(self):
        plan = variants.prepare_reproduction(["Name", "Score"], ["Name", "Points"], "provided")
        baseline = {"suite": {"exit_code": 0}, "failed": [{"group": "reported", "case": "full-rename", "check": "align"}]}
        with self.assertRaisesRegex(ValueError, "did not show"):
            variants.check_baseline(baseline, plan)
        baseline["failed"].append({"group": "additional", "case": "supplied-reproduction", "check": "align"})
        variants.check_baseline(baseline, plan)
        baseline["failed"].append({"group": "controls", "case": "first-fields", "check": "align"})
        with self.assertRaisesRegex(RuntimeError, "controls"):
            variants.check_baseline(baseline, plan)
