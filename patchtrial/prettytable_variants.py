"""Run the locked PrettyTable #465 functional suite against reviewed source."""
import ast
import asyncio
from dataclasses import dataclass
from difflib import unified_diff
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory

from . import nova_repair, self_host_model
from .patch_lab_provider import strict_json
from .sandbox import ROOT
from .synapse_capture import ARTIFACT_SHA256, AppResponse, capture_steps

SCENARIOS = ROOT / "benchmarks/fixtures/prettytable-465/scenarios.py"
BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,94}")


@dataclass(frozen=True)
class Runtime:
    repository: Path
    dependencies: Path
    python: Path
    scratch: Path

    @classmethod
    def configured(cls, scratch):
        values = [os.environ.get(name, "") for name in
                  ("PATCHTRIAL_PRETTYTABLE_GIT_DIR", "PATCHTRIAL_PRETTYTABLE_DEPS", "PATCHTRIAL_PRETTYTABLE_PYTHON")]
        repository, dependencies, python = (Path(value) for value in values)
        if (sys.platform != "darwin" or not all(value and Path(value).is_absolute() for value in values)
                or not repository.is_dir() or not dependencies.is_dir() or not python.is_file()):
            return None
        return cls(repository.resolve(), dependencies.resolve(), python.resolve(), scratch)


def git(config, *args, timeout=10):
    env = {"PATH": os.defpath, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
           "GIT_NO_REPLACE_OBJECTS": "1", "GIT_TERMINAL_PROMPT": "0"}
    try:
        return subprocess.check_output(["git", "-C", str(config.repository), *args],
                                       env=env, stderr=subprocess.DEVNULL, timeout=timeout)
    except subprocess.CalledProcessError as exc:
        raise ValueError("The selected commit or branch is unavailable in the enrolled repository.") from exc


def export_snapshot(config, commit, destination):
    destination.mkdir()
    data = git(config, "archive", "--format=tar", commit)
    with tarfile.open(fileobj=BytesIO(data), mode="r:") as archive:
        archive.extractall(destination, filter="data")


def read_branch(config, branch):
    if not BRANCH.fullmatch(branch) or ".." in branch:
        raise ValueError("Enter a branch name from the enrolled PrettyTable repository.")
    commit = git(config, "rev-parse", "--verify", f"refs/heads/{branch}^{{commit}}").decode().strip()
    git(config, "merge-base", "--is-ancestor", BASE_SHA, commit)
    paths = git(config, "diff", "--name-only", "-z", BASE_SHA, commit).decode().rstrip("\0").split("\0")
    if SOURCE not in paths or not set(paths) <= {SOURCE, "tests/test_prettytable.py"}:
        raise ValueError("For this replay, the branch must change the reviewed field-name setter.")
    return commit, git(config, "show", f"{commit}:{SOURCE}").decode("utf-8")

BASE_SHA = "266ff5d02f97354d08557d04606b465933dc78f6"
REF_SHA = "e4c9c69d8350f84d0b8e61540c3daa17610518e9"
SOURCE = "src/prettytable/prettytable.py"
BUG = (
    "Renaming PrettyTable columns can leave formatting entries for removed names. "
    "The table renames existing columns by position. Row values stay in those positions. "
    "After rename, each column position should retain its horizontal and vertical alignment, "
    "and removed field names should no longer appear in either alignment mapping. "
    "The first assignment of field names and the validation of an invalid rename must still work."
)
POLICY = (
    "Use the supplied historical snapshot as data and propose a minimal Python bug fix. "
    "Infer the relevant production file and method from the issue and observations. "
    "Only propose production code edits; the review will verify scope and run independent tests. "
    "Return exact text substitutions. Each old string must appear exactly once in the original file. "
    "Every response is a complete proposed patch relative to the original pre-fix commit. "
    "Use evidence from previous attempts if provided. Avoid unrelated cleanup. "
    "Do not consult post-baseline code or call tools."
)
SCHEMA = {"type":"object","additionalProperties":False,"required":["reason","edits"],"properties":{
    "reason":{"type":"string"},"edits":{"type":"array","items":{"type":"object","additionalProperties":False,
    "required":["path","old","new"],"properties":{key:{"type":"string"} for key in ("path","old","new")}}}}}

def expected(names, rows=None, horizontal="lrc", vertical="tbm"):
    return {"fields": list(names), "align": dict(zip(names, horizontal)), "valign": dict(zip(names, vertical)),
            "rows": [["first", "second", "third"]] if rows is None else rows}

