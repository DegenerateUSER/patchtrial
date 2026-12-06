"""Verify only the reviewed Kanboard task-move capture in the team console."""
from hashlib import sha256

from benchmarks import kanboard

from .benchmark_verdict import SCHEMA as COMPARISON_SCHEMA, evaluate, loads_evidence_json
from .fixtures import digest
from .kanboard_tool_pin import ADAPTER, ADAPTER_SHA256, CONTRACT, CONTRACT_SHA256, SERVER, SERVER_SHA256, tool_provenance, verified_source
from .synapse_capture import KANBOARD_TOOL, SYNAPSE_VERSION, kanboard_move_arguments
from .team_worker import HEX_256, WorkerError, _record, _valid_pin


COMMITS = {"baseline": kanboard.BASELINE, "reference": kanboard.REFERENCE}


def _check_inputs():
    try:
        for path, pin in ((SERVER, SERVER_SHA256), (CONTRACT, CONTRACT_SHA256), (ADAPTER, ADAPTER_SHA256)):
            verified_source(path, pin)
        for filename, expected in kanboard.INPUTS.items():
            data = kanboard.read_regular(kanboard.FIXTURES / filename, kanboard.REPLY_LIMIT)
            if sha256(data).hexdigest() != expected:
                raise WorkerError("HOST_ORACLE_UNAVAILABLE")
    except (OSError, ValueError):
        raise WorkerError("HOST_ORACLE_UNAVAILABLE") from None


def _summary(outcome):
    task = outcome["moved_task"]
    timers = outcome["timers"]
    if type(task[5]) not in (int, float) or any(type(timer) is not list or len(timer) != 5 for timer in timers):
        raise WorkerError("APP_OBSERVATION_MISMATCH")
    return {
        "estimate_hours": task[5],
        "task_moved": task[2] == 2,
        "timer_started": any(timer == [1, 1, 1, 1, 1] for timer in timers),
    }


def review_case(image_id):
    _check_inputs()
    assertions = kanboard.reviewed_expectations()
    return {
        "case_id": kanboard.CASE_ID, "baseline_commit": kanboard.BASELINE, "reference_commit": kanboard.REFERENCE,
        "assertions": assertions,
        "execution_scope": {"tool": KANBOARD_TOOL, "steps": [kanboard.MOVE_STEP], "arguments": kanboard_move_arguments(),
                            "operation": "Move the seeded task into the timer-triggering column and capture its estimate once per build.",
                            "synapse_cli_version": SYNAPSE_VERSION, **tool_provenance()},
        "kanboard": {"baseline": _summary(assertions["baseline"]), "reference": _summary(assertions["fixed"])},
        "worker": {"kind": "podman-rootless-linux-arm64", "image_id": image_id if _valid_pin(image_id) else None,
                   "schema": kanboard.TYPED_CAPTURE_SCHEMA},
    }


def _provenance(envelope):
    expected = {"schema": kanboard.TYPED_CAPTURE_SCHEMA, "case_id": kanboard.CASE_ID,
                "fixture_inputs": kanboard.INPUTS, "synapse_cli_version": SYNAPSE_VERSION, **tool_provenance()}
    if any(envelope.get(key) != value for key, value in expected.items()):
        raise WorkerError("PROVENANCE_MISMATCH")
    packet = _record(envelope.get("comparison"))
    captures, builds = _record(envelope.get("captures")), _record(packet.get("builds"))
    seed = packet.get("seed_sha256")
    if (type(seed) is not str or HEX_256.fullmatch(seed) is None or captures.keys() != COMMITS.keys()
            or builds.keys() != COMMITS.keys() or (packet.get("schema"), packet.get("case_id")) != (
                COMPARISON_SCHEMA, kanboard.CASE_ID)):
        raise WorkerError("PROVENANCE_MISMATCH")
    for role, commit in COMMITS.items():
        capture, build = _record(captures[role]), _record(builds[role])
        if (packet.get(f"{role}_commit") != commit or build.get("commit") != commit
                or build.get("seed_sha256") != seed or capture.get("source_archive_sha256") != kanboard.ARCHIVES[role]):
            raise WorkerError("PROVENANCE_MISMATCH")
    return captures, seed


def _text(value, reason):
    if type(value) is not str or len(value) > kanboard.REPLY_LIMIT:
        raise WorkerError(reason)
    try:
        raw = value.encode("utf-8")
    except UnicodeError:
        raise WorkerError(reason) from None
    if len(raw) > kanboard.REPLY_LIMIT:
        raise WorkerError(reason)
    return raw


