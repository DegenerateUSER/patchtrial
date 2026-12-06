import assert from "node:assert/strict";
import test from "node:test";
import { judgeProof } from "../lib/judge-evidence.ts";
import { presentTeamReceipt } from "../lib/team-receipt.ts";

const checkKeys = ["app_observations_valid", "baseline_reproduces", "reference_matches",
  "baseline_control_matches", "reference_control_matches", "provenance_matches", "tool_calls_match"];
const sample = (id, verdict) => ({ id, file: `${id}.json`, verdict, sha256: "a".repeat(64),
  markdown: "## PatchTrial verification\n\n**Evidence:** Retained-capture fixture\n" });
const fakeSource = { kind: "local-retained-capture-fixture", url: "https://example.invalid/sample",
  repository: "fictional-demo/never-render-this", title: "Synthetic example", note: "Synthetic only" };
const commits = { baseline_commit: "86a7fff9d484f65f1620888ae51da7b27a168b03",
  reference_commit: "63bd9f1bb6e9b460e189592c80f014d5ea772217" };
function kanboard(hours = 5) {
  const status = hours === 5 ? "VERIFIED" : "HOLD";
  return { schema: "patchtrial-team-run/v1", source: fakeSource, case: { id: "kanboard-5376" }, review: commits,
    run_id: "b".repeat(32), approval: { operator: "never-render-this" }, status,
    result: { status, checks: Object.fromEntries(checkKeys.map((key) => [key, key !== "reference_matches" || hours === 5])),
      reason: hours === 5 ? "REFERENCE_RESTORED_EXPECTED_OUTCOME" : "REFERENCE_OUTCOME_MISMATCH",
      evidence: { kanboard: { baseline: { estimate_hours: 0, task_moved: true, timer_started: true },
        reference: { estimate_hours: hours, task_moved: true, timer_started: true } },
        captures: { reference: { calls: [{ tool: "move_task_and_capture_estimate", step: "move-task", bridge_http: 200,
          arguments: {task_id: 1, column_id: 2}, output: { moved: true, task_id: 1, column_id: 2, time_estimated: hours },
          cli: { exit_code: 0 } }] } } } } };
}

test("judge proof reuses the saved outcomes and public pins without emitting synthetic identity data", () => {
  const input = kanboard();
  const proof = judgeProof("kanboard-fixed", input, presentTeamReceipt(input), sample("kanboard-fixed", "VERIFIED"));
  assert.deepEqual(proof.rows.map(({ baseline, reference }) => [baseline, reference]), [["0 h", "5 h"], ["Yes", "Yes"], ["Yes", "Yes"]]);
  assert.equal(proof.source.href, "https://github.com/kanboard/kanboard/issues/5376");
  assert.match(proof.pins[1].href, /63bd9f1bb6e9b460e189592c80f014d5ea772217$/);
  assert.equal(proof.passed, 7);
  assert.equal(proof.download, "/judge-samples/kanboard-fixed.json");
  assert.match(proof.command, /verify-receipt frontend\/public\/judge-samples\/kanboard-fixed\.json --sha256 [a-f0-9]{64} --format markdown$/);
  assert.match(proof.markdown, /^> Synthetic sample — not a live run\.\n\n## PatchTrial verification/);
  assert.doesNotMatch(JSON.stringify(proof), /never-render-this|example\.invalid|b{32}/);
});

test("the no-op example shows HOLD despite the same bridge status, PHP exit, and reported move", () => {
  const input = kanboard(0);
  const proof = judgeProof("kanboard-noop", input, presentTeamReceipt(input), sample("kanboard-noop", "HOLD"));
  assert.equal(proof.rows[0].reference, "0 h");
  assert.equal(proof.failedCheck, "reference_matches");
  assert.equal(proof.passed, 6);
  assert.deepEqual(proof.trace.map(({ calls: [call] }) => [call.bridgeHttp, call.cliExit, call.appHttp, call.output.moved]),
    [[200, 0, null, true]]);
});

test("rejects an archived projection, untrusted source, mixed sample and unsafe download path", () => {
  const model = (input, item) => judgeProof("kanboard-fixed", input, presentTeamReceipt(input), item);
  const fixed = sample("kanboard-fixed", "VERIFIED");
  for (const [input, item] of [
    [{ ...kanboard(), presentation: { kind: "recorded-redacted-projection" } }, fixed],
    [{ ...kanboard(), source: { ...fakeSource, url: "https://example.invalid.not-a-fixture.test/" } }, fixed],
    [kanboard(0), fixed], [kanboard(), { ...fixed, file: "../private.json" }],
  ]) assert.throws(() => model(input, item), /Unexpected static judge sample/);
});