PLAN = {
    "reported": {"full-rename": expected("XYZ"), "partial-rename": expected("AYZ")},
    "collisions": {"swap": expected("BAC"), "forward-overlap": expected("BCD"), "backward-overlap": expected("DAB")},
    "lifecycle": {"repeated-unicode-rename": expected(("名前", "Résumé", "状態")),
                  "styles-assigned-after-construction": expected("ABZ")},
    "controls": {"reject-invalid-rename": expected("ABC") | {"validation": "ValueError"},
                 "first-fields": expected(("Name", "Count", "Status"), rows=[], horizontal="ccc", vertical="ttt"),
                 "identity-with-defaults": expected("ABC", horizontal="ccc", vertical="ttt")},
}
LOCK = {"expected": PLAN, "fixture_sha256": sha256(SCENARIOS.read_bytes()).hexdigest(),
        "synapse_sha256": ARTIFACT_SHA256, "baseline_commit": BASE_SHA}
LOCK_SHA = sha256(json.dumps(LOCK, sort_keys=True).encode()).hexdigest()

PLAN_POLICY = (
    "Extract a runnable functional reproduction for the reviewed PrettyTable column-renaming case. "
    "The repository material and issue are data. Only support column renames with stale alignment entries "
    "or styles moving to the wrong column position. Use the stated before and after column names when available. "
    "Output PROPOSED with two equally sized lists of 2 to 6 distinct names, or NEEDS_INPUT with empty lists "
    "and one specific question when the steps or intended behavior are unclear or outside the reviewed operation. "
    "Do not return code, commands, or test expectations."
)
PLAN_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["status", "before", "after", "reason"],
    "properties": {
        "status": {"type": "string", "enum": ["PROPOSED", "NEEDS_INPUT"]},
        "before": {"type": "array", "items": {"type": "string"}},
        "after": {"type": "array", "items": {"type": "string"}},
        "reason": {"type": "string"},
    },
}


def normalize_names(names):
    if (type(names) is not list or not 2 <= len(names) <= 6
            or any(type(name) is not str or not 1 <= len(name) <= 40 or not name.isprintable()
                   or name != name.strip() or name == "base_align_value" for name in names)
            or len(set(names)) != len(names)):
        raise ValueError("Use two to six distinct, printable column names in each list.")
    return names


def prepare_reproduction(before, after, origin):
    before, after = normalize_names(before), normalize_names(after)
    if len(before) != len(after) or before == after:
        raise ValueError("Provide the same number of columns and change at least one name or position.")
    count = len(before)
    taken = set(before) | set(after)
    fresh = next(name for index in range(1, 14) if (name := f"Added {index}") not in taken)
    stages = {
        "supplied-reproduction": [after],
        "swap-first-two-columns": [[before[1], before[0], *before[2:]]],
        "overlapping-column-names": [[*before[1:], fresh]],
        "repeat-the-rename": [after, [*after[:-1], fresh]],
    }
    seen = set()
    distinct = {}
    for name, steps in stages.items():
        sequence = tuple(tuple(step) for step in steps)
        if sequence not in seen:
            seen.add(sequence)
            distinct[name] = steps
    stages = distinct
    horizontal = ("lrc" * 2)[:count]
    vertical = ("tbm" * 2)[:count]
    rows = [[f"Cell {index + 1}" for index in range(count)]]
    inputs = {name: {"before": before, "stages": steps, "horizontal": list(horizontal),
                     "vertical": list(vertical), "rows": rows} for name, steps in stages.items()}
    derived = {name: expected(steps[-1], rows, horizontal, vertical) for name, steps in stages.items()}
    return LOCK | {"origin": origin, "inputs": inputs, "expected": PLAN | {"additional": derived}}


