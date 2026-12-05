"""Render a local Markdown draft from verified candidate replay evidence."""
from dataclasses import asdict
import re

from .fixtures import CASES, Expectation


_STATE_COUNTS = ("workspace_count", "active_count", "correct_owner_count")


def _hex_digest(value, length):
    return isinstance(value, str) and re.fullmatch(rf"[0-9a-f]{{{length}}}", value) is not None


def _validated_runs(runs, baseline, candidate, expected_count) -> list[dict]:
    if not isinstance(runs, list) or len(runs) != 2:
        raise ValueError("A draft requires two replay runs")
    checks = (("original", "REPRODUCED", baseline, 500, 0),
              ("candidate", "PASSED", candidate, 200, expected_count))
    for run, (build, verdict, commit, http_status, count) in zip(runs, checks):
        if not isinstance(run, dict) or (run.get("build"), run.get("verdict")) != (build, verdict):
            raise ValueError("Expected a reproduced original followed by a passing candidate")
        if (not _hex_digest(run.get("commit"), 40) or run["commit"] != commit
                or not all(_hex_digest(run.get(key), 64) for key in ("build_sha256", "seed_sha256"))):
            raise ValueError(f"Invalid {build} run identifiers")
        calls = run.get("tool_calls")
        if (run.get("http_statuses") != [http_status, http_status]
                or run.get("control_passed") is not True or not isinstance(calls, list) or not calls):
            raise ValueError(f"Incomplete or unsuccessful {build} HTTP, control, or Synapse evidence")
        states = run.get("states_after_each_attempt")
        if not isinstance(states, list) or len(states) != 2:
            raise ValueError(f"Expected two independent state observations for the {build} run")
        for state in states:
            if (not isinstance(state, dict)
                    or any(type(state.get(key)) is not int or state[key] != count for key in _STATE_COUNTS)
                    or not isinstance(state.get("workspaces"), list) or len(state["workspaces"]) != count):
                raise ValueError(f"The {build} run did not establish the expected state after each attempt")
    if runs[0]["seed_sha256"] != runs[1]["seed_sha256"]:
        raise ValueError("The replay runs must use the same seed")
    return runs


def draft_markdown(result: dict) -> str:
    """Return a draft for human review; do not write a file or contact GitHub."""
    if not isinstance(result, dict) or result.get("status") != "VERIFIED":
        raise ValueError("A draft requires a VERIFIED candidate replay")
    baseline, candidate = result.get("baseline_commit"), result.get("candidate_commit")
    review = result.get("review_sha256")
    if not (_hex_digest(baseline, 40) and _hex_digest(candidate, 40) and _hex_digest(review, 64)):
        raise ValueError("Expected exact lowercase commit IDs and review SHA-256")

    case_id = result.get("case_id")
    case = CASES.get(case_id) if isinstance(case_id, str) else None
    if case is None or result.get("changed_path") != "activation.py":
        raise ValueError("A draft is scoped to one known fixture and activation.py")
    expected = result.get("expected")
    if (not isinstance(expected, dict) or type(expected.get("workspace_count")) is not int
            or expected != asdict(Expectation(case.customer_id, case.activation_id))):
        raise ValueError("The recorded expectation must match the fixture")

    runs = _validated_runs(result.get("runs"), baseline, candidate, expected["workspace_count"])
    lines = [
        "# PatchTrial candidate replay draft",
        "",
        f"**VERIFIED** for one synthetic workspace app fixture (`{case_id}`). "
        "This local replay used actual Synapse MCP calls and independent persisted-state checks.",
        "",
        "## Change scope",
        "",
        f"- Changed path: `{result['changed_path']}`",
        f"- Baseline commit: `{baseline}`",
        f"- Candidate commit: `{candidate}`",
        f"- Approved review SHA-256: `{review}`",
        f"- Shared seed SHA-256: `{runs[0]['seed_sha256']}`",
        "",
        "## Expected outcome",
        "",
        f"- Activation: `{expected['activation_id']}`",
        f"- Customer: `{expected['customer_id']}`",
        f"- After each attempt: {expected['workspace_count']} workspace with status "
        f"`{expected['workspace_status']}` for that customer.",
        "",
        "## Replay evidence",
        "",
        "Attempt state counts are shown as saved / active / correct owner.",
        "",
        "| Build | Verdict | HTTP attempts | Attempt 1 state | Attempt 2 state | Healthy control | Synapse calls | Build SHA-256 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for run in runs:
        http = ", ".join(map(str, run["http_statuses"]))
        states = [
            " / ".join(str(state[key]) for key in _STATE_COUNTS)
            for state in run["states_after_each_attempt"]
        ]
        lines.append(
            f"| {run['build']} | {run['verdict']} | {http} | {states[0]} | {states[1]} | Passed | "
            f"{len(run['tool_calls'])} | `{run['build_sha256']}` |"
        )
    lines += [
        "",
        "Human review required before merging. This is a technical test result, not merge approval. "
        "No GitHub activity was performed.",
    ]
    return "\n".join(lines) + "\n"
