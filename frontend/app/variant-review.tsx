"use client";

import { useEffect, useState, type FormEvent, type MouseEvent } from "react";
import { browserFetch } from "../lib/browser-session";
import styles from "./patch-lab.module.css";
import { ReviewedDiff } from "./reviewed-diff";

const endpoint = "/api/patch-lab/variants";
const groups: Record<string, string> = {
  reported: "Reported bug",
  collisions: "Overlapping column names",
  lifecycle: "Repeated renames and custom settings",
  controls: "Regression controls",
  additional: "Supplied reproduction and generated variants",
};
const labels: Record<string, string> = {
  fields: "Column names", align: "Horizontal alignment", valign: "Vertical alignment",
  rows: "Row data", validation: "Invalid rename handling",
};
const alignment: Record<string, string> = {
  l: "left", c: "center", r: "right", t: "top", m: "middle", b: "bottom",
};
type Setup = { proposal_sha256: string; groups: number; scenarios: number; checks: number; max_retries: number; codex_available: boolean };
type Assertion = { group: string; case: string; check: string; expected: unknown; actual: unknown; passed: boolean };
type Replay = { assertions: Assertion[]; passed: number; checks: number; suite: { exit_code: number; summary: string[] } };
type Attempt = { number: number; status: string; reason?: string; diff?: string; replay?: Replay };
type PlanMethod = "reviewed" | "provided" | "codex";
type Plan = {
  status: "READY"; plan_id: string; proposal_sha256: string; rationale: string; scenarios: number; checks: number;
  inputs: Record<string, { before: string[]; stages: string[][] }>;
  failures: Assertion[];
} | { status: "NEEDS_INPUT"; reason: string };
type VariantReceipt = {
  receipt_id: string; status: string; source: "nova" | "developer"; branch?: string;
  candidate_commit?: string; baseline_commit: string; maintainer_commit: string;
  plan_source?: string;
  baseline: Replay; maintainer: Replay; attempts: Attempt[];
};

