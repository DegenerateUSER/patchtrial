# Curated historical benchmark capture

The Python runner supports `linkding-1372`, `datasette-1681`, `datasette-3003`, and `datasette-3054`. The separate FreshRSS, Kanboard, and Healthchecks runners below use the same capture tool. These local functional comparisons run reviewed source and synthetic fixtures without a model. They run independently of the console and candidate execution path.

The same Synapse 0.1.9-generated `run_benchmark_step` tool invokes the planned steps of either case. The loopback bridge dispatches only the next built-in step, once, and captures the real application status separately from the bridge response. The app children use their real in-process request clients on fresh copies of an input seed. Linkding records the digest of the multipart file and the unfollowed import redirect. It checks that the actual SQLite copy still contains no bookmarks immediately before import, reads the committed IDs and URL spellings before the final listing, and requires the complete listing and post-listing rows to agree. Datasette runs real read-only filters against the archived releases' app code. Fixture and generated-tool digests are checked before use.

## Run locally

From the PatchTrial checkout. Tested with Python 3.14.6 on macOS arm64. Use a fresh trusted scratch directory on a local filesystem. The two virtual environments isolate dependency versions, not operating-system privileges.

```sh
scratch=$(mktemp -d "${TMPDIR:-/tmp}/patchtrial-curated.XXXXXXXX")
uv venv --python 3.14 "$scratch/datasette-env"
uv venv --python 3.14 "$scratch/linkding-env"
uv pip sync --require-hashes --no-build --python "$scratch/datasette-env/bin/python" benchmarks/locks/datasette.txt
uv pip sync --require-hashes --no-build --python "$scratch/linkding-env/bin/python" benchmarks/locks/linkding.txt

git init --bare "$scratch/linkding.git"
git -C "$scratch/linkding.git" -c credential.helper= fetch --no-tags --depth=2 \
  https://github.com/sissbruecker/linkding.git 30510d3463237f0653ea8c1cdbd889c070062566

git init --bare "$scratch/datasette.git"
git -C "$scratch/datasette.git" -c credential.helper= fetch --no-tags --depth=2 \
  https://github.com/simonw/datasette.git 82ed8d47f9c45c3ca3a28f58c66efdcf0e3640fd

"$scratch/datasette-env/bin/python" -m benchmarks.run --case linkding-1372 \
  --git-dir "$scratch/linkding.git" --app-python "$scratch/linkding-env/bin/python" --scratch "$scratch" \
  > "$scratch/linkding.json"
"$scratch/datasette-env/bin/python" -m benchmarks.run --case datasette-1681 \
  --git-dir "$scratch/datasette.git" --app-python "$scratch/datasette-env/bin/python" --scratch "$scratch" \
  > "$scratch/datasette.json"
```

The fetch and dependency setup are explicit. The benchmark itself reads the local Git objects and does not fetch. It validates the fixed commit's parent and compares archived source against the pinned Git blobs. Evidence (`patchtrial-synapse-capture/v2`) includes the fixture and tool digests, the observed operations, and the input and output of the unchanged comparator. Exit `0` means `VERIFIED`, `2` means `REJECTED` or `HOLD`, `1` means a setup, runtime, or inconsistent-observation error. Linkding's two builds receive identical seed bytes within each run. The separate pre-import SQLite file digests are observations, not equality checks: the initial authenticated GET also writes session metadata. The comparison requires the two original spellings in the old build and the exact observed survivor in the upstream fix.

## Run the curated suite and keep failures

After the same explicit setup, the curated serial suite runs Linkding #1372 and Datasette #1681 by default. A failure in one case still allows the next case to run.

```sh
"$scratch/datasette-env/bin/python" -m benchmarks.suite \
  --linkding-git-dir "$scratch/linkding.git" --linkding-python "$scratch/linkding-env/bin/python" \
  --datasette-git-dir "$scratch/datasette.git" --datasette-python "$scratch/datasette-env/bin/python" \
  --scratch "$scratch" --output-dir "$scratch/suite-run"
```

`--output-dir` must be new. The suite creates a `summary.json` with both planned case IDs before running either, then replaces it atomically after each state change. It saves one JSON capture and its SHA-256 for every valid comparison, including ones that did not reproduce the baseline or rejected the reference. A missing source object or invalid local venv path is `SETUP_FAILED`; a failure during replay or evidence validation is `RUNTIME_FAILED`. Neither counts as verified. Exit `0` means both verified, `1` means a setup/runtime/reporting error, and `2` means at least one comparison did not verify without a setup/runtime error. `Ctrl-C` during replay returns `130`; an interrupted run can leave the last snapshot marked incomplete. Run again in a different output directory rather than overwriting evidence. These records count curated upstream comparisons, not repairs or approvals.

