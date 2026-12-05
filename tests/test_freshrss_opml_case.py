"""Evidence and outcome contracts for the FreshRSS numeric OPML import."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from patchtrial.benchmark_verdict import evaluate


def state(*groups):
    files = {"42": "42.xml", "90": "90.xml", "News": "news.xml"}
    return {
        "integrity": "ok",
        "categories": sorted([*groups, "Uncategorized"]),
        "feeds": [[group, "https://example.test/" + files[group]] for group in groups],
        "entries": 0,
    }


class FreshRSSOPMLContractTests(unittest.TestCase):
    def test_numeric_groups_and_feed_assignments_must_be_restored(self):
        from benchmarks.freshrss_opml import comparison

        baseline, reference = state("News"), state("42", "90", "News")
        self.assertEqual(evaluate(comparison("a" * 64, state(), baseline, reference))["verdict"], "VERIFIED")
        reference["feeds"][0][0] = "Uncategorized"
        self.assertEqual(evaluate(comparison("a" * 64, state(), baseline, reference))["reason"],
                         "REFERENCE_OUTCOME_MISMATCH")

    def test_healthy_news_control_and_baseline_failure_are_required(self):
        from benchmarks.freshrss_opml import comparison

        baseline, reference = state("News"), state("42", "90", "News")
        self.assertEqual(evaluate(comparison("a" * 64, state(), reference, reference))["reason"],
                         "EXPECTED_FAILURE_NOT_REPRODUCED")
        reference["feeds"].pop()
        self.assertEqual(evaluate(comparison("a" * 64, state(), baseline, reference))["reason"],
                         "CONTROL_MISMATCH")

    def test_seed_must_have_only_the_default_category_and_no_feeds_or_entries(self):
        from benchmarks.freshrss_opml import comparison

        with self.assertRaisesRegex(ValueError, "Unexpected FreshRSS seed"):
            comparison("a" * 64, state("News"), state("News"), state("42", "90", "News"))

    def test_changed_archive_fails_without_extraction(self):
        from benchmarks import freshrss_opml

        with TemporaryDirectory() as folder:
            folder = Path(folder)
            archive = folder / "base.tar"
            archive.write_bytes(b"not the reviewed archive")
            dest = folder / "tree"
            with self.assertRaisesRegex(ValueError, "archive differs"):
                freshrss_opml.extract_archive(archive, dest, "baseline")
            self.assertFalse(dest.exists())

    def test_capture_preserves_cli_stdout_and_uses_independent_sql_readback(self):
        from benchmarks import freshrss_opml

        db_states = {b"seed": state(), b"baseline": state("News"),
                     b"reference": state("42", "90", "News")}
        cli_stdout = b'FreshRSS stdout with original line endings\r\n'

        def extract(_, dest, role):
            (dest / "data").mkdir(parents=True)
            return freshrss_opml.ARCHIVES[role]

        def run_local(command, *, env, stdout, stderr, **_):
            if command[0] == "/usr/bin/sqlite3":
                raw = json.dumps(db_states[Path(command[-1]).read_bytes()]).encode()
            else:
                entry = next(Path(arg) for arg in command if arg.endswith(".php"))
                db = Path(env["DATA_PATH"]) / "users/fixture/db.sqlite"
                if entry.name == "do-install.php":
                    stderr.write("FreshRSS install…\n".encode())
                if entry.name == "create-user.php":
                    db.parent.mkdir(parents=True)
                    db.write_bytes(b"seed")
                if entry.name == "import-for-user.php":
                    db.write_bytes(entry.parents[1].name.encode())
                raw = cli_stdout
            stdout.write(raw)
            return subprocess.CompletedProcess(command, 0)

        async def capture(steps, _):
            return [{"step": step, "tool": "run_benchmark_step", "bridge_http": 200,
                     "app": json.loads(operation().encode())} for step, operation in steps.items()]

        with (TemporaryDirectory() as folder,
              patch.object(freshrss_opml, "extract_archive", side_effect=extract),
              patch.object(subprocess, "run", side_effect=run_local),
              patch("patchtrial.synapse_capture.capture_steps", side_effect=capture)):
            evidence = freshrss_opml.replay(Path(folder), Path(sys.executable), Path(folder))

        self.assertEqual(evidence["verdict"]["verdict"], "VERIFIED")
        self.assertEqual(evidence["schema"], "patchtrial-freshrss-opml-cli-capture/v1")
        for role, db_key in (("baseline", b"baseline"), ("reference", b"reference")):
            observed = evidence["captures"][role]
            self.assertEqual(observed["calls"], [{
                "step": "import-opml", "tool": "run_benchmark_step", "bridge_http": 200,
                "cli": {"transport": "local-php-cli", "exit_code": 0,
                        "stdout": cli_stdout.decode(), "stdout_sha256": sha256(cli_stdout).hexdigest()},
            }])
            self.assertEqual(observed["before_sql"]["state"], state())
            self.assertEqual(observed["after_sql"]["state"], db_states[db_key])
