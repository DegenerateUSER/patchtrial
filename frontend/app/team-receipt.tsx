import { hoursText, presentRecordedControl, presentTeamReceipt, receiptHref, type KanboardComparison } from "../lib/team-receipt";
import { prSummarySource } from "../lib/team-pr-summary";
import { TeamPrSummary } from "./team-pr-summary";
import { DownloadLink } from "./download-link";

function truth(value: boolean | undefined) {
  return value === undefined ? "Not recorded" : value ? "Yes" : "No";
}

export function ExpectedKanboardRows({ outcomes }: { outcomes: KanboardComparison }) {
  const { baseline, reference } = outcomes;
  function saved(value: number | undefined) { return value === undefined ? "Not recorded" : hoursText(value); }
  return <table className="team-observations judge-observations">
    <caption>Expected after moving the task</caption>
    <thead><tr><th scope="col">Observation</th><th scope="col">Old commit</th><th scope="col">Fixed commit</th></tr></thead>
    <tbody>
      <tr><th scope="row">Saved estimate</th><td>{saved(baseline.estimate_hours)}</td><td>{saved(reference.estimate_hours)}</td></tr>
      <tr><th scope="row">Task moved</th><td>{truth(baseline.task_moved)}</td><td>{truth(reference.task_moved)}</td></tr>
      <tr><th scope="row">Automatic timer started</th><td>{truth(baseline.timer_started)}</td><td>{truth(reference.timer_started)}</td></tr>
    </tbody>
  </table>;
}

function RehearsalTable({ rows, caption, kanboard, candidate }: {
  rows: ReturnType<typeof presentTeamReceipt>["rehearsal"]; caption: string; kanboard: boolean; candidate: string;
}) {
  return <table className="team-observations judge-observations judge-rehearsal">
    <caption>{caption}</caption>
    <thead><tr><th scope="col">{kanboard ? "Observation" : "Filter"}</th><th scope="col">Old commit</th><th scope="col">{candidate}</th></tr></thead>
    <tbody>{rows.map(({ label, category, baseline, reference }, index) =>
      <tr key={label} className={kanboard && index === 0 ? "judge-estimate" : undefined} data-category={category}>
        <th scope="row"><small>{category}</small><strong>{label}</strong></th>
        <td>{baseline}</td><td>{reference}</td>
      </tr>)}</tbody>
  </table>;
}

function CheckList({ checks }: { checks: ReturnType<typeof presentTeamReceipt>["checks"] }) {
  return checks.length ? <dl className="team-checks">{checks.map(({ key, label, passed }) =>
    <div key={key}><dt>{label}</dt><dd data-passed={passed}>{passed ? "Passed" : "Not confirmed"}</dd></div>
  )}</dl> : <p className="muted">These checks were not recorded in this receipt.</p>;
}