def _evidence_json(raw, reason):
    try:
        return loads_evidence_json(raw)
    except (ValueError, RecursionError):
        raise WorkerError(reason) from None


def _call(capture):
    calls = capture.get("calls")
    if type(calls) is not list or len(calls) != 1:
        raise WorkerError("TOOL_CALL_MISMATCH")
    call = _record(calls[0])
    if (call.keys() != {"step", "tool", "bridge_http", "cli", "arguments", "duration_ms", "output"}
            or (call["step"], call["tool"]) != (kanboard.MOVE_STEP, KANBOARD_TOOL)
            or type(call["bridge_http"]) is not int or call["bridge_http"] != 200):
        raise WorkerError("TOOL_CALL_MISMATCH")
    args, duration = _record(call["arguments"]), call["duration_ms"]
    if (args != kanboard_move_arguments() or any(type(value) is not int for value in args.values())
            or type(duration) is not int or not 0 <= duration <= 30_000):
        raise WorkerError("TOOL_CALL_MISMATCH")
    cli = _record(call["cli"])
    if (cli.keys() != {"transport", "exit_code", "stdout", "stdout_sha256"}
            or cli["transport"] != "local-php-cli" or type(cli["exit_code"]) is not int or cli["exit_code"] != 0
            or sha256(_text(cli["stdout"], "TOOL_CALL_MISMATCH")).hexdigest() != cli["stdout_sha256"]):
        raise WorkerError("TOOL_CALL_MISMATCH")
    stdout = _evidence_json(_text(cli["stdout"], "TOOL_CALL_MISMATCH"), "TOOL_CALL_MISMATCH")
    output = _record(call["output"])
    if type(stdout) is not dict or digest(stdout) != digest(output):
        raise WorkerError("TOOL_CALL_MISMATCH")
    return call


def _database(capture, key):
    observation = _record(capture.get(key))
    if observation.keys() != {"raw", "state"}:
        raise WorkerError("APP_OBSERVATION_MISMATCH")
    raw = _text(observation["raw"], "APP_OBSERVATION_MISMATCH")
    state = _evidence_json(raw, "APP_OBSERVATION_MISMATCH")
    if type(state) is not dict or digest(state) != digest(observation["state"]):
        raise WorkerError("APP_OBSERVATION_MISMATCH")
    return state


def verify_job(envelope):
    checks = {"provenance_matches": False, "tool_calls_match": False, "app_observations_valid": False}
    try:
        _check_inputs()
        captures, seed = _provenance(_record(envelope))
        checks["provenance_matches"] = True
        calls = {role: _call(capture) for role, capture in captures.items()}
        checks["tool_calls_match"] = True
        expected_seed = kanboard.reviewed_seed()
        observations = {}
        for role, capture in captures.items():
            if digest(_database(capture, "before_sql")) != digest(expected_seed):
                raise WorkerError("APP_OBSERVATION_MISMATCH")
            observations[role] = (calls[role]["cli"]["stdout"], _database(capture, "after_sql"))
        try:
            packet = kanboard.comparison(seed, expected_seed, **observations)
            result = evaluate(packet)
        except (TypeError, ValueError):
            raise WorkerError("APP_OBSERVATION_MISMATCH") from None
        summary = {role: _summary(build["outcome"]) for role, build in packet["builds"].items()}
        checks["app_observations_valid"] = True
    except WorkerError as exc:
        return {"status": "HOLD", "reason": exc.reason, "checks": checks, "evidence": {}}
    return {
        "status": "VERIFIED" if result["verdict"] == "VERIFIED" else "HOLD", "reason": result["reason"],
        "checks": checks | result["checks"],
        "evidence": {"schema": "patchtrial-team-verification-evidence/v1", "case_id": kanboard.CASE_ID,
                     "fixture_inputs": kanboard.INPUTS, "synapse_cli_version": SYNAPSE_VERSION,
                     **tool_provenance(),
                     "comparison": packet, "kanboard": summary,
                     "captures": {role: {"source_archive_sha256": kanboard.ARCHIVES[role], "calls": [call],
                                         "before_sql": captures[role]["before_sql"], "after_sql": captures[role]["after_sql"]}
                                  for role, call in calls.items()}},
    }
