"""Tests for the Linkding worker's raw bookmark listing projection."""
import unittest

from benchmarks.app_worker import _linkding_listing_body


class LinkdingListingShapeTests(unittest.TestCase):
    def test_rejects_non_list_results(self):
        for results in ({}, ""):
            with self.subTest(results=results):
                body = {"count": 0, "next": None, "previous": None, "results": results}
                with self.assertRaisesRegex(ValueError, "'results' must be a JSON array"):
                    _linkding_listing_body(body)

    def test_rejects_a_non_object_body(self):
        with self.assertRaisesRegex(ValueError, "listing body must be a JSON object"):
            _linkding_listing_body([])

    def test_rejects_missing_listing_fields(self):
        for field in ("count", "next", "previous", "results"):
            with self.subTest(field=field):
                body = {"count": 0, "next": None, "previous": None, "results": []}
                del body[field]
                with self.assertRaisesRegex(ValueError, f"listing is missing required field '{field}'"):
                    _linkding_listing_body(body)

    def test_rejects_a_non_object_result(self):
        body = {"count": 2, "next": None, "previous": None, "results": [
            {"id": 9, "url": "https://patchtrial.invalid"}, None,
        ]}
        with self.assertRaisesRegex(ValueError, "'results' item 1 must be a JSON object"):
            _linkding_listing_body(body)

    def test_rejects_missing_result_fields(self):
        for field in ("id", "url"):
            with self.subTest(field=field):
                item = {"id": 9, "url": "https://patchtrial.invalid"}
                del item[field]
                body = {"count": 1, "next": None, "previous": None, "results": [item]}
                message = f"'results' item 0 is missing required field '{field}'"
                with self.assertRaisesRegex(ValueError, message):
                    _linkding_listing_body(body)

    def test_projects_an_empty_listing(self):
        body = {"count": 0, "next": None, "previous": None, "results": []}
        self.assertEqual(_linkding_listing_body(body), {
            "count": 0, "next": None, "previous": None, "rows": [],
        })

    def test_projects_a_populated_listing(self):
        next_page = "http://testserver/api/bookmarks/?limit=2&offset=4"
        previous_page = "http://testserver/api/bookmarks/?limit=2"
        url = "https://patchtrial.invalid"
        body = {"count": 6, "next": next_page, "previous": previous_page, "results": [
            {"id": 9, "url": url, "title": "Bookmark", "description": "Ordinary app field"},
            {"id": 3, "url": url + "/", "title": "Bookmark with a trailing slash"},
        ]}
        self.assertEqual(_linkding_listing_body(body), {
            "count": 6, "next": next_page, "previous": previous_page,
            "rows": [{"id": 9, "url": url}, {"id": 3, "url": url + "/"}],
        })
