import assert from "node:assert/strict";
import test from "node:test";
import { prepareProposal, proposalMatchesSelection, recentRunLabels, reviewedCases, selectedWorker } from "../lib/team-cases.ts";

const ready = { status: "READY" };
const unavailable = { status: "UNAVAILABLE", reason: "PINNED_IMAGE_UNAVAILABLE" };
const advertised = [
  { issue_number: 17, case_id: "datasette-1681", worker: ready },
  { issue_number: 23, case_id: "kanboard-5376", worker: unavailable },
];
const snapshot = { issue_number: 1980, case_id: "datasette-1980", source: "github-issue-snapshot",
  repository: "simonw/datasette", repository_id: 107914493, url: "https://github.com/simonw/datasette/issues/1980", worker: ready };
const tracking1980 = { ...advertised[0], issue_number: 1980, worker: unavailable };
const publicSelection = { number: 1980, source: "github-issue-snapshot", case_id: "datasette-1980" };
const trackerSelection = { number: 1980, source: "github-issues", case_id: "datasette-1681" };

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

test("canonical Datasette has a distinct picker identity and does not hide the two tracking cases", () => {
  const cases = reviewedCases([tracking1980, advertised[1], snapshot]);
  assert.deepEqual(cases.map(({ source, issue_number, case_id }) => [source, issue_number, case_id]), [
    ["github-issues", 1980, "datasette-1681"], ["github-issues", 23, "kanboard-5376"],
    ["github-issue-snapshot", 1980, "datasette-1980"],
  ]);
  assert.deepEqual(selectedWorker(ready, cases, 1980), unavailable);
  assert.deepEqual(selectedWorker(ready, cases, 23), unavailable);
  assert.equal(selectedWorker(unavailable, cases, 1980, "github-issue-snapshot").status, "READY");
});

test("bad snapshot identities invalidate the picker rather than becoming tracking cases", () => {
  for (const extra of [{ source: undefined }, { source: "other-source" }, { repository: "other/datasette" },
    { repository_id: "107914493" }, { repository_id: 42 }, { url: `${snapshot.url}/` },
    { issue_number: 1981 }, { case_id: "datasette-1681" }, { worker: { status: "READY", reason: {} } }]) {
    const cases = reviewedCases([tracking1980, advertised[1], { ...snapshot, ...extra }]);
    assert.deepEqual(cases, []);
    assert.equal(selectedWorker(ready, cases, 1980, snapshot.source), null);
  }
  assert.deepEqual(reviewedCases([snapshot, snapshot]), []);
  assert.equal(selectedWorker(ready, reviewedCases(undefined), 1980, snapshot.source), null);
});

test("proposal requests scope issue #1980 to the selected source", () => {
  const cases = reviewedCases([tracking1980, advertised[1], snapshot]);
  assert.deepEqual(prepareProposal(cases, publicSelection, "noop").payload,
    { issue_number: 1980, source: "github-issue-snapshot", candidate: "noop" });
  assert.deepEqual(prepareProposal(cases, trackerSelection, "fix").payload, { issue_number: 1980 });
  assert.deepEqual(prepareProposal(null, trackerSelection, "fix").payload, { issue_number: 1980 });
  assert.equal(prepareProposal(reviewedCases([tracking1980]), publicSelection, "fix"), null);
  assert.equal(prepareProposal(reviewedCases([snapshot]), trackerSelection, "fix"), null);
  assert.equal(prepareProposal(cases, { ...trackerSelection, case_id: "kanboard-5376" }, "fix"), null);
  assert.equal(prepareProposal([], publicSelection, "fix"), null);
  assert.equal(prepareProposal(null, publicSelection, "fix"), null);
});

test("proposal replies must bind the exact selected issue provenance", () => {
  const cases = reviewedCases([tracking1980, advertised[1], snapshot]);
  const publicRequest = prepareProposal(cases, publicSelection, "noop");
  const trackerRequest = prepareProposal(cases, trackerSelection, "fix");
  const repository = "example/qa";
  const pinnedSource = { kind: snapshot.source, number: 1980, repository: snapshot.repository,
    repository_id: snapshot.repository_id, url: snapshot.url, title: "Sort menu", state: "closed" };
  const publicReply = { source: pinnedSource, review: { case_id: "datasette-1980", candidate: "noop" } };
  const trackerSource = { ...pinnedSource, kind: "github-issue", repository, repository_id: 7,
    url: `https://github.com/${repository}/issues/1980`, title: "Tracking ticket" };
  const trackerReply = { source: trackerSource, review: { case_id: "datasette-1681" } };

  assert.equal(proposalMatchesSelection(publicReply, publicRequest, repository), true);
  assert.equal(proposalMatchesSelection(trackerReply, trackerRequest, repository), true);
  assert.equal(proposalMatchesSelection({ ...trackerReply, source: pinnedSource }, trackerRequest, repository), false);
  for (const source of [trackerSource, { ...pinnedSource, url: trackerSource.url },
    { ...pinnedSource, url: `${snapshot.url}/` }, { ...pinnedSource, repository_id: 7 }, null]) {
    assert.equal(proposalMatchesSelection({ ...publicReply, source }, publicRequest, repository), false);
  }
  assert.equal(proposalMatchesSelection({ ...publicReply, review: { ...publicReply.review, candidate: "fix" } },
    publicRequest, repository), false);
});

test("recent reviewed PRs distinguish Fix, No-op and Stale catalog without substituting the app issue number", () => {
  const kanboard = { case_id: "kanboard-5376", issue_number: 2 };
  const datasette = { case_id: "datasette-1980", issue_number: 1980 };
  assert.deepEqual(recentRunLabels({ ...kanboard, control: "fix", status: "VERIFIED" }),
    { title: "Kanboard #5376 · Fix", sourceIssue: "Issue #2" });
  assert.deepEqual(recentRunLabels({ ...kanboard, control: "noop", status: "HOLD" }),
    { title: "Kanboard #5376 · No-op", sourceIssue: "Issue #2" });
  assert.deepEqual(recentRunLabels({ ...kanboard, control: "stale", status: "HOLD" }),
    { title: "Kanboard #5376 · Stale catalog", sourceIssue: "Issue #2" });
  assert.deepEqual(recentRunLabels({ ...datasette, control: "fix", status: "VERIFIED" }),
    { title: "Datasette #1980 · Fix", sourceIssue: "Issue #1980" });
});

test("legacy and incomplete run summaries retain their stored issue-only label", () => {
  for (const run of [{ issue_number: 1, status: "VERIFIED" },
    { issue_number: 1, status: "VERIFIED", case_id: "datasette-1681", control: "fix" },
    { issue_number: 2, status: "HOLD", case_id: "kanboard-5376" },
    { issue_number: 1980, status: "HOLD", case_id: "datasette-1980", control: "other" },
    { issue_number: 1980, status: "HOLD", control: "stale" }]) {
    assert.deepEqual(recentRunLabels(run), { title: `Issue #${run.issue_number}`, sourceIssue: null });
  }
});
