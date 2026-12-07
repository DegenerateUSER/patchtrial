# Nova Workspace Patch Lab

This optional local console has two bundled repair cases. The workspace activation case reviews a single handler. The receipt formatting case tests bounded repairs across two source files, with Codex and automatic retries.

## Start a separate local console

Use the repo's Python dependencies, `npm --prefix frontend ci`, and `npm --prefix frontend run build`. On a free port, with a **new private state directory**:

```sh
umask 077
STATE=$(mktemp -d "${TMPDIR:-/tmp}/patchtrial-nova.XXXXXXXX")
.venv/bin/python -B -m patchtrial serve --port 18771 --state-dir "$STATE" --patch-lab
```

For local generation, add `--patch-model-port 18091 --patch-model qwen2.5-coder-1.5b-instruct` if that alias is served by a trusted offline OpenAI-compatible runtime. The lab sends one bounded schema-constrained request to the configured loopback port with no authentication, proxy, or remote fallback. Without a provider, developer mode is still usable. Do not replace the presentation server or reuse its state.

## Multi-file repair with Nova

Point `PATCHTRIAL_CODEX_HOME` at the signed-in Codex CLI home on the local runner. To select a model explicitly, set `PATCHTRIAL_NOVA_CODEX_MODEL`. In **Workspace Patch Lab → Multi-file repair with Nova**, review the expected results, authorize sending the bundled fixture to Codex, and choose **Max retries**. Two retries allow up to three attempts.

PatchTrial gives Codex the complete four-file receipt renderer fixture, issue description, approved assertions and observed baseline results. Each retry includes the prior candidates and expected versus observed results. Codex proposes replacement source for the bounded money module and total template. PatchTrial reviews the edited paths and syntax and records the rationale and exact diff.

Every candidate runs from a fresh copy. The generated Synapse MCP bridge invokes the renderer for two currencies and two subtotal controls. PatchTrial compares each output against the same approved assertions. The browser shows the attempts and downloadable JSON receipt. A verified repair stops the loop. Exhausted retries, an identical repeated patch, or an unavailable replay end with a hold for review.

## Review and replay

1. Open `http://127.0.0.1:18771` and choose **Workspace Patch Lab**. Lock the expected outcome: one active, correctly owned workspace after each of two Nova attempts. The lab reproduces the stock failure with a healthy control before allowing a candidate.
2. Choose **Use a developer’s patch** and paste one full `perform_activation` function, or choose **Generate a patch with PatchTrial**. A developer submission makes zero model calls. Generation asks the model to select a bounded statement edit offered from the actual pinned baseline, then applies only that edit. It does not use a prewritten corrected handler.
3. Review the normalized diff and exact candidate SHA-256, then select **Approve review and replay**. The pinned stock shell and bundled generated Synapse entrypoint execute the same activation twice from a clean private seed; an independent SQLite reader checks each attempt. An ineffective patch returning HTTP 200 still cannot pass. Changing source clears the candidate and result without changing the locked expectation.
4. Download the full JSON receipt and record the displayed checksum. The private journal preserves lock, baseline, exact model exchange when used, review and final receipt. The browser does not keep handler bodies in settings or browser storage.

```sh
.venv/bin/python -B -m patchtrial verify-patch-lab RECEIPT.json --sha256 EXACT_DOWNLOAD_SHA256
```

The offline command recomputes the approved bindings and verdict from saved observations without calling the model or starting the app. It is not a cryptographic attestation of who produced the receipt. A **VERIFIED** result applies only to this synthetic fixture and exact handler, not to deployment, merge approval, or other failures.

## PrettyTable variant review

On a local macOS runner, point `PATCHTRIAL_PRETTYTABLE_GIT_DIR` at the enrolled PrettyTable Git repository containing the pre-fix commit `266ff5d02f97354d08557d04606b465933dc78f6` and the shipped fix `e4c9c69d8350f84d0b8e61540c3daa17610518e9`. Set `PATCHTRIAL_PRETTYTABLE_PYTHON` to an absolute Python path and `PATCHTRIAL_PRETTYTABLE_DEPS` to an installed dependency directory containing `wcwidth`, `pytest`, and `pytest-lazy-fixtures`. The replay runs in fresh, network-disabled checkouts using the locked functional plan.

In **Workspace Patch Lab → PrettyTable variant review**, choose **Nova** or **Developer branch**. For a developer run, enter a local branch name from the enrolled Git repository. A GitHub branch can be fetched into that repository before the run. The endpoint resolves the name to one commit and tests the candidate’s field-rename code with the pinned baseline tests. Nova retries failures within the limit you choose and receives the earlier diffs and failed assertions. Developer runs return the same evidence after one attempt and do not call Codex.

The receipt compares the original, maintainer, and selected candidate across 10 scenarios and 41 assertions. Four calls through the Synapse MCP bridge run the scenario groups. Expand a check to see expected and observed values, or select an earlier attempt to inspect its failures. The JSON download includes every assertion, the Git commit pins, and the Synapse observations. The fixture covers the reviewed PrettyTable setter and the locked matrix.

### Build a plan from a reproduction

**Reuse reviewed tests** runs the existing matrix. To extend it, choose **Add my reproduction** and enter the original and renamed columns, or choose **Draft from a bug report with Codex** and paste the report. With consent, Codex sees reviewed repository material and returns the column names or a question about missing information. The runner derives expectations and variants from the rule that formatting follows column position. It keeps the existing tests as controls.

**Verify test plan** runs the pre-fix build through Synapse and checks the upstream suite. The plan becomes available for candidate review when the supplied reproduction exposes the alignment failure and the controls pass. The next run binds the verified plan and reuses its recorded baseline. It tests the maintainer patch and whichever candidate the user chooses against the same assertions. A new plan or server restart requires a fresh verification. Input from the report is treated as descriptions and column names for this enrolled operation.

## Rich #4260 review

Enroll the pinned Rich baseline on a local macOS runner by setting `PATCHTRIAL_RICH_GIT_DIR` to a Git checkout containing `3a109ccdffe5b2d0e30684a304fbd388e99ce57b`. Set `PATCHTRIAL_RICH_PYTHON` to an absolute Python path and `PATCHTRIAL_RICH_DEPS` to a dependency directory containing Rich's runtime dependencies, `pytest`, and `attrs`. Set `PATCHTRIAL_CODEX_HOME` as above.

Open **Workspace Patch Lab → Rich #4260 · Nova review**. Use the enrolled issue URL, approve the public report for Codex, and verify the test plan. Synapse captures the reported crash, nearby variants, and healthy layouts from the pinned build. The saved plan fixes the inputs and captures the original healthy renders for comparison.

Choose **Run Rich review with Nova** after reviewing the plan. Nova gets the tracked file inventory, relevant sources and tests, and observed failures. Each candidate runs in a separate, network-disabled snapshot against the same Synapse plan and the original Rich test suite. The review shows actual renders, the candidate diff, and a downloadable private journal receipt. **Open saved review** reloads the receipt from the same local runner.
