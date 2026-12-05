"""Replay the same approved operation with real MCP calls and an independent oracle."""
import asyncio
from contextlib import asynccontextmanager
import hashlib
import json
from pathlib import Path
import sys
import tempfile

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from .fixtures import MODE, RECOVERY, Approval, propose, approve
from .generate import OUTPUT
from .oracle import inspect_state, seed, state_matches
from .sandbox import SampleSources, isolated_sample, observe_http, python_child_environment


async def call_observed(session, tool, arguments, observations, trace, method, path):
    start = len(observations)
    result = await session.call_tool(tool, arguments)
    seen = observations[start:]
    if len(seen) != 1 or seen[0]["method"] != method or seen[0]["path"] != path:
        raise RuntimeError(f"Synapse tool {tool} did not make the expected single HTTP call")
    status = seen[0]["status"]
    trace.append({"tool": tool, "arguments": arguments, "method": method, "path": path, "status": status})
    if bool(result.isError) != (status >= 400):
        raise RuntimeError(f"Synapse tool status and observed HTTP response disagreed for {tool}")
    if result.isError:
        return status, None
    if result.structuredContent is not None:
        return status, result.structuredContent
    return status, json.loads(result.content[0].text)


def recovery_decision(job):
    rows = job["workspaces"]
    if not job["evidence_known"]:
        return "NEEDS_REVIEW", "The prior durable outcome could not be established."
    if not rows:
        return "CANDIDATE_FOR_RETRY", "No workspace from this job was found. Do not retry without separate approval."
    if len(rows) == 1 and rows[0]["status"] == "active" and rows[0]["customer_id"] == job["customer_id"]:
        return "LEAVE_ALONE", "An active, correctly owned workspace already exists."
    return "NEEDS_REVIEW", "The recorded workspace is inconsistent with the expected customer or state."


def identify_build(directory):
    digest = hashlib.sha256()
    for name in ("app.py", "activation.py"):
        digest.update(name.encode() + b"\0" + (directory / name).read_bytes() + b"\0")
    return digest.hexdigest()


@asynccontextmanager
async def synapse_session(server_file, url, log_path, *, timeout):
    params = StdioServerParameters(command=sys.executable, args=[str(server_file)],
                                  env=python_child_environment(ENDPOINT_BASE_URL=url, NO_PROXY="127.0.0.1"))
    with log_path.open("w") as log:
        async with asyncio.timeout(timeout), stdio_client(params, errlog=log) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                tools = {t.name for t in (await session.list_tools()).tools}
                if tools != {"activate", "get_recovery_job"}:
                    raise RuntimeError(f"Unexpected Synapse tool catalog: {sorted(tools)}")
                yield session


async def read_recovery(server_file, url, log_path, observations, trace):
    decisions = {}
    unavailable = "Recovery evidence is unavailable. Verify the durable outcome manually."
    try:
        async with synapse_session(server_file, url, log_path, timeout=6) as session:
            for job_id, _, owner, _ in RECOVERY:
                try:
                    status, job = await call_observed(session, "get_recovery_job", {"job_id": job_id},
                        observations, trace, "GET", f"/recovery-jobs/{job_id}")
                    if status != 200:
                        decision, reason = "NEEDS_REVIEW", f"Recovery read returned HTTP {status}. {unavailable}"
                    elif (not isinstance(job, dict) or job.get("job_id") != job_id or job.get("customer_id") != owner
                          or type(job.get("evidence_known")) is not bool or not isinstance(job.get("workspaces"), list)):
                        decision, reason = "NEEDS_REVIEW", f"Recovery record failed validation. {unavailable}"
                    else:
                        decision, reason = recovery_decision(job)
                except (IndexError, KeyError, RuntimeError, TypeError, ValueError):
                    decision, reason = "NEEDS_REVIEW", unavailable
                decisions[job_id] = (decision, reason)
    except TimeoutError:
        unavailable = "Recovery read session timed out. Verify the durable outcome manually."
    except Exception:
        # Session startup, transport, or teardown may fail independently of the replay.
        unavailable = "Recovery read session failed. Verify the durable outcome manually."
    report = []
    for job_id, _, owner, _ in RECOVERY:
        decision, reason = decisions.get(job_id, ("NEEDS_REVIEW", unavailable))
        report.append({"job_id": job_id, "customer_id": owner, "decision": decision, "reason": reason})
    return report


