"use client";

import { useEffect, useState, type FormEvent, type MouseEvent } from "react";
import { browserFetch } from "../lib/browser-session";
import styles from "./patch-lab.module.css";
import { ReviewedDiff } from "./reviewed-diff";

const endpoint = "/api/patch-lab/repair";
type Setup = {
  title: string;
  proposal_sha256: string;
  checks: Record<string, { expected: string }>;
  max_retries: number;
  codex_available: boolean;
};
type Check = { name: string; expected: string; actual: string; passed: boolean; control: boolean };
type Attempt = {
  number: number;
  status: "VERIFIED" | "REJECTED" | "HOLD";
  reason: string;
  review: { reason: string; files: { path: string; diff: string }[] } | null;
  replay: { checks: Check[] } | null;
};
type Result = {
  receipt_sha256: string;
  receipt: {
    receipt_id: string;
    status: "VERIFIED" | "HOLD";
    reason: string;
    baseline: { checks: Check[] } | null;
    attempts: Attempt[];
  };
};

function Checks({ checks }: { checks: Check[] }) {
  return <table className={styles.attempts}>
    <thead><tr><th scope="col">Check</th><th scope="col">Expected</th><th scope="col">Observed</th></tr></thead>
    <tbody>{checks.map((check) => <tr key={check.name}>
      <th scope="row">{check.name.replaceAll("-", " ")} ({check.passed ? "pass" : "fail"})</th>
      <td>{check.expected}</td><td>{check.actual || "No output"}</td>
    </tr>)}</tbody>
  </table>;
}

export function NovaRepair() {
  const [setup, setSetup] = useState<Setup | null>(null);
  const [retries, setRetries] = useState(2);
  const [consent, setConsent] = useState(false);
  const [result, setResult] = useState<Result | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    void browserFetch(endpoint, { cache: "no-store", signal: controller.signal })
      .then(async (response) => {
        if (response.ok) setSetup(await response.json());
      }).catch(() => {});
    return () => controller.abort();
  }, []);

  async function run(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!setup || !consent || pending) return;
    setPending(true);
    setResult(null);
    setError("");
    try {
      const response = await browserFetch(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ proposal_sha256: setup.proposal_sha256, max_retries: retries, consent }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "PatchTrial could not start the repair.");
      setResult(data);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "The Nova run did not complete.");
    } finally {
      setPending(false);
    }
  }

  async function download(event: MouseEvent<HTMLAnchorElement>) {
    event.preventDefault();
    if (!result) return;
    setError("");
    try {
      const path = `${endpoint}/receipts/${encodeURIComponent(result.receipt.receipt_id)}`;
      const response = await browserFetch(path, { cache: "no-store" });
      if (!response.ok) throw new Error("The repair receipt download failed.");
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = `nova-repair-${result.receipt.receipt_id}.json`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "The repair receipt download failed.");
    }
  }

  if (!setup) return null;
  return <details className={`panel ${styles.receipt}`}>
    <summary className={styles.repairTitle}>Multi-file repair with Nova</summary>
    <p className="panel-description">{setup.title}. This bundled case checks rendered text.</p>
    <form onSubmit={run}>
      <fieldset className={styles.sources} disabled={pending || !setup.codex_available}>
        <label className="field" htmlFor="nova-max-retries">Max retries</label>
        <select id="nova-max-retries" value={retries} onChange={(event) => setRetries(Number(event.target.value))}>
          {Array.from({ length: setup.max_retries + 1 }, (_, number) => <option key={number}>{number}</option>)}
        </select>
        <p className="panel-description">Up to {retries + 1} total {retries ? "attempts" : "attempt"}.</p>
        <details>
          <summary>Test and regression checks</summary>
          <ul>{Object.values(setup.checks).map(({ expected }) => <li key={expected}>{expected}</li>)}</ul>
        </details>
        <label className="field">
          <input type="checkbox" checked={consent} onChange={(event) => setConsent(event.target.checked)} />
          {" "}Send the complete bundled fixture and test evidence to Codex.
        </label>
        <div className="actions"><button className="button primary" type="submit" disabled={!consent}>
          Approve test and start repair
        </button></div>
      </fieldset>
    </form>
    {!setup.codex_available && <p className="panel-description">Connect Codex on this runner to start the repair.</p>}
    <p className="panel-description" role="status">{pending ? "Checking the original code and testing Codex patches…" : result?.receipt.reason}</p>
    {result && <section className={styles.subsection} aria-labelledby="nova-repair-result">
      <div className="panel-head"><h3 id="nova-repair-result">Multi-file repair receipt</h3>
        <span className="badge" data-tone={result.receipt.status}>{result.receipt.status === "HOLD" ? "ON HOLD" : "VERIFIED"}</span>
      </div>
      {result.receipt.baseline && <details><summary>Original test results</summary><Checks checks={result.receipt.baseline.checks} /></details>}
      {result.receipt.attempts.map((attempt) => <details key={attempt.number} open={attempt.status === "VERIFIED"}>
        <summary>Attempt {attempt.number} · {attempt.status === "HOLD" ? "On hold" : attempt.status === "REJECTED" ? "Rejected" : "Verified"}</summary>
        <p>{attempt.reason}</p>
        {attempt.replay && <Checks checks={attempt.replay.checks} />}
        {attempt.review && <>
          <p>{attempt.review.reason}</p>
          {attempt.review.files.map((file) => <ReviewedDiff key={file.path} diff={file.diff} />)}
        </>}
      </details>)}
      <div className="actions"><a className={`button ${styles.download}`}
        href={`${endpoint}/receipts/${encodeURIComponent(result.receipt.receipt_id)}`}
        download onClick={download}>Download repair receipt</a></div>
    </section>}
    {error && <p className="failure" role="alert">{error}</p>}
  </details>;
}
