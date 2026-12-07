"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { browserFetch } from "../lib/browser-session";
import { DownloadLink } from "./download-link";
import styles from "./issue-connect.module.css";

const endpoint = "/api/issue-connect";
const example = "https://github.com/simonw/datasette";
type Build = Record<string, number[]>;
type Plan = {
  source: string; baseline_commit: string; reference_commit: string;
  expectations: { baseline: Build; fixed: Build; control: Build }; steps: string[];
};
type Preview = {
  status: "PROPOSED" | "NEEDS_RECIPE";
  issue: { number: number; repository: string; url: string; title: string; state: string; description: string };
  plan: Plan | null; proposal_id: string | null; proposal_sha256: string | null;
};
type Approval = {
  approval_id: string; approval_sha256: string;
  sources: { developer: { available: boolean; candidate_commit: string; reason: string }; model: { available: boolean; reason: string } };
};
type Result = {
  status: "VERIFIED" | "HOLD"; reason: string | null; mcp_calls: number | null;
  receipt_id: string; receipt_sha256: string;
  observed: { baseline: Build; reference: Build; control: Build } | null;
};

async function api<T>(path: string, body?: Record<string, string>): Promise<T> {
  const response = await browserFetch(endpoint + path, {
    method: body ? "POST" : "GET", cache: "no-store", redirect: "error",
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  const value = await response.json();
  if (!response.ok) throw new Error(typeof value.detail === "string" ? value.detail : "Could not complete the issue step.");
  return value as T;
}

export function useIssueConnect() {
  const [enabled, setEnabled] = useState(false);
  useEffect(() => {
    let active = true;
    void api<{ enabled: boolean }>("").then((result) => {
      if (active && result.enabled) setEnabled(true);
    }).catch(() => {});
    return () => { active = false; };
  }, []);
  return enabled;
}

export function IssueConnect({ hidden, openNova }: { hidden: boolean; openNova: (() => void) | null }) {
  const [repository, setRepository] = useState("");
  const [issue, setIssue] = useState("");
  const [preview, setPreview] = useState<Preview | null>(null);
  const [approval, setApproval] = useState<Approval | null>(null);
  const [result, setResult] = useState<Result | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const planHeading = useRef<HTMLHeadingElement>(null);
  const sourceHeading = useRef<HTMLHeadingElement>(null);
  const receiptHeading = useRef<HTMLHeadingElement>(null);

  useEffect(() => { if (preview) planHeading.current?.focus(); }, [preview]);
  useEffect(() => { if (approval) sourceHeading.current?.focus(); }, [approval]);
  useEffect(() => { if (result) receiptHeading.current?.focus(); }, [result]);

  function clear() { setPreview(null); setApproval(null); setResult(null); setError(""); }
  async function run(label: string, work: () => Promise<void>) {
    if (busy) return;
    setBusy(label);
    setError("");
    try { await work(); }
    catch (failure) { setError(failure instanceof Error ? failure.message : "This step could not finish."); }
    finally { setBusy(""); }
  }
  function inspect(event: FormEvent) {
    event.preventDefault();
    clear();
    void run("Checking the public issue…", async () => {
      setPreview(await api<Preview>("/preview", { repository_url: repository.trim(), issue_url: issue.trim() }));
    });
  }
  function approve() {
    if (!preview?.proposal_id || !preview.proposal_sha256 || approval) return;
    const { proposal_id, proposal_sha256 } = preview;
    void run("Recording your approval…", async () => setApproval(await api<Approval>("/approve", { proposal_id, proposal_sha256 })));
  }
  function replay() {
    if (!approval || !approval.sources.developer.available || result) return;
    const { approval_id, approval_sha256, sources } = approval;
    void run("Replaying both pinned builds…", async () => setResult(await api<Result>("/replay", {
      approval_id, approval_sha256, source: "developer", candidate_commit: sources.developer.candidate_commit,
    })));
  }

  function stateTable(before: Build, after: Build, control: Build) {
    function rows(values: number[] | undefined) { return values?.length ? values.join(", ") : "No rows"; }
    return <table className="team-observations">
      <thead><tr><th scope="col">Filter</th><th scope="col">Original</th><th scope="col">Candidate</th></tr></thead>
      <tbody>
        <tr><th scope="row">Above 3.5</th><td>{rows(before.above_three_point_five)}</td><td>{rows(after.above_three_point_five)}</td></tr>
        <tr><th scope="row">Above −2</th><td>{rows(before.above_negative_two)}</td><td>{rows(after.above_negative_two)}</td></tr>
        <tr><th scope="row">Above 2 (control)</th><td>{rows(control.above_two)}</td><td>{rows(control.above_two)}</td></tr>
      </tbody>
    </table>;
  }

  return <div id="issue-connect" hidden={hidden}>
    <div className="intro"><h1>Connect a GitHub issue</h1><p>Review a reproduction plan for a public issue and replay it locally.</p></div>
    <div className="workspace">
      <div className="controls">
        <section className="panel">
          <h2>Issue source</h2>
          <form onSubmit={inspect}>
            <label className="field" htmlFor="issue-connect-repo">GitHub repository URL</label>
            <input id="issue-connect-repo" type="url" required value={repository} maxLength={200} className={styles.urlInput} spellCheck={false} disabled={!!busy} onChange={(e) => { setRepository(e.currentTarget.value); clear(); }} />
            <label className="field" htmlFor="issue-connect-link">GitHub issue URL</label>
            <input id="issue-connect-link" type="url" required value={issue} maxLength={200} className={styles.urlInput} spellCheck={false} disabled={!!busy} onChange={(e) => { setIssue(e.currentTarget.value); clear(); }} />
            <div className="actions">
              <button className="button primary" disabled={!!busy || !repository || !issue}>Fetch issue preview</button>
              <button className="button" type="button" disabled={!!busy} onClick={() => { clear(); setRepository(example); setIssue(example + "/issues/1681"); }}>Use Datasette example</button>
            </div>
          </form>
          <p role="status" className={styles.status}>{busy}</p>
          {error && <p role="alert" className="failure">{error}</p>}
        </section>
        {approval && <section className="panel">
          <h2 ref={sourceHeading} tabIndex={-1}>Fix source</h2>
          <fieldset disabled={!!busy} className={styles.sources}>
            <legend className="field">Available source for this issue</legend>
            <label><input type="radio" name="issue-fix-source" checked={approval.sources.developer.available} readOnly disabled={!approval.sources.developer.available} /> Use the reviewed developer fix</label>
            <p className="muted">{approval.sources.developer.reason}</p>
            <label><input type="radio" name="issue-fix-source" disabled /> Generate a patch with PatchTrial</label>
            <p className="muted">{approval.sources.model.reason}</p>
          </fieldset>
          <div className="actions"><button className="button primary" type="button" disabled={!!busy || !approval.sources.developer.available || !!result} onClick={replay}>Run reviewed replay</button>
            {openNova && <button className="button" type="button" onClick={openNova}>Open Nova Patch Lab</button>}</div>
        </section>}
      </div>
      <section className={`panel evidence ${styles.evidence}`}>
        <h2 ref={planHeading} tabIndex={-1}>Reproduction plan</h2>
        {!preview && <p className="panel-description">Enter an issue link to see the plan.</p>}
        {preview && <>
          <h3><a href={preview.issue.url} rel="noreferrer" target="_blank">{preview.issue.repository} #{preview.issue.number}</a></h3>
          <p>{preview.issue.title}</p><span className="badge">{preview.issue.state}</span>
          {preview.issue.description && <details><summary>GitHub issue text</summary><p className={styles.issueText}>{preview.issue.description}</p></details>}
          {!preview.plan && <p className="panel-description">Needs a reproduction recipe.</p>}
          {preview.plan && <>
            <p className="panel-description">{preview.plan.source}</p>
            <ol>{preview.plan.steps.map((step) => <li key={step}>{step}</li>)}</ol>
            <details><summary>Reviewed commits</summary><dl className="observations">
              <div><dt>Baseline</dt><dd><code>{preview.plan.baseline_commit}</code></dd></div>
              <div><dt>Candidate</dt><dd><code>{preview.plan.reference_commit}</code></dd></div>
            </dl></details>
            {stateTable(preview.plan.expectations.baseline, preview.plan.expectations.fixed, preview.plan.expectations.control)}
            <button className="button" type="button" disabled={!!busy || !!approval} onClick={approve}>{approval ? "Reproduction plan approved" : "Approve reproduction plan"}</button>
          </>}
        </>}
        {result && <section className={styles.receipt}>
          <h3 ref={receiptHeading} tabIndex={-1}>Replay receipt <span className="badge" data-tone={result.status}>{result.status}</span></h3>
          {result.reason && <p className="panel-description">{result.reason}</p>}
          {result.observed && stateTable(result.observed.baseline, result.observed.reference, result.observed.control)}
          <p className="muted">{result.mcp_calls ?? 0} recorded MCP calls</p>
          <div className="actions"><DownloadLink className="button" href={endpoint + "/receipts/" + encodeURIComponent(result.receipt_id)} filename={`issue-replay-${result.receipt_id}.json`}>Download JSON receipt</DownloadLink></div>
          <details><summary>Receipt checksum</summary><code>{result.receipt_sha256}</code></details>
        </section>}
      </section>
    </div>
  </div>;
}
