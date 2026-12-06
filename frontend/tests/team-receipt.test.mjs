import assert from "node:assert/strict";
import test from "node:test";
import { presentExecutionScope, presentRecordedControl, presentTeamReceipt, receiptHref, receiptLocation } from "../lib/team-receipt.ts";

const id = "a8b9bee9b94e4b0cadf7cb33963a2e4e";
const baselineCommit = "86a7fff9d484f65f1620888ae51da7b27a168b03";
const referenceCommit = "63bd9f1bb6e9b460e189592c80f014d5ea772217";
const old = { estimate_hours: 0, task_moved: true, timer_started: true };
const fixed = { estimate_hours: 5, task_moved: true, timer_started: true };

function receipt(evidence = {}, extra = {}) {
  return {
    run_id: id, case: { id: "kanboard-5376" }, status: "VERIFIED",
    source: { repository: "private/qa", url: "https://github.com/private/qa/issues/2" },
    review: { case_id: "kanboard-5376", baseline_commit: baselineCommit, reference_commit: referenceCommit,
      kanboard: { baseline: old, reference: fixed } },
    result: { reason: "REFERENCE_RESTORED_EXPECTED_OUTCOME", evidence },
    ...extra,
  };
}

test("shows actual persisted values and pinned public upstream links, not the QA tracker", () => {
  const view = presentTeamReceipt(receipt({ kanboard: { baseline: old, reference: fixed } }));
  assert.equal(view.source.href, "https://github.com/kanboard/kanboard/issues/5376");
  assert.equal(view.pins[0].commit, baselineCommit);
  assert.equal(view.pins[1].href, `https://github.com/kanboard/kanboard/commit/${referenceCommit}`);
  assert.deepEqual(view.outcomes, { baseline: old, reference: fixed });
  assert.match(view.explanation, /0 hours.*5 hours/);
  assert.doesNotMatch(JSON.stringify(view), /private\/qa/);
});

test("a stale Synapse review shows both catalog digests and zero app dispatches", () => {
  const approved = "a".repeat(64), live = "b".repeat(64);
  const view = presentTeamReceipt({ ...receipt(), schema: "patchtrial-synapse-pr-run/v1", status: "HOLD",
    case: { id: "datasette-1980" }, source: { kind: "local-qa-fixture" },
    review: { baseline_commit: baselineCommit, reference_commit: baselineCommit, candidate: "noop",
      discovery: { catalog_sha256: approved, synapse_cli_version: "0.1.9" } },
    result: { reason: "STALE_SYNAPSE_CATALOG", evidence: { dispatch_count: 0, call: null,
      live_catalog: { catalog_sha256: live } } },
  });
  assert.equal(view.source.href, "https://github.com/simonw/datasette/issues/1980");
  assert.match(view.explanation, /changed after approval/);
  assert.deepEqual(view.liveReview, { approved, live, appDispatches: 0, tool: null,
    localFixture: true, candidate: "noop", version: "0.1.9" });
  assert.deepEqual(view.trace, []);
});

test("live Kanboard derives the held no-op estimate from SQLite, not expected or legacy values", () => {
  const build = { outcome: { moved_task: [1, 1, 2, 1, "Track migration", 0], timers: [[1, 1, 1, 1, 1]] } };
  const comparison = { builds: { baseline: build, reference: build } };
  const view = presentTeamReceipt({ ...receipt(), schema: "patchtrial-synapse-pr-run/v1", status: "HOLD",
    review: { baseline_commit: baselineCommit, reference_commit: referenceCommit, candidate: "noop" },
    result: { reason: "REFERENCE_OUTCOME_MISMATCH", comparison, evidence: {
      dispatch_count: 2, kanboard: { baseline: old, reference: fixed },
    } },
  });
  assert.deepEqual(view.outcomes, { baseline: old, reference: old });
  assert.equal(view.pins[1].href, null);
  assert.deepEqual(view.rehearsal[0], { label: "Saved estimate", category: "No change", baseline: "0 h", reference: "0 h" });
  assert.match(view.explanation, /no-op.*0 hours.*0 hours/);
});

test("live Kanboard stale receipt does not claim independent SQLite observations", () => {
  const view = presentTeamReceipt({ ...receipt(), schema: "patchtrial-synapse-pr-run/v1", status: "HOLD",
    result: { reason: "STALE_SYNAPSE_CATALOG", evidence: { dispatch_count: 0, call: null } },
  });
  assert.equal(view.outcomes, null);
  assert.equal(view.rehearsalCaption, null);
});

