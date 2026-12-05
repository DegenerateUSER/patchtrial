"""Tests for the trusted historical adapters' evidence boundary."""
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


def cases():
    try:
        from benchmarks import cases as module
    except ImportError as exc:
        raise AssertionError("Historical benchmark adapters are not implemented") from exc
    return module


def captured_linkding(target):
    fixture_sha256 = cases().CASES["linkding-1372"].fixture_sha256
    return [
        {"step": "list-before", "app": {"method": "GET", "path": "/api/bookmarks/", "status": 200,
            "body": {"count": 0, "next": None, "previous": None, "rows": []}}},
        {"step": "import-bookmarks", "app": {"method": "POST", "path": "/settings/import", "status": 302,
            "body": {"location": "/settings/general", "import_file_sha256": fixture_sha256}}},
        {"step": "list-after", "app": {"method": "GET", "path": "/api/bookmarks/", "status": 200,
            "body": {"count": 2, "next": None, "previous": None,
                     "rows": [{"id": 1, "url": target}, {"id": 2, "url": target + "/keep"}]}}},
    ]


def linkding_replay(*, insert_on_listing=False, repeat_spelling=False):
    # Substitute only the two historical app installs. The seed copies, SQLite
    # observations, generated MCP calls, and verdict are the real runner's.
    from benchmarks import run
    from benchmarks.app_worker import USER

    def local_worker(_python, root, _home, _app, action):
        with closing(sqlite3.connect(root / "data" / "db.sqlite3")) as db, db:
            if action == "seed":
                db.execute("CREATE TABLE auth_user (id INTEGER PRIMARY KEY, username TEXT)")
                db.execute("INSERT INTO auth_user VALUES (1, ?)", (USER,))
                db.execute("CREATE TABLE bookmarks_bookmark (id INTEGER PRIMARY KEY, owner_id INTEGER, url TEXT)")
                return {"owner_id": 1}
            write_step = "list-after" if insert_on_listing else "import-bookmarks"
            if action == write_step:
                url = "https://patchtrial.invalid"
                urls = [url, url + "/keep"]
                if root.name == "baseline":
                    urls.append(url if repeat_spelling else url + "/")
                db.executemany("INSERT INTO bookmarks_bookmark (owner_id, url) VALUES (1, ?)",
                               [(value,) for value in urls])
            if action == "import-bookmarks":
                return {"method": "POST", "path": "/settings/import", "status": 302,
                        "body": {"location": "/settings/general",
                                 "import_file_sha256": sha256((root / "input.html").read_bytes()).hexdigest()}}
            rows = [{"id": ident, "url": url} for ident, url in db.execute(
                "SELECT id, url FROM bookmarks_bookmark ORDER BY id")]
            return {"method": "GET", "path": "/api/bookmarks/", "status": 200,
                    "body": {"count": len(rows), "next": None, "previous": None, "rows": rows}}

    case = run.CASES["linkding-1372"]
    with TemporaryDirectory() as directory, patch.object(run, "git", return_value=case.baseline.encode()), \
            patch.object(run, "extract", return_value="a" * 64), patch.object(run, "worker", local_worker):
        root = Path(directory).resolve()
        return run.replay("linkding-1372", root, Path("unused-python"), root)


