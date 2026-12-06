"""Local guard tests for the Linkding #1100 launcher; no network or trial runs."""
import importlib.util
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/linkding-1100/clean_replay.py"


def cli(*args):
    return subprocess.run([sys.executable, "-I", "-B", SCRIPT, *args], capture_output=True, text=True)


class CleanReplayTest(unittest.TestCase):
    def test_consent_is_required_before_creating_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            evidence = Path(temp) / "new-evidence"
            result = cli("--evidence", evidence)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("--accept-fixed-read-only", result.stderr)
            self.assertFalse(evidence.exists())

    def test_existing_evidence_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as temp:
            evidence = Path(temp) / "old-evidence"
            evidence.mkdir()
            existing = evidence / "fix-receipt.json"
            existing.write_bytes(b"existing test marker\n")
            result = cli("--accept-fixed-read-only", "--evidence", evidence)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Evidence path must be new", result.stderr)
            self.assertEqual(existing.read_bytes(), b"existing test marker\n")
            self.assertEqual(list(evidence.iterdir()), [existing])

    def test_changed_adapter_is_refused(self):
        self.assertTrue(SCRIPT.is_file(), "Clean-clone launcher has not been implemented")
        spec = importlib.util.spec_from_file_location("clean_replay", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "adapter"
            shutil.copytree(SCRIPT.parent, target)
            module.check_adapter(target)
            with (target / "fixture.json").open("ab") as stream:
                stream.write(b"\n")
            with self.assertRaisesRegex(ValueError, "fixture.json"):
                module.check_adapter(target)


if __name__ == "__main__":
    unittest.main()
