# Discover and verify a read-only FastAPI change

Start from a PatchTrial checkout containing `scripts/discovery/`. This CLI compares two reviewed upstream snapshots, runs Synapse's native source discovery on each, and binds the newly discovered GET to a review digest. The review phase does not read the oracle or take an operation name. No PatchTrial console, account, model, or hosted service is needed.

The worked example uses ParrotTasks. The runner contains no ParrotTasks adapter: only the [app manifest](examples/parrottasks.json), [oracle](examples/parrottasks-oracle.json) and app dependencies are specific to it.

## 1. Stage dependencies and source

Use a disposable **Linux ARM64** guest and a non-root account with working user/network namespaces. Have CPython 3.13 with `venv`/`pip`, Git, `curl`, `tar` with xz support, `jq`, `sha256sum`, `unshare` and `ip`. Start in the PatchTrial repo root. Staging needs public HTTPS; generation and replay run later with loopback only. Do not supply credentials or reuse a live database.

```sh
set -eu
umask 077
REPO=$(pwd -P)
DISCOVERY="$REPO/scripts/discovery"
RUN=$(mktemp -d "${TMPDIR:-/tmp}/patchtrial-discovery.XXXXXXXX")
TOOLS="$RUN/tools"
APP_PY="$RUN/app-python/bin/python"
MCP_PY="$TOOLS/mcp-python/bin/python"
LOCKS="$REPO/scripts/synapse-review"
mkdir -p "$RUN/home" "$RUN/evidence" "$TOOLS/synapse"
cd "$RUN"

DIST=node-v22.20.0-linux-arm64
curl --disable --fail --silent --show-error --location \
  --proto '=https' --proto-redir '=https' --output "$DIST.tar.xz" \
  "https://nodejs.org/dist/v22.20.0/$DIST.tar.xz"
printf '%s  %s\n' 06907b9c088ce62305bc1530e5c1ae1510245114645768f7750c349c5b6fe667 \
  "$DIST.tar.xz" | sha256sum -c -
tar -xJf "$DIST.tar.xz" -C "$TOOLS" "$DIST/bin/node" "$DIST/lib/node_modules/npm"
NODE="$TOOLS/$DIST/bin/node"
cp "$LOCKS/package.json" "$LOCKS/package-lock.json" "$TOOLS/synapse/"
: > npm-user.empty
: > npm-global.empty
env -i PATH="${NODE%/*}:/usr/bin:/bin" HOME="$RUN/home" CI=1 \
  "$NODE" "$TOOLS/$DIST/lib/node_modules/npm/bin/npm-cli.js" \
  --prefix "$TOOLS/synapse" ci --ignore-scripts --omit=optional --no-audit --no-fund \
  --registry=https://registry.npmjs.org/ --cache "$RUN/npm-cache" \
  --userconfig "$RUN/npm-user.empty" --globalconfig "$RUN/npm-global.empty"
```

The runner checks the Node executable, the official Synapse CLI entrypoint and CLI `0.1.9` before generating anything. Install the common Python lock and, in a separate app environment, the two extra ARM64 CPython 3.13 wheels used for this example. These are the SQLite test dependencies, not ParrotTasks' production dependency set.

```sh
python3.13 -m venv "$TOOLS/mcp-python"
python3.13 -m venv "$RUN/app-python"
locked_pip() {
  py=$1; shift
  env -i PATH=/usr/bin:/bin HOME="$RUN/home" TMPDIR="$RUN" PIP_CONFIG_FILE=/dev/null \
    "$py" -m pip --isolated --disable-pip-version-check "$@"
}
cat > app-extra.lock <<'LOCK'
sqlalchemy==2.0.48 --hash=sha256:2645b7d8a738763b664a12a1542c89c940daa55196e8d73e55b169cc5c99f65f
greenlet==3.3.1 --hash=sha256:65be2f026ca6a176f88fb935ee23c18333ccea97048076aef4db1ef5bc0713ac
LOCK
for py in "$MCP_PY" "$APP_PY"; do
  locked_pip "$py" install --only-binary=:all: --no-deps --require-hashes --no-cache-dir \
    --index-url https://pypi.org/simple -r "$LOCKS/requirements.lock"
done
locked_pip "$APP_PY" install --only-binary=:all: --no-deps --require-hashes --no-cache-dir \
  --index-url https://pypi.org/simple -r app-extra.lock
locked_pip "$MCP_PY" check
locked_pip "$APP_PY" check

APP="$DISCOVERY/examples/parrottasks.json"
ORACLE="$DISCOVERY/examples/parrottasks-oracle.json"
URL=$(jq -er '.repository' "$APP")
BASE=$(jq -er '.baseline.commit' "$APP")
FIX=$(jq -er '.landed.commit' "$APP")
public_git() {
  env -i PATH="$PATH" HOME="$RUN/home" GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null \
    GIT_TERMINAL_PROMPT=0 git -c credential.helper= -c init.templateDir= "$@"
}
public_git clone --no-checkout -- "$URL" upstream
public_git -C upstream worktree add --detach "$RUN/base" "$BASE"
public_git -C upstream worktree add --detach "$RUN/fix" "$FIX"
python3.13 -B "$DISCOVERY/runner.py" stage --app "$APP" --base base --fix fix --root staged
```

