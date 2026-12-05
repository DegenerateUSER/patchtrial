# Synapse findings

## Pinned local Auto generation

- Actual CLI version: **0.1.9**. Python runtime tested: **3.14.6 arm64**. The exact server in `generated/synapse_auto_server.py` was generated from `sandbox_app` with two explicit routes, not written by hand. Plain Auto generated without a model call or API key in the isolated build; we did not test hosted or Smart Names on this project.
- The generated server reads `ENDPOINT_BASE_URL` at runtime. Separate local stdio sessions using the same artifact route to different disposable builds; no regeneration is needed when only a handler's internals change and the HTTP surface stays the same.
- Successful generated tool output is the endpoint JSON; HTTP failures are tool errors. PatchTrial observes the real upstream HTTP status itself through a loopback observer, rather than guessing a status from an MCP message or a candidate-controlled field. The actual pass/fail uses a separate read-only state check.
- The build exposed `activate` and `get_recovery_job`. Process readiness `/health` was excluded. No real credentials, customer payloads, or external service calls are part of the demo.

## Optional discovery — measured on a tiny fixture, not this UI

With the same CLI version, adding a read-only route and explicitly selecting it with `--discover` produced `synapse_auto_server_2.py`, leaving the old file unchanged. Reconnecting to the old file still listed only its first tool; reconnecting to the new file made the new route callable. The tiny fixture rebuild was about **0.37 seconds**, not a timing claim for a real app. This does not establish hosted refresh behavior or in-process hot reload.

## Scope

One stateful application and deterministic replay harness. Guided proposals are not model runs. A candidate `PASSED` only means it met this incident's independently checked expectation and the healthy control. The sample is not a general-purpose code sandbox or a guarantee about production.
