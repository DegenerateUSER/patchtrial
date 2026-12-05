"""Contracts for the fixed template replay; synthetic markup is not replay evidence."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from benchmarks import datasette_summary as summary
from patchtrial.benchmark_verdict import evaluate

NAMES = ("one_view", "two_views", "mixed", "table_only")


def fragment(*, fixed):
    separator = ", " if fixed else ""
    texts = (f"0 tables{separator}1 view", f"0 tables{separator}2 views", "2 rows in 1 table, 1 view", "2 rows in 1 table")
    return ("<h1>Datasette</h1>" + "".join(
        f'<h2><a href="/{name}">{name}</a></h2><p>\n {text}\n</p>'
        f'<p><a href="/{name}/alpha">alpha</a></p>'
        for name, text in zip(NAMES, texts, strict=True)
    )).encode("ascii")


class DatasetteSummaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.before, self.after = fragment(fixed=False), fragment(fixed=True)

    def state(self):
        db = self.root / "db"
        db.mkdir()
        summary.seed_databases(db)
        return summary.sqlite_state(db)

    def test_stock_summary_change_is_verified_against_read_only_sqlite(self):
        state = self.state()
        packet = summary.comparison(state, self.before, self.after)
        self.assertEqual(summary.sqlite_state(self.root / "db"), state)
        self.assertEqual(evaluate(packet)["verdict"], "VERIFIED")
        self.assertEqual(packet["builds"]["reference"]["outcome"], {"one_view": "0 tables, 1 view", "two_views": "0 tables, 2 views"})
        self.assertEqual(packet["builds"]["reference"]["control"], {"mixed": "2 rows in 1 table, 1 view", "table_only": "2 rows in 1 table"})

    def test_reference_that_keeps_the_missing_separator_is_rejected(self):
        result = evaluate(summary.comparison(self.state(), self.before, self.before))
        self.assertEqual((result["verdict"], result["reason"]), ("REJECTED", "REFERENCE_OUTCOME_MISMATCH"))

    def test_changed_raw_controls_stop_even_when_whitespace_normalizes(self):
        after = self.after.replace(b"2 rows in 1 table, 1 view", b"2 rows in 1 table,  1 view")
        with self.assertRaisesRegex(ValueError, "Raw Datasette summary control changed"):
            summary.comparison(self.state(), self.before, after)

    def test_missing_or_ambiguous_summary_structure_stops(self):
        for raw in (self.after.replace(b'"/two_views"', b'"/one_view"', 1), self.after[:-4], b" " * 8193):
            with self.subTest(length=len(raw)), self.assertRaises(ValueError):
                summary.observe(raw)

    def test_sqlite_sidecar_is_not_part_of_the_reviewed_fixture(self):
        self.state()
        (self.root / "db" / "one_view.sqlite3-wal").touch()
        with self.assertRaisesRegex(ValueError, "without sidecars"):
            summary.sqlite_state(self.root / "db")

    def test_unknown_template_bytes_are_refused_before_staging(self):
        self.assertTrue(hasattr(summary, "stage_sources"), "Pinned Datasette source staging is missing")
        source = self.root / "baseline"
        source.mkdir()
        (source / "index.html").write_bytes(b"not the reviewed stock template")
        dest = self.root / "staged"
        with self.assertRaisesRegex(ValueError, "reviewed baseline"):
            summary.stage_sources(self.root, dest, "baseline")
        self.assertFalse(dest.exists())

    def test_bridge_receipt_binds_real_renderer_and_unchanged_fixture(self):
        self.assertTrue(hasattr(summary, "capture_record"), "Datasette step receipt validation is missing")
        dig = sha256(self.after).hexdigest()
        seed = "a" * 64
        pins = {"index.html": "b" * 64, "_action_menu.html": "c" * 64, "_description_source_license.html": "d" * 64}
        body = {"transport": "stock-template-content", "exit_code": 0, "stderr": "", "fragment": self.after.decode("ascii"),
                "fragment_sha256": dig, "loaded_templates": list(pins), "template_sha256": pins,
                "seed_before_sha256": seed, "seed_after_sha256": seed}
        call = {"step": "render-reference", "tool": "run_benchmark_step", "bridge_http": 200,
                "app": {"method": "POST", "path": "/fixture/datasette-2012/summary", "status": 200, "body": body}}
        parsed = summary.capture_record(call, "reference", seed, pins)
        self.assertEqual(parsed["bridge_http"], 200)
        self.assertEqual(parsed["render"], body)
        for field, value in (("exit_code", False), ("exit_code", 1), ("stderr", "warning"),
                             ("fragment_sha256", "0" * 64), ("seed_after_sha256", "0" * 64),
                             ("loaded_templates", ["index.html"]), ("transport", "http")):
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                broken = deepcopy(call)
                broken["app"]["body"][field] = value
                summary.capture_record(broken, "reference", seed, pins)
        with self.assertRaises(ValueError):
            summary.capture_record(dict(call, bridge_http=200.0), "reference", seed, pins)


if __name__ == "__main__":
    unittest.main()