`stage` rejects a dirty checkout, a wrong origin or commit/tree, and a landed commit whose sole parent is not the reviewed baseline. It exports tracked source bytes; generation works on copies, and the app launches from the untouched exports.

## 2. Review the discovered operation

```sh
sh "$DISCOVERY/phase-linux.sh" "$TOOLS" phase-review review \
  --root staged --output evidence/proposal.json
jq '{review_sha256, operation:.review.operation, pins:.review.sources,
     parent:.review.parent.routes, landed:.review.landed.routes,
     generated_sha256:.review.landed.generated_sha256}' evidence/proposal.json
```

Inspect the exact pins, full tool schemas and generated hash in `evidence/proposal.json` before approving. In this example the live MCP catalog goes from six tools to seven; the new `stats` tool maps to `GET /stats`. The runner discovers that from the vendor-generated request code and `tools/list`, not from the oracle. Review does not start the app.

## 3. Run the approved comparison and controls

In the same shell and directory, enter the exact `review_sha256` you just reviewed. The second digest is the separately preregistered ParrotTasks oracle (canonical JSON, not the file's raw SHA-256).

```sh
printf 'Reviewed proposal SHA-256: '
IFS= read -r REVIEW_SHA
ORACLE_SHA=1eeedce4493f49735d9bb337df459373e7fd80c84db71d0562bbdfb3765343eb
for mode in fix noop omission stale; do
  sh "$DISCOVERY/phase-linux.sh" "$TOOLS" "phase-$mode" run \
    --root staged --app-python "$APP_PY" --proposal evidence/proposal.json \
    --reviewed-sha256 "$REVIEW_SHA" --oracle "$ORACLE" --oracle-sha256 "$ORACLE_SHA" \
    --mode "$mode" --output "evidence/$mode-receipt.json"
done
```

| Mode | Expected verdict | MCP calls | Stock HTTP requests | What it tests |
| --- | --- | ---: | ---: | --- |
| `fix` | `VERIFIED` | 1 | 4 | Both builds are healthy. The parent returns 404 for `/stats`; the generated landed tool returns `{"recordings":2,"tasks":3}`, matching independent SQLite counts. |
| `noop` | `HOLD` | 0 | 4 | Both runs use the parent tree and reproduce the missing operation. |
| `omission` | `HOLD` | 0 | 0 | Synapse regenerates from the same landed source with the six historical GETs and identical tool schemas. Only `stats` is gone. |
| `stale` | `HOLD` | 0 | 0 | The full landed catalog was approved, but the live regenerated catalog omits `stats`. The runner stops before starting either app. |

A valid expected HOLD writes a receipt and exits zero; mismatched evidence stops the command. The HTTP count includes the positive health controls. Every phase uses new work and evidence paths. On a failure, inspect the phase's `generation.log`, `mcp.log` or `uvicorn.log` under `phase-*/work/`; preserve the failed directory rather than overwriting it.

## 4. Verify saved evidence without replay

```sh
cd "$RUN/evidence"
sha256sum fix-receipt.json noop-receipt.json omission-receipt.json stale-receipt.json > SHA256SUMS
sha256sum -c SHA256SUMS
while read -r expected file; do
  python3.13 -B "$DISCOVERY/runner.py" verify --receipt "$file" --sha256 "$expected"
done < SHA256SUMS
```

Keep the checksums, proposal and unedited receipts with the source revision. When verifying someone else's receipts, use their independently recorded checksum manifest. The offline check recomputes the decision from recorded catalog, approval, SQLite observations and access traces; it does not run Synapse, start the app, or attest who produced the bytes.

**Limits:** This is local functional QA for trusted, reviewed source; a loopback namespace is not a sandbox for arbitrary third-party code. The current schema supports a stock FastAPI/Uvicorn launch against synthetic SQLite and an exact JSON table-count oracle. It is not generic PR execution, a production test, or merge authorization. Another app needs its own pinned direct parent and landed revision, a data-only fixture and oracle, and a reviewed dependency environment. The full catalogs must be compatible with the supported native GET generator output, and review must find exactly one new argument-free static GET. Route templates are supported for retention in the control catalog, not for invocation.
