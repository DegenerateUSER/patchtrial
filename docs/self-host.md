# Run PatchTrial on your own machine

The console can run on a laptop or a private server. It binds to `127.0.0.1`. On a server, open it through an SSH tunnel or use it from the server itself. Start this mode with an explicit private state directory.

## Try the reviewed Datasette workflow

Build the console from the repository root using Node 22 or later and install the Python requirements. Follow the [historical benchmark setup](../benchmarks/README.md#run-locally) to stage the reviewed Datasette Git objects and hash-locked Python runtime. To compare a local copy, stage a folder containing the reviewed reference source. These commands assume that setup is complete and `DATASSETTE_GIT` and `DATASSETTE_PYTHON` point to the staged bare repository and Python executable.

```sh
npm --prefix frontend ci
npm --prefix frontend run build
umask 077
STATE=$(mktemp -d "${TMPDIR:-/tmp}/patchtrial-self-host.XXXXXXXX")
CANDIDATE=$(mktemp -d "${TMPDIR:-/tmp}/patchtrial-datasette-fix.XXXXXXXX")
git --git-dir="$DATASSETTE_GIT" archive --format=tar 82ed8d47f9c45c3ca3a28f58c66efdcf0e3640fd | tar -xf - -C "$CANDIDATE"
.venv/bin/python -m patchtrial serve --self-host --patch-lab --port 18774 --state-dir "$STATE" \
  --self-host-datasette-git-dir "$DATASSETTE_GIT" --self-host-datasette-python "$DATASSETTE_PYTHON" \
  --self-host-folder local-fix "$CANDIDATE"
```

Open [the local console](http://127.0.0.1:18774/), choose **Review a bug**, and click **Use Datasette example**. Review the original commit and test plan, approve them, and choose **Developer · Local folder** with `local-fix`. Inspect the resolved candidate, then click **Approve candidate and run test**. Save the JSON receipt and displayed checksum. The folder is checked against the reviewed Git tree, and the verification worker replays the staged source with Synapse against a synthetic fixture.

Choose **Developer · GitHub branch** to resolve the exact head commit and tree of a different branch in the same repo. A candidate can run this profile when it matches the reviewed tree and reference commit. A different or unreviewed candidate stays visible for review. The console saves actual results from the staged test and records the source identity that was approved.

## GitHub and model setup

- **Public GitHub repos** use anonymous read access by default. Select **GitHub issue** or **Enter a bug** to supply the issue; reports on the reviewed Datasette baseline can ask a model to match the enrolled numeric-filter recipe. Other reports stay in draft.
- **Private GitHub repos** can use `--self-host-github gh` with the runner's GitHub CLI session. For a GitHub App, install the App with Contents and Issues read access for the repository. Start the runner with `--self-host-github app --self-host-app-repo owner/repo --self-host-app-installation INSTALLATION_ID CLIENT_ID REPO_ID /private/path/app.pem` for a refreshable one-repo credential. Use an operator-owned PEM with mode `0600`. Alternatively, provide an externally rotated installation token through `PATCHTRIAL_GITHUB_APP_TOKEN`. Both private modes require `--operators-file`. Create a local reviewer with `python -m patchtrial operators --file /private/path/operators.json reviewer`, pass the operator file to the runner, then sign in to PatchTrial. Paste the repo and optional issue and click **Connect GitHub** to verify and save the connection. [GitHub App installation tokens](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-an-installation-access-token-for-a-github-app)
- **Codex subscription** can be used for the bundled Nova workspace fix. Sign in with Codex CLI in a dedicated profile directory and set `PATCHTRIAL_CODEX_HOME` to that absolute directory. Select **Workspace Patch Lab**, lock the baseline, choose **Generate a patch with PatchTrial**, and select **Use my Codex subscription**. PatchTrial calls Codex with the reviewed synthetic workspace input and accepts one of the supported edits.
- **OpenAI API key** is the other Nova model connection. Set `PATCHTRIAL_OPENAI_API_KEY` and `PATCHTRIAL_OPENAI_MODEL` in the runner environment. Then choose **Bring an OpenAI API key**. A generation request needs explicit consent. The test worker does not receive that key. API usage is billed to the configured account.

The developer verification profile currently covers Datasette #1681. Model-generated fixes currently cover the bundled Nova case. A pasted report or GitHub issue can be loaded as a draft. On the reviewed Datasette baseline, you can consent to send the report title and description to your selected model. The model may suggest the reviewed numeric-filter recipe, which you still have to approve. Other repositories need an enrolled profile. Automatic issue watching is future work. [HTTP contracts and evidence](self-host-api.md)

The [private Datasette QA profile](self-host-qa-replica.md) adds a separately enrolled private baseline and fix branch. It checks both private source trees against the reviewed snapshots and records the exact private and staged runtime identities in the receipt.
