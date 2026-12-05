"""Functional oracle for the fixed JSON Feed conversion fixture."""
from hashlib import sha256
from importlib import import_module
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from patchtrial.benchmark_verdict import evaluate

FIXTURES = Path(__file__).resolve().parents[1] / "benchmarks" / "fixtures"
INSERTION = (b'<media:content url="https://example.test/clip.mp3" type="audio/mpeg" '
             b'length="4096"></media:content>\n\t\t\t')
AUDIO_DESCRIPTION = b'<description><![CDATA[<p>One audio clip.</p>]]></description>'


class FreshRSSJSONFeedContract(unittest.TestCase):
    def specimens(self):
        baseline = (FIXTURES / "freshrss-9510-oracle.xml").read_bytes()
        reference = baseline.replace(AUDIO_DESCRIPTION, INSERTION + AUDIO_DESCRIPTION, 1)
        seed = (FIXTURES / "freshrss-9510.json").read_bytes()
        return seed, baseline, reference

    def test_stock_rss_restores_the_exact_enclosure(self):
        try:
            adapter = import_module("benchmarks.freshrss_json_feed")
        except ModuleNotFoundError as exc:
            if exc.name != "benchmarks.freshrss_json_feed":
                raise
            self.fail("No JSON Feed capture adapter")
        seed, baseline, reference = self.specimens()
        verdict = evaluate(adapter.comparison(seed, baseline, baseline, reference))
        self.assertEqual((verdict["verdict"], verdict["reason"]),
                         ("VERIFIED", "REFERENCE_RESTORED_EXPECTED_OUTCOME"))

    def test_unchanged_rss_success_is_rejected(self):
        from benchmarks.freshrss_json_feed import comparison

        seed, baseline, _ = self.specimens()
        verdict = evaluate(comparison(seed, baseline, baseline, baseline))
        self.assertEqual((verdict["verdict"], verdict["reason"]), ("REJECTED", "REFERENCE_OUTCOME_MISMATCH"))

    def test_wrong_metadata_is_not_the_expected_attachment(self):
        from benchmarks.freshrss_json_feed import comparison

        seed, baseline, reference = self.specimens()
        changed = reference.replace(b'length="4096"', b'length="1"')
        self.assertEqual(evaluate(comparison(seed, baseline, baseline, changed))["verdict"], "REJECTED")

    def test_repeated_capture_may_only_ignore_channel_clock_variance(self):
        from benchmarks.freshrss_json_feed import comparison

        seed, baseline, reference = self.specimens()
        packet = comparison(seed, baseline, baseline, reference)
        self.assertEqual(comparison(seed, baseline, baseline, reference.replace(b"19:45:37", b"19:45:38")), packet)
        # The template calls date() and gmdate() separately, including at a second boundary.
        split_clock = reference.replace(b"19:45:37 GMT", b"19:45:38 GMT", 1)
        self.assertEqual(comparison(seed, baseline, baseline, split_clock), packet)
        reversed_clock = reference.replace(b"19:45:37 GMT", b"19:45:36 GMT", 1)
        with self.assertRaisesRegex(ValueError, "channel timestamps"):
            comparison(seed, baseline, baseline, reversed_clock)
        for old, new in ((b"Text note", b"Changed note"),
                         (b"20 Oct 2026 12:00:00", b"20 Oct 2026 12:01:00")):
            with self.subTest(field=old):
                change = reference.replace(old, new)
                self.assertEqual(evaluate(comparison(seed, baseline, baseline, change))["reason"], "CONTROL_MISMATCH")

    def test_invalid_or_incomplete_xml_cannot_return_a_verdict(self):
        from benchmarks.freshrss_json_feed import comparison

        seed, baseline, reference = self.specimens()
        with self.assertRaisesRegex(ValueError, "well-formed XML"):
            comparison(seed, baseline, baseline, reference[:-12])
        with self.assertRaisesRegex(ValueError, "fixture GUIDs"):
            comparison(seed, baseline, baseline, reference.replace(b"fixture-text-002", b"fixture-audio-001"))
        with self.assertRaisesRegex(ValueError, "oracle digest"):
            comparison(seed, baseline + b"\n", baseline, reference)

    def test_wrong_archive_and_interpreter_are_rejected_before_use(self):
        from benchmarks import freshrss_json_feed as adapter

        with TemporaryDirectory() as folder:
            path = Path(folder)
            fake = path / "fake"
            fake.write_bytes(b"not a pinned input")
            fake.chmod(0o700)
            with self.assertRaisesRegex(ValueError, "archive differs"):
                adapter._stage_archive(fake, path / "tree", "baseline")
            self.assertFalse((path / "tree").exists())
            with self.assertRaisesRegex(ValueError, "PHP executable differs"):
                adapter._validate_php(fake)

    def test_php_capture_drains_real_child_stdout_and_fails_on_stderr_or_oversize(self):
        from benchmarks import freshrss_json_feed as adapter

        with TemporaryDirectory() as folder:
            def run(code):
                return adapter._run_php([sys.executable, "-I", "-B", "-c", code], Path(folder), {}, b"seed")

            self.assertEqual(run("import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"), (0, b"seed"))
            with self.assertRaisesRegex(ValueError, "wrote stderr"):
                run("import sys; sys.stderr.write('ordinary converter error')")
            with self.assertRaisesRegex(ValueError, "output limit"):
                run("print('x' * 10000)")
            with self.assertRaisesRegex(ValueError, "exit 7"):
                run("raise SystemExit(7)")

    def test_stalled_cli_is_reaped_before_returning(self):
        from benchmarks import freshrss_json_feed as adapter

        launched = []
        popen = subprocess.Popen

        def launch(*args, **kwargs):
            child = popen(*args, **kwargs)
            launched.append(child)
            return child

        with (TemporaryDirectory() as folder,
              patch.object(adapter, "CLI_TIMEOUT", 0.25),
              patch.object(adapter.subprocess, "Popen", side_effect=launch)):
            with self.assertRaisesRegex(TimeoutError, "deadline"):
                adapter._run_php([sys.executable, "-I", "-B", "-c", "import time; time.sleep(8)"],
                                 Path(folder), {}, b"seed")
        self.assertEqual(len(launched), 1)
        self.assertIsNotNone(launched[0].returncode)

    def test_public_capture_keeps_real_cli_bytes_separate_from_bridge_status(self):
        from benchmarks import freshrss_json_feed as adapter

        seed, baseline, reference = self.specimens()
        outputs = {"baseline": baseline, "reference": reference}
        seen = []

        async def bridge(steps, _):
            return [{"step": step, "tool": "run_benchmark_step", "bridge_http": 200,
                     "app": json.loads(invoke().encode())} for step, invoke in steps.items()]

        def convert(command, work, env, raw):
            role = command[-1]
            seen.append(work)
            self.assertEqual(raw, seed)
            self.assertEqual(work.name, f"{role}-run")
            self.assertEqual(Path(env["DATA_PATH"]).parent, work)
            self.assertTrue(Path(env["DATA_PATH"]).is_dir())
            self.assertIn(f"SCRATCH={work}", command)
            self.assertIn(f"open_basedir={work}", command)
            return 0, outputs[role]

        with (TemporaryDirectory() as folder,
              patch.object(adapter, "_stage_archive", side_effect=lambda _, dest, role: (dest.mkdir(), role)[1]),
              patch.object(adapter, "_validate_php", return_value="pinned-php"),
              patch.object(adapter, "_run_php", side_effect=convert),
              patch("patchtrial.synapse_capture.capture_steps", side_effect=bridge)):
            evidence = adapter.replay(Path(folder), Path(sys.executable), Path(folder))
        self.assertEqual([path.name for path in seen], ["baseline-run", "reference-run"])
        self.assertEqual(evidence["verdict"]["verdict"], "VERIFIED")
        for role, raw in outputs.items():
            [call] = evidence["captures"][role]["calls"]
            self.assertEqual(call, {"step": f"convert-{role}", "tool": "run_benchmark_step", "bridge_http": 200,
                                    "cli": {"transport": "local-php-cli", "exit_code": 0,
                                            "stdout": raw.decode(), "stdout_sha256": sha256(raw).hexdigest()}})