async def replay_version(directory, version, seed_file, server_file, expected, *, sources: SampleSources | None = None):
    trace, result_states, statuses, recovery = [], [], [], []
    control = propose("control").expected
    with isolated_sample(directory, version, seed_file, sources=sources) as (db, target), observe_http(target) as (url, observations):
        build_digest = identify_build(directory)
        async with synapse_session(server_file, url, directory / "mcp.stderr", timeout=15) as session:
            for _ in range(2):
                status, _ = await call_observed(
                    session, "activate", {"activation_id": expected.activation_id}, observations, trace,
                    "POST", f"/activations/{expected.activation_id}")
                statuses.append(status)
                result_states.append(inspect_state(db, expected))
            control_status, _ = await call_observed(
                session, "activate", {"activation_id": control.activation_id}, observations, trace,
                "POST", f"/activations/{control.activation_id}")
            control_passed = control_status == 200 and state_matches(inspect_state(db, control), control)
        records_match = all(state_matches(state, expected) for state in result_states)
        if not control_passed:
            verdict, reason = "HOLD", "The healthy activation control failed; the experiment is inconclusive."
        elif version == "original":
            if statuses == [500, 500] and all(state["workspace_count"] == 0 for state in result_states):
                verdict, reason = "REPRODUCED", "Both activation requests failed and neither saved a workspace."
            else:
                verdict, reason = "NOT_REPRODUCED", "The original build did not show the expected failure; testing stopped."
        elif statuses == [200, 200] and records_match:
            verdict, reason = "PASSED", "Exactly one active, correctly owned workspace persisted after both requests."
        elif statuses == [200, 200]:
            verdict, reason = "REJECTED", "Both requests returned HTTP 200, but the independent state check did not find the approved outcome."
        else:
            verdict, reason = "REJECTED", "The candidate operation did not complete successfully on both attempts."
        if version == "corrected" and verdict == "PASSED":
            recovery = await read_recovery(server_file, url, directory / "mcp-recovery.stderr", observations, trace)
    return {"build": version, "verdict": verdict, "reason": reason, "http_statuses": statuses,
            "state": result_states[-1], "states_after_each_attempt": result_states, "control_passed": control_passed,
            "build_sha256": build_digest, "tool_calls": trace}, recovery


def summarize_error(exc):
    if isinstance(exc, BaseExceptionGroup):
        return "; ".join(summarize_error(child) for child in exc.exceptions)
    return f"{type(exc).__name__}: {exc}"


async def run_trial(approval: Approval, *, server_file: Path = OUTPUT):
    if not isinstance(approval, Approval) or approve(approval.proposal, approval.proposal.digest) != approval:
        raise ValueError("A valid, locked approval is required")
    expected = approval.proposal.expected
    result = {"case_id": approval.proposal.case.id, "approval_sha256": approval.digest, "mode": MODE,
              "status": "HOLD", "runs": [], "triage": [],
              "notes": ["Synthetic case; candidates are prewritten; pass is scoped to this approved expectation."]}
    if not server_file.is_file():
        result["notes"].append("Synapse-generated server is missing; generate it before retrying.")
        return result
    server_file = server_file.resolve()
    try:
        with tempfile.TemporaryDirectory(prefix="patchtrial-") as directory:
            root = Path(directory)
            seed_file = root / "seed.sqlite"
            seed(seed_file)
            seed_digest = hashlib.sha256(seed_file.read_bytes()).hexdigest()
            for version in ("original", "fake", "corrected"):
                run, triage = await replay_version(root / version, version, seed_file, server_file, expected)
                run["seed_sha256"] = seed_digest
                result["runs"].append(run)
                if version == "original" and run["verdict"] != "REPRODUCED":
                    return result
                if version == "corrected" and run["verdict"] == "PASSED":
                    result["triage"] = triage
    except Exception as exc:
        result["notes"].append(f"Trial stopped without verification: {summarize_error(exc)}")
        return result
    if [run["verdict"] for run in result["runs"]] == ["REPRODUCED", "REJECTED", "PASSED"]:
        result["status"] = "VERIFIED"
    return result
