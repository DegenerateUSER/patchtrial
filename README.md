# PatchTrial

## Vibe-a-thon judging

- [Open the judge walkthrough (no sign-in)](https://degenerateuser.github.io/patchtrial/judge/)
- [Reproduce the Synapse PR review from a clean clone](#reproduce-the-reviewed-pr-flow-from-a-clean-clone)
- [Pitch deck (PDF)](docs/judging/patchtrial-pitch.pdf)
- [70-second recorded demo (MP4)](https://raw.githubusercontent.com/DegenerateUSER/patchtrial/main/docs/judging/patchtrial-demo.mp4)
- [Source snapshot at submission](https://github.com/DegenerateUSER/patchtrial/tree/120b28664de489bb5f03a0890db5392bff7383f6)

The [Linux QA results](https://degenerateuser.github.io/patchtrial/judge/#synapse-qa) include six downloadable receipts for Datasette #1980 and Kanboard #5376. Separately, the clean-clone Apple Silicon CLI quickstart covers the held-out [Datasette #512 / PR #2985](https://github.com/simonw/datasette/pull/2985).

| Held-out trial | Verdict | App dispatches |
| --- | --- | ---: |
| Upstream fix | VERIFIED | 2 |
| Same-tree no-op | HOLD · original behavior reproduced | 2 |
| Stale Synapse catalog | HOLD · catalog mismatch | 0 |

Earlier Linux QA also verified Datasette #1681 and Kanboard #5376 through named browser approval. Both saved receipts matched their original downloads after restart.

The deck, recording and current `main` are available for the December 6 follow-up. The link above preserves the original source snapshot.

### Read-only judge walkthrough

With frontend dependencies installed, build the production export and serve it on loopback from the repository root. This does not start the PatchTrial API or an isolated worker.

```sh
npm --prefix frontend run build
python -m http.server 18772 --bind 127.0.0.1 --directory frontend/out
```

Open `http://127.0.0.1:18772/judge.html`. No account is needed.

1. **Kanboard #5376:** the saved estimate goes from 0 h to 5 h; the move and automatic timer still work. Select **No-op control**: the MCP bridge still reports HTTP 200, PHP exits 0, and the tool reports a move, but the saved estimate is still 0 h. The verdict is **HOLD**, not VERIFIED.
2. **Datasette #1681:** `> 3.5` goes from no rows to row 6, and `> -2` goes from no rows to rows 2–6. The `> 2` control still returns rows 5 and 6.
3. **How we know** links to the upstream issue, pinned builds and generated tool. **Offline check & PR summary** provides a copyable command, a labeled draft and the expected SHA-256. The receipt JSON downloads are deterministic synthetic samples.

From an installed PatchTrial checkout, verify the included Kanboard fix without starting a service:

```sh
python -m patchtrial verify-receipt frontend/public/judge-samples/kanboard-fixed.json \
  --sha256 f45ea4d8046e1869e286c5db7dd25a661466c17ce0d9843c01b3bcb15b82d721 --format markdown
```

Use the matching file and digest from the [sample manifest](frontend/public/judge-samples/manifest.json) for the other cases. The manifest preserves the CLI Markdown verbatim; the UI's copied and downloadable PR drafts add an explicit synthetic label. A matching digest checks exact bytes, and verification recomputes the verdict from those bytes. Neither is a signature or evidence of a live run. A valid HOLD sample verifies successfully but is not a passing fix. The recorded projection alone cannot be verified as a team receipt.

| Evidence | Measured scope | What it covers |
| --- | --- | --- |
| Private website QA (summary only) | 2 approved runs, both VERIFIED at 7/7 | Kanboard #5376 and Datasette #1681; original downloads matched after restart. No private receipts are included here. |
| Frozen historical benchmarks | 14 distinct captures across 5 apps; 50 documented MCP calls | Datasette 5, FreshRSS 4, Healthchecks 1, Kanboard 2, Linkding 2. These are curated bench captures, not 14 website runs. The two website cases also occur in this corpus; don't add the counts. |
| Synthetic walkthrough downloads | 3 receipts: 2 VERIFIED and 1 HOLD, spanning 2 cases | Offline recomputation and a no-op that stays at 0 h; not new app executions. |
| Archived public projection | 1 recorded Kanboard walkthrough | Redacted observed presentation and a rejected comparator input, not a downloadable team receipt. |

The historical counts come from the frozen corpus index (SHA-256 `4f1b7a5aa07cd9aa1923e0a2b7585a82917d016f39c2211b94976d0e254fe051`). The table includes aggregate metadata only.

## What PatchTrial does

**The alert went green. The customer was still stuck.** PatchTrial replays an approved activation case on three disposable builds of a sample SaaS. A patch that hides the error returns `200 OK` but gets rejected because no workspace was saved. A corrected candidate passes only after both attempts leave exactly one active, correctly owned workspace. This is an incident-specific verification result, not permission to merge.

For the private team workflow, see [Connect a GitHub issue inbox](TEAM-CONSOLE.md).

For read-only FastAPI changes, see [Discover and verify a new GET from source](scripts/discovery/README.md). This separate Linux ARM64 CLI uses Synapse's native discovery and a synthetic SQLite oracle, without an app-specific adapter.

## Run it

From the repository root, with `uv` and Python 3.14 available:

```sh
uv run --no-project --python 3.14 --with-requirements requirements.txt python -m patchtrial demo
```

That first dependency setup may require network access. Once the dependencies are installed, the demo has no model, API key, or remote runtime dependency. It uses the included, unmodified Synapse-generated server. A pinned virtualenv can run the same Python commands directly.

```sh
# Detailed, live evidence (digest, HTTP observations, MCP calls, and saved state)
uv run --no-project --python 3.14 --with-requirements requirements.txt python -m patchtrial demo --case archive --json
# All tests
uv run --no-project --python 3.14 --with-requirements requirements.txt python -m unittest discover -s tests -v
```

### Next.js browser console

From the repository root, with Node.js 22+ and npm available:

```sh
npm --prefix frontend ci
npm --prefix frontend run build
uv run --no-project --python 3.14 --with-requirements requirements.txt python -m patchtrial serve
```

Open `http://127.0.0.1:8765`. The Next.js App Router build exports into `frontend/out/`; the Python process serves the export and API on the same local origin. No Next.js server or model is needed at runtime in guided mode. Rebuild and restart after changing frontend code. Confirm TypeScript with `npm --prefix frontend run typecheck` after a build. The CLI works without the browser build.

Use a trusted local machine. Don't expose the console on your network or turn the runner into a service for untrusted candidate code. `--case control` is a meaningful negative control: it returns HOLD and exits 2 without testing candidates, because the reported failure did not occur.

For an opt-in local workflow that verifies a developer-supplied or locally generated Nova activation patch, see the [Workspace Patch Lab](docs/nova-patch-lab.md).

To preview a public issue and approve a scoped local replay for a reviewed case, see [Connect a GitHub issue](docs/issue-connect.md).

For GitHub access, developer-supplied branch or folder candidates, and model connections on your own runner, see [Run PatchTrial on your own machine](docs/self-host.md).

### Authenticated operator console

Create a private state directory and issue one credential per operator. Hand each operator their generated password through a private channel. The credential file stores only the digests.

```sh
install -d -m 700 ./private-state
python -m patchtrial operators --file ./private-state/operators.json reviewer
python -m patchtrial serve --state-dir ./private-state --operators-file ./private-state/operators.json
```

Open the loopback console and sign in with your operator name and generated password. For remote access, use an authenticated encrypted tunnel to the host’s loopback interface. Each operator controls their own proposals and approvals, and the service runs one trial at a time. `/api/approvals/recent` shows the approval audit. Each downloadable receipt identifies the approving operator and binds the approval to the reviewed expectation. Pending approvals expire on restart, and the audit and finished receipts remain available.

The authenticated console runs the same pinned synthetic fixtures. The historical adapter commands run separately from the browser console.

### Start from a demo notification

In **Choose an incident → Import a demo alert**, choose **Use demo alert** or paste one synthetic Grafana-format notification, then choose **Review pasted alert**. The console accepts only one untruncated `firing` alert for `WorkspaceActivationFailed` in `patchtrial-demo`, with a fingerprint and an activation/customer pair from the bundled failed fixtures. The request is limited to 16 KiB. Messages, annotations, and URLs are not used; only the reviewed references and fingerprint are bound to the approval. Importing never runs the trial by itself. A rejected import invalidates the previous approval.

This is a manual local import, not a connected Grafana contact point or a production webhook. Do not paste real alerts or credentials. The built-in incident picker still works without the import.

### Verify a reviewed local Git commit

This CLI path accepts a **trusted local copy of the two-file sample**, with `app.py` and the original `activation.py` from `sandbox_app/` committed at the Git root. Create a branch with one direct child commit that changes only `activation.py`. It is not a general sandbox for arbitrary code. The browser demo continues to use the bundled candidates.

From the PatchTrial repository, in the installed Python environment:

```sh
python -m patchtrial candidate review --repo "$SAMPLE_REPO" --base "$BASE_SHA" --candidate "$FIX_SHA" --case nova
# Read the emitted diff and expected outcome; copy review_sha256 only after reviewing them.
python -m patchtrial candidate verify --repo "$SAMPLE_REPO" --base "$BASE_SHA" --candidate "$FIX_SHA" \
  --case nova --reviewed-sha256 "$REVIEW_SHA256" --draft-pr ./candidate-pr.md
```

Use full lowercase commit IDs, not moving branch names. The runner reads the exact committed source blobs; it does not switch the working tree or execute uncommitted edits. A digest for a different case or commit won't run. The original build must reproduce the bug, and the candidate must save exactly one active workspace for the right customer on both attempts without breaking the healthy control. `REJECTED` and `HOLD` exit `2` and create no draft. A verified draft is a new local Markdown file; the command does not overwrite it, push a branch, open a PR, or authorize a merge.

### Compare captured benchmark evidence offline

```sh
python -m patchtrial.benchmark_verdict ./comparison.json
```

This checks a `patchtrial-functional-comparison/v1` packet from a trusted local capture workflow. It performs no replay, Git operation, model call, or network request. It compares the supplied commit and seed IDs and checks the observations against the supplied control, baseline, and fixed expectations. `VERIFIED` means those fields match. The command cannot establish which code ran, whether the producer is authentic, or whether the expectations were independent. The verdict is not permission to run code or a stand-alone merge gate.

The packet has `schema`, `case_id`, `baseline_commit`, `reference_commit`, `seed_sha256`, `expectations` (`control`, `baseline`, `fixed`), and `builds` (`baseline` and `reference`, each with exactly `commit`, `seed_sha256`, `control`, and `outcome`). Expectations are nonempty JSON objects. The baseline and fixed expectations describe the same check fields with different values. Comparisons require exact fields and values. In particular, `1` (integer) and `1.0` (decimal) are different, so use consistent numeric forms in expectations and observations. Duplicate keys, nonfinite numbers, and decimal literals that lose value when round-tripped are rejected. Input is limited to a 256 KiB file with at most 64 levels of nesting. Exit codes: `0` for `VERIFIED`, `2` for `HOLD` or `REJECTED`, `1` for invalid input. The digest covers canonical JSON for the supplied packet; it is not a signature.

### Replay curated historical bugs through the same Synapse tool

The opt-in [benchmark CLI](benchmarks/README.md) runs pinned Linkding bookmark-import, Datasette numeric-filter and FreshRSS unread-count comparisons through a shared local capture bridge. FreshRSS uses a separate PHP-based command; the two-case Python suite keeps its existing prerequisites. Each app supplies fixed operations and its own independent outcome check. This is not a console feature or a runner for untrusted repositories.

## How it works

1. Choose a **synthetic** alert and review the exact business expectation. The browser holds an approval bound to the expectation digest; the CLI automatically uses its bundled fixture for a reproducible demo.
2. Generate a seed SQLite file, copy it for each build, and launch the fixed app shell with one of three labeled **prewritten** implementations. The sandbox processes do not inherit the operator's environment and have no integrations. They are local process isolates, **not** a security boundary for untrusted code.
3. The MCP client invokes the same Synapse-generated `activate` tool in each session. `ENDPOINT_BASE_URL` points at that session's loopback observer; it records actual upstream HTTP status. The sample route and tool surface stay the same. Both replays and an independent healthy control must be accounted for.
4. A separate read-only SQLite checker tests row count, status, and ownership after each request. A tool error, failed healthy control, or unreproduced baseline is not a verified fix. The report includes seed, build, and approval digests; validations apply only to this case.
5. The second generated tool, `get_recovery_job`, inspects three previous jobs on the corrected fixture. The results are **leave alone**, **candidate for retry**, or **needs review**. There is no retry button or external recovery write.

## Synapse setup

The CLI scanned the sample application's HTTP routes in Auto mode. We chose `POST /activations/{activation_id}` to replay the actual operation and `GET /recovery-jobs/{job_id}` to read consequences. The process-only `/health` route is not an agent tool. We do not use Synapse as a log collector or verdict calculator.

Regenerate with Node.js 20+ and npm (use the isolated test environment if available):

```sh
uv run --no-project --python 3.14 --with-requirements requirements.txt python -m patchtrial.generate
```

The command pins Synapse CLI `0.1.9`, selects only those two routes, and uses plain local Auto (without Smart Names or an LLM call). The generated Python is included for the reproducible demo. See [FINDINGS.md](FINDINGS.md) for the separate discovery probe and its limitations.

### Reproduce the reviewed PR flow from a clean clone

Use a native Apple Silicon Mac with Homebrew `node` (and npm), `uv`, and `python@3.14`, plus Apple Git and `sandbox-exec`. Kanboard alone also needs Homebrew PHP with PDO SQLite at `/opt/homebrew/bin/php`. The first setup uses public npm, PyPI and GitHub; it needs no GitHub App, model, secrets, or private QA artifacts. Run this from a trusted checkout containing this quickstart:

```sh
/opt/homebrew/bin/python3.14 scripts/bootstrap-synapse-review.py .replay/clean
runtime="$PWD/.replay/clean"
python="$runtime/venv/bin/python"
synapse="$runtime/synapse/node_modules/@2ndbrainlabs-ai/synapse-cli/dist/index.js"
inputs="$runtime/inputs"
```

The output directory must be new. Continue only after the script exits `0`. It uses the locked npm dependency tree without lifecycle scripts, hash-locked Python wheels, the official Synapse 0.1.9 entrypoint pin, and exact Git/archive pins. If setup fails, investigate the error and choose a new output directory; do not reuse partial inputs or substitute an unpinned dependency. The launcher checks the declarations and freshly generated server against their artifact pins before making a real MCP `tools/list` request. The runner repeats discovery and compares it against the approved catalog before the single permitted tool call.

```sh
umask 077
evidence="$runtime/evidence"
mkdir "$evidence"
"$python" -B -m patchtrial review-pr review --case datasette-512 --candidate fix \
  --synapse-cli "$synapse" --review-inputs "$inputs" > "$evidence/fix-proposal.json"
```

Open the saved proposal and review the exact commits, expected behavior, and generated catalog. Copy its `review_sha256` into `REVIEW_SHA256`. This only approves the local replay, not a merge or deployment.

```sh
"$python" -B -m patchtrial review-pr run --synapse-cli "$synapse" --review-inputs "$inputs" \
  --proposal "$evidence/fix-proposal.json" --reviewed-sha256 "$REVIEW_SHA256" \
  --receipt "$evidence/fix.json"
# Use the receipt_sha256 printed by the run (not the proposal digest).
"$python" -B -m patchtrial verify-receipt "$evidence/fix.json" \
  --sha256 "$RECEIPT_SHA256" --format markdown
```

The held-out [Datasette #512 / PR #2985](https://github.com/simonw/datasette/pull/2985) compares the attribution in the main page content, not the global footer. Expect **VERIFIED** for the upstream fix and **HOLD** for `--candidate noop` (a separately executed, byte-identical baseline tree). Use new proposal and receipt filenames for each replay. A CLI HOLD exits `2`; the offline command still succeeds when it independently recomputes that valid HOLD. A checksum is not a signature.

To exercise the stale control, create a dedicated mode-`0700` directory and a mode-`0600` `selector.json` containing `{"datasette-512":"A"}`. Pass `--heldout-catalog-selector "$selector"` to both `review` and `run` (where `selector` is the absolute path to the file). Review a fresh fix proposal under A. Before running it with the unchanged approval digest, atomically replace the selector in the same directory with a mode-`0600` file containing `{"datasette-512":"B"}`. B is a separately pinned, description-only contract revision. Expect **HOLD / STALE_SYNAPSE_CATALOG**, no tool call and zero app dispatches. Restore A afterwards and verify the stale receipt offline too.

The same bootstrap stages the `datasette-1980` and `kanboard-5376` inputs for their existing local CLI workflows. The held-out case is not enrolled in the team inbox. This quickstart uses the existing macOS Seatbelt isolation for reviewed code and is not a sandbox for arbitrary PRs or a reconstruction of the private Linux rootless-Podman image. The [authenticated team console](TEAM-CONSOLE.md) is separate; its Linux image, vendor, and isolation checks are unchanged.

### Standalone Linux ARM64 trial: Linkding #1100

The [Linkding #1100 replay notes](scripts/linkding-1100/README.md) cover a synthetic, authenticated, read-only bundle listing. The parent returned `404`; the landed build returned the SQLite-verified ordered list through one generated Synapse MCP call. The same-tree and stale-catalog controls held. This adapter runs separately from the operator console and team worker.

## Built vs. planned

- **Built:** Next.js operator console with manual demo alert intake, deterministic guided replay, standalone CLI with trusted sample commit verification and local draft evidence, real Synapse MCP, independent persisted-state checker, and read-only historical job triage.
- **Experimental local planner:** with a separately started loopback model server supporting schema-constrained `/v1/chat/completions`, run `python -m patchtrial serve --model-port 18091 --model qwen2.5-0.5b-instruct` in the same Python environment. Default runs are guided. The optional model cannot approve or decide the verdict. It is not called for the known healthy fixture, and a malformed or mismatched proposal cannot be approved. One Nova model-assisted trial passed; a later completion probe observed invented references for Archive and Quarry. Treat this as experimental, not a general diagnosis capability or a reliable live-demo default.
- **Not shipped:** autonomous diagnosis, real Grafana, live candidate generation, voice, real GitHub PRs, deployment, or production recovery.
- **Compatibility:** only this Python/SQLite sample is validated. A new adapter needs a supported API, reproducible safe inputs, a disposable clone with external effects disabled, and an authoritative state assertion. Load, race, UI, and security incidents may need a different verification strategy.

Do not represent a guided run as an LLM run. A model proposal is separate from approval, actual MCP operations, and the persisted-state verdict.
