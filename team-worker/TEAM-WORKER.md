# Build the PatchTrial team worker

Build the image for the configured recipe. Each worker runs two pinned historical source revisions against a reviewed fixture. The team issue and its text are stored as review provenance.

## Datasette build context

- Choose an arm64 Linux base image with CPython 3.14, `venv`, and `/usr/bin/git`. Keep an immutable local base image reference and record its published digest.
- Place the reviewed checkout's `patchtrial/`, `benchmarks/`, and `generated/` trees in an empty build context. Include `requirements.release.lock` from the PatchTrial demo release and a `wheels/` directory with the packages in that lock and `benchmarks/locks/datasette.txt`. Use Python 3.14 Linux arm64 wheels. Both installs use pinned hashes and the local wheel directory.
- Stage a bare Git store as `datasette.git/` with the exact commits `f40d838429f0c3ef963bb1561024b630f5f24804` and `82ed8d47f9c45c3ca3a28f58c66efdcf0e3640fd`. Keep credentials, hooks, remotes, alternates and other repositories outside the build context. The worker verifies both archived source digests before replay.

```sh
podman build --network=none --pull=never --platform linux/arm64 \
  --build-arg BASE_IMAGE="$PINNED_LOCAL_BASE" \
  --file team-worker/Containerfile --tag patchtrial-team "$REVIEWED_CONTEXT"
podman image inspect patchtrial-team --format '{{.Id}}'
```

Set `worker_image_id` to the full local image ID in the private team config (top level in v1; on the matching `reviewed_issues` entry in v2).

## Kanboard build context

Use a reviewed, preloaded Linux ARM64 runtime with the PatchTrial Python runner at `/opt/patchtrial/runner/bin/python`, the PDO SQLite-enabled PHP CLI wrapper at `/opt/patchtrial/kanboard/php`, and `/usr/bin/sqlite3`. The PHP wrapper accepts PHP CLI options and opens the pinned script in the isolated worker.

- Place `patchtrial/`, `benchmarks/`, and `generated/` in a clean build context.
- Export the exact Kanboard Git revisions and file inventory in [the benchmark guide](../benchmarks/README.md#replay-the-kanboard-automatic-subtask-timer-separately). Use a bare repository with `refs/heads/reference` pointing to `63bd9f1bb6e9b460e189592c80f014d5ea772217` because Git expands that ref name in the archived `app/constants.php`. Stage the verified `baseline.tar` and `reference.tar` in `kanboard-archives/`.
- Copy `Kanboard.Containerfile` to the context and build with the full local runtime image ID.
- The typed Kanboard capture uses schema `patchtrial-kanboard-cli-capture/v2`; the image must carry `io.patchtrial.kanboard.capture=patchtrial-kanboard-cli-capture/v2`. Do not repoint an existing QA configuration until the derived image has been checked; prior receipts stay readable independently of readiness.
- `generated/kanboard_move_server.py` is unchanged Synapse 0.1.9 output. Local Auto found the correct endpoint but made its parameters `Any`. The separate `kanboard_move_adapter.py` publishes and enforces the exact integer schema, then calls the generated function. The bridge also refuses any other path or second dispatch. Provenance records all three digests (scanned contract, raw output, and adapter).

```sh
podman build --network=none --pull=never --platform linux/arm64 \
  --build-arg BASE_IMAGE="$PINNED_LOCAL_RUNTIME" \
  --file "$REVIEWED_CONTEXT/Kanboard.Containerfile" --tag patchtrial-team-kanboard "$REVIEWED_CONTEXT"
podman image inspect patchtrial-team-kanboard --format '{{.Id}}'
```

Configure the case as `kanboard-5376` and set its `worker_image_id` to the full local image ID. The browser receipt compares the saved estimate, task move, and timer on both commits. SQLite checks the persisted task, subtask, and automatic action separately from the PHP response.

## Host acceptance

Use a dedicated rootless Podman service account on Linux arm64 with delegated cgroup v2 CPU, memory and PID controllers. Confirm that readiness succeeds with the configured image. Run the pinned case from the authenticated team inbox and review the recorded calls, independent state checks, and receipt SHA-256. Rehearse app restart, an interrupted run, an invalid or changed image, receipt restore, and a controlled HOLD before admitting a team.

Version 2 reserves one container name for both recipes. If cleanup cannot be confirmed, the current console disables approvals and trials for both cases and keeps saved receipts readable. Before restarting, have the operator inspect the local worker; startup readiness refuses any occupied shared or earlier recipe-specific slot. The runner never removes a container merely by its name.
