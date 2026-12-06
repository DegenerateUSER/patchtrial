# Linkding #1100: standalone Linux ARM64 replay

This is a fixed functional test of Linkding's authenticated `GET /api/bundles/`, using only a synthetic user and SQLite fixtures. It does not run the PatchTrial console, team worker, or any existing Linkding service. There is no caller-supplied URL, credential, or write operation.

## Run all three controls from a clean clone

On Linux ARM64 with CPython 3.13.5, Git, curl, GNU tar, xz, util-linux `unshare`, iproute2, and cgroup v2, run this once from the clone that contains the launcher. Use an unprivileged account with user namespaces enabled, HTTPS access for setup, and 1 GiB of available scratch space. Choose a new output path outside the clone.

```sh
python3 -I -B scripts/linkding-1100/clean_replay.py --accept-fixed-read-only --evidence "$PWD/../linkding-1100-evidence"
```

The consent flag approves the three fixed synthetic, read-only local controls. The launcher fetches the exact public commits and checksum-pinned dependencies, prints each reviewed proposal digest before replay, and uses a fresh loopback-only network namespace for each phase. It verifies all three receipts offline and writes `SHA256SUMS` and `summary.json` alongside the receipts. An overall exit of zero means the fix verified and both expected HOLD controls verified. For a guest with a small system disk, use `--scratch-parent` to select an existing filesystem with enough room.

## Recorded result

| Check | Observation |
| --- | --- |
| Parent and same-tree no-op | The bundle route was absent and returned `404`; the shared authenticated profile GET returned `200`. |
| Landed | One generated `list_bundles` call returned `200`. The full response matched the independent read-only SQLite query: orders `[10, 20, 30]` from rows inserted as `[30, 10, 20]`. |
| Old catalog on the landed build | Only `get_user_profile` was discoverable through the old GET selection. The comparison held without dispatching to the app. |
| Stale approval | The approved old catalog differed from the live landed catalog. The replay held before any MCP call or app request. |

## Inputs and provenance

- Source release: keep this checkout for the nine adapter files and this guide. For replay, create a **separate** PatchTrial checkout at `64fd7832670a719325a18b2dff169be1dbeb73a1` (tree `e0c8ed07e8b3b65283fcf827ccf85bf27bc7ce61`). The exact runner verifies that original experiment commit and clean tracked tree. The source release commit is not a substitute for the base. Copy only `app.py`, `contract.py`, `fixture.json`, `isolate.sh`, `oracle.py`, `rules.py`, `runner.py`, `synapse.py`, and `verify.py` to `scripts/linkding-1100/` in the base checkout as untracked inputs. Keep their bytes unchanged; the review and offline verifier bind their SHA-256 hashes.
- From the public `sissbruecker/linkding` repository, stage `upstream` at landed commit `549554cc17ab395b4c73c3e9bf0fc28603fd6dc3` (tree `07869646db588a8c59be6f45d67e0ab058e330cb`) and `upstream-base` at its sole parent `20e31397cc4a7d06befcab1f375998b8bdfad55c` (tree `935757f2d96a9de4a116111b51c214bad3e043ac`). The no-op uses the parent tree again. Both upstream `requirements.txt` files have SHA-256 `a061a9cd37a367fd22b1cbcd945a5a5fde42a6ebe19824cf096d85d5d4bc6fc5`.
- Stage CPython `3.13.5` and two independent virtual environments. The app uses Django `5.1.10` and DRF `3.15.2` from [`linux-aarch64-py313-sqlite.lock`](linux-aarch64-py313-sqlite.lock), SHA-256 `accfba3b0d17dd3244610e0f6756204fe74186c1a7f909c4ed0d2e7acdc92016`. PostgreSQL and uWSGI are not needed by the SQLite fixture. Huey `2.5.1` used a wheel built offline from the verified public source release. The lock pins the resulting wheel bytes; do not silently substitute a differently built artifact. The MCP venv uses [`scripts/synapse-review/requirements.lock`](../synapse-review/requirements.lock) (`mcp 1.30.0`, `requests 2.34.2`). Use `pip install --require-hashes` from the staged wheels and check both environments with `pip check`.
- Verify the official Linux ARM64 Node `22.20.0` archive against its published SHA-256 list. The executable SHA-256 is `840d5ee21241ce964443ace2e1dd8224c84e51379b6202e3e93cc716325df356`. Node `20.19.6` reported the CLI version but failed during native route parsing. In a separate directory, install [`scripts/synapse-review/package.json`](../synapse-review/package.json) and its [npm lock](../synapse-review/package-lock.json) with `npm ci --ignore-scripts --no-audit --no-fund`. The official Synapse Auto CLI `0.1.9` entrypoint SHA-256 is `014b8c37745748d42ee1c69d9d5bf51edfe702f26b81e5e0a9942570fe00c9ba`.

## Reviewing a separate local reproduction

[`isolate.sh`](isolate.sh) is the **recorded QA launcher**, with fixed guest staging paths retained to preserve the tested file hash. It is not a portable installer. On a disposable Linux ARM64 guest, stage the public inputs in the recorded layout if using it verbatim: the private disk root contains `patchtrial`, `upstream`, `upstream-base`, the signed Debian Git `2.47.3` runtime under `git-runtime/usr`, and the app venv. The private tmpfs root contains the separate MCP venv, Node binary, and the locked `synapse` install. See the path arguments in [`runner.py`](runner.py). Dependency staging is separate from replay. Each launch uses a fresh rootless network namespace with loopback only, no default route, and a new SQLite fixture. Do not run the fixture against a shared or live service.

For a separately approved run using the staged layout, set `LAUNCHER` to the copied `isolate.sh`, `NODE` to the pinned executable, and `EVIDENCE` to a new directory in the private scratch. Generate and review the proposals before passing any digest. The runner derives the selected GETs from real per-tree route resolution, builds with Synapse Auto, and reads the live MCP catalog again before any tool dispatch.

```sh
sh "$LAUNCHER" --node "$NODE" review "$EVIDENCE"
# Review the saved proposal and set REVIEW_SHA256 to its exact review digest.
# MODE is fix, noop, or stale; choose a new receipt file per mode.
sh "$LAUNCHER" --node "$NODE" run \
  --proposal "$EVIDENCE/$MODE-proposal.json" \
  --reviewed-sha256 "$REVIEW_SHA256" \
  --receipt "$EVIDENCE/$MODE-receipt.json"
```

Expected exits are `0` for fix and `2` for each valid HOLD. An import, migration, startup, or generation error is not a successful control. To verify saved evidence without replaying it, use the **receipt** hash (not the review hash) with the standard-library-only verifier, from the source release checkout:

```sh
python3 -E -s -B scripts/linkding-1100/verify.py RECEIPT.json RECEIPT_SHA256
```

The checksum authenticates neither a publisher nor a runner; it binds the saved bytes for offline recomputation. This standalone experiment does not claim an official benchmark ranking.