export function ReceiptCard({ receipt, standalone = false, fresh = false, recordedControl }: {
  receipt: unknown; standalone?: boolean; fresh?: boolean; recordedControl?: unknown;
}) {
  const view = presentTeamReceipt(receipt);
  const control = presentRecordedControl(receipt, recordedControl);
  const summary = prSummarySource(receipt);
  const title = view.source?.title ?? "Patch verdict";
  const live = view.liveReview;
  const Heading = standalone ? "h1" : "h3";
  const href = receiptHref(view.id);
  return <article className="judge-receipt" aria-labelledby="receipt-title">
    <div className="panel-head judge-heading">
      <div>
        <p className="eyebrow">{view.status === "RUNNING" ? "Run in progress" : fresh ? "Just completed" : "Recorded run"}
          {view.recordedAt && <> · {view.recordedDateLabel} <time dateTime={view.recordedAt}>{view.recordedAt.replace("T", " ").slice(0, 19)} UTC</time></>}
        </p>
        <Heading id="receipt-title">{title}</Heading>
      </div>
      <span className="badge judge-badge" data-tone={view.status}>{view.status}</span>
    </div>
    <p className="judge-decision">{view.explanation}</p>
    {live && <section className="expectation team-operation" aria-label="Live replay evidence">
      <strong>{live.localFixture ? "Local QA replay · tracking issue fixture" : "Live PR replay"}</strong>
      <p>{live.candidate === "noop" ? "Same-tree no-op" : "Upstream fix"} · {live.appDispatches ?? "Unknown"} app dispatches</p>
      <p>Generated MCP tool: {live.tool ? <code>{live.tool}</code> : "Not called"}{live.version && <> · Synapse {live.version}</>}</p>
      {live.vendorTreeSha256 && <p>Pinned vendor tree SHA-256: <code>{live.vendorTreeSha256}</code></p>}
      <details><summary>Approved and live catalog digests</summary><dl className="team-checks">
        <div><dt>Approved catalog</dt><dd><code>{live.approved ?? "Not recorded"}</code></dd></div>
        <div><dt>Live catalog</dt><dd><code>{live.live ?? "Unavailable"}</code></dd></div>
      </dl></details>
      {view.reason && <p>Verifier reason: <code>{view.reason}</code></p>}
    </section>}
    {view.rehearsalCaption && <RehearsalTable rows={view.rehearsal} caption={view.rehearsalCaption}
      kanboard={view.outcomes !== null} candidate={view.pins[1].label} />}
    <div className="judge-sources" aria-label="Public upstream sources">
      {view.source && <a href={view.source.href} target="_blank" rel="noreferrer">Public GitHub issue <span aria-hidden="true">↗</span></a>}
      {view.pins[1].href && live?.candidate !== "noop" && <a href={view.pins[1].href} target="_blank" rel="noreferrer">Pinned fix <code>{view.pins[1].commit?.slice(0, 7)}</code> <span aria-hidden="true">↗</span></a>}
    </div>
    <div className="actions judge-actions">
      {!standalone && href && <a className="button team-link" href={href}>Open saved receipt</a>}
      {view.id && view.status !== "RUNNING" && <DownloadLink className="button team-link"
        href={`/api/team/runs/${view.id}/download`} filename={`patchtrial-team-${view.id}.json`}>Download JSON receipt</DownloadLink>}
      {standalone && <span className="muted">Share this address within the local demo.</span>}
      {summary && <TeamPrSummary key={`${summary.caseId}:${summary.runId}`} runId={summary.runId} />}
    </div>
    <details className="judge-details">
      <summary>How we know</summary>
      <section aria-label="Captured Synapse MCP calls">
        <h3>Captured Synapse MCP calls</h3>
        {view.synapseVersion && <p className="muted">Synapse CLI <code>{view.synapseVersion}</code>. Listed in captured order for each build.</p>}
        {view.provenance && <p className="muted">Synapse generated the operation. PatchTrial’s type adapter restricts its integer arguments.</p>}
        {view.trace.some(({ calls }) => calls.some(({ cliExit }) => cliExit !== null)) &&
          <p className="muted">Bridge HTTP is the tool transport response, not a Kanboard HTTP response or proof of saved state.</p>}
        {view.trace.length ? view.trace.map(({ role, label, calls }) => <div className="judge-trace" key={role}>
          <h4>{label}</h4>
          <table className="team-observations judge-call-table">
            <thead><tr><th scope="col">Order · step</th><th scope="col">Tool</th><th scope="col">Recorded result</th><th scope="col">Duration</th></tr></thead>
            <tbody>{calls.map(({ order, tool, step, bridgeHttp, cliExit, appHttp, durationMs, arguments: args, output }) => <tr key={order}>
              <th scope="row">{order} · <code>{step}</code></th><td><code>{tool}</code>
                {args && <><br /><small className="muted"><code>task_id={args.task_id}, column_id={args.column_id}</code></small></>}
              </td>
              <td>{[bridgeHttp !== null ? `Bridge HTTP ${bridgeHttp}` : null, cliExit !== null ? `PHP exit ${cliExit}` : null,
                appHttp !== null ? `App HTTP ${appHttp}` : null].filter(Boolean).join(" · ") || "Not recorded"}
                {output && <><br /><small>Tool returned {hoursText(output.time_estimated)}; move {output.moved ? "reported" : "not reported"}.</small></>}
              </td>
              <td>{durationMs === null ? "Not recorded" : `${durationMs} ms`}</td>
            </tr>)}</tbody>
          </table>
        </div>) : live?.tool ? <p>Called <code>{live.tool}</code> after matching the live catalog. The complete exchange summary is in the downloadable receipt.</p>
          : <p className="muted">No MCP calls were recorded for this receipt.</p>}
      </section>
      <section aria-label="Independent state read-back">
        <h3>Independent state read-back</h3>
        {view.outcomes && <p className="muted">Separately from the tool calls, the verifier checked SQLite for the saved estimate, task move, automatic timer, and unaffected control state.</p>}
        <CheckList checks={view.checks.filter(({ group }) => group === "readback")} />
      </section>
      <section aria-label="Pinned revisions and provenance">
        <h3>Pinned revisions</h3>
        <dl className="team-checks">{view.pins.map(({ role, label, commit, href: pin }) =>
          <div key={role}><dt>{label}</dt><dd>{pin ? <a href={pin} target="_blank" rel="noreferrer"><code>{commit}</code></a>
            : <code>{commit ?? "Not recorded"}</code>}</dd></div>
        )}</dl>
        {view.provenance && <details><summary>Synapse artifact provenance</summary>
          <dl className="team-checks">
            <div><dt>Generated server SHA-256</dt><dd><code>{view.provenance.generated}</code></dd></div>
            <div><dt>Scanned contract SHA-256</dt><dd><code>{view.provenance.contract}</code></dd></div>
            <div><dt>Type adapter SHA-256</dt><dd><code>{view.provenance.adapter}</code></dd></div>
          </dl>
        </details>}
        <CheckList checks={view.checks.filter(({ group }) => group === "provenance")} />
        {view.reason && <p className="muted">Verifier reason: <code>{view.reason}</code></p>}
      </section>
    </details>
    {control && <section className="judge-control" id="recorded-control" aria-labelledby="recorded-control-title">
      <div className="panel-head judge-heading"><div><p className="eyebrow">Recorded benchmark control · not a team run</p>
        <h2 id="recorded-control-title">Contrast: estimate-erased control</h2></div>
        <span className="badge judge-badge" data-tone={control.verdict}>{control.verdict}</span>
      </div>
      <p><strong>Unmet check:</strong> The reference did not match the reviewed saved estimate.</p>
      {control.savedByKnownFix && control.savedInControl && <dl className="observations">
        <div><dt>Known fix · VERIFIED receipt</dt><dd>{control.savedByKnownFix} saved</dd></div>
        <div><dt>Estimate-erased comparator input</dt><dd>{control.savedInControl} saved</dd></div>
      </dl>}
      <p className="muted"><code>{control.failedCheck} = false</code>. A comparator rejection means the supplied outcome missed the expectation. The team journal uses <strong>HOLD</strong> when it does not verify a replay, including a mismatch or incomplete evidence.</p>
      <details><summary>Recorded control provenance</summary>
        <p>Reason: <code>{control.reason}</code></p><p>Comparator input SHA-256: <code>{control.inputHash}</code></p>
        {control.savedInControl && <p>The control value was recovered from the exact hash-matched comparison input, not from a second tool call.</p>}
      </details>
    </section>}
  </article>;
}
