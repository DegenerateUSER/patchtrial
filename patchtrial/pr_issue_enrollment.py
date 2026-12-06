"""Read-only GitHub metadata for the built-in Datasette #1980 enrollment."""
from hashlib import sha256
import json
import os
from pathlib import Path
import stat


CASE_ID = "datasette-1980"
REPOSITORY = "simonw/datasette"
REPOSITORY_ID = 107914493
ISSUE_NUMBER = 1980
GITHUB_ID = 1524867951
ISSUE_URL = f"https://github.com/{REPOSITORY}/issues/{ISSUE_NUMBER}"
SOURCE_KIND = "github-issue-snapshot"
SNAPSHOT_SHA256 = "8923afee3e6ac078e82e23f58ce58cc9d2b53c42b469cd4ec573b7110e36131d"
SNAPSHOT_PATH = Path(__file__).with_name("pr_contracts") / "datasette-1980-issue.json"


def datasette_snapshot_source(team_id: str) -> dict:
    """Return the exact proposal evidence from a checked local snapshot, not a live fetch."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(SNAPSHOT_PATH, flags), "rb") as snapshot:
        if not stat.S_ISREG(os.fstat(snapshot.fileno()).st_mode):
            raise ValueError("Expected a regular bundled Datasette issue snapshot")
        raw = snapshot.read(4096)
    if sha256(raw).hexdigest() != SNAPSHOT_SHA256:
        raise ValueError("The built-in Datasette issue snapshot does not match its SHA-256 pin")
    issue = json.loads(raw)
    if (issue["number"], issue["id"], issue["html_url"]) != (ISSUE_NUMBER, GITHUB_ID, ISSUE_URL):
        raise ValueError("The built-in Datasette issue snapshot does not match its GitHub identity")
    return {"kind": SOURCE_KIND, "team_id": team_id, "repository": REPOSITORY, "repository_id": REPOSITORY_ID,
            "number": ISSUE_NUMBER, "github_id": GITHUB_ID, "url": ISSUE_URL, "title": issue["title"],
            "state": issue["state"], "updated_at": issue["updated_at"], "snapshot_sha256": SNAPSHOT_SHA256}
