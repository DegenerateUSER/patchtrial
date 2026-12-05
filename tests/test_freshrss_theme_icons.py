"""Contract for the fixed FreshRSS #9564 icon replay."""
from copy import deepcopy
from hashlib import sha256
from importlib import import_module
from importlib.util import find_spec
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from patchtrial.benchmark_verdict import evaluate

MODULE = "benchmarks.freshrss_theme_icons"
GENERIC = "../themes/icons/link.svg"
NORD = "../themes/Nord/icons/link.svg"
NORD_SHA = "b2c746d0a8b5797cf42c753a0eb7ae1d5e909ceef814d56e74532979b7073fd1"
INCLUDES = ["probe.php", "constants.php", "lib/lib_rss.php", "lib/Minz/Model.php",
            "lib/Minz/Configuration.php", "app/Models/FilterActionsTrait.php", "app/Models/UserConfiguration.php",
            "app/Models/Context.php", "lib/Minz/Helper.php", "lib/Minz/Url.php", "app/Models/Themes.php", "user.php"]


def image(src):
    return f'<img class="icon" src="{src}" loading="lazy" alt="↗️" />'


def pair(reference=NORD):
    # Synthetic samples of the known direct-output shape, not runtime receipts.
    return {
        "baseline": {"nord-cold": image(GENERIC), "nord-preloaded": image(NORD)},
        "reference": {"nord-cold": image(reference), "nord-preloaded": image(NORD)},
    }


def fixture_call():
    """Synthetic receipt for parser tests only; live evidence comes from Synapse."""
    cli = {}
    for mode, html in pair()["reference"].items():
        packet = {"html": html, "mode": mode, "preloaded_theme": "Nord" if mode == "nord-preloaded" else None,
                  "configuration": {"theme": "Nord", "icons_as_emojis": False}, "included_php": INCLUDES}
        raw = json.dumps(packet, ensure_ascii=True) + "\n"
        cli[mode] = {"stdout": raw, "stdout_sha256": sha256(raw.encode("ascii")).hexdigest(),
                     "exit_code": 0, "stderr": ""}
    files = {"probe.php": "a" * 64}
    body = {"transport": "stock-link-icon-cli", "cli": cli, "before": files, "after": files.copy()}
    call = {"step": "icon-reference", "tool": "run_benchmark_step", "bridge_http": 200,
            "app": {"method": "POST", "path": "/fixture/freshrss-9564/link-icon", "status": 200, "body": body}}
    return call, files


class FreshRSSThemeIconContract(unittest.TestCase):
    def setUp(self):
        if find_spec(MODULE) is None:
            self.fail("The fixed FreshRSS theme-icon replay is missing")
        self.case = import_module(MODULE)

    def test_layout_free_outcome_changes_and_preload_stays_nord(self):
        packet = self.case.comparison(pair())
        self.assertEqual(evaluate(packet)["verdict"], "VERIFIED")
        builds = packet["builds"]
        self.assertEqual(builds["baseline"]["outcome"]["src"], GENERIC)
        self.assertEqual(builds["reference"]["outcome"], {"src": NORD, "asset_sha256": NORD_SHA})
        self.assertEqual(builds["baseline"]["control"], builds["reference"]["control"])
        self.assertEqual(builds["reference"]["control"], builds["reference"]["outcome"])

    def test_a_wrong_reference_is_rejected_without_rewriting_the_observation(self):
        packet = self.case.comparison(pair(reference=GENERIC))
        self.assertEqual(packet["builds"]["reference"]["outcome"]["src"], GENERIC)
        self.assertEqual(evaluate(packet)["reason"], "REFERENCE_OUTCOME_MISMATCH")

    def test_only_one_stock_image_with_a_pinned_asset_is_accepted(self):
        for html in (image(NORD) + image(NORD), "<!--unexpected-->" + image(NORD),
                     image("https://example.invalid/link.svg"), image(NORD).replace('class="icon"', 'class="other"'),
                     image(NORD).replace('loading="lazy"', 'width="1"')):
            with self.subTest(html=html), self.assertRaisesRegex(ValueError, "stock icon"):
                self.case.observe(html)

    def test_unpinned_source_is_rejected_before_any_stage_is_created(self):
        stage = self.case.stage_sources
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            shared = root / "source-review-1/shared"
            shared.mkdir(parents=True)
            (shared / "constants.php").write_bytes(b"?" * 3739)
            target = root / "staged"
            with self.assertRaisesRegex(ValueError, "Pinned FreshRSS input differs"):
                stage(root, target, "baseline")
            self.assertFalse(target.exists())

    def test_symlinked_parent_cannot_supply_the_reviewed_source(self):
        stage = self.case.stage_sources
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            other = root / "other"
            other.mkdir()
            (other / "constants.php").write_bytes(b"?" * 3739)
            review = root / "source-review-1"
            review.mkdir()
            (review / "shared").symlink_to(other, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "Unexpected FreshRSS input path"):
                stage(root, root / "staged", "baseline")

    def test_bridge_success_does_not_mask_a_wrong_php_receipt(self):
        consume = self.case.capture_record
        original, files = fixture_call()
        _, rendered = consume(original, "reference", files)
        self.assertEqual(rendered, pair()["reference"])
        for key, bad in (("exit_code", 1), ("exit_code", False), ("stderr", "notice"), ("stdout_sha256", "")):
            with self.subTest(key=key, bad=bad):
                call = deepcopy(original)
                call["app"]["body"]["cli"]["nord-cold"][key] = bad
                with self.assertRaisesRegex(ValueError, "PHP observation"):
                    consume(call, "reference", files)

    def test_stale_sources_and_unexpected_includes_are_not_evidence(self):
        consume = self.case.capture_record
        call, files = fixture_call()
        change = deepcopy(call)
        change["app"]["body"]["after"]["probe.php"] = "b" * 64
        with self.assertRaisesRegex(ValueError, "staged inputs"):
            consume(change, "reference", files)
        cli = call["app"]["body"]["cli"]["nord-preloaded"]
        packet = json.loads(cli["stdout"])
        packet["included_php"].append("unexpected.php")
        cli["stdout"] = json.dumps(packet) + "\n"
        cli["stdout_sha256"] = sha256(cli["stdout"].encode("ascii")).hexdigest()
        with self.assertRaisesRegex(ValueError, "fixture or include inventory"):
            consume(call, "reference", files)
