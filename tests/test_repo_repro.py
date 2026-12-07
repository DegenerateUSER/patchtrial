"""Typed public-functional reproduction: controls, frozen data and source-only edits."""
import io
import json
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory
import unittest

from patchtrial.synapse_capture import TOOL

FILES = {"src/minilib/math.py": b"def double(value):\n    return value + 2\n",
         "README.md": b"## Development\nUse Python and run the tests.",
         "pyproject.toml": b"[project]\nname = 'minilib'\n",
         ".github/workflows/test.yml": b"name: Tests\n",
         "tests/test_math.py": b"def test_double():\n    assert double(2) == 4\n"}
EDITABLE = ("src/minilib/math.py",)
PLAN = {"kind": "python-json-call/v1", "operation": {"module": "minilib.math", "symbol": "double", "method": ""},
        "checks": [{"id": "reported", "input": {"args": [3], "kwargs": {}}, "expected": 6, "reported": 5},
                   {"id": "control", "input": {"args": [2], "kwargs": {}}, "expected": 4}],
        "rationale": "Preserve the existing two-value check while testing multiplication."}


def trace(left=5, right=4, *, infrastructure=False):
    recorded = []
    for ident, value in (("reported", left), ("control", right)):
        failed = infrastructure and ident == "reported"
        recorded.append({"step": ident, "tool": TOOL, "bridge_http": 200, "app": {
            "method": "GET", "path": f"/python-checks/{ident}", "status": 500 if failed else 200,
            "body": {"status": "INFRASTRUCTURE_ERROR", "reason": "Missing staged Python dependency: minilib_dep."}
            if failed else {"status": "RETURNED", "value": value}}})
    return recorded


