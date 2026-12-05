"""Verify two reviewed commits with the guided replay engine and its independent oracle."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from .candidate_git import CommitReview
from .engine import replay_version, summarize_error
from .fixtures import approve
from .generate import OUTPUT
from .oracle import seed

MODE = "GUIDED COMMIT — deterministic replay; no model called"


async def run_candidate_trial(review: CommitReview, reviewed_sha256: str, *, server_file: Path = OUTPUT):
    if review.review_sha256 != reviewed_sha256:
        raise ValueError("Reviewed digest does not match this incident, baseline and candidate commit")
    approval = approve(review.proposal, review.proposal.digest)
    data = review.describe()
    data.pop("diff")
    result = {**data, "type": "patchtrial-commit-trial/v1", "status": "HOLD", "mode": MODE,
              "approval_sha256": approval.digest, "runs": [],
              "notes": ["A local trial on the synthetic sample. A pass is scoped to this case, not permission to merge."]}
    if not server_file.is_file():
        result["notes"].append("Synapse-generated server is missing. No candidate was tested.")
        return result
    try:
        with TemporaryDirectory(prefix="patchtrial-commit-") as tmp:
            root = Path(tmp)
            seed_file = root / "seed.sqlite"
            seed(seed_file)
            seed_hash = sha256(seed_file.read_bytes()).hexdigest()
            for label, commit, sources in (("original", review.baseline_commit, review.original),
                                           ("candidate", review.candidate_commit, review.candidate)):
                observed, _ = await replay_version(root / label, label, seed_file, server_file.resolve(),
                                                   approval.proposal.expected, sources=sources)
                result["runs"].append({**observed, "commit": commit, "seed_sha256": seed_hash})
                if label == "original" and observed["verdict"] != "REPRODUCED":
                    return result
                if label == "candidate":
                    result["status"] = {"PASSED": "VERIFIED", "REJECTED": "REJECTED", "HOLD": "HOLD"}[observed["verdict"]]
    except Exception as exc:
        result["status"] = "HOLD"
        result["notes"].append(f"Commit trial stopped without verification: {summarize_error(exc)}")
    return result
