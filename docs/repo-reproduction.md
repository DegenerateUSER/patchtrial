# Review a bug: generic Python reproduction (opt-in)

The experimental lane handles one operator-enrolled, **ordinary functional issue in a public GitHub repository** per console. It does not handle vulnerability reports, network services, arbitrary shell/test commands, or patches outside a predetermined Python source scope. Existing Datasette, Rich, PrettyTable and Nova demonstrations do not use this lane by default.

## Runtime contract

Operator configuration (not provided by the browser): an exact public GitHub repository and issue number, a full original commit, its Git tree ID, and a staged regular Git source tar with a SHA-256 pin. Configure a relative import root (`.` or e.g. `src`) and the exact existing Python files Nova may edit. Optional pre-staged pure-Python dependency archives must be separately pinned; no installation, builds, package index access, source checkout hooks, or issue-provided setup commands occur at runtime. Provide a supported Python interpreter using the normal server environment. For v1 the app runner is macOS Seatbelt: fail closed if the isolated process cannot be used. No project process gets home credentials, shell/tools or external network. The trusted Synapse MCP bridge runs outside the app subprocess; the operation gets only local data.

A reproduction is a `python-json-call/v1` plan: import a regular repository module, call a public synchronous function (or call a public method of an object constructed with the supplied JSON arguments), and compare its JSON result. The planned failing example specifies the expected behavior and the distinct reported actual value. A separate healthy control must match on both builds. Unknown dependency, exception, bad import, timeout, unreachable driver or invalid output is an infrastructure HOLD, never a reproduction. This version does not support arbitrary test modules, shell snippets, assertions about exceptions, or unreviewed source paths. The planner reads setup docs, CI, manifests, and functional test excerpts as text. It skips security workflows and vulnerability-specific test material when building that context. The workflow freezes the test data and runner before accepting any candidate.

### Stage and start

Review the issue text, its links, and the enrolled source before staging it. Select a regular Python project whose defect can be expressed as two JSON-returning local calls. The lane does not discover dependencies or decide whether a public report is safe based on keywords alone; the operator must screen it. Stage a **complete uncompressed Git archive** from the exact commit (no checkout required); confirm the Git tree and independently record the archive SHA-256. Submodules, symlinks, archives that omit tree entries (for example via `export-ignore`), native extensions, and packages that require writing beside their source are outside this lane. For dependencies, supply both `dependency_archive` and `dependency_sha256` only if needed; the archive root must contain the reviewed importable dependency directories/files, not wheels or a virtual environment. No install is run by PatchTrial.

Put the following fields in a local JSON file; replace placeholders with your actual pins and absolute archive path. Use the canonical lowercase GitHub `owner/repository`, a numeric issue number, full commit and tree IDs, import root `.` or a relative directory, and one or two importable existing production `.py` files (not tests or setup).

```json
{
  "repository": "owner/repository",
  "issue_number": 42,
  "commit": "<40 lowercase hex characters>",
  "tree": "<40 lowercase hex characters>",
  "archive": "/absolute/path/to/baseline.tar",
  "archive_sha256": "<64 lowercase hex characters>",
  "import_root": ".",
  "editable_paths": ["package/module.py"]
}
```

From a build with isolated frontend assets (`npm --prefix frontend run build`) and the normal PatchTrial Python dependencies installed:

```sh
umask 077
STATE=$(mktemp -d "$TMPDIR/patchtrial-reproduction-state.XXXXXXXX")
.venv/bin/python -m patchtrial serve --self-host --self-host-github anonymous \
  --port 18777 --state-dir "$STATE" \
  --self-host-reproduction-config /absolute/path/to/reproduction.json
```

Choose an unused loopback port. Open **Review a bug**, use the public GitHub issue URL and the full original commit, inspect the staged source, then review and approve the exact draft. A separately signed-in Codex CLI profile may be enabled by setting `PATCHTRIAL_CODEX_HOME` to its absolute directory and having `codex` on `PATH`; do not point this service at a personal profile. An OpenAI API provider is not needed for inspection or replay and must not be used without cost authorization. When no provider is configured the UI permits inspection, not drafting. An incorrect plan or an infrastructure failure yields `HOLD`; no repair is dispatched. Nova has at most two candidate attempts, each based on the original, and it does not push or publish anything.

