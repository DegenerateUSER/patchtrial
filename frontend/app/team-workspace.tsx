"use client";

import { browserFetch } from "../lib/browser-session";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { reviewedCases, selectedWorker, type TeamWorker } from "../lib/team-cases";
import { isRecordedProjection, presentExecutionScope, receiptHref, type KanboardComparison } from "../lib/team-receipt";
import { ExpectedKanboardRows, ReceiptCard } from "./team-receipt";

type Issue = { number: number; title: string; state: string; eligibility: "CURATED" | "METADATA_ONLY" };
type Page = { issues: Issue[]; page: number; has_more: boolean };

type Review = {
  case_id?: string; baseline_commit?: string; base_commit?: string; reference_commit?: string;
  worker?: { image_id?: string }; assertions?: Record<string, Record<string, unknown>>; kanboard?: KanboardComparison;
  execution_scope?: unknown;
};
type Proposal = { proposal_id: string; proposal_sha256: string; review: Review; source: Issue };
type Approval = { approval_id: string; approved_at: string };
type Run = { run_id: string; issue_number: number; status: string; started_at: string };
type Receipt = {
  run_id: string; status: string; approval?: object;
};
export type Team = {
  team_id: string; repository: string; source: string;
  worker: TeamWorker;
  reviewed_cases?: unknown;
  recorded_review?: Review;
  recorded_control?: unknown;
};

class TeamError extends Error {
  constructor(readonly status: number, message: string) { super(message); }
}

async function teamApi<T>(path = "", payload?: Record<string, string | number>, signal?: AbortSignal): Promise<T> {
  const response = await browserFetch(`/api/team${path}`, {
    cache: "no-store", signal, method: payload ? "POST" : "GET",
    headers: payload ? { "Content-Type": "application/json" } : undefined,
    body: payload ? JSON.stringify(payload) : undefined,
  });
  const data = await response.json().catch(() => null);
  if (!response.ok || data === null) {
    const wait = response.headers.get("Retry-After");
    const messages: Record<number, string> = {
      401: "Sign in with your team operator credential.",
      403: "Your operator account does not have access to this workspace.",
      429: wait && /^\d+$/.test(wait) ? `GitHub is rate limiting the source. Retry in ${wait} seconds.`
        : "GitHub is rate limiting the source. Wait before refreshing.",
    };
    throw new TeamError(response.status, messages[response.status] ?? (
      typeof data?.detail === "string" ? data.detail : "The team service did not respond. Retry from here."
    ));
  }
  return data as T;
}

export function getTeam(signal?: AbortSignal) {
  return teamApi<Team>("", undefined, signal);
}

function detail(failure: unknown) {
  return failure instanceof Error ? failure.message : "The action could not be completed.";
}


function issueLink(repository: string, number?: number) {
  const slug = repository.split("/").map(encodeURIComponent).join("/");
  return `https://github.com/${slug}/issues${number ? `/${number}` : ""}`;
}

function Workflow({ issue, approved, busy, receipt }: {
  issue: Issue | null; approved: boolean; busy: boolean; receipt: Receipt | null;
}) {
  const current = receipt ? 3 : approved || busy ? 2 : issue ? 1 : 0;
  const steps = [
    ["GitHub issue", issue ? `#${issue.number} selected` : "Select a reported issue"],
    ["Reviewed expectation", approved ? "Approval recorded" : "Inspect input and assertions"],
    ["Isolated replay", busy ? "Replay in progress" : receipt ? "Run recorded" : "Waiting for approval"],
    ["Saved evidence", receipt ? receipt.status : "Receipt after replay"],
  ];
  return <ol className="team-workflow" aria-label="Review workflow">
    {steps.map(([step, note], index) =>
      <li key={step} data-reached={index <= current} aria-current={index === current ? "step" : undefined}>
        <span className="team-workflow-node" aria-hidden="true" />
        <strong>{step}</strong><small>{note}</small>
      </li>
    )}
  </ol>;
}

