# PatchTrial self-host API — UI contract v1

Opt-in, same-origin local console; prefix `/api/self-host`. JSON POSTs require `Content-Type: application/json`. IDs are 32 lowercase hex characters; values ending `_sha256` are 64 lowercase hex characters. Git commit and Git tree IDs are 40 lowercase hex characters. Treat all GitHub and pasted text as plain text, not HTML, prompts, commands or instructions. There is no API for credentials, installation, remote writes, or arbitrary execution.

## 1. Capability discovery — `GET /api/self-host`

```json
{
  "enabled": true,
  "github_mode": "anonymous",
  "recipe": {"id": "datasette-1681", "verification_available": true},
  "local_snapshots": [{"id": "datasette-review"}],
  "model": {"available": false, "reason": "Model drafting is not configured."}
}
```

`github_mode` is `anonymous`, `gh`, or `app`, selected only by the operator at startup. An empty `local_snapshots` array means local source is not configured. A missing feature returns 404. No authentication account details, paths, or credentials are returned.

## 2. Repo and bug intake — `POST /api/self-host/intake`

```json
{
  "repository_url": "https://github.com/simonw/datasette",
  "baseline": {"kind": "commit", "value": "f40d838429f0c3ef963bb1561024b630f5f24804"},
  "bug": {"kind": "github_issue", "url": "https://github.com/simonw/datasette/issues/1681"}
}
```

Baseline can also be `{"kind":"branch","value":"main"}`; branch names are literal and resolved to exact commit and tree IDs. An explicit commit must be a full lowercase SHA. For paste use `"bug":{"kind":"pasted","title":"…","description":"…"}` (title 1–256 chars, description 1–4000 chars). Unknown repositories, issue IDs, unreviewed baselines, and pasted bugs stay drafts. An ordinary branch name outside the vetted comparison is **not** a reason to execute it.

Response keys:

- `status`: `PROPOSED` or `NEEDS_RECIPE`; `reason`: display text.
- `repository`: `{id, repository, url, default_branch, private}`; `repository` is canonical `owner/repo`.
- `baseline`: `{kind, value, commit, tree}`. Show the resolved commit (not just the requested branch).
- `bug`: for GitHub, `{kind:"github_issue", github_id, number, repository, url, title, state, updated_at, description}`; for paste, the submitted `{kind,title,description}`.
- `plan`: `{case_id, source, baseline_commit, reference_commit, fixture_sha256, synapse_sha256, lockfile_sha256, expectations, steps}` for the exact reviewed recipe; otherwise `null`.
- `proposal_id`, `proposal_sha256`: strings only for a matched plan, else `null`. A draft cannot directly create an approval or run a test. A supported draft can request a recipe suggestion with explicit consent.

## Optional model-assisted recipe match — `POST /api/self-host/draft-plan`

For a draft on the reviewed public Datasette baseline, intake returns `draft_id` and `draft_sha256`. Check provider setup with `draft_models` from capability discovery. After the operator consents, submit those IDs with `provider` (`codex` or `openai`) and `consent: true`. Only the report title and description go to the chosen provider. It may select the reviewed numeric-filter recipe or decline. The response carries the usual intake result and a provenance digest. A positive match still needs the normal plan and candidate approvals. No provider text becomes a command or runtime input. No model call is made for an unregistered baseline.

## 3. Approve exact plan — `POST /api/self-host/approve`

Request `{ "proposal_id": "…", "proposal_sha256": "…" }`. Returns `{approval_id, approval_sha256, sources}`. `sources.developer` has `{available, reason, kinds}` (`kinds` contains `github_branch` and, when configured, `local_snapshot`); `sources.model` has `{available, reason}`. Approval alone does not resolve a candidate or execute a test. Show fix choices only after approval.

## 4. Resolve developer candidate — `POST /api/self-host/candidate`

```json
{
  "approval_id": "…",
  "approval_sha256": "…",
  "source": "developer",
  "developer": {"kind": "github_branch", "branch": "my-fix"}
}
```

