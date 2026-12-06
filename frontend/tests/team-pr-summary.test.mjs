import assert from "node:assert/strict";
import test from "node:test";
import { copyPrMarkdown, loadPrSummary, prSummarySource } from "../lib/team-pr-summary.ts";

const datasette = "datasette-1681";
const kanboard = "kanboard-5376";
const runId = "a8b9bee9b94e4b0cadf7cb33963a2e4e";
const capture = { calls: [{ step: "local-fixture" }] };
const invalidIds = [undefined, null, 123, "", runId.slice(1), runId.toUpperCase(), `${runId}\n`,
  ` ${runId}`, `/${runId}`, `${runId}?x=1`, `%2f${runId}`, `${runId.slice(1)}g`];

function saved(caseId = datasette, status = "VERIFIED") {
  return {
    schema: "patchtrial-team-run/v1", scope: "team-curated-functional", case: { id: caseId }, run_id: runId,
    status, finished_at: "2026-12-05T02:00:00.001+00:00", approval: { operator: "local-only-reviewer" },
    result: { status, run_id: runId, evidence: {
      schema: "patchtrial-team-verification-evidence/v1", case_id: caseId,
      comparison: { schema: "patchtrial-functional-comparison/v1", case_id: caseId },
      captures: { baseline: capture, reference: capture },
      ...(caseId === kanboard ? { synapse_type_binding: "strict-mcp-adapter/v1" } : {}),
    } },
  };
}

function withEvidence(receipt, fields) {
  return { ...receipt, result: { ...receipt.result, evidence: { ...receipt.result.evidence, ...fields } } };
}

test("routes completed supported receipts by case and run ID only", () => {
  for (const caseId of [datasette, kanboard]) {
    for (const status of ["VERIFIED", "HOLD"]) {
      assert.deepEqual(prSummarySource(saved(caseId, status)), { caseId, runId });
    }
  }
});

test("hides the action for legacy, recorded-only, or unsupported receipt sources", () => {
  const receipt = saved();
  for (const [label, candidate] of [
    ["legacy schema", { ...receipt, schema: undefined }],
    ["different scope", { ...receipt, scope: "guided-replay" }],
    ["recorded projection", { ...saved(kanboard), presentation: { kind: "recorded-redacted-projection" } }],
    ["unsupported case", saved("other-1681")],
    ["inferred case", { ...receipt, case: undefined, review: { case_id: datasette } }],
    ["untyped Kanboard", withEvidence(saved(kanboard), { synapse_type_binding: undefined })],
    ["unknown Kanboard adapter", withEvidence(saved(kanboard), { synapse_type_binding: "strict-mcp-adapter/v2" })],
  ]) assert.equal(prSummarySource(candidate), null, label);
});

test("hides the action when the terminal evidence is missing or mismatched", () => {
  const receipt = saved(datasette, "HOLD");
  for (const [label, candidate] of [
    ["running", saved(datasette, "RUNNING")],
    ["interrupted", saved(datasette, "INTERRUPTED")],
    ["unfinished", { ...receipt, finished_at: null }],
    ["empty evidence", { ...receipt, result: { ...receipt.result, evidence: {} } }],
    ["mismatched result status", { ...receipt, result: { ...receipt.result, status: "VERIFIED" } }],
    ["mismatched result ID", { ...receipt, result: { ...receipt.result, run_id: "0".repeat(32) } }],
    ["mismatched evidence case", withEvidence(receipt, { case_id: kanboard })],
    ["no saved comparison", withEvidence(receipt, { comparison: undefined })],
    ["missing reference capture", withEvidence(receipt, { captures: { baseline: capture } })],
    ["empty calls", withEvidence(receipt, { captures: { baseline: capture, reference: { calls: [] } } })],
  ]) assert.equal(prSummarySource(candidate), null, label);
});

test("never normalizes a malformed receipt ID into a PR summary source", () => {
  const receipt = saved();
  for (const invalid of invalidIds) {
    assert.equal(prSummarySource({ ...receipt, run_id: invalid, result: { ...receipt.result, run_id: invalid } }), null,
      JSON.stringify(invalid));
  }
});

