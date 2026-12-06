# PatchTrial team console

## Report, review, run

Report bugs in the team's connected GitHub repository. On the PatchTrial sign-in screen, use the reviewer name and password provided by your administrator. Open **Team issue inbox** and refresh the source. Each issue shows whether the administrator has enrolled a reviewed replay recipe. The browser session is confined to the tab and expires after four hours. Select **Sign out** in the console header to end it. API clients can still authenticate with the existing operator credential over the private connection.

For an eligible issue, open **Review replay**. The screen shows the baseline and reference commits, the pinned worker image, and the expected observations. Approve that plan and start the isolated replay. The evidence view records the independent checks and who approved the run. Download the JSON receipt for the exact recorded evidence.

## Check a downloaded receipt offline

Save the exact downloaded JSON bytes and the expected `X-Receipt-SHA256` from the download through a trusted channel. From a local checkout containing the pinned fixtures, run:

```sh
python -m patchtrial verify-receipt /path/to/receipt.json --sha256 "$EXPECTED_SHA256"
python -m patchtrial verify-receipt /path/to/receipt.json --sha256 "$EXPECTED_SHA256" --format markdown
```

Use a regular local file and an exact 64-digit lowercase SHA-256. The checker opens the file read-only. It recomputes the saved proposal and approval digests, compares the review to the built-in pins, and evaluates the retained observations against the local fixtures. Supported inputs are complete Datasette receipts and typed Kanboard team receipts. A consistent `HOLD` with sufficient evidence exits 0 with verdict `HOLD`; malformed, unsupported, incomplete, inconsistent, or digest-mismatched files are rejected with no summary. Archived demo projections are not team receipts.

Offline checks do not rerun the applications, prove the worker's isolation or identity, validate who signed in, or establish that a receipt came from GitHub or the private journal. A hash from the same potentially modified file is not an independent reference. The browser's **PR summary** uses the same checker on saved journal bytes and copies Markdown only; it does not create or submit a PR. The text omits private tracker, reviewer, approval, run, worker and filesystem details.

## Reviewed replay flow

```mermaid
flowchart LR
  A[GitHub issue] --> B{Reviewed recipe}
  B -->|Available| C[Lock the observed expectation]
  B -->|Pending| D[Issue stays in the inbox]
  C --> E[Named operator approval]
  E --> F[Network-disabled Linux worker]
  F --> G[Independent state comparison]
  G -->|Control and reference match| H[Verified receipt]
  G -->|Evidence is inconclusive| I[Hold receipt]
```

The console supports the reviewed Datasette decimal-filter regression (`datasette-1681`) and the Kanboard task-estimate regression (`kanboard-5376`). With a version 2 configuration, both can appear under **Reviewed cases** even if a tracking issue is not on the current issue page. Choosing a case fetches and verifies its enrolled issue identity before showing the recipe; a new selection replaces that operator's previous proposal and unused approval. The same named approval, isolated-worker slot, journal, and download apply to both. The older single-case and metadata-only configurations still work.

## Set up a team

1. Create a dedicated GitHub App. Grant read access to Issues and install the app only on the team's selected repository. Record the repository's immutable ID and the GitHub App installation ID. Place the private key in an operator-owned service directory with mode `0600`.
2. On a Linux Arm VM, run rootless Podman under a dedicated service account with cgroup v2 CPU, memory, and PID limits. Build the pinned worker described in [the worker guide](team-worker/TEAM-WORKER.md). Record the full local image ID. The console checks that the local image and isolation settings are available.
3. Create a fresh state directory and issue one operator credential per person.

```sh
install -d -m 700 ./team-state
python -m patchtrial operators --file ./team-state/operators.json reviewer
```

4. Save the team configuration as `team.json`, mode `0600`. The values below are illustrative. A metadata-only installation can omit `reviewed_issue` and `worker_image_id`.

```json
{
  "version": 1,
  "team_id": "my-team",
  "repository": "owner/repository",
  "repository_id": 123456789,
  "operator_names": ["reviewer"],
  "github_app": {
    "client_id": "<GitHub App client ID>",
    "installation_id": 12345678,
    "private_key_file": "/opt/patchtrial/github-app.pem"
  },
  "reviewed_issue": {
    "number": 42,
    "github_id": 1234567890,
    "case_id": "datasette-1681"
  },
  "worker_image_id": "<sha256:full-local-podman-image-id>"
}
```

To opt in to the picker, use `"version": 2` and replace both top-level `reviewed_issue` and `worker_image_id` with the following field. Use real issue numbers and immutable issue IDs from the **same connected tracking repository**, and the matching full local worker image IDs. Do not copy these illustrative values into QA.

```json
{
  "reviewed_issues": [
    {"number": 42, "github_id": 1234567890, "case_id": "datasette-1681", "worker_image_id": "<full Datasette image ID>"},
    {"number": 43, "github_id": 1234567891, "case_id": "kanboard-5376", "worker_image_id": "<full typed Kanboard image ID>"}
  ]
}
```

The version 2 list accepts one or two distinct reviewed recipes. An omitted image allows review, not approval or replay. Keep the same team and repository identifiers to retain existing receipts; no journal migration or GitHub permission change is needed. A canonical upstream repository can enroll only its own known upstream issue; use your team's Issues-read tracking repository to enroll both. An issue, PR, or request body cannot supply a recipe, commit, image, command, or fixture.

5. Build the console with `npm --prefix frontend ci` and `npm --prefix frontend run build`. Start it from the same environment as the installed PatchTrial packages.

```sh
python -m patchtrial serve --port 8765 --state-dir ./team-state \
  --operators-file ./team-state/operators.json --team-config ./team-state/team.json
```

The console listens on loopback. For a private pilot, each operator can forward that port over their team SSH connection and open `http://127.0.0.1:8765`. Back up the team journal separately from the worker image and GitHub key. Reopen a completed receipt after restart and restore before adding a team.
