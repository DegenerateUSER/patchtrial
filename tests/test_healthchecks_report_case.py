"""The monthly report must preserve the difference between blank and missing cells."""
import unittest

from benchmarks.healthchecks_report import observe


class HealthchecksReportTests(unittest.TestCase):
    def test_missing_month_is_distinct_from_an_explicit_blank_cell(self):
        header = "| Status | Name | Oct. 2025 | Nov. 2025 |"
        control_row = "| up | Older control | All good! | All good! |"
        common = {"handled": True, "subject": "Monthly Report"}
        baseline = {**common, "text": f"{header}\n| up | New check | All good! |\n{control_row}"}
        reference = {**common, "text": f"{header}\n| up | New check | | All good! |\n{control_row}"}

        baseline_control, baseline_outcome = observe(baseline)
        reference_control, reference_outcome = observe(reference)
        self.assertEqual(baseline_control, reference_control)
        self.assertEqual(baseline_control["older"], ["up", "All good!", "All good!"])
        self.assertEqual(baseline_outcome, {"new": ["up", "All good!"]})
        self.assertEqual(reference_outcome, {"new": ["up", "", "All good!"]})

    def test_incomplete_report_cannot_supply_an_outcome(self):
        with self.assertRaisesRegex(ValueError, "Unexpected report table"):
            observe({"handled": True, "subject": "Monthly Report", "text": "| Status | Name |"})
