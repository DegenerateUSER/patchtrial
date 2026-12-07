"""Trusted execution and evidence for one locked Nova workspace trial."""
from contextlib import closing
from dataclasses import asdict
from difflib import unified_diff
from hashlib import sha256
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from .fixtures import approve, digest, propose
from .generate import OUTPUT
from .oracle import seed
from .patch_lab_handler import compile_handler
from .patch_lab_provider import apply_edit, model_provenance, offered_edits, request_text, strict_json
from .self_host_model import choice_provenance
from .sandbox import APP, SampleSources

PROTOCOL = "patchtrial-nova-patch/v1"
CASE = propose("nova")
EXPECTED = asdict(CASE.expected)
EXPECTATION_APPROVAL = approve(CASE, CASE.digest).digest
PINS = {
    "app_sha256": "d93e29887ed4ff05bf58bde7fa6e982191aa4e9aedddfe12c933bdfe6087d7fc",
    "original_sha256": "940cbfd35129808aeb6ab4b8d7c392501d095f625c1e5ba6f91bb81c711dc95e",
    "synapse_sha256": "50df19cffbf02fd3e362fe6aead3122d9dc879264d1729856530169b5e7b799e",
}


def sha(data: bytes) -> str:
    return sha256(data).hexdigest()


def assets() -> tuple[SampleSources, bytes]:
    original = SampleSources((APP / "app.py").read_bytes(), (APP / "activation.py").read_bytes())
    server = OUTPUT.read_bytes()
    if [sha(original.app), sha(original.activation), sha(server)] != list(PINS.values()):
        raise ValueError("The pinned Nova baseline, shell or Synapse server changed.")
    return original, server


def build_sha(app: bytes, handler: bytes) -> str:
    return sha(b"app.py\0" + app + b"\0activation.py\0" + handler + b"\0")


def lock_record(run_id, locked_at, seed_sha256):
    return {"protocol": PROTOCOL, "run_id": run_id, "locked_at": locked_at, "case_id": CASE.case.id,
            "expected": EXPECTED, "attempts": 2, "proposal_sha256": CASE.digest,
            "expectation_approval_sha256": EXPECTATION_APPROVAL, "seed_sha256": seed_sha256, **PINS}


def create_seed():
    with TemporaryDirectory(prefix="patchtrial-nova-seed-") as tmp:
        path = Path(tmp) / "seed.sqlite"
        seed(path)
        return path.read_bytes()


def seed_fingerprint(seed_bytes):
    """Hash the schema and contents portably across SQLite runtime versions."""
    with closing(sqlite3.connect(":memory:")) as db:
        db.deserialize(seed_bytes)
        return sha("\n".join(db.iterdump()).encode())


def nova_model_inputs(original, lock, baseline):
    request = strict_json(request_text('nova', original, lock['expected'], baseline))
    instruction = request['messages'][0]['content'] + '\n' + request['messages'][1]['content']
    return instruction, tuple(offered_edits(original))


def build_review(lock, baseline, revision, original, handler: str, exchange=None):
    if exchange is None:
        provenance = {"source": "developer", "model_calls": 0}
    else:
        if 'provider' in exchange:
            if set(exchange) != {'provider', 'response'}:
                raise ValueError('Malformed hosted model exchange.')
            instruction, choices = nova_model_inputs(original.activation, lock, baseline)
            evidence = choice_provenance(exchange['provider'], instruction, choices, exchange['response'])
            edit = evidence.pop('choice')
            provenance = evidence | {'source': 'model', 'model_calls': 1, 'edit': edit,
                                     'protocol': 'hosted-ast-edit/v1'}
        else:
            port, model = exchange["port"], exchange["model"]
            request, response = exchange["request"], exchange["response"]
            if request != request_text(model, original.activation, lock["expected"], baseline):
                raise ValueError("The saved local request does not match the locked inputs.")
            edit, provenance = model_provenance(port, model, original.activation, request, response)
        if handler != compile_handler(apply_edit(original.activation, edit), original.activation).decode():
            raise ValueError("The candidate does not match the model's returned edit.")
    compiled = compile_handler(handler, original.activation)
    normalized_base = compile_handler(original.activation.decode(), original.activation)
    if compiled == normalized_base:
        raise ValueError("The candidate does not change the baseline handler.")
    text = compiled.decode()
    change = "".join(unified_diff(normalized_base.decode().splitlines(keepends=True),
                                  text.splitlines(keepends=True), "baseline/activation.py", "candidate/activation.py"))
    view = {"handler": text, "handler_sha256": sha(compiled), "diff": change, "provenance": provenance}
    return view | {"review_sha256": digest({"protocol": PROTOCOL, "lock_sha256": digest(lock),
            "baseline_evidence_sha256": digest(baseline), "revision": revision, "changed_path": "activation.py", **view})}


def replay_approval(lock, review):
    return digest({"decision": "approve-nova-handler-replay", "lock_sha256": digest(lock),
                   "expectation_approval_sha256": EXPECTATION_APPROVAL, "review_sha256": review["review_sha256"]})


