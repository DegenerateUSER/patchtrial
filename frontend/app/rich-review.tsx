"use client";

import { useEffect, useId, useState, type FormEvent } from "react";
import { browserFetch } from "../lib/browser-session";
import { DownloadLink } from "./download-link";
import { CodeBlock, ReviewedDiff } from "./reviewed-diff";
import styles from "./patch-lab.module.css";

const endpoint = "/api/patch-lab/rich";
const labels: Record<string, string> = {
  "terminal-1": "1-column terminal",
  "terminal-2": "2-column terminal",
  "terminal-3": "3-column terminal",
  "terminal-10": "10-column terminal",
  "nested-panel": "Table inside a panel",
  "two-columns": "Table with two columns",
  "no-header": "Table with no header",
  "expand-and-minimum": "Expanded table with a minimum width",
  "unicode-label": "Table with a wide Unicode label",
  "nested-extra-wide-minimum": "Panel with a larger minimum width",
  "no-min:nested-panel": "Panel with no minimum width",
  "no-min:terminal-1": "1-column terminal with no minimum width",
  "no-min:terminal-2": "2-column terminal with no minimum width",
  wide: "Wide terminal",
  "normal-expand": "Expanded table with room to render",
};
const groups = {
  reported: "Reported issue",
  variants: "Bug variants",
  controls: "Healthy controls",
} as const;

type Setup = { issue_url: string; max_retries: number; codex_available: boolean };
type Case = { width: number; minimum: number | null; panel?: number };
export type RichCases = Record<string, Record<string, Case>>;
type Observation = { error: string | null; message?: string; text: string };
export type RichResult = { checks: number; passed: number; suite: { summary: string[] }; observations: Record<string, Observation> };
type Plan = { plan_id: string; proposal_sha256: string; base_commit: string; cases: RichCases; baseline: RichResult };
type Attempt = { number: number; status: string; reason: string; diff?: string; replay?: RichResult };
export type RichReceipt = {
  receipt_id: string; status: "VERIFIED" | "HOLD"; baseline_commit: string; provider?: string; source?: "nova" | "developer"; schema?: string;
  plan: { cases: RichCases }; baseline: RichResult; attempts: Attempt[];
};
export type RichDownload = { receipt: RichReceipt; receipt_sha256: string };

async function request<T>(path: string, payload: object): Promise<T> {
  const response = await browserFetch(path, { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload) });
  const data = await response.json();
  if (!response.ok) throw new Error(data.detail ?? "PatchTrial could not complete this step.");
  return data as T;
}

function Outcome({ observation, build }: { observation?: Observation; build: string }) {
  if (!observation) return <span>Unavailable</span>;
  if (observation.error) return <><strong>{observation.error}</strong>{observation.message && <div>{observation.message}</div>}</>;
  return <CodeBlock label={`${build} rendering`}>{observation.text}</CodeBlock>;
}