test("loads the server Markdown unchanged from the authenticated same-origin GET", async (t) => {
  const markdown = "## Verification\n\n| Old | Fixed |\n| 0 h | 5 h |\n";
  const fetch = t.mock.method(globalThis, "fetch", async () => Response.json({ markdown, operator: "local-only-reviewer" }));
  const { signal } = new AbortController();

  assert.deepEqual(await loadPrSummary(runId, signal), { kind: "ready", markdown });
  assert.equal(fetch.mock.callCount(), 1);
  assert.deepEqual(fetch.mock.calls[0].arguments, [`/api/team/runs/${runId}/pr-summary`, {
    method: "GET", credentials: "same-origin", mode: "same-origin", redirect: "error", cache: "no-store", signal,
  }]);
});

test("does not request a summary for a malformed run ID", async (t) => {
  const fetch = t.mock.method(globalThis, "fetch", async () => Response.json({ markdown: "must not be requested" }));
  const { signal } = new AbortController();
  for (const invalid of invalidIds) assert.deepEqual(await loadPrSummary(invalid, signal), { kind: "error" });
  assert.equal(fetch.mock.callCount(), 0);
});

test("a 409 exposes only the insufficient-evidence state", async (t) => {
  t.mock.method(globalThis, "fetch", async () => Response.json({
    detail: "local-only-reviewer", markdown: "should not render",
  }, { status: 409 }));
  assert.deepEqual(await loadPrSummary(runId, new AbortController().signal), { kind: "insufficient" });
});

test("bad responses and network failures never supply replacement Markdown", async (t) => {
  const failures = [
    ["rejected request", () => Response.json({ markdown: "not a summary" }, { status: 401 })],
    ["missing field", () => Response.json({ detail: "private response" })],
    ["wrong field type", () => Response.json({ markdown: 123 })],
    ["blank text", () => Response.json({ markdown: " \n " })],
    ["invalid JSON", () => new Response("not JSON")],
    ["network failure", () => { throw new Error("private exception"); }],
  ];
  const responses = failures.map(([, respond]) => respond);
  const fetch = t.mock.method(globalThis, "fetch", async () => responses.shift()());
  const { signal } = new AbortController();
  for (const [label] of failures) assert.deepEqual(await loadPrSummary(runId, signal), { kind: "error" }, label);
  assert.equal(fetch.mock.callCount(), failures.length);
});

test("discards a response that arrives after the receipt request is aborted", async (t) => {
  const { promise, resolve } = Promise.withResolvers();
  const fetch = t.mock.method(globalThis, "fetch", () => promise);
  const request = new AbortController();
  const loading = loadPrSummary(runId, request.signal);
  request.abort();
  resolve(Response.json({ markdown: "stale Markdown" }));

  assert.equal(await loading, null);
  assert.equal(await loadPrSummary(runId, request.signal), null);
  assert.equal(fetch.mock.callCount(), 1);
});

test("copies exactly the text shown in the Markdown field", async (t) => {
  const field = { value: "## PatchTrial verification\n\n`0 h` → `5 h`\n", focus: t.mock.fn(), select: t.mock.fn() };
  const writeText = t.mock.fn(async () => {});

  assert.equal(await copyPrMarkdown(field, writeText, new AbortController().signal), "copied");
  assert.deepEqual(writeText.mock.calls.map(({ arguments: args }) => args), [[field.value]]);
  assert.equal(field.focus.mock.callCount(), 0);
  assert.equal(field.select.mock.callCount(), 0);
});

test("selects the displayed Markdown for manual copy when the clipboard fails", async () => {
  const actions = [];
  const field = { value: "## Summary\n", focus: () => actions.push("focus"), select: () => actions.push("select") };
  const deny = async () => { throw new Error("Permission denied"); };

  assert.equal(await copyPrMarkdown(field, deny, new AbortController().signal), "manual");
  assert.deepEqual(actions, ["focus", "select"]);
  assert.equal(field.value, "## Summary\n");
});

test("does not refocus a closed or replaced summary after a late clipboard failure", async (t) => {
  const { promise, reject } = Promise.withResolvers();
  const request = new AbortController();
  const field = { value: "## Previous run\n", focus: t.mock.fn(), select: t.mock.fn() };
  const copying = copyPrMarkdown(field, () => promise, request.signal);
  request.abort();
  reject(new Error("Permission denied"));

  assert.equal(await copying, null);
  assert.equal(field.focus.mock.callCount(), 0);
  assert.equal(field.select.mock.callCount(), 0);
});
