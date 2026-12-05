"""Synthetic incident evidence and immutable, owner-reviewable expectations."""
from dataclasses import asdict, dataclass
import hashlib
import json
import re

MODE = "GUIDED — deterministic planner; no model called"
ALERT_RULE = "WorkspaceActivationFailed"
ALERT_ENVIRONMENT = "patchtrial-demo"


def digest(value):
    return hashlib.sha256(json.dumps(value, separators=(",", ":"), sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class Case:
    id: str
    title: str
    summary: str
    customer_id: str
    activation_id: str


CASES = {
    case.id: case for case in (
        Case("nova", "Nova Studio · activation replay", "Customer cannot enter a workspace after an activation retry.", "customer-nova", "activation-nova"),
        Case("archive", "Archive Works · activation replay", "Repeated activation returned an error and the workspace is missing.", "customer-archive", "activation-archive"),
        Case("quarry", "Quarry Lab · activation replay", "Activation stayed unfulfilled after a recorded retry.", "customer-quarry", "activation-quarry"),
        Case("control", "Negative control · healthy activation", "Check that a healthy baseline cannot produce a verified fix.", "customer-control", "activation-control"),
    )
}

RECOVERY = (
    ("job-nova-104", "old-nova-committed", "customer-nova", 1),
    ("job-archive-105", "old-archive-missing", "customer-archive", 1),
    ("job-quarry-106", "old-quarry-unknown", "customer-quarry", 0),
)


@dataclass(frozen=True)
class Expectation:
    customer_id: str
    activation_id: str
    workspace_count: int = 1
    workspace_status: str = "active"


@dataclass(frozen=True)
class Proposal:
    case: Case
    expected: Expectation
    digest: str
    alert_fingerprint: str | None = None


@dataclass(frozen=True)
class Approval:
    proposal: Proposal
    digest: str


def propose(case_id: str, *, alert_fingerprint: str | None = None) -> Proposal:
    if not isinstance(case_id, str) or case_id not in CASES:
        raise ValueError("Unknown incident fixture")
    case = CASES[case_id]
    expected = Expectation(case.customer_id, case.activation_id)
    material = {"case": case.id, "expectation": asdict(expected), "attempts": 2}
    if alert_fingerprint is not None:
        if case_id == "control" or not isinstance(alert_fingerprint, str) or not re.fullmatch(r"[0-9a-f]{16}", alert_fingerprint):
            raise ValueError("Expected a 16-character lowercase hexadecimal fingerprint for a failed demo activation")
        material["grafana_import"] = {"rule": ALERT_RULE, "status": "firing",
                                      "environment": ALERT_ENVIRONMENT, "fingerprint": alert_fingerprint}
    return Proposal(case, expected, digest(material), alert_fingerprint)


def approve(proposal: Proposal, reviewed_digest: str) -> Approval:
    if (not isinstance(proposal, Proposal) or proposal.digest != reviewed_digest
            or propose(proposal.case.id, alert_fingerprint=proposal.alert_fingerprint) != proposal):
        raise ValueError("The reviewed proposal does not match this incident and expectation")
    return Approval(proposal, digest({"decision": "approve-test", "proposal_sha256": reviewed_digest}))


def alert_for(case: Case, alert_fingerprint: str | None = None):
    imported = [] if alert_fingerprint is None else [
        f"Rule: {ALERT_RULE} · firing", f"Fingerprint: {alert_fingerprint}",
    ]
    return {
        "title": "Workspace activation did not complete" if case.id != "control" else "Healthy job reported by monitor",
        "source": ("Imported Grafana-format demo alert" if imported else "Synthetic alert · no production data"),
        "lines": [
            *imported,
            f"Activation reference: {case.activation_id}",
            f"Customer reference: {case.customer_id}",
            "Expected outcome: customer can open one active workspace after retry.",
        ],
    }