async def replay(label, seed_bytes, sources, server):
    from .engine import replay_version

    with TemporaryDirectory(prefix="patchtrial-nova-replay-") as tmp:
        root = Path(tmp)
        db, entry = root / "seed.sqlite", root / "synapse_auto_server.py"
        db.write_bytes(seed_bytes)
        entry.write_bytes(server)
        run, _ = await replay_version(root / label, label, db, entry, CASE.expected, sources=sources)
        return run | {"seed_sha256": sha(seed_bytes), "seed_fixture_sha256": seed_fingerprint(seed_bytes)}


def _check(ok, message):
    if not ok:
        raise ValueError(message)


def _state_counts(state: dict):
    rows = state["workspaces"]
    _check(type(rows) is list and all(type(row) is dict and set(row) == {"workspace_id", "status", "customer_id"}
           and all(isinstance(v, str) for v in row.values()) for row in rows), "Invalid SQLite row evidence")
    counts = (len(rows), sum(row["status"] == CASE.expected.workspace_status for row in rows),
              sum(row["customer_id"] == CASE.expected.customer_id for row in rows))
    keys = ("workspace_count", "active_count", "correct_owner_count")
    _check(set(state) == {*keys, "workspaces"} and all(type(state[key]) is int for key in keys)
           and counts == tuple(state[key] for key in keys), "SQLite row evidence disagrees with its counts")
    return counts


def replay_verdict(run, label, seed_sha256, app, handler):
    _check(run["build"] == label and run["build_sha256"] == build_sha(app, handler)
           and run["seed_sha256"] == seed_sha256, "Replay does not bind the exact build and seed")
    statuses = run["http_statuses"]
    states = run["states_after_each_attempt"]
    trace = run["tool_calls"]
    _check(type(statuses) is list and len(statuses) == len(states) == 2 and len(trace) == 3
           and all(type(status) is int and 100 <= status <= 599 for status in statuses)
           and type(run["control_passed"]) is bool and digest(run["state"]) == digest(states[-1]),
           "Expected two traced activation attempts and one healthy control")
    control_status = trace[-1]["status"]
    for ident, status, call in zip([CASE.expected.activation_id] * 2 + ["activation-control"],
                                    [*statuses, control_status], trace):
        _check(type(status) is int and 100 <= status <= 599 and digest(call) == digest({
            "tool": "activate", "arguments": {"activation_id": ident}, "method": "POST",
            "path": f"/activations/{ident}", "status": status}), "Unexpected Synapse activation trace")
    counts = [_state_counts(state) for state in states]
    _check(not run["control_passed"] or control_status == 200, "Healthy control disagrees with its HTTP trace")
    if not run["control_passed"]:
        result = "HOLD"
    elif label == "original":
        result = "REPRODUCED" if statuses == [500, 500] and counts == [(0, 0, 0)] * 2 else "NOT_REPRODUCED"
    else:
        count = CASE.expected.workspace_count
        result = "PASSED" if statuses == [200, 200] and counts == [(count,) * 3] * 2 else "REJECTED"
    _check(result == run["verdict"], "Replay verdict disagrees with recorded evidence")
    return result


def verify_evidence(receipt):
    """Recompute from saved observations, not a signature or a new execution."""
    source, _ = assets()
    lock, baseline, review = (receipt[key] for key in ("lock", "baseline", "review"))
    _check(receipt["schema"] == PROTOCOL and receipt["case_id"] == CASE.case.id
           and receipt["run_id"] == lock["run_id"] and receipt["expectation_approval_sha256"] == EXPECTATION_APPROVAL
           and digest(lock) == digest(lock_record(lock["run_id"], lock["locked_at"], lock["seed_sha256"])),
           "Invalid locked expectation or pinned assets")
    seed_fixture = seed_fingerprint(create_seed())
    _check(baseline["seed_fixture_sha256"] == seed_fixture, "The receipt's seed differs from the trusted fixture")
    _check(replay_verdict(baseline, "original", lock["seed_sha256"], source.app, source.activation) == "REPRODUCED",
           "The approved baseline was not reproduced")
    expected_review = build_review(lock, baseline, receipt["revision"], source, review["handler"], receipt["exchange"])
    _check(digest(expected_review) == digest(review) and receipt["approval_sha256"] == replay_approval(lock, review),
           "The receipt does not bind the reviewed handler, provenance and approval")
    candidate = receipt["candidate"]
    _check(candidate is None or candidate["seed_fixture_sha256"] == seed_fixture, "Candidate fixture differs")
    status = "HOLD" if candidate is None else {"PASSED": "VERIFIED", "REJECTED": "REJECTED", "HOLD": "HOLD"}[
        replay_verdict(candidate, "candidate", lock["seed_sha256"], source.app, review["handler"].encode())]
    _check(status == receipt["status"], "Recorded status disagrees with offline replay evidence")
    return status