function label(value: string) {
  const words = value.replaceAll("-", " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

function describe(value: unknown, check: string) {
  if ((check === "align" || check === "valign") && value && typeof value === "object") {
    return Object.entries(value).map(([name, direction]) => `${name}: ${alignment[String(direction)] ?? direction}`).join(", ");
  }
  return JSON.stringify(value);
}

function ResultCell({ entry }: { entry?: Assertion }) {
  return <td data-verdict={entry ? entry.passed ? "PASSED" : "REJECTED" : undefined}>
    {entry ? entry.passed ? "Pass" : "Fail" : "—"}
  </td>;
}

function Observations({ entry, reference, candidate, title }: {
  entry: Assertion; reference?: Assertion; candidate?: Assertion; title: string;
}) {
  return <details>
    <summary>{labels[entry.check] ?? label(entry.check)}</summary>
    <dl className={styles.variantObservations}>
      <dt>Expected</dt><dd>{describe(entry.expected, entry.check)}</dd>
      <dt>Original</dt><dd>{describe(entry.actual, entry.check)}</dd>
      <dt>Maintainer</dt><dd>{reference ? describe(reference.actual, entry.check) : "—"}</dd>
      <dt>{title}</dt><dd>{candidate ? describe(candidate.actual, entry.check) : "—"}</dd>
    </dl>
  </details>;
}

export function VariantReview() {
  const [setup, setSetup] = useState<Setup | null>(null);
  const [source, setSource] = useState<"nova" | "developer">("nova");
  const [branch, setBranch] = useState("");
  const [retries, setRetries] = useState(2);
  const [consent, setConsent] = useState(false);
  const [planMethod, setPlanMethod] = useState<PlanMethod>("reviewed");
  const [before, setBefore] = useState("");
  const [after, setAfter] = useState("");
  const [issue, setIssue] = useState("");
  const [draftConsent, setDraftConsent] = useState(false);
  const [plan, setPlan] = useState<Plan | null>(null);
  const [planning, setPlanning] = useState(false);
  const [receipt, setReceipt] = useState<VariantReceipt | null>(null);
  const [attemptNumber, setAttemptNumber] = useState(0);
  const [differences, setDifferences] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    const signal = new AbortController();
    void browserFetch(endpoint, { cache: "no-store", signal: signal.signal })
      .then(async (response) => {
        if (response.ok) {
          const value = await response.json() as Setup;
          setSetup(value);
          if (!value.codex_available) setSource("developer");
        }
      }).catch(() => {});
    return () => signal.abort();
  }, []);

  async function prepare(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (planMethod === "reviewed" || pending || planning) return;
    setPlanning(true);
    setError("");
    setPlan(null);
    try {
      const names = (input: string) => input.split("\n").map((name) => name.trim()).filter(Boolean);
      const response = await browserFetch(`${endpoint}/plan`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(planMethod === "provided" ? { method: planMethod, before: names(before), after: names(after) }
          : { method: planMethod, issue: issue.trim(), consent: draftConsent }),
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || "PatchTrial could not prepare the test plan.");
      setPlan(payload);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "The test plan could not be prepared.");
    } finally {
      setPlanning(false);
    }
  }

  const readyPlan = plan?.status === "READY" ? plan : null;

  async function run(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!setup || pending || planning || (planMethod !== "reviewed" && !readyPlan)) return;
    setPending(true);
    setError("");
    setReceipt(null);
    setDifferences(false);
    try {
      const response = await browserFetch(endpoint, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ proposal_sha256: readyPlan?.proposal_sha256 ?? setup.proposal_sha256, source,
          ...(readyPlan ? { plan_id: readyPlan.plan_id } : {}),
          ...(source === "developer" ? { branch: branch.trim() } : { max_retries: retries, consent }) }),
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || "PatchTrial could not run the variant review.");
      setReceipt(payload.receipt);
      setAttemptNumber(payload.receipt.attempts.at(-1)?.number ?? 0);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "The variant review did not complete.");
    } finally {
      setPending(false);
    }
  }

  const downloadPath = receipt ? `${endpoint}/receipts/${encodeURIComponent(receipt.receipt_id)}` : null;
  async function download(event: MouseEvent<HTMLAnchorElement>) {
    event.preventDefault();
    if (!downloadPath || !receipt) return;
    try {
      const response = await browserFetch(downloadPath, { cache: "no-store" });
      if (!response.ok) throw new Error("The variant receipt could not be downloaded.");
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = `prettytable-${receipt.receipt_id}.json`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "The variant receipt could not be downloaded.");
    }
  }

  if (!setup) return null;
  const attempt = receipt?.attempts.find((entry) => entry.number === attemptNumber);
  const candidate = attempt?.replay;
  const title = receipt?.source === "developer" ? "Developer" : "Nova";

  return <details className={`panel ${styles.receipt}`}>
    <summary className={styles.repairTitle}>PrettyTable variant review</summary>
    <p className="panel-description">Column renames can leave stale alignment settings. This review runs {setup.scenarios} scenarios in {setup.groups} Synapse groups and checks {setup.checks} results.</p>
    <label className="field" htmlFor="variant-plan-method">Test plan</label>
    <select id="variant-plan-method" value={planMethod} disabled={pending || planning} onChange={(event) => {
      setPlanMethod(event.target.value as PlanMethod); setPlan(null); setReceipt(null); setError("");
    }}>
      <option value="reviewed">Reuse reviewed tests</option>
      <option value="provided">Add my reproduction</option>
      <option value="codex" disabled={!setup.codex_available}>Draft from a bug report with Codex</option>
    </select>
    {planMethod !== "reviewed" && <form onSubmit={prepare}>
      <fieldset className={styles.sources} disabled={pending || planning}>
        <legend className="field">Reproduce the original bug</legend>
        <p className="panel-description">This enrolled test covers column renames. Alignment follows the old column position and row data stays the same.</p>
        {planMethod === "provided" ? <div className={styles.variantPlanInputs}>
          <label className="field">Before renaming
            <textarea className={styles.variantInput} rows={3} value={before} placeholder="One column name per line"
              onChange={(event) => { setBefore(event.target.value); setPlan(null); }} required />
          </label>
          <label className="field">After renaming
            <textarea className={styles.variantInput} rows={3} value={after} placeholder="One column name per line"
              onChange={(event) => { setAfter(event.target.value); setPlan(null); }} required />
          </label>
        </div> : <>
          <label className="field">Bug report and reproduction steps
            <textarea className={styles.variantInput} rows={4} maxLength={4800} value={issue}
              onChange={(event) => { setIssue(event.target.value); setPlan(null); }} required />
          </label>
          <label className="field"><input type="checkbox" checked={draftConsent} onChange={(event) => setDraftConsent(event.target.checked)} />
            {" "}Send this report and reviewed public repository context to Codex.</label>
        </>}
        <div className="actions"><button className="button" type="submit" disabled={planMethod === "codex" && !draftConsent}>
          Verify test plan
        </button></div>
      </fieldset>
    </form>}
    {planning && <p className="panel-description" role="status">Replaying the proposed test on the original code…</p>}
    {plan?.status === "NEEDS_INPUT" && <p className="failure" role="alert">{plan.reason}</p>}
    {readyPlan && <section className={styles.subsection} aria-labelledby="variant-locked-plan">
      <div className="panel-head"><h3 id="variant-locked-plan">Verified reproduction</h3><span className="badge" data-tone="VERIFIED">LOCKED</span></div>
      <p className="panel-description">The original code reproduced the supplied failure. {readyPlan.scenarios} scenarios and {readyPlan.checks} assertions are ready for review.</p>
      <p className="panel-description">{readyPlan.rationale}</p>
      <details open>
        <summary>Reproduction and generated variants</summary>
        <ul>{Object.entries(readyPlan.inputs).map(([name, spec]) => <li key={name}>
          <strong>{label(name)}</strong>{" "}{[spec.before, ...spec.stages].map((step) => step.join(", ")).join(" → ")}
        </li>)}</ul>
      </details>
      <details>
        <summary>Confirmed failures on the original code</summary>
        <ul>{readyPlan.failures.map((failure) => <li key={failure.check}>
          {labels[failure.check]} · Expected {describe(failure.expected, failure.check)} · Observed {describe(failure.actual, failure.check)}
        </li>)}</ul>
      </details>
    </section>}
    <form onSubmit={run}>
      <fieldset className={styles.sources} disabled={pending || planning || (planMethod !== "reviewed" && !readyPlan)}>
        <legend className="field">Who supplies the fix?</legend>
        <label className={styles.source}><input name="variant-source" type="radio" checked={source === "nova"}
          disabled={!setup.codex_available} onChange={() => setSource("nova")} /> Nova</label>
        <label className={styles.source}><input name="variant-source" type="radio" checked={source === "developer"}
          onChange={() => setSource("developer")} /> Developer branch</label>
        {source === "developer" ? <label className="field">Branch in the enrolled repository
          <input className={styles.variantInput} value={branch} placeholder="fix/column-alignment"
            maxLength={95} required onChange={(event) => setBranch(event.target.value)} />
        </label> : <>
          <label className="field" htmlFor="variant-max-retries">Max retries</label>
          <select id="variant-max-retries" value={retries} onChange={(event) => setRetries(Number(event.target.value))}>
            {Array.from({ length: setup.max_retries + 1 }, (_, index) => <option key={index}>{index}</option>)}
          </select>
          <label className="field"><input type="checkbox" checked={consent} onChange={(event) => setConsent(event.target.checked)} />
            {" "}Send the reviewed public code and test observations to Codex.</label>
        </>}
        <div className="actions"><button type="submit" className="button primary"
          disabled={source === "nova" ? !consent || !setup.codex_available : !branch.trim()}>Run variant review</button></div>
      </fieldset>
    </form>
    {pending && <p className="panel-description" role="status">Running the locked checks and the upstream test suite…</p>}
    {error && <p className="failure" role="alert">{error}</p>}
    {receipt && <section className={styles.subsection} aria-labelledby="variant-receipt">
      <div className="panel-head">
        <h3 id="variant-receipt">Variant review receipt</h3>
        <span className="badge" data-tone={receipt.status}>{receipt.status === "HOLD" ? "ON HOLD" : receipt.status}</span>
      </div>
      <p className="panel-description">{receipt.branch ? <>Branch <code>{receipt.branch}</code> at <code>{receipt.candidate_commit?.slice(0, 12)}</code>.</> :
        `Nova made ${receipt.attempts.length} ${receipt.attempts.length === 1 ? "attempt" : "attempts"}.`}</p>
      {receipt.attempts.length > 1 && <div>
        <label className="field" htmlFor="variant-attempt">Show attempt</label>
        <select id="variant-attempt" value={attemptNumber} onChange={(event) => setAttemptNumber(Number(event.target.value))}>
          {receipt.attempts.map((entry) => <option key={entry.number} value={entry.number}>
            Attempt {entry.number} · {label(entry.status.toLowerCase())}
          </option>)}
        </select>
      </div>}
      <dl className={styles.receiptChecks}>
        <div><dt>Original</dt><dd>{receipt.baseline.passed}/{receipt.baseline.checks} passed</dd></div>
        <div><dt>Maintainer</dt><dd>{receipt.maintainer.passed}/{receipt.maintainer.checks} passed</dd></div>
        <div><dt>{title}</dt><dd>{candidate ? `${candidate.passed}/${candidate.checks} passed` : "No replay result"}</dd></div>
      </dl>
      {candidate && <p className="panel-description">Upstream tests for this attempt · {candidate.suite.summary.at(-1) ?? "No summary recorded"}</p>}
      {attempt?.reason && <p className="panel-description">{attempt.reason}</p>}
      <label className="field"><input type="checkbox" checked={differences} onChange={(event) => setDifferences(event.target.checked)} />{" "}Only show checks that failed on a build</label>
      {Object.entries(groups).map(([id, heading]) => {
        const entries = receipt.baseline.assertions
          .map((entry, index) => ({ entry, reference: receipt.maintainer.assertions[index], candidate: candidate?.assertions[index] }))
          .filter(({ entry, reference, candidate }) => entry.group === id
            && (!differences || !entry.passed || !reference?.passed || candidate?.passed === false));
        if (!entries.length) return null;
        return <details className={styles.variantGroup} key={id} open={id === "reported" || id === "collisions"}>
          <summary>{heading} · {entries.length} checks</summary>
          <table className={styles.variantTable} aria-label={`${heading} checks`}>
            <thead><tr><th scope="col">Scenario and check</th><th scope="col">Original</th><th scope="col">Maintainer</th><th scope="col">{title}</th></tr></thead>
            <tbody>{entries.map(({ entry, reference, candidate }) => <tr key={`${entry.case}/${entry.check}`}>
              <th scope="row"><span>{label(entry.case)}</span>
                <Observations entry={entry} reference={reference} candidate={candidate} title={title} /></th>
              <ResultCell entry={entry} /><ResultCell entry={reference} /><ResultCell entry={candidate} />
            </tr>)}</tbody>
          </table>
        </details>;
      })}
      {attempt?.diff && <details className={styles.variantGroup}><summary>Code changes in this attempt</summary><ReviewedDiff diff={attempt.diff} /></details>}
      {downloadPath && <div className="actions"><a href={downloadPath} className={`button ${styles.download}`}
        onClick={download} download>Download variant receipt</a></div>}
    </section>}
  </details>;
}