function ReviewInputs({ review }: { review: Review }) {
  const assertions = review.assertions;
  const scope = presentExecutionScope(review);
  function rows(role: string, key: string) {
    const ids = assertions?.[role]?.[key];
    if (!Array.isArray(ids) || !ids.every(Number.isSafeInteger)) return "Unavailable";
    return ids.length ? ids.join(", ") : "No rows";
  }
  return <div className="team-review">
    {scope && <section className="expectation team-operation" aria-label="Scope of approval">
      <strong>Scope of approval</strong>
      <p><b>Synapse-generated tool:</b> <code>{scope.tool}</code></p>
      {scope.arguments && <p><b>Fixed integer arguments:</b> <code>task_id={scope.arguments.task_id}, column_id={scope.arguments.column_id}</code> · enforced by PatchTrial’s type adapter.</p>}
      <p><b>Operation:</b> {scope.operation}</p>
      <p><b>Reviewed {scope.steps.length === 1 ? "step" : "steps"}:</b> {scope.steps.map((step, index) =>
        <span key={`${index}-${step}`}>{index > 0 && " → "}<code>{step}</code></span>)}</p>
      <p className="muted">Only the pinned replay on disposable fixture copies. Not approval to merge or deploy.</p>
    </section>}
    <dl>
      <div><dt>Recipe</dt><dd>{review.case_id || "Approved functional replay"}</dd></div>
      <div><dt>Baseline commit</dt><dd><code>{review.baseline_commit ?? review.base_commit ?? "Unavailable"}</code></dd></div>
      <div><dt>Reference commit</dt><dd><code>{review.reference_commit ?? "Unavailable"}</code></dd></div>
      {review.worker?.image_id && <div><dt>Worker image</dt><dd><code>{review.worker.image_id}</code></dd></div>}
    </dl>
    {review.kanboard && <ExpectedKanboardRows outcomes={review.kanboard} />}
    {assertions && <>
      {!review.kanboard && <table className="team-observations">
        <caption>Expected rows</caption>
        <thead><tr><th scope="col">Filter</th><th scope="col">Baseline</th><th scope="col">Reference</th></tr></thead>
        <tbody>
          <tr><th scope="row">Greater than 2</th><td>{rows("control", "above_two")}</td><td>{rows("control", "above_two")}</td></tr>
          <tr><th scope="row">Greater than 3.5</th><td>{rows("baseline", "above_three_point_five")}</td><td>{rows("fixed", "above_three_point_five")}</td></tr>
          <tr><th scope="row">Greater than −2</th><td>{rows("baseline", "above_negative_two")}</td><td>{rows("fixed", "above_negative_two")}</td></tr>
        </tbody>
      </table>}
      <details><summary>Expected observations</summary><pre>{JSON.stringify(assertions, null, 2)}</pre></details>
    </>}
  </div>;
}

async function loadReceipt(id: string, signal?: AbortSignal): Promise<Receipt> {
  if (!receiptHref(id)) throw new Error("Invalid receipt link.");
  const saved = await teamApi<Receipt>(`/runs/${id}`, undefined, signal);
  if (saved.run_id !== id) throw new Error("The journal returned a different receipt ID.");
  return saved;
}

export function SavedTeamReceipt({ id, brand, sessionControl }: { id: string | null; brand: ReactNode; sessionControl?: ReactNode }) {
  const [receipt, setReceipt] = useState<Receipt | null>(null);
  const [error, setError] = useState("");
  const [control, setControl] = useState<unknown>(null);
  useEffect(() => {
    if (!id) return;
    const abort = new AbortController();
    loadReceipt(id, abort.signal).then(async (saved) => {
      if (abort.signal.aborted) return;
      setReceipt(saved);
      if (isRecordedProjection(saved)) {
        const source = await getTeam(abort.signal).catch(() => null);
        if (!abort.signal.aborted && source?.source === "recorded-only") setControl(source.recorded_control);
      }
    }).catch((failure: unknown) => {
      if (!abort.signal.aborted) setError(detail(failure));
    });
    return () => abort.abort();
  }, [id]);
  return <main className="console team-console judge-page">
    <header className="topbar">{brand}<div className="topbar-end">
      <a className="button team-link" href="/#team-history">Back to Recent runs</a>{sessionControl}
    </div></header>
    {!id ? <p role="alert" className="failure">Invalid receipt link. Open a saved run from Recent runs.</p> : error
      ? <p role="alert" className="failure">{error}</p> : receipt
        ? <ReceiptCard receipt={receipt} standalone recordedControl={control} />
        : <p role="status" className="status-line">Opening saved receipt…</p>}
  </main>;
}

