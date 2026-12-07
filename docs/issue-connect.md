# Connect a public GitHub issue

This optional local screen reads public GitHub issue metadata, suggests a reproduction plan only when a reviewed local recipe matches, and asks before running that recipe. It is separate from the team inbox and the bundled Nova model demo. No GitHub credentials are used and the feature never writes to GitHub.

## Run locally

Build the console (`npm --prefix frontend ci` and `npm --prefix frontend run build`) and install the project's Python requirements in `.venv`. Prepare **only** the staged Datasette runtime and local Git objects described under [`Run locally` in the historical benchmark guide](../benchmarks/README.md#run-locally): use `benchmarks/locks/datasette.txt` with required hashes and no source builds, and materialize the exact reference `82ed8d47f9c45c3ca3a28f58c66efdcf0e3640fd` with its direct parent `f40d838429f0c3ef963bb1561024b630f5f24804`. Install and fetch separately, before starting the console; issue URLs never become runtime paths, commands or fetch arguments.

```sh
umask 077
STATE=$(mktemp -d "${TMPDIR:-/tmp}/patchtrial-issue-connect.XXXXXXXX")
.venv/bin/python -B -m patchtrial serve --port 18773 --state-dir "$STATE" \
  --issue-connect --issue-datasette-git-dir "$DATASSETTE_GIT" \
  --issue-datasette-python "$DATASSETTE_PYTHON" --patch-lab
```

Set `DATASSETTE_GIT` to the staged bare repo directory and `DATASSETTE_PYTHON` to the staged venv's `bin/python`. Without those two options, preview and plan approval work but the developer replay is unavailable. For a separately trusted offline Nova provider, add `--patch-model-port 18091 --patch-model qwen2.5-coder-1.5b-instruct`. Do not reuse another console's port or state.

1. On `http://127.0.0.1:18773`, open **Connect a GitHub issue**, paste `https://github.com/simonw/datasette` and `https://github.com/simonw/datasette/issues/1681`, and fetch the preview. The GET verifies the issue and repository identity. The matched plan comes from the local recipe, not the issue description or a model.
2. Review the expectation and two exact commits. **Approve reproduction plan** records the snapshot and plan digests without launching the app. Only the known pinned upstream developer candidate is available for Datasette. For local generation or a pasted handler, open the separate **Nova Patch Lab** demo; it does not use the imported issue.
3. Choose the developer candidate and run the reviewed replay. Datasette's fixed Synapse bridge and synthetic SQLite benchmark read `> 2`, `> 3.5` and `> -2` on both pinned builds. The control stays `[5,6]`, and the fixed decimal and negative results are `[6]` and `[2,3,4,5,6]`. A real receipt contains the approved issue/plan, selected candidate, generated MCP observations and local comparator verdict. Save the downloadable JSON and its displayed SHA-256. This verifies only the scoped local comparison, not GitHub CI, arbitrary repair, or permission to merge.

Only normalized HTTPS GitHub repo and `/issues/<number>` URLs are accepted. No redirects, linked requests, credential lookups or executable issue text. Unsupported issues remain drafts marked **Needs a reproduction recipe**. An approval cannot be reused, and a new preview revokes pending approval. A failed runner holds; it never substitutes a prior result.

## Future VPS watch and approval queue (design only)

Keep watching separate from execution. A read-only watcher could poll an explicit repo allowlist with conditional requests and rate-limit backoff, deduplicate using immutable issue IDs, detect state or content changes, and enqueue display-only snapshots. Match only enrolled recipes and invalidate approvals when the snapshot, recipe, inputs or expected outcome changes. An operator reviews and approves one snapshot, exact candidate and runner version. A private, bounded worker pulls only that authorized job, runs with no write credentials, and records the decision and result. Unknown issues stay in triage; watching must never trigger automatic repair, merge or deployment. No watcher, subscription, VPS configuration or background worker is shipped by this change.