class HistoricalAdapterTests(unittest.TestCase):
    def test_linkding_listing_cannot_supply_the_imports_missing_write(self):
        with self.assertRaisesRegex(ValueError, "Listing changed the committed bookmark rows"):
            linkding_replay(insert_on_listing=True)

    def test_linkding_baseline_requires_both_original_url_spellings(self):
        evidence = linkding_replay(repeat_spelling=True)
        self.assertEqual(evidence["comparison"]["builds"]["baseline"]["outcome"]["equivalent_url_count"], 2)
        self.assertEqual(evidence["verdict"]["verdict"], "HOLD")

    def test_linkding_listing_ids_must_match_sqlite(self):
        target = "https://patchtrial.invalid"
        captured = captured_linkding(target)
        durable = [row.copy() for row in captured[-1]["app"]["body"]["rows"]]
        captured[-1]["app"]["body"]["rows"][0]["id"] = 99
        with self.assertRaisesRegex(ValueError, "SQLite rows disagree"):
            cases().linkding_observation(captured, [], durable)

    def test_linkding_import_requires_digest_of_multipart_file(self):
        target = "https://patchtrial.invalid"
        captured = captured_linkding(target)
        durable = captured[-1]["app"]["body"]["rows"]
        body = captured[1]["app"]["body"]
        del body["import_file_sha256"]
        with self.assertRaisesRegex(ValueError, "uploaded fixture digest"):
            cases().linkding_observation(captured, [], durable)
        body["import_file_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "uploaded fixture digest"):
            cases().linkding_observation(captured, [], durable)

    def test_linkding_requires_agreement_with_durable_state(self):
        module = cases()
        target = "https://patchtrial.invalid"
        captured = captured_linkding(target)
        durable = captured[-1]["app"]["body"]["rows"]
        control, outcome = module.linkding_observation(captured, [], durable)
        self.assertEqual(control, {"import_http": 302, "listing_http": 200, "unique_count": 1, "initial_empty": True})
        self.assertEqual(outcome, {"equivalent_url_count": 1, "equivalent_urls": [target]})
        with self.assertRaisesRegex(ValueError, "SQLite"):
            module.linkding_observation(captured, [], [*durable, {"id": 3, "url": target}])

    def test_linkding_refuses_an_incomplete_baseline_observation(self):
        module = cases()
        target = "https://patchtrial.invalid"
        captured = captured_linkding(target)
        captured[0]["app"]["body"]["next"] = "another-page"
        with self.assertRaisesRegex(ValueError, "incomplete"):
            module.linkding_observation(captured, [], captured[-1]["app"]["body"]["rows"])

    def test_datasette_bridge_success_does_not_mask_bad_app_status(self):
        module = cases()
        evidence = [{"step": step, "bridge_http": 200, "app": {
            "method": "GET", "path": f"/readings/adjusted.json?value__gt={threshold}&_sort=id",
            "status": 200, "body": {"ok": True, "truncated": False, "next": None, "next_url": None,
                "rows": [{"id": ident} for ident in ids]},
        }} for step, threshold, ids in zip(module.CASES["datasette-1681"].steps, ("2", "3.5", "-2"), ([5, 6], [], []))]
        self.assertEqual(module.datasette_observation(evidence), (
            {"above_two": [5, 6]}, {"above_three_point_five": [], "above_negative_two": []}))
        evidence[0]["app"]["status"] = 500
        with self.assertRaisesRegex(ValueError, "Datasette application status"):
            module.datasette_observation(evidence)

    def test_datasette_rejects_truncated_filter_evidence(self):
        module = cases()
        value = {"ok": True, "truncated": True, "next": None, "next_url": None, "rows": [{"id": 5}]}
        with self.assertRaisesRegex(ValueError, "incomplete"):
            module.datasette_ids(value)
        value["truncated"] = False
        self.assertEqual(module.datasette_ids(value), [5])

    def test_datasette_json_preserves_the_difference_between_text_and_arrays(self):
        module = cases()
        path = "/bench/t.json?_shape=objects"
        raw = [{"id": 1, "value": '["a","b"]'}]
        decoded = [{"id": 1, "value": ["a", "b"]}]
        evidence = [{"step": step, "bridge_http": 200, "app": {
            "method": "GET", "path": route, "status": 200, "body": {
                "ok": True, "truncated": False, "next": None, "next_url": None, "rows": rows},
        }} for step, route, rows in zip(module.CASES["datasette-3003"].steps, (path, path + "&_json=value"),
                                       (raw, decoded))]
        self.assertEqual(module.datasette_json_observation(evidence), ({"rows": raw}, {"rows": decoded}))
        evidence[-1]["app"]["path"] = path
        with self.assertRaisesRegex(ValueError, "Unexpected application operation"):
            module.datasette_json_observation(evidence)

    def test_datasette_pagination_requires_the_continuation_to_be_captured(self):
        module = cases()
        labels = module.CASES["datasette-3054"].steps
        evidence = []
        for label, sort in zip(labels, ("id", "status"), strict=True):
            path = f"/bench/items.json?_shape=objects&_sort={sort}"
            evidence.append({"step": label, "app": {"status": 200, "method": "GET", "path": path,
                "body": {"pages": [{"path": path, "http_status": 200,
                    "body": {"ok": True, "truncated": False, "next": None, "next_url": None,
                             "rows": [{"id": "a", "status": "b"}]}}]}}})
        control, outcome = module.datasette_pagination_observation(evidence)
        self.assertEqual(control, outcome)
        body = evidence[-1]["app"]["body"]["pages"][0]["body"]
        body.update(next="b,a", next_url="http://localhost/bench/items.json?_shape=objects&_sort=status&_next=b%2Ca")
        with self.assertRaisesRegex(ValueError, "Missing Datasette continuation page"):
            module.datasette_pagination_observation(evidence)
