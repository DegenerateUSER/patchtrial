import assert from "node:assert/strict";
import test from "node:test";
import { reviewedCases, selectedWorker } from "../lib/team-cases.ts";

const ready = { status: "READY" };
const unavailable = { status: "UNAVAILABLE", reason: "PINNED_IMAGE_UNAVAILABLE" };
const advertised = [
  { issue_number: 17, case_id: "datasette-1681", worker: ready },
  { issue_number: 23, case_id: "kanboard-5376", worker: unavailable },
];

test("a selected case uses only its own worker status, never aggregate readiness", () => {
  const cases = reviewedCases(advertised);
  assert.deepEqual(cases.map(({ issue_number, case_id }) => [issue_number, case_id]), [[17, "datasette-1681"], [23, "kanboard-5376"]]);
  assert.equal(selectedWorker(ready, cases, 17).status, "READY");
  assert.equal(selectedWorker(ready, cases, 23).status, "UNAVAILABLE");
  assert.equal(selectedWorker(ready, cases, null), null);
  assert.equal(selectedWorker(ready, cases, 7), null);
});

test("an old server keeps its legacy worker while malformed enrollment data cannot enable approval", () => {
  assert.equal(reviewedCases(undefined), null);
  assert.equal(selectedWorker(ready, reviewedCases(undefined), null), ready);
  for (const invalid of [null, {}, [{ ...advertised[0], case_id: "other" }],
    [advertised[0], { ...advertised[1], issue_number: 17 }],
    [advertised[0], { ...advertised[1], case_id: "datasette-1681" }],
    [{ ...advertised[0], issue_number: "17" }],
    [{ ...advertised[0], worker: { status: "UNKNOWN" } }]]) {
    assert.deepEqual(reviewedCases(invalid), []);
    assert.equal(selectedWorker(ready, reviewedCases(invalid), 17), null);
  }
});
