"""One opt-in private QA identity; execution always uses the canonical staged source."""
from dataclasses import dataclass

from .issue_connect_replay import CASE, ISSUE_ID, check_capture, known_plan
from .public_issue import WEB
from .self_host_github import oid
from .self_host_profile import (REVIEWED_BASELINE_TREE, REVIEWED_REFERENCE_TREE,
                                _BASELINE_ARCHIVE_SHA256, _REFERENCE_ARCHIVE_SHA256)

REPLICA_PROFILE = "datasette-1681-qa-replica"
REPLICA_REPOSITORY = "degenerateuser/patchtrial-e2e-qa"
REPLICA_REPOSITORY_ID = 1482403090
REPLICA_ISSUE_NUMBER = 1
REPLICA_ISSUE_ID = 6773389717


@dataclass(frozen=True)
class QAReplica:
    baseline_commit: str
    candidate_commit: str

    def __post_init__(self):
        baseline, candidate = oid(self.baseline_commit), oid(self.candidate_commit)
        if (baseline == candidate or {baseline, candidate} & {CASE.baseline, CASE.reference, "0" * 40}):
            raise ValueError("Use two distinct private QA replica commits, neither an upstream pin.")


def canonical_plan() -> dict:
    plan = known_plan(dict(zip(("repository", "number", "github_id"), ISSUE_ID)))
    assert plan is not None
    return plan


def canonical_archive_hashes() -> dict:
    return {"baseline": _BASELINE_ARCHIVE_SHA256, "reference": _REFERENCE_ARCHIVE_SHA256}


def runtime_comparison() -> dict:
    archives = canonical_archive_hashes()
    return {"kind": "canonical-upstream-tree-equivalent", "repository": ISSUE_ID[0],
            "issue_number": ISSUE_ID[1], "github_id": ISSUE_ID[2],
            "baseline": {"commit": CASE.baseline, "tree": REVIEWED_BASELINE_TREE,
                         "archive_sha256": archives["baseline"]},
            "reference": {"commit": CASE.reference, "tree": REVIEWED_REFERENCE_TREE,
                          "archive_sha256": archives["reference"]}}


def qa_replica_plan(replica: QAReplica | None, repo, baseline, bug) -> dict | None:
    url = f"{WEB}/{REPLICA_REPOSITORY}"
    if (replica is None or repo.get("private") is not True
            or (repo.get("repository"), repo.get("id"), repo.get("url")) != (REPLICA_REPOSITORY, REPLICA_REPOSITORY_ID, url)
            or (bug.get("kind"), bug.get("repository"), bug.get("number"), bug.get("github_id"), bug.get("url"))
                != ("github_issue", REPLICA_REPOSITORY, REPLICA_ISSUE_NUMBER, REPLICA_ISSUE_ID, f"{url}/issues/{REPLICA_ISSUE_NUMBER}")
            or (baseline.get("commit"), baseline.get("tree")) != (replica.baseline_commit, REVIEWED_BASELINE_TREE)):
        return None
    return canonical_plan() | {
        "profile": REPLICA_PROFILE,
        "source": "Reviewed Datasette #1681 private QA replica; only the equivalent staged upstream archives run.",
        "baseline_commit": replica.baseline_commit,
        "reference_commit": replica.candidate_commit,
        "runtime_comparison": runtime_comparison(),
    }


def is_qa_replica(plan) -> bool:
    return plan.get("profile") == REPLICA_PROFILE


def candidate_matches(plan, resolved) -> bool:
    return ((not is_qa_replica(plan) or resolved.get("kind") == "github_branch")
            and (resolved.get("commit"), resolved.get("tree")) == (plan["reference_commit"], REVIEWED_REFERENCE_TREE))


def check_replica_capture(capture, archives) -> dict:
    if (archives != canonical_archive_hashes()
            or {role: item["source_archive_sha256"] for role, item in capture["captures"].items()} != archives):
        raise ValueError("Runner source differs from the canonical upstream archive pins.")
    return check_capture(capture, canonical_plan())
