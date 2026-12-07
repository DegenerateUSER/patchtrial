# Nova Workspace Patch Lab

This optional local console verifies one bounded change to the bundled synthetic Nova activation handler. The existing guided three-build demo is unchanged. This is not a tool for running arbitrary patches or repairing an arbitrary repository.

## Start a separate local console

Use the repo's Python dependencies, `npm --prefix frontend ci`, and `npm --prefix frontend run build`. On a free port, with a **new private state directory**:

```sh
umask 077
STATE=$(mktemp -d "${TMPDIR:-/tmp}/patchtrial-nova.XXXXXXXX")
.venv/bin/python -B -m patchtrial serve --port 18771 --state-dir "$STATE" --patch-lab
```

For local generation, add `--patch-model-port 18091 --patch-model qwen2.5-coder-1.5b-instruct` if that alias is served by a trusted offline OpenAI-compatible runtime. The lab sends one bounded schema-constrained request to the configured loopback port with no authentication, proxy, or remote fallback. Without a provider, developer mode is still usable. Do not replace the presentation server or reuse its state.

## Review and replay

1. Open `http://127.0.0.1:18771` and choose **Workspace Patch Lab**. Lock the expected outcome: one active, correctly owned workspace after each of two Nova attempts. The lab reproduces the stock failure with a healthy control before allowing a candidate.
2. Choose **Use a developer’s patch** and paste one full `perform_activation` function, or choose **Generate a patch with PatchTrial**. A developer submission makes zero model calls. Generation asks the model to select a bounded statement edit offered from the actual pinned baseline, then applies only that edit. It does not use a prewritten corrected handler.
3. Review the normalized diff and exact candidate SHA-256, then select **Approve review and replay**. The pinned stock shell and bundled generated Synapse entrypoint execute the same activation twice from a clean private seed; an independent SQLite reader checks each attempt. An ineffective patch returning HTTP 200 still cannot pass. Changing source clears the candidate and result without changing the locked expectation.
4. Download the full JSON receipt and record the displayed checksum. The private journal preserves lock, baseline, exact model exchange when used, review and final receipt. The browser does not keep handler bodies in settings or browser storage.

```sh
.venv/bin/python -B -m patchtrial verify-patch-lab RECEIPT.json --sha256 EXACT_DOWNLOAD_SHA256
```

The offline command recomputes the approved bindings and verdict from saved observations without calling the model or starting the app. It is not a cryptographic attestation of who produced the receipt. A **VERIFIED** result applies only to this synthetic fixture and exact handler, not to deployment, merge approval, or other failures.