test("Linux v2 receipts present actual dispatch counts and estimate readback", () => {
  const baseline = { outcome: { moved_task: [1, 1, 2, 1, "Track migration", 0], timers: [[1, 1, 1, 1, 1]] } };
  const reference = { outcome: { ...baseline.outcome, moved_task: [1, 1, 2, 1, "Track migration", 5] } };
  const view = presentTeamReceipt({ ...receipt(), schema: "patchtrial-synapse-pr-run/v2",
    result: { reason: "REFERENCE_RESTORED_EXPECTED_OUTCOME", comparison: { builds: { baseline, reference } },
      evidence: { dispatch_count: 2 } },
  });
  assert.equal(view.liveReview.appDispatches, 2);
  assert.deepEqual(view.outcomes, { baseline: old, reference: fixed });
});

test("only a Linux v2 receipt exposes its exact pinned vendor tree SHA-256", () => {
  const tree = "c".repeat(64);
  const schema = "patchtrial-synapse-pr-run/v2";
  const base = receipt();
  const linux = { ...base, schema, case: { id: "datasette-1980" },
    review: { ...base.review, case_id: "datasette-1980", worker: { kind: "linux-arm64-rootless-podman",
      vendor_bundle_sha256: "a".repeat(64), vendor_tree_sha256: tree } } };
  assert.equal(presentTeamReceipt(linux).liveReview.vendorTreeSha256, tree);
  for (const pin of [undefined, {}, tree.toUpperCase(), `${tree}\n`]) {
    const review = { ...linux.review, worker: { ...linux.review.worker, vendor_tree_sha256: pin } };
    assert.equal(presentTeamReceipt({ ...linux, review }).liveReview.vendorTreeSha256, null);
  }
  assert.equal(Object.hasOwn(presentTeamReceipt({ ...linux, schema: "patchtrial-synapse-pr-run/v1" }).liveReview,
    "vendorTreeSha256"), false);
  assert.equal(presentTeamReceipt({ ...linux, schema: "patchtrial-team-run/v1" }).liveReview, null);
});

test("live Kanboard review displays typed arguments separately from the generated Any schema", () => {
  const tool = "move_task_and_capture_estimate", arguments_ = { task_id: 1, column_id: 2 };
  const scope = { tool, steps: ["base", "fix"], operation: "Move the seeded task.", arguments: arguments_ };
  const discovery = { case_id: "kanboard-5376", catalog_sha256: "a".repeat(64),
    contract_sha256: "b".repeat(64), generated_sha256: "c".repeat(64),
    catalog: { tools: [{ name: tool, inputSchema: { type: "object" } }] } };
  const review = { case_id: "kanboard-5376", execution_scope: scope, discovery };
  assert.deepEqual(presentExecutionScope(review)?.arguments, arguments_);
  assert.equal(presentExecutionScope(review)?.provenance, undefined);
  assert.equal(presentExecutionScope({ ...review, execution_scope: { ...scope, arguments: { ...arguments_, task_id: true } } }), null);
});

test("missing recorded observations are not silently upgraded to review expectations", () => {
  const view = presentTeamReceipt(receipt());
  assert.deepEqual(view.outcomes, { baseline: {}, reference: {} });
  assert.doesNotMatch(view.explanation, /0 hours|5 hours/);
  assert.deepEqual(view.trace, []);
});

test("the receipt separates the one saved-estimate change from the two proven controls", () => {
  const view = presentTeamReceipt(receipt({ kanboard: { baseline: old, reference: fixed } }));
  assert.deepEqual(view.rehearsal.map(({ label, category }) => [label, category]), [
    ["Saved estimate", "What changed"],
    ["Automatic timer started", "Stayed working"],
    ["Task moved", "Stayed working"],
  ]);
  assert.deepEqual(view.rehearsal.map(({ baseline, reference }) => [baseline, reference]), [
    ["0 h", "5 h"], ["Yes", "Yes"], ["Yes", "Yes"],
  ]);
});

test("unchanged estimate and missing or failed controls cannot look like recovery", () => {
  const view = presentTeamReceipt(receipt({ kanboard: { baseline: old, reference: {
    estimate_hours: 0, task_moved: false,
  } } }));
  assert.deepEqual(view.rehearsal.map(({ category, reference }) => [category, reference]), [
    ["No change", "0 h"], ["Not fully recorded", "Not recorded"], ["Did not stay working", "No"],
  ]);
  assert.equal(presentTeamReceipt(receipt()).rehearsal.every(({ category }) => category === "Not fully recorded"), true);
});

