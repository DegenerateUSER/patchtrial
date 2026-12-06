import type { BuildRun, Trial } from "../lib/trial";
import { DownloadLink } from "./download-link";

const builds: Record<BuildRun["build"], string> = {
  original: "Original build", fake: "False-green patch", corrected: "Corrected patch",
};
const recovery = {
  LEAVE_ALONE: "Leave alone", CANDIDATE_FOR_RETRY: "Candidate for retry", NEEDS_REVIEW: "Needs review",
};

export function TrialEvidence({ result }: { result: Trial | null }) {
  return (
    <section className="panel evidence" aria-labelledby="evidence-heading">
      <div className="panel-head">
        <div><p className="eyebrow">03 / Evidence</p><h2 id="evidence-heading">Patch comparison</h2></div>
        {result && <span className="badge" data-tone={result.status}>{result.status}</span>}
      </div>
      <p className="panel-description">Same input and starting state. Three prewritten builds. The saved state decides.</p>
      {!result ? <div className="empty"><span aria-hidden="true">◎</span><div><strong>No trial yet</strong><p>Approve an expectation and run the comparison to see real results.</p></div></div> : <>
        <div id="verdicts" className="build-list" aria-label="Build verdicts">
          {result.runs.length === 0 && <p className="empty">No builds could be verified.</p>}
          {result.runs.map((run) => (
            <article key={run.build} className="build-row" data-verdict={run.verdict}>
              <div className="build-line">
                <h3>{builds[run.build]}</h3>
                <span className="badge" data-tone={run.verdict}>{run.verdict.replaceAll("_", " ")}</span>
              </div>
              <dl className="observations">
                <div><dt>HTTP</dt><dd>{run.http_statuses.join(" / ")}</dd></div>
                <div><dt>Workspaces saved</dt><dd>{run.state.workspace_count}</dd></div>
                <div><dt>Healthy control</dt><dd>{run.control_passed ? "Pass" : "Fail"}</dd></div>
              </dl>
              <p>{run.reason}</p>
              <details>
                <summary>State after each attempt</summary>
                <ol>
                  {run.states_after_each_attempt.map((state, index) => (
                    <li key={index}>Saved {state.workspace_count} · Active {state.active_count} · Correct owner {state.correct_owner_count}</li>
                  ))}
                </ol>
              </details>
            </article>
          ))}
        </div>
        {result.notes.length > 0 && <p className="evidence-note">{result.notes.join(" ")}</p>}
        <div className="actions">
          <DownloadLink className="button" href={`/api/runs/${encodeURIComponent(result.run_id)}/download`}
            filename={`patchtrial-${result.run_id}.json`}>Download JSON evidence</DownloadLink>
        </div>
        <details id="trace" className="trace">
          <summary>Synapse MCP trace &amp; digests</summary>
          <p>Approval SHA-256 <code>{result.approval_sha256}</code></p>
          {result.runs.map((run) => <div className="trace-build" key={run.build}>
            <h3>{builds[run.build]}</h3>
            <p>Build SHA-256 <code>{run.build_sha256}</code></p>
            <p>Seed SHA-256 <code>{run.seed_sha256}</code></p>
            <ul>{run.tool_calls.map((call, index) => <li key={index}><code>{call.tool} · {call.method} {call.path} → HTTP {call.status}</code></li>)}</ul>
          </div>)}
        </details>
        <div id="triage" className="triage">
          {result.triage.length > 0 && <><h3>Prior-job triage <small>Read-only</small></h3><ul>
            {result.triage.map((job) => <li key={job.job_id}>
              <strong>{recovery[job.decision]}</strong><code>{job.job_id}</code><p>{job.reason}</p>
            </li>)}
          </ul></>}
        </div>
      </>}
    </section>
  );
}