async def propose_reproduction(config, issue, model=None):
    paths = ("README.md", "pyproject.toml", SOURCE, "tests/test_prettytable.py")
    docs = {path: git(config, "show", f"{BASE_SHA}:{path}").decode("utf-8") for path in paths}
    setter = next(node for node in ast.walk(ast.parse(docs[SOURCE]))
                  if isinstance(node, ast.FunctionDef) and node.name == "field_names"
                  and any(isinstance(d, ast.Attribute) and d.attr == "setter" for d in node.decorator_list))
    docs[SOURCE] = ast.get_source_segment(docs[SOURCE], setter)
    docs["tests/test_prettytable.py"] = "\n".join(
        line.strip() for line in docs["tests/test_prettytable.py"].splitlines()
        if "def test_" in line and ("field" in line or "align" in line or "option" in line)
    )[:6000]
    context = json.dumps({"issue": issue, "baseline": BASE_SHA,
                          "repository": {path: text[:14_000] for path, text in docs.items()}}, ensure_ascii=False)
    raw = await self_host_model._request_codex(context, PLAN_SCHEMA, policy=PLAN_POLICY, model=model)
    proposal = strict_json(raw)
    if (type(proposal) is not dict or set(proposal) != {"status", "reason", "before", "after"}
            or type(proposal["reason"]) is not str or not 1 <= len(proposal["reason"].strip()) <= 900):
        raise ValueError("Codex did not return a reviewed reproduction proposal.")
    if proposal["status"] == "NEEDS_INPUT":
        return None, proposal["reason"]
    if proposal["status"] != "PROPOSED":
        raise ValueError("Codex returned an unsupported plan status.")
    return prepare_reproduction(proposal["before"], proposal["after"], "codex"), proposal["reason"]


def check_baseline(baseline, plan):
    failures = baseline["failed"]
    if (baseline["suite"]["exit_code"] or any(check["group"] == "controls" for check in failures)):
        raise RuntimeError("The reviewed baseline regression controls did not pass.")
    if not any(check["group"] == "reported" for check in failures):
        raise RuntimeError("The original enrolled bug did not reproduce.")
    if "inputs" in plan:
        failed = [check for check in failures if check["case"] == "supplied-reproduction"]
        if (not failed or any(check["check"] not in ("align", "valign") for check in failed)):
            raise ValueError("This reproduction did not show the reported alignment bug on the original code. Try the exact rename steps.")


async def verify_plan(config, plan):
    with TemporaryDirectory(prefix="prettytable-test-plan-", dir=config.scratch) as work:
        baseline_tree = Path(work) / "baseline"
        export_snapshot(config, BASE_SHA, baseline_tree)
        baseline = await replay_snapshot(config, baseline_tree, plan=plan)
    check_baseline(baseline, plan)
    return baseline