def tar_bytes(files):
    dest = io.BytesIO()
    with tarfile.open(fileobj=dest, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        for path, value in files.items():
            info = tarfile.TarInfo(path)
            info.size = len(value)
            archive.addfile(info, io.BytesIO(value))
    return dest.getvalue()


class PlanTests(unittest.TestCase):
    def test_runtime_config_demands_exact_pins_and_absolute_archives(self):
        from patchtrial.repo_repro import Runtime

        with TemporaryDirectory() as directory:
            path = Path(directory) / "runtime.json"
            good = {"repository": "example/minilib", "issue_number": 42, "commit": "1" * 40,
                    "tree": "2" * 40, "archive": str(path.with_name("source.tar")),
                    "archive_sha256": "3" * 64, "import_root": "src", "editable_paths": list(EDITABLE)}
            path.write_text(json.dumps(good), encoding="utf-8")
            self.assertEqual(Runtime.from_file(path).editable_paths, EDITABLE)
            for invalid in ({"archive": "source.tar"}, {"dependency_archive": str(path)}, {"issue_number": True},
                            {"commit": "1" * 39}, {"extra": "unexpected"}, {"editable_paths": ["tests/test_math.py"]}):
                with self.subTest(invalid=invalid):
                    path.write_text(json.dumps(good | invalid), encoding="utf-8")
                    with self.assertRaises(ValueError):
                        Runtime.from_file(path)

    def test_plan_requires_typed_operation_and_exact_reported_mismatch(self):
        from patchtrial.repo_repro import validate_plan
        frozen = validate_plan(PLAN, FILES, "src")
        self.assertEqual(frozen["checks"], PLAN["checks"])
        for change in (PLAN | {"command": "unwanted"}, PLAN | {"operation": {"module": "os", "symbol": "system", "method": ""}},
                       PLAN | {"checks": [PLAN["checks"][0] | {"reported": 6}, PLAN["checks"][1]]},
                       PLAN | {"checks": [PLAN["checks"][0], PLAN["checks"][1] | {"input": PLAN["checks"][0]["input"]}]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate_plan(change, FILES, "src")

    def test_only_intended_baseline_failure_with_healthy_control_unlocks(self):
        from patchtrial.repo_repro import check_trace
        for evidence, baseline, okay, status in (
            (trace(), True, True, "ASSERTION_MISMATCH"), (trace(6), True, False, "PASS"),
            (trace(0), True, False, "ASSERTION_MISMATCH"), (trace(right=7), True, False, "ASSERTION_MISMATCH"),
            (trace(infrastructure=True), True, False, "INFRASTRUCTURE_ERROR"), (trace(6), False, True, "PASS"),
            (trace(), False, False, "ASSERTION_MISMATCH")):
            with self.subTest(evidence=evidence, baseline=baseline):
                result = check_trace(PLAN, evidence, baseline=baseline)
                self.assertIs(result["qualified"], okay)
                self.assertEqual(result["checks"][0]["status"], status)
        with self.assertRaises(ValueError):
            check_trace(PLAN, trace()[::-1], baseline=True)

    def test_candidate_scope_is_existing_reviewed_source_and_no_semantic_noop(self):
        from patchtrial.repo_repro import review_candidate
        good = {"files": [{"path": EDITABLE[0], "content": "def double(value):\n    return value * 2\n"}], "reason": "Multiply by two."}
        changes, review = review_candidate(FILES, EDITABLE, good)
        self.assertNotEqual(changes[EDITABLE[0]], FILES[EDITABLE[0]])
        self.assertIn("+    return value * 2", review["files"][0]["diff"])
        self.assertNotIn("tests/test_math.py", changes)
        for target, content in (("tests/test_math.py", "def test_x():\n    pass\n"),
                                (EDITABLE[0], "# no functional change\ndef double(value):\n    return value + 2\n"),
                                (EDITABLE[0], "import subprocess\ndef double(value):\n    return value * 2\n")):
            bad = {"files": [{"path": target, "content": content}], "reason": "Reject."}
            with self.subTest(target=target, content=content), self.assertRaises(ValueError):
                review_candidate(FILES, EDITABLE, bad)

    def test_context_has_all_available_categories_and_freezes_real_bytes(self):
        from patchtrial.repo_repro import context_files
        original = context_files(FILES, EDITABLE, {"title": "Double returns wrong value", "description": "double(3) returns 5."})
        self.assertEqual({x["kind"] for x in original}, {"docs", "manifest", "ci", "test", "source"})
        note = next(x for x in original if x["path"] == "README.md")
        self.assertIn("Use Python", note["text"])
        self.assertEqual(len(note["sha256"]), 64)

    def test_functional_planning_omits_security_regressions_from_context(self):
        from patchtrial.repo_repro import context_files

        source = FILES | {
            "tests/test_dos_prevention.py": b"# Double returns wrong value. Confidential fixture marker.",
            ".github/workflows/codeql-analysis.yml": b"name: Code scanning",
            "tests/test_also_math.py": b"# Regression for a published vulnerability.",
        }
        issue = {"title": "Double returns wrong value", "description": "double(3) returns 5."}
        paths = {item["path"] for item in context_files(source, EDITABLE, issue)}
        self.assertIn("tests/test_math.py", paths)
        self.assertIn(".github/workflows/test.yml", paths)
        self.assertEqual(paths & (set(source) - set(FILES)), set())

    def test_git_snapshot_checks_exact_tree_and_rejects_bad_paths(self):
        from patchtrial.repo_repro import unpack_archive, git_tree
        original = tar_bytes(FILES)
        files, modes = unpack_archive(original)
        self.assertEqual(files, FILES)
        tree = git_tree(files, modes)
        self.assertEqual(len(tree), 40)
        overwritten = FILES | {EDITABLE[0]: b"a different byte sequence"}
        self.assertNotEqual(git_tree(overwritten, modes), tree)
        for paths in ({"../danger.py": b"no"}, {"A.py": b"one", "a.py": b"two"}, {"pkg/.git/config": b"no"},
                      {"pkg": b"file", "pkg/mod.py": b"not a child directory"}):
            with self.subTest(paths=paths), self.assertRaises(ValueError):
                unpack_archive(tar_bytes(paths))


class ModelTests(unittest.IsolatedAsyncioTestCase):
    async def test_model_gets_actual_context_as_untrusted_data_and_a_strict_schema(self):
        from unittest.mock import AsyncMock, patch
        from patchtrial.repo_repro import context_files, model_plan
        issue = {"title": "Double fails", "description": "double(3) gives 5; expected 6."}
        docs = context_files(FILES, EDITABLE, issue)
        wire = PLAN | {"checks": [{"id": row["id"], "input_json": json.dumps(row["input"]),
                                  "expected_json": json.dumps(row["expected"]),
                                  "reported_json": json.dumps(row["reported"]) if "reported" in row else ""}
                                 for row in PLAN["checks"]]}
        with patch("patchtrial.self_host_model._request_codex", new=AsyncMock(return_value=json.dumps(wire))) as request:
            result, evidence = await model_plan("codex", issue, docs, FILES, "src")
        self.assertEqual(result, PLAN)
        awaited = request.await_args
        assert awaited is not None
        (prompt, schema), kwargs = awaited
        self.assertIn("double(3) gives 5", prompt)
        self.assertIn("Use Python and run the tests.", prompt)
        self.assertIn("data", kwargs["policy"])
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(evidence["provider"], "codex")
        self.assertEqual(len(evidence["response_sha256"]), 64)