## API contract for the UI

Prefix `/api/self-host/reproduction` (same origin). `GET` returns `{enabled, providers:{codex:boolean,openai:boolean}, kind}`; 404 if not enabled. Standard errors use `detail`. Bodies strict JSON. A single run and its hashes, not the browser, own what gets executed.

1. `POST /inspect` `{repository_url, issue_url, baseline_commit, ordinary_functional:true}` verifies eligibility and pins and returns `{run_id, context_sha256, status:"CONTEXT_READY", repository, issue, baseline_commit, tree, context_files:[{path,kind,sha256}], editable_paths:[string]}`. No model or running project code. Show context paths and the public report already in Review a bug.
2. `POST /plan` `{run_id, context_sha256, provider, consent:true}` drafts from the real issue and bounded pinned docs, manifests, CI, tests and source. Returns `{status:"PROPOSED", plan_sha256, plan:{kind,operation:{module,symbol,method},checks:[{id,input:{args,kwargs},expected,reported?}],rationale}, provenance}`. `method` is an empty string for a function; method calls use optional `input.call_args` and `input.call_kwargs`. IDs are `reported` then `control`; only `reported` has `reported`. There are no shell/URL/test-program fields. Review exact inputs, expected values, reported value, and editable paths.
3. `POST /baseline` `{run_id, plan_sha256, approve:true}` locks the exact reviewed plan and executes the original code; returns `{status:"REPRODUCED"|"HOLD",reason,baseline_sha256,baseline:{checks,synapse},can_revise_control,receipt_id?,receipt_sha256?}`. `checks` entries expose `id`, `status`, `actual`, `expected`, and `passed`. Infrastructure failures keep Nova locked. If only the healthy control was wrong, `POST /replan` with the exact `run_id`, `plan_sha256`, `baseline_sha256`, selected `provider`, and `consent:true` asks for one replacement control. The reported operation, input, wrong result, and expected result stay fixed. Approve the new plan before replaying it. The previous hold receipt remains downloadable.
4. `POST /nova` `{run_id, plan_sha256, baseline_sha256, provider, consent:true}` proposes bounded source-only edits with Nova and replays the *same* frozen plan on fresh copies. Returns `{status:"VERIFIED"|"HOLD",reason,baseline,attempts,receipt_id,receipt_sha256}`. Each attempt has `status`, `reason`, optional `files:[{path,diff}]`, optional `replay:{checks,synapse}` and provider provenance. Show all evaluated attempts, not just the last diff. Credentials are managed on the server only. Calling OpenAI requires configured access and explicit per-request consent; don't use it for this no-spend verification.
5. `GET /receipts/{receipt_id}` downloads private JSON with `X-Receipt-SHA256`. The journal binds issue and baseline identity, source/environment hashes, actual captured model provenance, approved change scope, plan hash, and before/after Synapse evidence. A saved answer is not a signed attestation, universal correctness claim, or GitHub action.

## Verified browser example

[sqlparse #842](https://github.com/andialbrecht/sqlparse/issues/842) reports that aligned formatting puts `ONLY` on its own line in a pagination clause. The browser run inspected upstream commit `7d5bbe37a381913c2e86c135833ce4329c642cd0`. Codex selected `sqlparse.format` and drafted the reported input and a healthy control. Synapse observed the exact wrong line break on the original. Nova changed the aligned indentation filter, and Synapse replayed both checks in a clean copy. Both passed on the first Nova attempt.

The first browser draft had an incorrect expected result for its healthy control. PatchTrial recorded a hold and kept Nova locked. A fresh draft supplied a passing control. Tests also cover the separate control-revision endpoint and its fresh approval requirement.

The downloaded receipt was checked against its checksum, staged Git tree, approved plan, Synapse observations, and candidate source bytes. With the same Nova patch, an independent isolated run passed 26 upstream formatter tests, five additional pagination inputs and two unchanged formatting controls. The browser receipt covers the checks in its own plan.