The checked-in MCP artifact is generated from `generated/benchmark_step_contract.py` (copy it to `app.py` in an empty scratch directory before scanning). The observed generator command was `synapse build --auto --local --provider ollama --llm-base-url http://127.0.0.1:1 --server-name patchtrial-benchmark-steps --endpoints 'POST /steps/{step_id}'` with Synapse 0.1.9 and telemetry off.

Pass `--case datasette-3003` to run the JSON decoding case through the suite. Repeat `--case` to select several comparisons. Each selected app's Git directory must contain all pins for that app's selected cases.

## Replay Datasette JSON column decoding

Use the same hash-locked Datasette environment. Prepare a separate local repository with the pinned reference and its direct parent.

```sh
git init --bare "$scratch/datasette-3003.git"
git -C "$scratch/datasette-3003.git" -c credential.helper= fetch --no-tags --depth=2 \
  https://github.com/simonw/datasette.git 030d4821f3da5a9a6a236ec27f9e527b1ad1fb93
"$scratch/datasette-env/bin/python" -m benchmarks.run --case datasette-3003 \
  --git-dir "$scratch/datasette-3003.git" --app-python "$scratch/datasette-env/bin/python" \
  --scratch "$scratch" > "$scratch/datasette-3003.json"
```

Both builds return raw JSON strings for the ordinary table view. For the view with `_json=value`, the parent still returns strings and the reference returns arrays. SQLite's JSON functions supply the expected row IDs and ordered elements. The replay records both application responses and checks that the database copies and original seed remain byte-identical.

## Replay Datasette sort ties across pages

Use the same hash-locked Datasette environment. Prepare a local bare repository containing the reference `fc67ea939ce50d507d6f39bf54e4827ff6f9b7f3` and its direct parent `1a8cdb8f7194fa669cfaa14ec1cfac3b4e20d564`, then run `benchmarks.run --case datasette-3054` with that repository.

The app's continuation links drive the bounded traversal of both sorts. Each real response and its path are preserved in the capture. Independent SQLite queries supply the complete ordered rows. The baseline repeats `z` and skips `c` when the first page is sorted by status. The fix returns every row in the expected order. Both builds retain the same primary-key sort and the seed bytes.

## Replay the FreshRSS unread-count fix separately

Use the same installed PatchTrial Python environment (no additional Python packages for the app), a trusted PHP 8.4+ CLI, and `/usr/bin/curl` 8.4+ for total request and streamed body limits. The PHP CLI must provide cURL, DOM, XML, `pdo_sqlite` and `Pdo\Sqlite` with `php -n` (without a `php.ini`). The general test suite skips the FreshRSS live HTTP transport tests when that curl capability is unavailable; the version-parser checks still run. The replay takes a local bare repo containing the exact reviewed parent and fix below. Fetch is an explicit setup step, not part of the replay. Use only a fresh trusted repo and a private scratch directory; do not substitute a live FreshRSS profile.

```sh
git init --bare "$scratch/freshrss.git"
git -C "$scratch/freshrss.git" -c credential.helper= fetch --no-tags --depth=2 \
  https://github.com/FreshRSS/FreshRSS.git 244d9169665994fe148048e773099e241c9a5d09
"$scratch/datasette-env/bin/python" -m benchmarks.freshrss \
  --git-dir "$scratch/freshrss.git" --php /opt/homebrew/bin/php --scratch "$scratch" \
  > "$scratch/freshrss-8694.json"
jq '.comparison' "$scratch/freshrss-8694.json" > "$scratch/freshrss-comparison.json"
"$scratch/datasette-env/bin/python" -m patchtrial.benchmark_verdict "$scratch/freshrss-comparison.json"
```

The `1a490f778fb83fe30d4731e92cf224f610fc2873` baseline and `244d9169665994fe148048e773099e241c9a5d09` reference each serve the stock `p/i` dispatcher on a kernel-assigned loopback port with their own byte-matched synthetic SQLite database. The same generated tool performs two `GET /?c=javascript&a=nbUnreadsPerFeed` reads per build. Every call retains its separate bridge status and real app status, selected headers, original JSON and raw digest. Neither fixture server performs a feed refresh. No credentials or cookies are sent by the request client.

