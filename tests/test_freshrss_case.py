import json
from hashlib import sha256
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from patchtrial.benchmark_verdict import SCHEMA, evaluate
from benchmarks import freshrss_case


BASE = "1a490f778fb83fe30d4731e92cf224f610fc2873"
FIX = "244d9169665994fe148048e773099e241c9a5d09"
ROUTE = "/?c=javascript&a=nbUnreadsPerFeed"
STEPS = ("unread-counts", "repeat-unread-counts")
MIME = "application/json; charset=UTF-8"
BASE_BODY = '{"feeds":{"11":3,"22":4,"33":0},"tags":{"44":2}}'
FIX_BODY = '{"feeds":{"22":4,"33":0},"tags":{"44":2}}'


def calls(raw, repeat=None):
    bodies = (raw, repeat if repeat is not None else raw)
    return [
        {"step": step, "tool": "run_benchmark_step", "bridge_http": 200,
         "app": {"method": "GET", "path": ROUTE, "status": 200,
                 "body": {"content_type": MIME, "redirect": False, "raw": body,
                          "sha256": sha256(body.encode("utf-8")).hexdigest()}}}
        for step, body in zip(STEPS, bodies, strict=True)
    ]


class FreshRSSOutcomes(unittest.TestCase):
    def observation(self, trace):
        return freshrss_case.observation(trace)

    def decision(self, reference):
        seed = "a" * 64
        controls = {"visible_feeds": {"22": 4, "33": 0}, "tags": {"44": 2}}
        old_control, old_outcome = self.observation(calls(BASE_BODY))
        control, outcome = self.observation(calls(reference))
        return evaluate({"schema": SCHEMA, "case_id": "freshrss-8694", "baseline_commit": BASE,
                         "reference_commit": FIX, "seed_sha256": seed,
                         "expectations": {"control": controls, "baseline": {"other_feeds": {"11": 3}},
                                          "fixed": {"other_feeds": {}}},
                         "builds": {"baseline": {"commit": BASE, "seed_sha256": seed,
                                                  "control": old_control, "outcome": old_outcome},
                                    "reference": {"commit": FIX, "seed_sha256": seed,
                                                  "control": control, "outcome": outcome}}})

    def test_exact_response_change_verifies(self):
        self.assertEqual(self.decision(FIX_BODY)["verdict"], "VERIFIED")

    def test_200_with_wrong_body_is_rejected(self):
        for body in (BASE_BODY, FIX_BODY.replace('"22":4', '"11":0,"22":4'),
                     FIX_BODY.replace('"22":4', '"22":4,"99":1')):
            with self.subTest(body=body):
                self.assertEqual(self.decision(body)["verdict"], "REJECTED")

    def test_missing_visible_zero_and_missing_tag_hold(self):
        for body in (FIX_BODY.replace(',"33":0', ''), FIX_BODY.replace('"44":2', '')):
            with self.subTest(body=body):
                self.assertEqual(self.decision(body)["reason"], "CONTROL_MISMATCH")

    def test_bad_app_status_cannot_pass_with_200_bridge(self):
        trace = calls(FIX_BODY)
        trace[0]["app"]["status"] = 500
        with self.assertRaisesRegex(ValueError, "HTTP"):
            self.observation(trace)

    def test_wrong_operation_or_missing_repeat_is_invalid(self):
        trace = calls(FIX_BODY)
        trace[0]["app"]["path"] = "/?c=index"
        with self.assertRaisesRegex(ValueError, "operation"):
            self.observation(trace)
        with self.assertRaisesRegex(ValueError, "sequence"):
            self.observation(calls(FIX_BODY)[:1])

    def test_duplicate_or_malformed_count_maps_are_invalid(self):
        examples = ('{"feeds":{"22":5,"22":4,"33":0},"tags":{"44":2}}',
                    '{"feeds":[],"tags":{"44":2}}',
                    FIX_BODY.replace('"33":0', '"33":false'),
                    FIX_BODY.replace('"33":0', '"33":0.0'),
                    FIX_BODY.replace('"33":0', '"033":0'),
                    FIX_BODY.replace('"44":2', '"44":-2'))
        for body in examples:
            with self.subTest(body=body), self.assertRaisesRegex(ValueError, "JSON|count"):
                self.observation(calls(body))

    def test_body_digest_and_exact_repeat_are_checked(self):
        trace = calls(FIX_BODY)
        trace[0]["app"]["body"]["sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "digest"):
            self.observation(trace)
        with self.assertRaisesRegex(ValueError, "repeat"):
            self.observation(calls(FIX_BODY, FIX_BODY + "\n"))

    def test_runtime_headers_are_checked(self):
        for field, value in (("content_type", "text/html"), ("redirect", True), ("redirect", 0)):
            with self.subTest(field=field, value=value):
                trace = calls(FIX_BODY)
                trace[1]["app"]["body"][field] = value
                with self.assertRaisesRegex(ValueError, "HTTP"):
                    self.observation(trace)

    def test_control_and_regression_counts_are_kept_separate(self):
        expected_response = json.loads(FIX_BODY)
        control, outcome = self.observation(calls(FIX_BODY))
        self.assertEqual(control, {"visible_feeds": expected_response["feeds"], "tags": {"44": 2}})
        self.assertEqual(outcome, {"other_feeds": {}})

    def test_sqlite_oracle_uses_actual_entry_and_tag_rows(self):
        with TemporaryDirectory() as directory:
            db = Path(directory) / "seed.db"
            with sqlite3.connect(db) as connection:
                connection.executescript("""
                    CREATE TABLE feed (id INTEGER PRIMARY KEY, priority, cache_nbEntries, cache_nbUnreads);
                    CREATE TABLE entry (id INTEGER PRIMARY KEY, id_feed REFERENCES feed(id), is_read);
                    CREATE TABLE tag (id INTEGER PRIMARY KEY);
                    CREATE TABLE entrytag (id_tag REFERENCES tag(id), id_entry REFERENCES entry(id));
                    INSERT INTO feed VALUES (11,-10,3,3), (22,10,5,4), (33,-5,1,0);
                    INSERT INTO entry VALUES (1,11,0), (2,11,0), (3,11,0), (4,22,0), (5,22,0),
                        (6,22,0), (7,22,0), (8,22,1), (9,33,1);
                    INSERT INTO tag VALUES (44);
                    INSERT INTO entrytag VALUES (44,4), (44,5), (44,8);
                """)
                self.assertEqual(freshrss_case.expectations(db), {
                    "control": {"visible_feeds": {"22": 4, "33": 0}, "tags": {"44": 2}},
                    "baseline": {"other_feeds": {"11": 3}}, "fixed": {"other_feeds": {}},
                })
                connection.execute("UPDATE entry SET is_read=1 WHERE id=6")
                connection.commit()
                with self.assertRaisesRegex(ValueError, "SQLite feed rows"):
                    freshrss_case.expectations(db)
