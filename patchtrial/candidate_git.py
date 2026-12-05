"""Read exact source blobs from the trusted two-file sample, never a checkout."""
from dataclasses import asdict, dataclass
from difflib import unified_diff
from hashlib import sha256
import os
from pathlib import Path
import re
import subprocess
import sys

from .fixtures import Proposal, digest, propose
from .sandbox import APP, SampleSources

SHA1 = re.compile(r"[0-9a-f]{40}")
HANDLER = "activation.py"
SHELL = "app.py"
MAX_SOURCE_BYTES = 16_384


def _git(repo: Path, *args: str) -> bytes:
    # The system stub can pick x86_64 under a translated desktop shell.
    binary = ["/usr/bin/arch", "-arm64", "/usr/bin/git"] if sys.platform == "darwin" and os.uname().machine == "arm64" else ["git"]
    try:
        run = subprocess.run([*binary, "--no-pager", "-c", "protocol.allow=never", "-C", str(repo), *args],
                             capture_output=True, timeout=5, check=False,
                             env={"PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                                  "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"})
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError("The local Git reader could not run. Install Git or check the sample repository.") from exc
    if run.returncode != 0:
        raise ValueError(f"Git {args[0]} could not read the requested local sample object or repository")
    return run.stdout


def _tree(repo: Path, commit: str) -> dict[str, str]:
    entries = {}
    for raw in _git(repo, "ls-tree", "-z", commit).split(b"\0")[:-1]:
        header, _, path = raw.partition(b"\t")
        match = re.fullmatch(rb"100644 blob ([0-9a-f]{40})", header)
        if path not in (b"app.py", b"activation.py") or match is None:
            raise ValueError("The sample commit must contain only regular, non-executable app.py and activation.py files")
        file_name = path.decode("ascii")
        if file_name in entries:
            raise ValueError("The sample commit has duplicate source entries")
        entries[file_name] = match[1].decode("ascii")
    if set(entries) != {SHELL, HANDLER}:
        raise ValueError("The sample commit must contain both app.py and activation.py")
    return entries


def _read_source(repo: Path, blob: str) -> bytes:
    size = int(_git(repo, "cat-file", "-s", blob).strip())
    if not 0 < size <= MAX_SOURCE_BYTES:
        raise ValueError("Sample source files must be nonempty and at most 16 KiB")
    source = _git(repo, "cat-file", "blob", blob)
    if len(source) != size:
        raise ValueError("Sample source blob length changed")
    return source


@dataclass(frozen=True)
class CommitReview:
    baseline_commit: str
    candidate_commit: str
    proposal: Proposal
    original: SampleSources
    candidate: SampleSources

    @property
    def review_sha256(self):
        return digest({"protocol": "patchtrial-commit-review/v1", "base": self.baseline_commit,
                       "candidate": self.candidate_commit, "proposal_sha256": self.proposal.digest,
                       "app_sha256": sha256(self.original.app).hexdigest(),
                       "original_sha256": sha256(self.original.activation).hexdigest(),
                       "candidate_sha256": sha256(self.candidate.activation).hexdigest()})

    def describe(self):
        before = self.original.activation.decode("utf-8").splitlines(keepends=True)
        after = self.candidate.activation.decode("utf-8").splitlines(keepends=True)
        return {"case_id": self.proposal.case.id, "baseline_commit": self.baseline_commit,
                "candidate_commit": self.candidate_commit, "changed_path": HANDLER,
                "review_sha256": self.review_sha256, "expected": asdict(self.proposal.expected),
                "diff": "".join(unified_diff(before, after, "baseline/activation.py", "candidate/activation.py"))}


def review_commits(repo: Path, base: str, candidate: str, case: str) -> CommitReview:
    if SHA1.fullmatch(base) is None or SHA1.fullmatch(candidate) is None:
        raise ValueError("Provide full lowercase 40-character Git commit IDs, not branch names or abbreviated revisions")
    if base == candidate:
        raise ValueError("Choose a candidate commit different from the baseline")
    root = repo.resolve(strict=True)
    top = _git(root, "rev-parse", "--show-toplevel").rstrip(b"\n")
    if top != os.fsencode(root):
        raise ValueError("Specify the root of the trusted two-file sample repository")
    for commit in (base, candidate):
        if _git(root, "cat-file", "-t", commit).strip() != b"commit":
            raise ValueError("Both object IDs must identify commits")
    header = _git(root, "cat-file", "commit", candidate).partition(b"\n\n")[0]
    parents = [line.removeprefix(b"parent ") for line in header.split(b"\n") if line.startswith(b"parent ")]
    if parents != [base.encode("ascii")]:
        raise ValueError("The candidate must be a single direct child of the reviewed baseline")
    original_tree, candidate_tree = _tree(root, base), _tree(root, candidate)
    if original_tree[SHELL] != candidate_tree[SHELL]:
        raise ValueError("app.py must remain unchanged; only activation.py may differ")
    if original_tree[HANDLER] == candidate_tree[HANDLER]:
        raise ValueError("The candidate must change activation.py")
    app = _read_source(root, original_tree[SHELL])
    original_handler = _read_source(root, original_tree[HANDLER])
    if app != (APP / SHELL).read_bytes() or original_handler != (APP / HANDLER).read_bytes():
        raise ValueError("The baseline must match the bundled synthetic sample, not a different application")
    candidate_handler = _read_source(root, candidate_tree[HANDLER])
    try:
        candidate_handler.decode("utf-8")
    except UnicodeError as exc:
        raise ValueError("The candidate handler must be reviewable UTF-8 source") from exc
    return CommitReview(base, candidate, propose(case), SampleSources(app, original_handler), SampleSources(app, candidate_handler))