export function TeamWorkspace({ initial, brand, openDemo, sessionControl }: {
  initial: Team; brand: ReactNode; openDemo: () => void; sessionControl?: ReactNode;
}) {
  const [team, setTeam] = useState(initial);
  const [page, setPage] = useState<Page | null>(null);
  const [loading, setLoading] = useState(true);
  const [issue, setIssue] = useState<Issue | null>(null);
  const [proposal, setProposal] = useState<Proposal | null>(null);
  const [approval, setApproval] = useState<Approval | null>(null);
  const [runs, setRuns] = useState<Run[]>([]);
  const [receipt, setReceipt] = useState<Receipt | null>(null);
  const [busy, setBusy] = useState("");
  const [sourceError, setSourceError] = useState("");
  const [actionError, setActionError] = useState("");
  const [historyError, setHistoryError] = useState("");
  const busyRef = useRef(false);
  const recordedOnly = team.source === "recorded-only";
  const cases = recordedOnly ? null : reviewedCases(team.reviewed_cases);
  const worker = selectedWorker(team.worker, cases, issue?.number ?? null);
  const workerReady = worker?.status === "READY";

  async function inbox(number: number, signal?: AbortSignal) {
    setLoading(true);
    setSourceError("");
    try { setPage(await teamApi<Page>(`/issues?page=${number}`, undefined, signal)); }
    catch (failure) { if (!signal?.aborted) setSourceError(detail(failure)); }
    finally { if (!signal?.aborted) setLoading(false); }
  }

  async function history(signal?: AbortSignal) {
    try {
      setRuns((await teamApi<{ runs: Run[] }>("/runs", undefined, signal)).runs);
      setHistoryError("");
    } catch (failure) { if (!signal?.aborted) setHistoryError(detail(failure)); }
  }

  useEffect(() => {
    const abort = new AbortController();
    if (initial.source === "recorded-only") setLoading(false);
    else void inbox(1, abort.signal);
    void history(abort.signal).then(() => {
      if (!abort.signal.aborted && window.location.hash === "#team-history") document.getElementById("team-history")?.scrollIntoView();
    });
    return () => abort.abort();
  }, []);

  async function act(label: string, action: () => Promise<void>) {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(label);
    setActionError("");
    try { await action(); }
    catch (failure) { setActionError(detail(failure)); }
    finally { busyRef.current = false; setBusy(""); }
  }

  function select(item: Issue) {
    setIssue(item);
    setProposal(null);
    setApproval(null);
    setReceipt(null);
    setActionError("");
  }

  function propose(number: number) {
    const picked = cases?.find((item) => item.issue_number === number);
    if (!picked && (issue?.number !== number || issue.eligibility !== "CURATED")) return;
    void act("Loading the reviewed recipe…", async () => {
      setProposal(null);
      setApproval(null);
      setReceipt(null);
      if (issue?.number !== number) setIssue(null);
      const reviewed = await teamApi<Proposal>("/proposals", { issue_number: number });
      if (reviewed.source.number !== number || (picked && reviewed.review.case_id !== picked.case_id)) {
        throw new Error("The returned proposal did not match the selected reviewed case.");
      }
      setIssue({ ...reviewed.source, eligibility: "CURATED" });
      setProposal(reviewed);
      setTeam(await getTeam());
    });
  }

  function approve() {
    if (!proposal || approval) return;
    void act("Recording operator approval…", async () => {
      setApproval(await teamApi<Approval>("/approvals", {
        proposal_id: proposal.proposal_id, proposal_sha256: proposal.proposal_sha256,
      }));
    });
  }

  function run() {
    if (!approval) return;
    void act("Running the reviewed replay…", async () => {
      setApproval(null);
      try {
        const result = await teamApi<{ run_id: string }>("/trials", { approval_id: approval.approval_id });
        setReceipt(await loadReceipt(result.run_id));
      } catch (failure) {
        throw new Error(detail(failure) + " Check Recent runs for the receipt before trying again.");
      } finally {
        await history();
      }
    });
  }


  return <main className="console team-console">
    <header className="topbar">{brand}<div className="topbar-end">
      <span className="mode">{team.team_id}</span>
      {!recordedOnly && <button className="button small" disabled={!!busy} onClick={openDemo}>Demo fixtures</button>}
      {sessionControl}
    </div></header>
    <div className="intro team-intro">
      <div><h1>{recordedOnly ? "Recorded evidence" : "Team issue inbox"}</h1>
        <p>{recordedOnly ? "Read-only demo. No live source, approval or replay is available here." : "Review a reported issue, approve a pinned replay, and save the evidence."}</p></div>
      <a className="team-source-link" href={issueLink(team.repository)} target="_blank" rel="noreferrer">{team.repository} issues</a>
    </div>
    {!recordedOnly && <Workflow issue={issue} approved={Boolean(approval || receipt?.approval)} busy={busy.startsWith("Running")} receipt={receipt} />}
    <div className="workspace team-grid">
      <section className="panel team-inbox" aria-labelledby="team-source">
        <div className="panel-head"><h2 id="team-source">{recordedOnly ? "Curated case" : "GitHub issues"}</h2>
          {!recordedOnly && <button className="button small" disabled={loading || !!busy} onClick={() => void inbox(page?.page ?? 1)}>Refresh issues</button>}
        </div>
        {cases && <section className="team-case-picker" aria-labelledby="team-cases-title">
          <h3 id="team-cases-title">Reviewed cases</h3>
          <p className="panel-description">Select a case to fetch its tracking issue and review the pinned replay.</p>
          {cases.length ? <ul className="team-issues">{cases.map((item) =>
            <li key={item.case_id}><button type="button" aria-pressed={issue?.number === item.issue_number}
              disabled={loading || !!busy} onClick={() => propose(item.issue_number)}>
              <span><strong>{item.label}</strong><small>Tracking issue #{item.issue_number}</small></span>
              <span className="team-eligibility" data-ready={item.worker.status === "READY"}>
                {item.worker.status === "READY" ? "Worker ready" : "Worker unavailable"}
              </span>
            </button></li>)}</ul> : <p className="failure" role="alert">No valid reviewed cases were returned.</p>}
        </section>}
        {sourceError && <p role="alert" className="failure">{sourceError}</p>}
        {loading && <p role="status">Fetching issues…</p>}
        {!loading && !sourceError && page?.issues.length === 0 && <p className="panel-description">There are no GitHub issues on this page.</p>}
        <ul className="team-issues">
          {page?.issues.map((item) => <li key={item.number}><button aria-pressed={issue?.number === item.number} disabled={!!busy} onClick={() => select(item)}>
            <span><small>#{item.number} · {item.state}</small><strong>{item.title}</strong></span>
            <span className="team-eligibility" data-ready={item.eligibility === "CURATED"}>{item.eligibility === "CURATED" ? "Recipe ready" : "Source only"}</span>
          </button></li>)}
        </ul>
        {page && (page.page > 1 || page.has_more) && <div className="team-pager">
          <button className="button small" disabled={page.page < 2 || loading || !!busy} onClick={() => void inbox(page.page - 1)}>Previous</button>
          <span>Page {page.page}</span>
          <button className="button small" disabled={!page.has_more || loading || !!busy} onClick={() => void inbox(page.page + 1)}>Next</button>
        </div>}
        {recordedOnly ? <><h3>Kanboard #5376</h3><p className="panel-description">Estimated time disappears after an automatic timer starts.</p>
          <div className="actions"><a className="button team-link" href="#team-history">Browse recorded receipts</a></div></> : <details className="team-setup">
          <summary>How team setup works</summary>
          <ol><li>Install the PatchTrial GitHub App on the team's chosen repository with Issues read access.</li>
            <li>Your administrator adds named operators and links approved replay recipes to issue numbers.</li>
            <li>File bugs in GitHub Issues. Select an issue with a recipe to start a review.</li></ol>
        </details>}
      </section>
      <section className="panel team-review-panel" aria-labelledby="team-review">
        <div className="panel-head"><h2 id="team-review">{recordedOnly ? "Pinned review preview" : "Review and run"}</h2>
          <span className="badge" data-tone={workerReady ? "VERIFIED" : "HOLD"}>{recordedOnly ? "Read-only" : !worker ? "Select a reviewed case" : workerReady ? "Worker ready" : "Worker unavailable"}</span>
        </div>
        {!recordedOnly && worker && !workerReady && <div className="team-worker-status">
          <p className="muted">The isolated worker is unavailable. You can still review issues and open saved receipts.</p>
          <button className="button small" disabled={!!busy} onClick={() => void act("Checking worker…", async () => setTeam(await getTeam()))}>Check worker</button>
        </div>}
        {recordedOnly && team.recorded_review && <ReviewInputs review={team.recorded_review} />}
        {!recordedOnly && !issue && !receipt && <p className="panel-description">Select an issue to see its approved inputs and expected behavior.</p>}
        {issue && <div className="team-selected"><h3>{issue.title}</h3><a href={issueLink(team.repository, issue.number)} target="_blank" rel="noreferrer">Open issue #{issue.number} on GitHub</a></div>}
        {issue?.eligibility === "METADATA_ONLY" && !receipt && <p className="panel-description">This issue has no reviewed replay. Ask your administrator to link an approved recipe.</p>}
        {issue?.eligibility === "CURATED" && !proposal && !receipt && <button className="button" disabled={!!busy} onClick={() => propose(issue.number)}>Review replay</button>}
        {proposal && !receipt && <><ReviewInputs review={proposal.review} /><details><summary>Proposal digest</summary><code>{proposal.proposal_sha256}</code></details>
          <div className="actions">
            <button className="button" disabled={!!busy || Boolean(approval || receipt) || !workerReady} onClick={approve}>Approve replay</button>
            <button className="button primary" disabled={!!busy || !approval} onClick={run}>Run in isolated worker</button>
          </div>
        </>}
        {busy && <p role="status" className="status-line">{busy}</p>}
        {actionError && <p className="failure" role="alert">{actionError}</p>}
        {receipt && <><ReceiptCard receipt={receipt} fresh />
          {issue?.eligibility === "CURATED" && receipt.status !== "RUNNING" && <div className="actions">
            <button className="button" disabled={!!busy} onClick={() => select(issue)}>Start a new review</button>
          </div>}
        </>}
      </section>
    </div>
    <section className="team-history" id="team-history" aria-labelledby="team-history-title">
      <div className="panel-head"><h2 id="team-history-title">Recent runs</h2><button className="button small" disabled={!!busy} onClick={() => void history()}>Refresh runs</button></div>
      {historyError && <p role="alert" className="failure">{historyError}</p>}
      {!runs.length && !historyError && <p className="muted">Saved runs will appear here after the first replay.</p>}
      <ul>{runs.map((item) => { const href = receiptHref(item.run_id); return <li key={item.run_id}>
        <span><strong>Issue #{item.issue_number}</strong><small>{new Date(item.started_at).toLocaleString()}</small></span>
        <span className="badge" data-tone={item.status}>{item.status}</span>
        {href && !busy ? <a className="button team-link" href={href}>View receipt</a> : <button className="button small" disabled>View receipt</button>}
      </li>; })}</ul>
    </section>
  </main>;
}