test("approval shows the generated tool and fixed operation from the proposal, never from issue metadata or results", () => {
  const scope = { tool: "run_benchmark_step", steps: ["move-task"], operation: "Move the seeded task once per build." };
  assert.deepEqual(presentExecutionScope({ execution_scope: scope }), scope);
  assert.equal(presentExecutionScope({ case_id: "kanboard-5376", tool: "run_benchmark_step" }), null);
  assert.equal(presentExecutionScope({ execution_scope: { ...scope, steps: ["https://bad.local/"] } }), null);
  assert.equal(presentExecutionScope({ execution_scope: { ...scope, steps: [] } }), null);
});

test("maintains capture order by build and shows only recorded timing and results", () => {
  const first = { tool: "run_benchmark_step", step: "first", bridge_http: 200, cli: { exit_code: 0 } };
  const second = { tool: "run_benchmark_step", step: "second", bridge_http: 200, app: { status: 204 }, duration_ms: 0 };
  const view = presentTeamReceipt(receipt({ captures: { reference: { calls: [second] }, baseline: { calls: [first, second] } } }));
  assert.deepEqual(view.trace.map(({ role, calls }) => [role, calls.map(({ order, step }) => [order, step])]),
    [["baseline", [[1, "first"], [2, "second"]]], ["reference", [[1, "second"]]]]);
  assert.equal(view.trace[0].calls[0].tool, "run_benchmark_step");
  assert.equal(view.trace[0].calls[0].durationMs, null);
  assert.equal(view.trace[0].calls[1].durationMs, 0);
  assert.equal(view.trace[0].calls[0].cliExit, 0);
  assert.equal(view.trace[0].calls[1].appHttp, 204);
});

test("the adapted generated tool exposes the pinned integers and actual tool output without replacing SQLite", () => {
  const tool = "move_task_and_capture_estimate";
  const args = { task_id: 1, column_id: 2 };
  const proof = { synapse_sha256: "a".repeat(64), synapse_contract_sha256: "b".repeat(64), synapse_adapter_sha256: "c".repeat(64),
    synapse_cli_version: "0.1.9", synapse_type_binding: "strict-mcp-adapter/v1" };
  const scope = { tool, operation: "Move and capture once per build.", steps: ["move-task"], arguments: args, ...proof };
  assert.deepEqual(presentExecutionScope({ execution_scope: scope }).arguments, args);
  assert.equal(presentExecutionScope({ execution_scope: { ...scope, arguments: { task_id: "1", column_id: 2 } } }), null);
  const output = { moved: true, ...args, time_estimated: 0 };
  const view = presentTeamReceipt(receipt({ ...proof, kanboard: { baseline: old, reference: fixed },
    captures: { baseline: { calls: [{ tool, step: "move-task", arguments: args, output, bridge_http: 200, duration_ms: 53 }] } },
  }));
  assert.deepEqual(view.trace[0].calls[0].arguments, args);
  assert.deepEqual(view.trace[0].calls[0].output, output);
  assert.equal(view.provenance.adapter, proof.synapse_adapter_sha256);
  assert.equal(view.rehearsal[0].reference, "5 h");
});

test("a held decision names the failed check and can display a real false observation", () => {
  const view = presentTeamReceipt(receipt({}, {
    status: "HOLD", result: { reason: "REFERENCE_OUTCOME_MISMATCH", checks: { reference_matches: false },
      evidence: { kanboard: { baseline: old, reference: { estimate_hours: 0, task_moved: false } } } },
  }));
  assert.equal(view.outcomes.reference.task_moved, false);
  assert.equal(view.outcomes.reference.timer_started, undefined);
  assert.match(view.explanation, /did not match the reviewed outcome/);
  assert.deepEqual(view.checks.map(({ key, passed }) => [key, passed]), [["reference_matches", false]]);
});

const datasetteExpectations = {
  control: { above_two: [5, 6] },
  baseline: { above_three_point_five: [], above_negative_two: [] },
  fixed: { above_three_point_five: [6], above_negative_two: [2, 3, 4, 5, 6] },
};
const datasetteBuilds = {
  baseline: { control: datasetteExpectations.control, outcome: datasetteExpectations.baseline },
  reference: { control: datasetteExpectations.control, outcome: datasetteExpectations.fixed },
};

function datasetteReceipt(builds, { status = "VERIFIED", reason } = {}) {
  return {
    status, review: { case_id: "datasette-1681", base_commit: baselineCommit, assertions: datasetteExpectations },
    result: { reason, evidence: {
      comparison: { expectations: datasetteExpectations, builds },
      captures: { baseline: { calls: [{ tool: "run_benchmark_step", step: "decimal", app: { status: 200 } }] } },
    } },
    checks: { reference_matches: status === "VERIFIED" },
  };
}