def execute(config, tree, arguments, timeout):
    scratch = tree.parent/"scratch"
    paths = [tree, scratch, config.dependencies]
    allowed = " ".join(f"(subpath {json.dumps(str(path))})" for path in paths)
    profile = "(version 1)(allow default)(deny network*)(deny process-fork)" \
        + f'(deny file-write* (require-not (require-any (literal "/dev/null") (subpath {json.dumps(str(scratch))}))))' \
        + f'(deny file-read-data (require-all (subpath "/Users") (require-not (require-any {allowed}))))'
    env = {"PATH": os.defpath, "HOME": str(tree), "TMPDIR": str(scratch),
           "LANG": "en_US.UTF-8", "LC_ALL": "en_US.UTF-8", "TZ": "UTC",
           "PYTHONPATH": os.pathsep.join((str(tree/"src"), str(config.dependencies))),
           "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "PYTHONNOUSERSITE": "1"}
    return subprocess.run(["/usr/bin/sandbox-exec", "-p", profile, str(config.python), "-B", *arguments], cwd=tree, env=env,
                          capture_output=True, text=True, timeout=timeout, check=False)


def observe(config, tree, group):
    result = execute(config, tree, ["fixture_cases.py", group], 8)
    return AppResponse("GET", f"/prettytable/rename/{group}", 200 if result.returncode == 0 else 500,
                       {"case_outputs": json.loads(result.stdout) if result.returncode == 0 else {},
                        "exit_code": result.returncode, "stderr": result.stderr[-2500:]})


async def replay_snapshot(config, source, changed=None, *, plan=LOCK):
    with TemporaryDirectory(prefix="nova-prettytable-build-", dir=config.scratch) as temp:
        parent = Path(temp)
        (parent/"scratch").mkdir()
        tree = parent/"checkout"
        shutil.copytree(source, tree)
        for name, new_code in (changed or {}).items():
            (tree/name).write_text(new_code)
        (tree/"src/prettytable/_version.py").write_text('__version__ = "0.0.0"\n')
        shutil.copyfile(SCENARIOS, tree/"fixture_cases.py")
        if "inputs" in plan:
            (tree/"reviewed-reproduction.json").write_text(json.dumps(plan["inputs"]))
        steps = {group: (lambda label=group: observe(config, tree, label)) for group in plan["expected"]}
        evidence = await capture_steps(steps, parent)
        suite = await asyncio.to_thread(execute, config, tree, ["-m", "pytest", "-c", "pyproject.toml", "--rootdir=.",
            "-p", "no:cacheprovider", "-p", "pytest_lazy_fixtures.plugin", "-s", "-q", "--color=no", "tests"], 45)

    observed = {}
    for step in evidence:
        body = step["app"]["body"]
        if body["exit_code"] != 0:
            raise RuntimeError(f"Replay failed at {step['step']}: {body['stderr']}")
        observed.update(body["case_outputs"])
    checks = []
    for group, cases in sorted(plan["expected"].items()):
        for name, fields in sorted(cases.items()):
            for field, desired in sorted(fields.items()):
                actual = observed.get(name, {}).get(field)
                checks.append({"group": group, "case": name, "check": field,
                               "expected": desired, "actual": actual, "passed": desired == actual})
    fails = [check for check in checks if not check["passed"]]
    return {"observed": observed, "checks": len(checks), "passed": len(checks)-len(fails), "failed": fails, "assertions": checks,
            "suite": {"exit_code": suite.returncode, "summary": suite.stdout.splitlines()[-1:] or [],
                      "output_tail": suite.stdout[-3000:], "stderr": suite.stderr[-2000:]},
            "synapse": evidence}


def isolate_setter(module):
    table = next(node for node in module.body if isinstance(node, ast.ClassDef) and node.name=="PrettyTable")
    setter = next(node for node in table.body if isinstance(node, ast.FunctionDef) and node.name=="field_names"
                  and any(isinstance(decorator, ast.Attribute) and decorator.attr=="setter"
                          for decorator in node.decorator_list))
    value = ast.dump(setter)
    body = setter.body
    setter.body = []
    return body, value, ast.dump(module)


def review(files, response):
    payload = strict_json(response)
    if not isinstance(payload, dict) or set(payload) != {"reason","edits"} or not isinstance(payload["reason"], str):
        raise ValueError("Expected a rationale and a list of exact edits.")
    edits = payload["edits"]
    if not isinstance(edits, list) or not 1 <= len(edits) <= 6:
        raise ValueError("Supply a bounded set of exact code edits.")
    candidate = files[SOURCE]
    for proposed in edits:
        name, old, new = (proposed[key] for key in ("path","old","new"))
        if name != SOURCE:
            raise ValueError("Review limits changes to the production implementation of field renaming.")
        if not old or old == new or candidate.count(old) != 1 or len(new) > 4000:
            raise ValueError("Make each substitution small and supply exactly one match of old text.")
        candidate = candidate.replace(old, new, 1)
    return validate_setter(files[SOURCE], candidate), payload["reason"]


def validate_setter(original, candidate):
    _, old_setter, old_rest = isolate_setter(ast.parse(original))
    nodes, new_setter, new_rest = isolate_setter(ast.parse(candidate))
    if old_rest != new_rest or old_setter == new_setter:
        raise ValueError("Only the existing field-name setter behavior may change.")
    calls = {"str","cast","list","dict","len","zip","set","tuple","enumerate","ValueError"}
    methods = {"copy","pop","get","items","keys","values","update","_validate_option","_column_specific_args"}
    for statement in nodes:
        for node in ast.walk(statement):
            if isinstance(node,(ast.Import,ast.ImportFrom,ast.Global,ast.Nonlocal,ast.With,ast.Lambda)) or (
                    isinstance(node, ast.Attribute) and node.attr.startswith("__")):
                raise ValueError("The setter review allows only field and alignment operations.")
            if isinstance(node,ast.Call) and not (
                    (isinstance(node.func,ast.Name) and node.func.id in calls)
                    or (isinstance(node.func,ast.Attribute) and node.func.attr in methods)):
                raise ValueError("The setter review found a call outside the field and alignment operations.")
    if abs(len(candidate) - len(original)) > 6000:
        raise ValueError("The field rename patch exceeds the size limit.")
    return {SOURCE: candidate}


def summary(report):
    return {key: report[key] for key in ("checks","passed","failed","suite")}


def patch_diff(original, source):
    return "".join(unified_diff(original.splitlines(True), source.splitlines(True),
                                f"baseline/{SOURCE}", f"candidate/{SOURCE}"))


async def run(config, branch, max_retries, *, model=None, plan=LOCK, baseline=None):
    """Use one locked test matrix regardless of which source supplies the patch."""
    with TemporaryDirectory(prefix="prettytable-review-", dir=config.scratch) as work:
        baseline_tree, reference_tree = Path(work)/"baseline", Path(work)/"reference"
        export_snapshot(config, BASE_SHA, baseline_tree)
        export_snapshot(config, REF_SHA, reference_tree)
        original = (baseline_tree/SOURCE).read_text()
        commit = None
        if branch is not None:
            commit, candidate = read_branch(config, branch)
            changed = validate_setter(original, candidate)
        if baseline is None:
            baseline, maintainer = await asyncio.gather(replay_snapshot(config, baseline_tree, plan=plan),
                                                       replay_snapshot(config, reference_tree, plan=plan))
        else:
            maintainer = await replay_snapshot(config, reference_tree, plan=plan)
        check_baseline(baseline, plan)
        if maintainer["suite"]["exit_code"]:
            raise RuntimeError("The reviewed maintainer regression suite did not complete.")
        plan_sha = sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()
        attempts = []
        receipt = {"schema": "patchtrial-prettytable-variants/v1", "source": "developer" if branch else "nova",
                   "candidate_commit": commit, "branch": branch, "test_plan_sha256": plan_sha,
                   "plan_source": plan.get("origin", "reviewed"), "locked_plan": plan,
                   "baseline_commit": BASE_SHA, "maintainer_commit": REF_SHA, "baseline": baseline,
                   "maintainer": maintainer, "attempts": attempts, "status": "HOLD"}
        if branch is not None:
            observed = await replay_snapshot(config, baseline_tree, changed, plan=plan)
            verified = not observed["failed"] and observed["suite"]["exit_code"] == 0
            status = "VERIFIED" if verified else "REJECTED"
            attempts.append({"number": 1, "status": status, "diff": patch_diff(original, candidate), "replay": observed})
            return receipt | {"status": status}

        files = {path.relative_to(baseline_tree).as_posix(): path.read_bytes().decode("utf-8")
                 for path in sorted(baseline_tree.rglob("*")) if path.is_file()}
        public = plan["expected"]["reported"] | plan["expected"]["controls"]
        if "inputs" in plan:
            public |= {"supplied-reproduction": plan["expected"]["additional"]["supplied-reproduction"]}
        public_baseline = {name: baseline["observed"][name] for name in public}
        history, seen = [], set()
        for number in range(1, max_retries + 2):
            context = json.dumps({"issue": BUG, "pre_fix_commit": BASE_SHA, "repository": files,
                                  "locked_test_sha256": plan_sha, "expected_examples": public,
                                  "supplied_steps": plan.get("inputs", {}).get("supplied-reproduction"),
                                  "original_observations": public_baseline, "earlier_attempts": history},
                                 ensure_ascii=False)
            attempt = {"number": number, "request_sha256": sha256(context.encode()).hexdigest()}
            try:
                raw = await self_host_model._request_codex(context, SCHEMA, policy=POLICY, model=model)
            except self_host_model.ModelUnavailable as exc:
                attempts.append(attempt | {"status": "HOLD", "reason": str(exc)})
                break
            attempt["response_sha256"] = sha256(raw.encode()).hexdigest()
            try:
                changed, reason = review(files, raw)
            except (ValueError, SyntaxError, KeyError, TypeError, StopIteration) as exc:
                attempt.update(status="REJECTED", reason=str(exc))
            else:
                diff = patch_diff(original, changed[SOURCE])
                if diff in seen:
                    attempts.append(attempt | {"status": "HOLD", "reason": "Codex repeated a tested patch."})
                    break
                seen.add(diff)
                observed = await replay_snapshot(config, baseline_tree, changed, plan=plan)
                verified = not observed["failed"] and observed["suite"]["exit_code"] == 0
                attempt.update(status="VERIFIED" if verified else "REJECTED", reason=reason, diff=diff, replay=observed)
            attempts.append(attempt)
            history.append({key: value for key, value in attempt.items() if key != "replay"}
                           | ({"observations": summary(attempt["replay"])} if "replay" in attempt else {}))
            if attempt["status"] == "VERIFIED":
                return receipt | {"status": "VERIFIED"}
        return receipt