export function RichReview() {
  const [setup, setSetup] = useState<Setup | null>(null);
  const [open, setOpen] = useState(false);
  const [issue, setIssue] = useState("");
  const [plan, setPlan] = useState<Plan | null>(null);
  const [run, setRun] = useState<RichDownload | null>(null);
  const [planningConsent, setPlanningConsent] = useState(false);
  const [repairConsent, setRepairConsent] = useState(false);
  const [retries, setRetries] = useState(2);
  const [pending, setPending] = useState<"plan" | "repair" | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    const options = { cache: "no-store" as const, signal: controller.signal };
    void browserFetch(endpoint, options).then(async (response) => {
      if (!response.ok) return;
      const value = await response.json() as Setup;
      setSetup(value);
      setIssue(value.issue_url);
      const params = new URLSearchParams(window.location.search);
      const savedId = params.get("richReceipt");
      const planId = params.get("richPlan");
      if (savedId && /^[a-f0-9]{32}$/.test(savedId)) {
        setOpen(true);
        const saved = await browserFetch(`${endpoint}/receipts/${savedId}`, options);
        if (!saved.ok) throw new Error("This Rich receipt could not be opened.");
        const receipt = await saved.json() as RichReceipt;
        setRun({ receipt, receipt_sha256: saved.headers.get("X-Receipt-Sha256") ?? "" });
      } else if (planId && /^[a-f0-9]{32}$/.test(planId)) {
        setOpen(true);
        const saved = await browserFetch(`${endpoint}/plans/${planId}`, options);
        if (!saved.ok) throw new Error("This Rich test plan could not be opened.");
        setPlan(await saved.json() as Plan);
      }
    }).catch((failure) => {
      if (!controller.signal.aborted) setError(failure.message);
    });
    return () => controller.abort();
  }, []);

  async function prepare(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setPlan(null);
    setRun(null);
    setRepairConsent(false);
    setPending("plan");
    try {
      const verified = await request<Plan>(`${endpoint}/plan`, { issue_url: issue.trim(), consent: planningConsent });
      setPlan(verified);
      const current = new URL(window.location.href);
      current.searchParams.delete("richReceipt");
      current.searchParams.set("richPlan", verified.plan_id);
      window.history.replaceState(null, "", current);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "The reproduction did not complete.");
    } finally {
      setPending(null);
    }
  }

  async function repair(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!plan) return;
    setError("");
    setRun(null);
    setPending("repair");
    try {
      const result = await request<RichDownload>(endpoint, { plan_id: plan.plan_id, proposal_sha256: plan.proposal_sha256,
        max_retries: retries, consent: repairConsent });
      setRun(result);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "The Nova run did not complete.");
    } finally {
      setPending(null);
    }
  }

  if (!setup) return null;
  const count = plan ? countRichCases(plan.cases) : 0;

  return <details className={`panel ${styles.receipt}`} open={open} onToggle={(event) => setOpen(event.currentTarget.open)}>
    <summary className={styles.repairTitle}>Rich #4260 · Nova review</summary>
    <p className="panel-description">Rich tables can crash when a terminal or panel is too narrow. Test the reported crash and check that layouts that already work stay the same.</p>
    {!setup.codex_available && <p className="failure">Connect Codex on this runner to start Nova.</p>}
    <form onSubmit={prepare}>
      <fieldset className={styles.sources} disabled={pending !== null || !setup.codex_available}>
        <legend className="field">Verify the original issue</legend>
        <label className="field">Rich GitHub issue URL
          <input className={styles.variantInput} type="url" required value={issue} onChange={(event) => {
            setIssue(event.target.value); setPlan(null); setRun(null); setError("");
          }} />
        </label>
        <label className="field"><input type="checkbox" checked={planningConsent}
          onChange={(event) => setPlanningConsent(event.target.checked)} />{" "}Send the public Rich issue to Codex to draft a test plan.</label>
        <div className="actions"><button className="button" disabled={!planningConsent || issue.trim() !== setup.issue_url}>Verify Rich test plan</button></div>
      </fieldset>
    </form>
    {plan && <section className={styles.subsection} aria-labelledby="rich-plan">
      <div className="panel-head"><h3 id="rich-plan">Rich reproduction</h3><span className="badge" data-tone="VERIFIED">LOCKED</span></div>
      <p className="panel-description">Synapse reproduced the original crash at <code>{plan.base_commit.slice(0, 12)}</code>. {count} scenarios and {plan.baseline.checks} assertions are ready for Nova.</p>
      <RichScenarioList cases={plan.cases} />
      <form onSubmit={repair}>
        <fieldset className={styles.sources} disabled={pending !== null || !setup.codex_available}>
          <legend className="field">Nova repair</legend>
          <label className="field" htmlFor="rich-retries">Max retries</label>
          <select id="rich-retries" value={retries} onChange={(event) => setRetries(Number(event.target.value))}>
            {Array.from({ length: setup.max_retries + 1 }, (_, index) => <option key={index}>{index}</option>)}
          </select>
          <label className="field"><input type="checkbox" checked={repairConsent}
            onChange={(event) => setRepairConsent(event.target.checked)} />{" "}Send reviewed public Rich code and the locked results to Codex.</label>
          <div className="actions"><button className="button primary" disabled={!repairConsent}>Run Rich review with Nova</button></div>
        </fieldset>
      </form>
    </section>}
    {pending && <p className="panel-description" role="status">{pending === "plan"
      ? "Drafting the test plan and checking the original Rich build…" : "Nova is proposing a fix and Synapse is replaying the locked scenarios…"}</p>}
    {error && <p className="failure" role="alert">{error}</p>}
    {run && <RichReceiptView key={run.receipt.receipt_id} run={run}
      downloadUrl={`${endpoint}/receipts/${run.receipt.receipt_id}`} savedUrl={`?richReceipt=${run.receipt.receipt_id}`} />}
  </details>;
}