The independent SQLite oracle counts actual rows, checks cached totals, and compares pre/post fixture bytes. A `200` with the baseline response on the reference is rejected. The fixed outcome omits hidden feed 11 (previously 3); visible feed counts 4 and 0 and tag count 2 must remain unchanged. This proves the actual HTTP route, not the browser banner. CLI exits `0` for verified, `2` for held/rejected comparisons, `1` for setup or replay errors, and `130` for interruption. Keep stderr and exit code with any unsuccessful run; no success packet is emitted for a failed capture.

## Replay the Kanboard automatic subtask timer separately

Use an existing PatchTrial Python environment on macOS arm64, native PHP with PDO SQLite, and the local `/usr/bin/sandbox-exec` and `/usr/bin/sqlite3`. From a trusted local Kanboard repository with the two pinned Git objects, export each revision using the exact inventory below. Keep archives and work files in private scratch; there is no fetch or install inside the replay.

```sh
mkdir "$scratch/kanboard-archives"
git --git-dir "$kanboard_git" -c tar.umask=0022 archive --format=tar \
  86a7fff9d484f65f1620888ae51da7b27a168b03 -- app libs vendor LICENSE composer.json composer.lock \
  > "$scratch/kanboard-archives/baseline.tar"
git --git-dir "$kanboard_git" -c tar.umask=0022 archive --format=tar \
  63bd9f1bb6e9b460e189592c80f014d5ea772217 -- app libs vendor LICENSE composer.json composer.lock \
  > "$scratch/kanboard-archives/reference.tar"
python -m benchmarks.kanboard --archive-dir "$scratch/kanboard-archives" \
  --php /opt/homebrew/bin/php --scratch "$scratch" > "$scratch/kanboard-5376.json"
```

The runner checks each archive's exact size and SHA-256 before extraction. It calls the stock task-position model with its real dispatcher and automatic action, not the HTTP API.

The standalone output uses `patchtrial-kanboard-cli-capture/v1`. Each published call records `step`, `tool`, the measured loopback bridge HTTP status (`bridge_http`), and a separate `cli` result: `transport` is `local-php-cli`, `exit_code` is `0` only after PHP succeeds, `stdout` is the original stdout decoded as UTF-8, and `stdout_sha256` hashes the original bytes. The shared bridge's internal envelope is not published. Kanboard receives no HTTP request and returns no HTTP status.

The comparison checks stdout from the verified call against a separate SQLite query of the exact task, subtask and open-timer rows. Both builds move the task and start the timer; only the reference preserves its estimate of 5. The unrelated task's estimate of 9 and the configured rule must remain unchanged.

Both roles in each run start with byte-identical copies. A fresh run starts from an independently generated seed, so its raw DB digest can change even when the normalized observations agree. No credentials, notification delivery, app listener or external API are needed. The restriction on the local PHP process is not a production sandbox. The exit codes follow the FreshRSS convention above.

## Replay the FreshRSS numeric OPML category fix

Use the installed PatchTrial Python environment on macOS arm64, `/usr/bin/sandbox-exec`, `/usr/bin/sqlite3`, and a trusted native PHP with DOM, libxml, SimpleXML, and PDO SQLite under `php -n`. Export the two pinned revisions from a trusted local FreshRSS repository into private scratch.

```sh
mkdir "$scratch/freshrss-opml-archives"
git --git-dir "$freshrss_git" -c tar.umask=0022 archive --format=tar \
  8e281292f98ccbb6b8a3fab4d798b12145f3277d -- app cli data extensions lib p/i p/themes \
  LICENSE.txt composer.json config-user.default.php config.default.php constants.php opml.default.xml \
  > "$scratch/freshrss-opml-archives/baseline.tar"
git --git-dir "$freshrss_git" -c tar.umask=0022 archive --format=tar \
  02aaa56aca7972c6d5a1ab1b81543cb415217fbe -- app cli data extensions lib p/i p/themes \
  LICENSE.txt composer.json config-user.default.php config.default.php constants.php opml.default.xml \
  > "$scratch/freshrss-opml-archives/reference.tar"
python -m benchmarks.freshrss_opml --archive-dir "$scratch/freshrss-opml-archives" \
  --php /opt/homebrew/bin/php --scratch "$scratch" > "$scratch/freshrss-9551.json"
```

Each archive and fixture must match its pinned SHA-256. The stock CLI imports the same OPML file into matching copies of an empty synthetic profile. A separate read-only SQLite query checks the exact categories and feed assignments, the unchanged `News` control and default category, database integrity, and zero articles. Both imports exit successfully. Only the reference retains the numeric categories `42` and `90` and assigns their feeds correctly.