Or send `"developer":{"kind":"local_snapshot","snapshot_id":"datasette-review"}`. The branch must be in the same repository and differ from the baseline branch/commit. Local selection is by operator-defined ID, never a client-supplied path. Both a bare Git snapshot (`--self-host-snapshot ID GIT_DIR COMMIT`) and an enrolled working folder (`--self-host-folder ID PATH`) use the same `local_snapshot` request. The folder's tracked bytes and executable modes must match the reviewed reference tree. Resolution is read-only and does **not** execute the candidate or run Git commands in the folder. A different, legitimate Git commit can be shown but cannot be run by this profile.

Response: `{status, reason, source, approval_sha256, candidate, candidate_id, candidate_sha256}`. `status` is `READY_FOR_VERIFICATION` or `NOT_REVIEWED`. `candidate` contains `{kind, branch, snapshot_id, commit, tree}` (`branch` or `snapshot_id` is null when not applicable). Only the reviewed candidate has non-null `candidate_id` and `candidate_sha256`. Show the exact candidate commit and tree. Any new candidate selection revokes the previous candidate review. Model draft integration is a separate backend adapter; until configured, `source:"model"` is unavailable, and it never reads arbitrary issue content or runs generated commands.

## 5. Verify the selected candidate — `POST /api/self-host/verify`

Request `{approval_id, approval_sha256, candidate_id, candidate_sha256}`. The server consumes that pair once before invoking the fixed, staged local runner. Returns `{status, reason, observed, mcp_calls, receipt_id, receipt_sha256, approval_sha256, candidate_sha256, decision_sha256}`. `status` is `VERIFIED` or `HOLD`; evidence fields can be `null` when the run did not produce complete evidence. Do not display a null observation or call count as zero. Never retry an ambiguous verify automatically.

`GET /api/self-host/receipts/{receipt_id}` downloads exact private local JSON. `X-Receipt-SHA256` matches the checksum returned by the verification response. The receipt binds repository/issue identity, baseline commit/tree, approval, selected source/commit/tree, decision and actual runner evidence. For a local selection it records only the enrollment ID and resolved fingerprints, never the folder path. No GitHub response dump, pasted description, credentials or filesystem paths in receipts.

## Limits and setup status

- The only executable developer profile initially is the reviewed **Datasette #1681** numeric-filter comparison, baseline `f40d838429f0c3ef963bb1561024b630f5f24804`, reference `82ed8d47f9c45c3ca3a28f58c66efdcf0e3640fd`, using staged trusted Git objects, a preinstalled pinned runtime and the existing read-only synthetic SQLite/Synapse check. GitHub issue identity and the reviewed source fingerprints must match; a moving branch is never passed to the test runner. This is not a generic repo interpreter.
- The local console is single-operator. A new intake revokes pending choices; a superseded/expired approval or mismatched digest returns 409. Other errors use `{"detail":"…"}`; 422 invalid input, 403 out-of-scope App repo, 404 not found or disabled, 429 bounded provider rate limit, 502 provider error, 503 unavailable runtime/credential source. No browser credential fields. Use 429 as a wait state, not an automatic retry.
- `gh` means an explicitly selected installed, signed-in GitHub CLI account used only as the server’s credential source. `app` means an externally provisioned, expiring installation credential with read-only Metadata/Contents/Issues permissions and an explicit repository allowlist. Both modes require local console sign-in. This API does not install the App, run OAuth, store its key, or mint tokens. Credentials are never sent to the browser or to the test runtime. See [self-host setup](self-host.md) for startup flags.

### Verified scope

The public Datasette #1681 browser acceptance used anonymous GitHub intake and an enrolled working folder, and verified the pinned comparison with six MCP calls. The downloaded receipt was checked offline against both staged source archive hashes and the actual test observations. Branch resolution and the two authenticated GitHub modes were tested with simulated responses; no live private account, GitHub App installation, or authenticated branch replay was tested.
