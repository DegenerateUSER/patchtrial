# Linux Synapse coverage

This runner evaluates four pinned functional cases. Each case compares the
upstream first parent and landed commit against a local fixture and an
independent observation. See [HELDOUT.md](HELDOUT.md) for the two predictions
recorded before the held-out executions.

The launcher uses an unprivileged Linux aarch64 account and runs each phase in
a separate user and network namespace with only loopback available. The
official Synapse CLI generates the MCP server for the fixture. The approved
proposal binds the catalog, revision pins, adapter and runner. The stale
control generates a changed catalog and must stop before any fixture dispatch.

## Run a case

Prepare clean copies of the exact `BASE` and `FIX` commits from the matching
adapter in [cases.json](cases.json). The landed commit must have the baseline
as its sole parent. Stage host prerequisites before running the trial. The
launcher expects Git, Python, the `unshare` and `ip` commands, plus the
following files under `TOOLS`:

- `node-v22.20.0-linux-arm64/bin/node` and
  `synapse/node_modules/@2ndbrainlabs-ai/synapse-cli/dist/index.js` at the two
  SHA-256 pins in [runner.py](runner.py). The tested Synapse CLI version is
  0.1.9.
- `mcp-python/bin/python` in an environment with MCP 1.30.0.

Pass a PHP CLI with PDO SQLite, DOM, curl, intl, mbstring and zip for FreshRSS.
For Healthchecks or Linkding, pass a Python interpreter with the pinned
upstream app dependencies installed. The acceptance run used PHP 8.4 and
Python 3.13.5. For Linkding, preserve `version.txt` in each checkout.

```sh
scripts/coverage/run-linux.sh CASE TOOLS BASE FIX APP_TOOL NEW_EVIDENCE \
  --accept-fixed-fixtures
```

`NEW_EVIDENCE` must be a new path. The launcher records its proposals, run
logs, JSON receipts, offline verdicts and receipt checksums there. An expected
fix returns `VERIFIED`. An unchanged candidate and a stale catalog return
`HOLD` with distinct reasons.

## Verify a saved receipt offline

From the evidence directory, run `sha256sum -c SHA256SUMS`. To recompute a
verdict, use the pinned runner and the case adapter that produced the receipt:

```sh
TOOLS/mcp-python/bin/python -E -s -B scripts/coverage/runner.py verify CASE \
  --mode fix --evidence EVIDENCE --checksum RECEIPT_SHA256
```

Use `noop` or `stale` with the corresponding receipt hash to verify those
controls. This command reads the recorded catalog, traces and observations.
It does not replay the upstream application.