The `patchtrial-freshrss-opml-cli-capture/v1` evidence records the measured bridge HTTP status separately from the PHP CLI exit code, stdout, and stdout hash. The importer receives a local file with synthetic URLs. No app HTTP endpoint or feed refresh is used. The exit codes follow the FreshRSS convention above.

## Replay the Healthchecks monthly report alignment fix

Use the existing PatchTrial Python environment on macOS arm64 and a separate Healthchecks venv for the application dependencies. The pinned upstream `requirements.txt` is identical across both revisions. The verified run used Python 3.14.6 and a hash-locked environment. The report checkpoint records the dependency lock and the hashes for the few packages that needed local wheels.

```sh
git init --bare "$scratch/healthchecks.git"
git -C "$scratch/healthchecks.git" -c credential.helper= fetch --no-tags --depth=2 \
  https://github.com/healthchecks/healthchecks.git 3bc1d12f92ee06948ccb8f851fa695f866cebab4
python -m benchmarks.healthchecks_report --git-dir "$scratch/healthchecks.git" \
  --app-python "$healthchecks_venv/bin/python" --scratch "$scratch" > "$scratch/healthchecks-1236.json"
```

The replay runs the stock single-report command against matching SQLite copies. The clock is fixed to December 1, 2025 UTC. Each command produces one monthly report in the Django in-memory outbox, with network access denied for the application child. Independent SQLite reads confirm the two check creation dates, healthy status, absence of downtime events, and advancement of the report schedule.

The older check keeps both month cells. On the baseline, the November-only check puts its result in the October column. The reference leaves October blank and displays the result under November. The capture preserves the exact plain-text table and the CLI result separately from the measured loopback bridge HTTP status.

## Replay the Linkding bookmark preview for URLs with ports

The Linkding #815 comparison uses the reviewed archives named `baseline.tar`
(`cb0301fd9e55bc5bb4eb50ae3800a9a5d0168145`) and `reference.tar`
(`7572aa5bc969554c4a057d9225f85a6c613283c7`). Use the existing native
PatchTrial Python environment and the separate historical Linkding environment
(CPython 3.12.1 with x86_64 dependencies on the verified Mac). The adapter
checks both archive hashes and the fixture inputs before invoking the stock app.

```sh
"$patchtrial_python" -B -m benchmarks.linkding_auto_tags \
  --archive-dir "$reviewed_archives" --app-python "$linkding_python" \
  --scratch "$scratch" > "$scratch/linkding-815.json"
```

The same three already-saved synthetic URLs are previewed on both revisions.
The baseline's explicit-port preview returns 500; the reference suggests
`demo`. The same-host URL without a port still suggests `demo`, and the other
host gets no suggestion. Separate read-only SQLite observations check bookmark
ownership, saved URL spellings, the rule, and tag state before and after.

`patchtrial-linkding-preview-capture/v1` keeps the measured loopback bridge
HTTP status separate from the status observed by Django's in-process test
client. Successful observations contain parsed application JSON; the failed
step's `app.body.error_type` only records the observed exception class, not the
raw error page. The case does not exercise bookmark creation, metadata fetching,
browser behavior, or wire HTTP to Linkding. The app child cannot reach the
network. CLI exits: 0 for VERIFIED, 2 for a non-verified comparison, 1 for setup
or capture failure, 130 for an interrupt.

## Replay FreshRSS JSON Feed audio enclosure conversion

FreshRSS PR #9510 documents a dropped JSON Feed audio attachment. For this fixed
replay, `baseline.tar` uses `6efe941e0f56822229af2dab619b14b64b3d8e09`, and
`reference.tar` uses `931fb4164018ddd955df61a97a43bc793e45c4a0`. Each reviewed
archive contains the 19 stock converter dependencies and the upstream license.
Use the pinned macOS arm64 PHP 8.5.2 executable and the existing PatchTrial
Python runtime. This is a standalone capture, not an added requirement for the
original two-case suite.

```sh
"$patchtrial_python" -B -m benchmarks.freshrss_json_feed \
  --archive-dir "$reviewed_archives" --php "$reviewed_php" \
  --scratch "$private_scratch" > "$new_evidence_file"
```

The stock converter processes the same local JSON bytes for both commits. The
reference should preserve the fixture's audio URL, MIME type and length on the
correct GUID. Both titles, item dates and the no-attachment item must match the
separately recorded XML control. The XML structure comparison ignores layout
whitespace and the two channel clock values; each capture retains the complete
original XML stdout and hash. No feed refresh, media fetch or browser is used.