export function countRichCases(cases: RichCases) {
  return Object.values(cases).reduce((total, group) => total + Object.keys(group).length, 0);
}

export function RichScenarioList({ cases }: { cases: RichCases }) {
  return <details>
        <summary>Review all scenarios</summary>
        {Object.entries(groups).map(([group, title]) => <div key={group}>
          <h4>{title}</h4>
          <ul>{Object.entries(cases[group]).map(([name, spec]) => <li key={name}>
            {labels[name]} · {spec.width}-column terminal{spec.panel ? ` · ${spec.panel}-column panel` : ""}{spec.minimum ? ` · minimum ${spec.minimum}` : ""}
          </li>)}</ul>
        </div>)}
      </details>;
}

export function RichReceiptView({ run, downloadUrl, savedUrl }: { run: RichDownload; downloadUrl: string; savedUrl: string }) {
  const { receipt } = run;
  const [attemptNumber, setAttemptNumber] = useState(receipt.attempts.at(-1)?.number ?? 0);
  const headingId = useId();
  const attempt = receipt.attempts.find((entry) => entry.number === attemptNumber);
  const count = countRichCases(receipt.plan.cases);
  const candidate = receipt.source === "developer" ? "Developer" : "Nova";
  return <section className={styles.subsection} aria-labelledby={headingId}>
      <div className="panel-head"><h3 id={headingId}>Rich #4260 · Review receipt</h3>
        <span className="badge" data-tone={receipt.status}>{receipt.status === "VERIFIED" ? "VERIFIED" : "ON HOLD"}</span></div>
      <p className="panel-description">Baseline <code>{receipt.baseline_commit.slice(0, 12)}</code> · {count} scenarios · {receipt.attempts.length} {receipt.attempts.length === 1 ? "attempt" : "attempts"}</p>
      {receipt.attempts.length > 1 && <label className="field">Show attempt
        <select value={attemptNumber} onChange={(event) => setAttemptNumber(Number(event.target.value))}>
          {receipt.attempts.map((entry) => <option key={entry.number} value={entry.number}>{entry.number} · {entry.status}</option>)}
        </select>
      </label>}
      <dl className={styles.receiptChecks}>
        <div><dt>Original</dt><dd>{receipt.baseline.passed}/{receipt.baseline.checks} checks passed</dd></div>
        <div><dt>{candidate}</dt><dd>{attempt?.replay ? `${attempt.replay.passed}/${attempt.replay.checks} checks passed` : "No replay result"}</dd></div>
        <div><dt>Rich test suite</dt><dd>{attempt?.replay?.suite.summary.at(-1)?.replace(/ in [\d.]+s$/, "") ?? "No suite result"}</dd></div>
      </dl>
      {attempt?.reason && <details className={styles.variantGroup}>
        <summary>{attempt.diff && receipt.source !== "developer" ? "Nova’s rationale before replay" : "Attempt details"}</summary>
        <p className="panel-description">{attempt.reason}</p>
      </details>}
      {attempt?.diff && <details className={styles.variantGroup} open>
        <summary>Code changes in this attempt</summary>
        <ReviewedDiff diff={attempt.diff} />
      </details>}
      {Object.entries(groups).map(([group, title]) => <details className={styles.variantGroup} key={group}>
        <summary>{title} · {Object.keys(receipt.plan.cases[group]).length} scenarios</summary>
        <table className={styles.variantTable} aria-label={title}>
          <thead><tr><th scope="col">Scenario</th><th scope="col">Original</th><th scope="col">{candidate}</th></tr></thead>
          <tbody>{Object.keys(receipt.plan.cases[group]).map((name) => <tr key={name}><th scope="row">{labels[name]}</th>
            <td><Outcome observation={receipt.baseline.observations[name]} build="Original" /></td>
            <td><Outcome observation={attempt?.replay?.observations[name]} build={candidate} /></td>
          </tr>)}</tbody>
        </table>
      </details>)}
      <div className="actions">
        <DownloadLink href={downloadUrl} filename={`rich-4260-${receipt.receipt_id}.json`}
          className={`button ${styles.download}`}>Download Rich receipt</DownloadLink>
        <a href={savedUrl} className="button">Open saved review</a>
      </div>
      <p className="panel-description">Receipt SHA-256 <code>{run.receipt_sha256}</code></p>
    </section>;
}
