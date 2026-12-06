"""Regression boundary for the common normal PR-review runner."""
import asyncio
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from patchtrial.pr_review import PRReviewRunner, review_digest
from patchtrial.pr_synapse import CatalogChanged, seal_catalog


CASE = "datasette-1980"


class LinuxReceiptBindingTests(unittest.TestCase):
    def test_linux_scope_binds_runtime_and_both_reviewed_catalog_revisions(self):
        from patchtrial.pr_review import LINUX_RUN_SCHEMA, LINUX_SCOPE, pinned_review, receipt_format, validate_review
        from patchtrial.pr_synapse import REVISION_B

        case = "datasette-1980"
        surface = REVISION_B[case]
        catalog = seal_catalog({"tools": [{"name": "capture_sort_menu", "inputSchema": {"type": "object"}}]},
                               case_id=case, contract_sha256=surface.contract_sha256,
                               generated_sha256=surface.generated_sha256)
        review = {**pinned_review(case, "fix", linux=True), "discovery": catalog}
        self.assertEqual(receipt_format(review), (LINUX_RUN_SCHEMA, LINUX_SCOPE))
        self.assertEqual(review["worker"]["image_id"],
                         "sha256:9248f36f538896fdeb2f2ef68595b9a98439737e6d6f526f902ea1c8fe582d49")
        self.assertEqual(review["worker"]["vendor_tree_sha256"],
                         "3cffdb2ef6d50b9724d9f6ec6a5b4146f92781062cc5961e3da3f89543ca66c8")
        validate_review(review)
        modified = deepcopy(review)
        modified["worker"]["image_id"] = "sha256:" + "a" * 64
        with self.assertRaises(ValueError):
            validate_review(modified)
        changed_vendor = deepcopy(review)
        changed_vendor["worker"]["vendor_tree_sha256"] = "a" * 64
        with self.assertRaises(ValueError):
            validate_review(changed_vendor)
        with self.assertRaises(ValueError):
            validate_review({**pinned_review(case, "fix"), "discovery": catalog})


class PRReviewGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_kanboard_stale_approval_blocks_all_php_work(self):
        from patchtrial.pr_synapse import SURFACES

        case = "kanboard-5376"
        self.assertIn(case, SURFACES, "Kanboard must use the normal pinned Synapse review surface")
        surface = SURFACES[case]
        identity = {"case_id": case, "contract_sha256": surface.contract_sha256,
                    "generated_sha256": surface.generated_sha256}
        def catalog(description):
            return seal_catalog({"tools": [{"name": "move_task_and_capture_estimate", "description": description,
                                          "inputSchema": {"type": "object"}}]}, **identity)
        old, live = catalog("before"), catalog("after")
        with TemporaryDirectory() as folder:
            root = Path(folder)
            runner = PRReviewRunner(cli=None, inputs=root, scratch=root)
            with patch.object(runner.synapse, "review", return_value=old):
                review = await runner.review(case, "noop")
            with (patch("patchtrial.pr_kanboard.capture_pair") as php,
                  patch.object(runner.synapse, "invoke", side_effect=CatalogChanged(live))):
                result = await runner.run(review, review_digest(review))
            php.assert_not_called()
        self.assertEqual(result["reason"], "STALE_SYNAPSE_CATALOG")
        self.assertEqual(result["evidence"]["dispatch_count"], 0)
        self.assertIsNone(result["evidence"]["call"])

    async def test_stale_approved_catalog_never_dispatches_the_app(self):
        from patchtrial.pr_synapse import SURFACES
        surface = SURFACES[CASE]
        identity = dict(case_id=CASE, contract_sha256=surface.contract_sha256,
                        generated_sha256=surface.generated_sha256)
        raw = {"tools": [{"name": "capture_sort_menu", "description": "formerly listed",
                          "inputSchema": {"type": "object"}}]}
        old = seal_catalog(raw, **identity)
        changed = deepcopy(raw)
        changed["tools"][0]["description"] = "now listed"
        live = seal_catalog(changed, **identity)
        with TemporaryDirectory() as folder:
            root = Path(folder)
            runner = PRReviewRunner(cli=None, inputs=root, scratch=root)
            with patch.object(runner.synapse, "review", return_value=old):
                review = await runner.review(CASE, "fix")
            dispatch = Mock(side_effect=AssertionError("app must not run"))
            with (patch("patchtrial.pr_datasette.capture_pair", dispatch),
                  patch.object(runner.synapse, "invoke", side_effect=CatalogChanged(live))):
                result = await runner.run(review, review_digest(review))
            dispatch.assert_not_called()
        self.assertEqual(result["status"], "HOLD")
        self.assertEqual(result["reason"], "STALE_SYNAPSE_CATALOG")
        self.assertEqual(result["evidence"]["dispatch_count"], 0)
        self.assertEqual(result["evidence"]["live_catalog"], live)
