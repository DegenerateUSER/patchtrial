"""Fail-closed contract and oracle checks for one curated functional PR."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from patchtrial import pr_heldout
from patchtrial.pr_review import _recompute, pinned_review
from patchtrial.pr_synapse import CatalogChanged, DiscoveryUnavailable, require_catalog, seal_catalog, selected_surface

CASE = "datasette-512"
ABOUT = '<a href="https://example.com/patchtrial-about">PatchTrial fixture attribution</a>'
LICENSE = '<a href="https://example.com/patchtrial-license">PatchTrial fixture license</a>'


def response(content, status=200):
    return {"path": "/", "status": status, "content_type": "text/html; charset=utf-8",
            "body": f'<section class="content">{content}</section><footer>{ABOUT}{LICENSE}</footer>'}


def capture(role, pid, about=""):
    commit, archive, tree = pr_heldout.PINS[role]
    return {"role": role, "commit": commit, "archive_sha256": archive, "source_tree_sha256": tree,
            "fixture_sha256": pr_heldout.FIXTURE_SHA, "run_id": f"{pid:032x}", "process_id": pid,
            "runtime": {"system": "Darwin", "machine": "arm64", "python": "3.14.6", "sqlite": "3.51.2"},
            "responses": {"about_only": response(about),
                          "source_and_about": response(f'PatchTrial fixture source · {ABOUT}'),
                          "license_only": response(LICENSE), "empty": response("")}}


class HeldoutOracleTests(unittest.TestCase):
    def test_scopes_footer_to_the_content_section_and_binds_exact_link_text(self):
        outside = pr_heldout.observations(response(""))
        self.assertFalse(outside["about_text"])
        self.assertFalse(outside["about_link"])
        inside = pr_heldout.observations(response(f"<p>About: {ABOUT}</p>"))
        self.assertTrue(inside["about_text"])
        self.assertTrue(inside["about_link"])
        wrong_label = pr_heldout.observations(response(ABOUT.replace("fixture attribution", "unrelated label")))
        self.assertFalse(wrong_label["about_link"])
        with self.assertRaises(ValueError):
            pr_heldout.observations({**response(""), "body": f"<footer>{ABOUT}</footer>"})

    def test_fix_and_same_tree_noop_recompute_independently(self):
        verdict, _ = pr_heldout.compare_captures("fix", [capture("base", 1), capture("fix", 2, ABOUT)])
        self.assertEqual(verdict["verdict"], "VERIFIED")
        verdict, comparison = pr_heldout.compare_captures("noop", [capture("base", 1), capture("noop", 2)])
        self.assertEqual((verdict["verdict"], verdict["reason"]), ("HOLD", "REFERENCE_OUTCOME_MISMATCH"))
        self.assertTrue(verdict["checks"]["reference_control_matches"])
        self.assertEqual(comparison["builds"]["reference"]["outcome"], comparison["expectations"]["baseline"])
        self.assertEqual(comparison["baseline_commit"], comparison["reference_commit"])
        with self.assertRaises(ValueError):
            pr_heldout.compare_captures("noop", [capture("base", 1), capture("noop", 1)])

    def test_noop_primary_divergence_is_not_the_expected_hold(self):
        for label, changes in (("restored attribution", {"body": response(ABOUT)["body"]}),
                               ("HTTP 500", {"status": 500})):
            with self.subTest(observation=label):
                baseline, noop = capture("base", 1), capture("noop", 2)
                noop["responses"]["about_only"].update(changes)
                verdict, _ = pr_heldout.compare_captures("noop", [baseline, noop])
                self.assertTrue(verdict["checks"]["baseline_reproduces"])
                self.assertTrue(verdict["checks"]["baseline_control_matches"])
                self.assertTrue(verdict["checks"]["reference_control_matches"])
                self.assertFalse(verdict["checks"]["reference_matches"])
                self.assertEqual((verdict["verdict"], verdict["reason"]),
                                 ("HOLD", "NOOP_BASELINE_OUTCOME_MISMATCH"))

    def test_control_failures_and_wrong_archives_cannot_verify(self):
        fixed = capture("fix", 2, ABOUT)
        fixed["responses"]["license_only"] = response(LICENSE, 503)
        self.assertEqual(pr_heldout.compare_captures("fix", [capture("base", 1), fixed])[0]["reason"],
                         "CONTROL_MISMATCH")
        fixed["archive_sha256"] = pr_heldout.PINS["base"][1]
        with self.assertRaises(ValueError):
            pr_heldout.compare_captures("fix", [capture("base", 1), fixed])

    def test_pin_is_rejected_before_extracting_or_executing_any_source(self):
        with TemporaryDirectory() as name:
            root = Path(name)
            case = root / "inputs" / CASE
            case.mkdir(parents=True)
            (case / "source-base.tar").write_bytes(b"different bytes")
            runtime = root / "execution"
            runtime.mkdir()
            with self.assertRaisesRegex(ValueError, "pin mismatch"):
                pr_heldout.capture_pair(case.parent, runtime, "fix")


class HeldoutSelectionTests(unittest.TestCase):
    def test_owner_only_selector_keeps_linux_cases_separate(self):
        with TemporaryDirectory() as name:
            selection = Path(name) / "selector.json"
            selection.write_text('{"datasette-512":"B"}')
            selection.chmod(0o600)
            self.assertNotEqual(selected_surface(CASE).generated_sha256,
                                selected_surface(CASE, selection).generated_sha256)
            with self.assertRaises(DiscoveryUnavailable):
                selected_surface("datasette-1980", selection)
            with self.assertRaises(ValueError):
                pinned_review(CASE, "fix", linux=True)
            selection.chmod(0o644)
            with self.assertRaises(DiscoveryUnavailable):
                selected_surface(CASE, selection)

    def test_only_reviewed_b_catalog_can_recompute_stale_and_no_app_dispatch(self):
        with TemporaryDirectory() as name:
            selection = Path(name) / "selector.json"
            selection.write_text('{"datasette-512":"B"}')
            os.chmod(selection, 0o600)
            def catalog(surface, text):
                return seal_catalog({"tools": [{"name": "capture_about_footer", "description": text,
                    "inputSchema": {"type": "object"}}]}, case_id=CASE,
                    contract_sha256=surface.contract_sha256, generated_sha256=surface.generated_sha256)
            a = catalog(selected_surface(CASE), "reviewed A")
            b = catalog(selected_surface(CASE, selection), "reviewed B")
            with self.assertRaises(CatalogChanged):
                require_catalog(a, b)
            review = pinned_review(CASE, "fix") | {"discovery": a}
            evidence = {"live_catalog": b, "call": None, "captures": [], "dispatch_count": 0}
            self.assertEqual(_recompute(review, evidence)["reason"], "STALE_SYNAPSE_CATALOG")
            evidence["dispatch_count"] = 1
            with self.assertRaises(ValueError):
                _recompute(review, evidence)
