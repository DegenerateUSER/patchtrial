import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from copy import deepcopy
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from patchtrial.pr_synapse import CatalogError, seal_catalog, require_catalog, ReviewedSynapse
from patchtrial.synapse_capture import AppResponse, _observe_steps


class ReplayGateTests(unittest.TestCase):
    def test_callback_cannot_dispatch_until_approval_and_is_single_use(self):
        ready = Event()
        calls = []

        def fixture():
            calls.append(True)
            return AppResponse("GET", "/fixture", 200, {})

        with _observe_steps({"replay": fixture}, authorize=ready.is_set) as (url, observations, _):
            request = Request(url + "/steps/replay", method="POST")
            with self.assertRaises(HTTPError) as denied:
                urlopen(request, timeout=2)
            self.assertEqual(denied.exception.code, 409)
            denied.exception.close()
            self.assertEqual((calls, observations), ([], []))
            ready.set()
            with urlopen(request, timeout=2) as response:
                self.assertEqual(response.status, 200)
            with self.assertRaises(HTTPError) as duplicate:
                urlopen(request, timeout=2)
            self.assertEqual(duplicate.exception.code, 409)
            duplicate.exception.close()
        self.assertEqual(calls, [True])


class OwnerCatalogRevisionTests(unittest.TestCase):
    def test_selector_rotates_only_the_reviewed_description_artifacts(self):
        from patchtrial.pr_synapse import SURFACES, selected_surface

        with TemporaryDirectory() as folder:
            selector = Path(folder) / "selection.json"
            selector.write_text('{"datasette-1980":"B","kanboard-5376":"A"}')
            selector.chmod(0o600)
            a = SURFACES["datasette-1980"]
            b = selected_surface("datasette-1980", selector)
            self.assertNotEqual((a.contract_sha256, a.generated_sha256),
                                (b.contract_sha256, b.generated_sha256))
            self.assertEqual((a.selector, a.path, a.arguments, a.server_name),
                             (b.selector, b.path, b.arguments, b.server_name))
            self.assertEqual(selected_surface("kanboard-5376", selector), SURFACES["kanboard-5376"])

    def test_selector_rejects_unvetted_and_public_selections(self):
        from patchtrial.pr_synapse import DiscoveryUnavailable, selected_surface

        with TemporaryDirectory() as folder:
            root = Path(folder)
            selector = root / "selection.json"
            selector.write_text('{"datasette-1980":"A","kanboard-5376":"arbitrary.py"}')
            selector.chmod(0o600)
            with self.assertRaises(DiscoveryUnavailable):
                selected_surface("datasette-1980", selector)
            selector.write_text('{"datasette-1980":"A","kanboard-5376":"A"}')
            selector.chmod(0o644)
            with self.assertRaises(DiscoveryUnavailable):
                selected_surface("datasette-1980", selector)
            link = root / "linked.json"
            selector.chmod(0o600)
            link.symlink_to(selector)
            with self.assertRaises(DiscoveryUnavailable):
                selected_surface("datasette-1980", link)


class CatalogApprovalTests(unittest.TestCase):
    def setUp(self):
        self.raw = {"tools": [{"name": "capture_sort_menu", "description": "Pinned fixture tool",
                              "inputSchema": {"type": "object", "properties": {"probe": {}}}}]}
        self.identity = dict(case_id="datasette-1980", contract_sha256="1" * 64, generated_sha256="2" * 64)

    def test_reviewed_catalog_can_be_run_verbatim(self):
        approved = seal_catalog(self.raw, **self.identity)
        self.assertEqual(approved["catalog"], self.raw)
        self.assertEqual(len(approved["catalog_sha256"]), 64)
        require_catalog(approved, seal_catalog(deepcopy(self.raw), **self.identity))

    def test_schema_change_with_same_tool_name_blocks_execution(self):
        approved = seal_catalog(self.raw, **self.identity)
        changed = deepcopy(self.raw)
        changed["tools"][0]["inputSchema"]["properties"]["probe"] = {"type": "integer"}
        with self.assertRaises(CatalogError):
            require_catalog(approved, seal_catalog(changed, **self.identity))

    def test_catalog_tamper_and_absence_are_not_approval(self):
        live = seal_catalog(self.raw, **self.identity)
        changed = deepcopy(live)
        changed["catalog"]["tools"][0]["description"] = "Other contract"
        for approved in (None, {}, changed):
            with self.subTest(approved=approved), self.assertRaises(CatalogError):
                require_catalog(approved, live)

    def test_generator_or_contract_swap_is_not_approval(self):
        approved = seal_catalog(self.raw, **self.identity)
        for field in ("contract_sha256", "generated_sha256"):
            live = seal_catalog(self.raw, **(self.identity | {field: "3" * 64}))
            with self.subTest(field=field), self.assertRaises(CatalogError):
                require_catalog(approved, live)

    def test_paginated_empty_or_unexpected_catalog_fails_closed(self):
        for raw in ({"tools": []}, self.raw | {"nextCursor": "more"},
                    {"tools": [{"name": "unexpected"}]}, {"tools": self.raw["tools"] * 2}):
            with self.subTest(raw=raw), self.assertRaises(CatalogError):
                seal_catalog(raw, **self.identity)


@unittest.skipUnless(os.environ.get("PATCHTRIAL_TEST_SYNAPSE_CLI"), "requires the reviewed vendor installation")
class LocalVendorTests(unittest.IsolatedAsyncioTestCase):
    async def test_review_and_invoke_use_fresh_official_lists_and_one_real_post(self):
        with TemporaryDirectory() as temp:
            synapse = ReviewedSynapse(Path(os.environ["PATCHTRIAL_TEST_SYNAPSE_CLI"]), Path(temp))
            review = await synapse.review("datasette-1980")
            self.assertEqual(review["catalog"]["tools"][0]["name"], "capture_sort_menu")
            hits = []

            def read():
                hits.append(True)
                return AppResponse("GET", "/qa/fixture", 200, {"marker": "local callback"})

            changes = deepcopy(review["catalog"])
            changes["tools"][0]["description"] = "Old surface"
            stale = seal_catalog(changes, **{key: review[key] for key in
                                  ("case_id", "contract_sha256", "generated_sha256")})
            with self.assertRaises(CatalogError):
                await synapse.invoke("datasette-1980", stale, read)
            self.assertFalse(hits)
            response = await synapse.invoke("datasette-1980", review, read)
            self.assertEqual(hits, [True])
            self.assertEqual(response["tool"], "capture_sort_menu")
            self.assertEqual(response["bridge_http"], 200)
            self.assertEqual(response["app"]["body"], {"marker": "local callback"})