test("a Datasette receipt compares the observed rows returned by both builds", () => {
  const view = presentTeamReceipt(datasetteReceipt(datasetteBuilds));
  assert.deepEqual(view.rehearsal, [
    { label: "Greater than 2", category: "Unchanged control", baseline: "5, 6", reference: "5, 6" },
    { label: "Greater than 3.5", category: "What changed", baseline: "No rows", reference: "6" },
    { label: "Greater than −2", category: "What changed", baseline: "No rows", reference: "2, 3, 4, 5, 6" },
  ]);
  assert.equal(view.rehearsalCaption, "Observed row IDs returned by Datasette");
});

test("a held Datasette receipt displays recorded rows rather than either set of expectations", () => {
  const view = presentTeamReceipt(datasetteReceipt({
    baseline: { ...datasetteBuilds.baseline, outcome: { above_three_point_five: [6], above_negative_two: [4] } },
    reference: { control: { above_two: [6] }, outcome: { above_three_point_five: [6], above_negative_two: [5] } },
  }, { status: "HOLD", reason: "CONTROL_MISMATCH" }));
  assert.deepEqual(view.rehearsal.map(({ category, baseline, reference }) => [category, baseline, reference]), [
    ["Control changed", "5, 6", "6"], ["No change", "6", "6"], ["What changed", "4", "5"],
  ]);
});

test("an earlier Datasette receipt can keep its pins, HTTP results, and checks without Kanboard placeholders", () => {
  const view = presentTeamReceipt(datasetteReceipt(undefined));
  assert.equal(view.outcomes, null);
  assert.deepEqual(view.rehearsal, []);
  assert.equal(view.rehearsalCaption, null);
  assert.equal(view.explanation, "The recorded replay verified that the fixed commit met the reviewed expectation.");
  assert.equal(view.pins[0].commit, baselineCommit);
  assert.equal(view.trace[0].calls[0].appHttp, 200);
  assert.equal(view.checks[0].passed, true);
});

test("missing or malformed Datasette filter fields leave the legacy receipt intact", () => {
  for (const [label, invalidReference] of [
    ["missing control", { outcome: datasetteBuilds.reference.outcome }],
    ["missing filter", { ...datasetteBuilds.reference, outcome: { above_three_point_five: [6] } }],
    ["string row ID", { ...datasetteBuilds.reference, outcome: { ...datasetteBuilds.reference.outcome, above_negative_two: ["2"] } }],
    ["scalar row ID", { ...datasetteBuilds.reference, control: { above_two: 6 } }],
  ]) {
    const view = presentTeamReceipt(datasetteReceipt({ ...datasetteBuilds, reference: invalidReference }));
    assert.deepEqual(view.rehearsal, [], label);
    assert.equal(view.rehearsalCaption, null, label);
    assert.equal(view.explanation, "The recorded replay verified that the fixed commit met the reviewed expectation.", label);
  }
});

test("receipt URLs are stable and accept only one exact journal identifier", () => {
  assert.equal(receiptHref(id), `/?receipt=${id}`);
  assert.deepEqual(receiptLocation(`?receipt=${id}`), { kind: "receipt", id });
  assert.deepEqual(receiptLocation("?other=1"), { kind: "workspace" });
  for (const invalid of ["?receipt=", "?receipt=%2F..%2Ftest", `?receipt=${id.toUpperCase()}`, `?receipt=${id}&receipt=${id}`]) {
    assert.deepEqual(receiptLocation(invalid), { kind: "invalid" });
  }
  assert.equal(receiptHref("/other"), null);
});

test("the recorded negative control is a comparator rejection, not a new or held journal run", () => {
  const control = { schema: "patchtrial-functional-verdict/v1", case_id: "kanboard-5376",
    verdict: "REJECTED", reason: "REFERENCE_OUTCOME_MISMATCH", input_sha256: "a".repeat(64),
    checks: { reference_matches: false } };
  const good = receipt({ kanboard: { baseline: old, reference: fixed } },
    { presentation: { kind: "recorded-redacted-projection" } });
  const view = presentRecordedControl(good, control);
  assert.equal(view.verdict, "REJECTED");
  assert.equal(view.failedCheck, "reference_matches");
  assert.equal(view.savedByKnownFix, "5 hours");
  assert.equal(presentRecordedControl(good, { ...control, verdict: "HOLD" }), null);
  assert.equal(presentRecordedControl(good, { ...control, checks: { reference_matches: true } }), null);
  assert.equal(presentRecordedControl({ ...good, presentation: undefined }, control), null);
  assert.equal(presentRecordedControl({ ...good, case: { id: "datasette-1681" } }, control), null);
});