`patchtrial-freshrss-json-feed-cli-capture/v1` reports the actual PHP exit and
stdout as CLI evidence, separately from the IPv4-loopback MCP bridge status.
The two PHP processes use separate disposable write scopes under the same
reviewed no-network profile; this is not a host isolation guarantee. CLI exits:
0 VERIFIED, 2 comparison did not verify, 1 invalid input or failed capture,
130 interrupted.

## Replay the Kanboard time-summary precision fix

This standalone render compares `63bd9f1bb6e9b460e189592c80f014d5ea772217`
with its child `7927ea8a88d9f714de0b61ccf4732625b15df599`. It uses the
case evidence packet's reviewed `baseline.tar`, `reference.tar`,
`render-summary.php`, and `tasks.sqlite3` as read-only inputs. Use macOS
arm64 with the existing PatchTrial Python runtime, pinned PHP CLI with SQLite3,
and an owner-only scratch directory. Nothing is installed or fetched by the runner.

```sh
"$patchtrial_python" -B -m benchmarks.kanboard_summary \
  --inputs "$reviewed_case_inputs" --php "$reviewed_php" \
  --scratch "$private_scratch" > "$new_evidence_file"
```

Only the stock English time-tracking summary is rendered. The old summary displays
`1.236 hours` spent and `2.764 hours` remaining; the fixed summary displays
`1.24 hours` and `2.76 hours`. The estimate, already-rounded second task and SQLite
bytes must not change. The capture includes original HTML and measured PHP exit,
separate from the Synapse bridge status. No Kanboard HTTP or browser is involved.
Exit `0` means verified, `2` means the comparison did not verify, `1` means a
setup/capture error and `130` means interrupted.

## Replay the Datasette index summary separator

The fixed `datasette-2012` replay renders only the stock `index.html` content
block and two pinned native includes from `b140f4d7346825e9ccd7fd94c1c8bd48cd0b7c38`
and `e4e6f9196245e03a2ba124f8ba0c6fa13f48ee2d`. Use the case receipt's reviewed
`inputs-1/`: `baseline/` and `reference/` each contain the three unchanged source
files, and `sqlite/` contains the four sealed synthetic databases. The inputs
are verified by size and digest before use. The renderer uses the pinned arm64
CPython 3.14.9 binary and the reviewed local `site-packages` root (Jinja2 3.1.6
and MarkupSafe 3.0.4); it does not use Python startup files or install anything.
Run the existing PatchTrial MCP environment separately from the renderer:

```sh
"$patchtrial_python" -B -m benchmarks.datasette_summary \
  --inputs "$reviewed_case_inputs" --render-python "$reviewed_render_python" \
  --packages "$reviewed_render_site_packages" --scratch "$private_scratch" \
  > "$new_evidence_file"
```

The original HTML fragment, observed process exit, and bridge status are separate
fields. The bridge has two fixed steps, one per role. The view-only fixture text
changes from `0 tables1 view` and `0 tables2 views` to `0 tables, 1 view` and
`0 tables, 2 views`. The mixed and table-only summary text and SQLite snapshots
must not change. This does not start Datasette or prove its HTTP/browser path.
The renderer's no-network profile is process-local, not general host isolation.
Exit codes match the Kanboard replay above.

## Replay the FreshRSS layout-free website-link icon

FreshRSS #9564 uses only the stock `_i('link')` call from the feed settings
website button, with synthetic Nord preferences and no layout. It compares
`f1c0dddae8d2ee5bb3e96711f2fc88ed24a3e462` and `df1953f8d3748af15515faba12f12a968f94e0a6`.
Pass the reviewed case report directory containing `source-review-1/` (the
exact PHP closure and stock assets) and `direct-spec-1/` (`probe.php` and
`user.php`). The adapter checks size and SHA-256 for every staged file.

```sh
"$patchtrial_python" -B -m benchmarks.freshrss_theme_icons \
  --inputs "$reviewed_case_report" --php "$reviewed_arm64_php" \
  --scratch "$private_scratch" > "$new_evidence_file"
```

Each of two loopback Synapse steps uses fresh PHP CLI processes for the cold
and layout-preloaded modes. The cold icon changes from the generic stock SVG
to the Nord stock SVG; preloaded runs on both revisions keep the Nord SVG. Raw
PHP receipts and process status are separate from the bridge status. Asset
bytes, synthetic preferences, and unchanged source files are pinned. No app
HTTP, browser, feed refresh, or packages are needed. The macOS sandbox is
process-local, not production worker isolation. Exit codes are `0` verified,
`2` comparison rejected, `1` setup/capture failed, and `130` interrupted.
