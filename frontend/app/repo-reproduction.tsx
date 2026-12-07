"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { browserFetch } from "../lib/browser-session";
import { DownloadLink } from "./download-link";
import styles from "./issue-connect.module.css";
import { CodeBlock, ReviewedDiff } from "./reviewed-diff";

const endpoint = "/api/self-host/reproduction";
type Provider = "codex" | "openai" | "gemini";
type Config = { enabled: boolean; providers: Record<Provider, boolean>; kind: string };
type Step = "inspect" | "plan" | "baseline" | "replan" | "nova";
type CheckId = "reported" | "control";
type Json = null | boolean | number | string | Json[] | { [key: string]: Json };
type Context = {
  status: "CONTEXT_READY";
  run_id: string;
  context_sha256: string;
  baseline_commit: string;
  tree: string;
  context_files: { path: string; kind: string; sha256: string }[];
  editable_paths: string[];
};
type Proposed = {
  status: "PROPOSED";
  plan_sha256: string;
  plan: {
    kind: string;
    operation: { module: string; symbol: string; method: string };
    checks: { id: CheckId; input: { args: Json[]; kwargs: Record<string, Json>; call_args?: Json[];
      call_kwargs?: Record<string, Json> }; expected: Json; reported?: Json }[];
    rationale: string;
  };
  provenance: Json;
};
type Replay = {
  checks: { id: CheckId; status: string; actual?: Json; expected?: Json; passed?: boolean | null }[];
  synapse: Json;
};
type Journal = { receipt_id?: string; receipt_sha256?: string };
type Baseline = Journal & {
  status: "REPRODUCED" | "HOLD";
  reason: string;
  baseline_sha256: string;
  baseline: Replay;
  can_revise_control?: boolean;
};
type NovaResult = Required<Journal> & {
  status: "VERIFIED" | "HOLD";
  reason: string;
  baseline: Replay;
  attempts: { status: string; reason: string; files?: { path: string; diff: string }[];
    replay?: Replay; provenance?: Json }[];
};

const pendingText: Record<Step, string> = {
  inspect: "Checking eligibility and pinned source…",
  plan: "Drafting the two Python checks with the selected provider…",
  baseline: "Replaying the approved checks on the original commit…",
  replan: "Asking the model for a simpler healthy control…",
  nova: "Nova is proposing changes and replaying the frozen checks…",
};
const checkLabels: Record<CheckId, string> = { reported: "Reported case", control: "Healthy control" };

export function useRepoReproduction() {
  const [config, setConfig] = useState<Config | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    void browserFetch(endpoint, { cache: "no-store", redirect: "error", signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) return; // The optional route is absent when disabled.
        const value = await response.json() as Config;
        if (!controller.signal.aborted && value.enabled === true) setConfig(value);
      }).catch(() => {});
    return () => controller.abort();
  }, []);
  return config;
}

function json(value: unknown, indent?: number) {
  return JSON.stringify(value, null, indent) ?? "Not recorded";
}

function JsonEvidence({ label, value }: { label: string; value: Json }) {
  return <details><summary>{label}</summary><CodeBlock label={label}>{json(value, 2)}</CodeBlock></details>;
}

function ReplayProof({ replay, label }: { replay: Replay; label: string }) {
  return <>
    {replay.checks.length ? <table className="team-observations">
      <caption>{label}</caption>
      <thead><tr><th scope="col">Check</th><th scope="col">Expected</th><th scope="col">Observed</th><th scope="col">Result</th></tr></thead>
      <tbody>{replay.checks.map((check) => <tr key={check.id}>
        <th scope="row">{checkLabels[check.id]}</th>
        <td><code>{json(check.expected)}</code></td><td><code>{json(check.actual)}</code></td>
        <td>{check.passed === true ? "Passed · " : check.passed === false ? "Not passed · " : ""}{check.status}</td>
      </tr>)}</tbody>
    </table> : <p className="panel-description">No checks completed.</p>}
    {replay.synapse != null && <JsonEvidence label={`${label} Synapse evidence`} value={replay.synapse} />}
  </>;
}

function ProviderConsent({ kind, providers, provider, consent, disabled, onProvider, onConsent }: {
  kind: "plan" | "replan" | "nova"; providers: Config["providers"]; provider: Provider; consent: boolean; disabled: boolean;
  onProvider: (provider: Provider) => void; onConsent: (consent: boolean) => void;
}) {
  const prefix = `repo-reproduction-${kind}`;
  const providerName = { codex: "Codex", openai: "OpenAI", gemini: "Gemini" }[provider];
  return <>
    <label className="field" htmlFor={`${prefix}-provider`}>{kind === "nova" ? "Nova provider" : "Planning provider"}</label>
    <select id={`${prefix}-provider`} value={provider} disabled={disabled || !Object.values(providers).some(Boolean)}
      onChange={(event) => onProvider(event.target.value as Provider)}>
      <option value="codex" disabled={!providers.codex}>Codex</option>
      <option value="openai" disabled={!providers.openai}>OpenAI API</option>
      <option value="gemini" disabled={!providers.gemini}>Gemini API</option>
    </select>
    {providers[provider] ? <>
      {provider === "openai" && <p className="panel-description">This request may incur OpenAI API charges.</p>}
      <label className="field" htmlFor={`${prefix}-consent`}>
        <input id={`${prefix}-consent`} type="checkbox" checked={consent} disabled={disabled}
          onChange={(event) => onConsent(event.target.checked)} />{" "}
        {kind === "plan" ? `Send the public report and pinned repository context to ${providerName} for this draft.`
          : kind === "replan" ? `Send the observed control mismatch to ${providerName} to revise the control.`
            : `Send the public source, approved checks, and baseline observations to ${providerName} for this repair.`}
      </label>
    </> : <p className="panel-description">{Object.values(providers).some(Boolean)
      ? "Select a configured provider to continue." : "No model provider is configured on this runner."}</p>}
  </>;
}

export function RepoReproduction({ config, repositoryUrl, issueUrl, baselineCommit, busy }: {
  config: Config; repositoryUrl: string; issueUrl: string; baselineCommit: string; busy: boolean;
}) {
  const [functional, setFunctional] = useState(false);
  const [context, setContext] = useState<Context | null>(null);
  const [draft, setDraft] = useState<{ value: Proposed; wire: string } | null>(null);
  const [baseline, setBaseline] = useState<Baseline | null>(null);
  const [result, setResult] = useState<NovaResult | null>(null);
  const [planProvider, setPlanProvider] = useState<Provider>("codex");
  const [novaProvider, setNovaProvider] = useState<Provider>("codex");
  const [planConsent, setPlanConsent] = useState(false);
  const [novaConsent, setNovaConsent] = useState(false);
  const [controlConsent, setControlConsent] = useState(false);
  const [previousJournal, setPreviousJournal] = useState<Journal | null>(null);
  const [pending, setPending] = useState<Step | null>(null);
  const [error, setError] = useState("");
  const request = useRef<AbortController | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);

  const proposal = draft?.value;
  const completed = result ? "nova" : baseline ? "baseline" : proposal ? "plan" : context ? "inspect" : null;
  const disabled = busy || pending !== null;
  const canRunNova = baseline?.status === "REPRODUCED" && Boolean(baseline.baseline_sha256);
  const journal = result ?? baseline;

  useEffect(() => () => request.current?.abort(), []);
  useEffect(() => { if (completed) heading.current?.focus(); }, [completed]);

  async function act<T>(step: Step, body: object, accept: (value: T, wire: string) => void) {
    if (disabled || request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setError("");
    setPending(step);
    try {
      const response = await browserFetch(`${endpoint}/${step}`, {
        method: "POST", cache: "no-store", redirect: "error", signal: controller.signal,
        headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
      });
      const wire = await response.text();
      let data;
      try { data = JSON.parse(wire); } catch { throw new Error("The reproduction runner did not return JSON."); }
      if (!response.ok) throw new Error(typeof data?.detail === "string" ? data.detail : "The reproduction step did not complete.");
      if (!data || typeof data !== "object") throw new Error("The reproduction runner returned an invalid response.");
      if (!controller.signal.aborted) accept(data as T, wire);
    } catch (failure) {
      if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : "The reproduction step failed.");
    } finally {
      request.current = null;
      if (!controller.signal.aborted) setPending(null);
    }
  }

  function inspect(event: FormEvent) {
    event.preventDefault();
    if (!functional || context) return;
    void act<Context>("inspect", { repository_url: repositoryUrl, issue_url: issueUrl,
      baseline_commit: baselineCommit, ordinary_functional: true }, setContext);
  }

  function plan(event: FormEvent) {
    event.preventDefault();
    if (disabled || !context || proposal || !planConsent || !config.providers[planProvider]) return;
    setPlanConsent(false);
    void act<Proposed>("plan", { run_id: context.run_id, context_sha256: context.context_sha256,
      provider: planProvider, consent: true }, (value, wire) => setDraft({ value, wire }));
  }

  function runBaseline() {
    if (!context || !proposal || baseline) return;
    void act<Baseline>("baseline", { run_id: context.run_id, plan_sha256: proposal.plan_sha256,
      approve: true }, setBaseline);
  }

  function reviseControl(event: FormEvent) {
    event.preventDefault();
    if (!context || !proposal || !baseline?.can_revise_control || !controlConsent || !config.providers[planProvider]) return;
    setControlConsent(false);
    void act<Proposed>("replan", { run_id: context.run_id, plan_sha256: proposal.plan_sha256,
      baseline_sha256: baseline.baseline_sha256, provider: planProvider, consent: true }, (value, wire) => {
      setPreviousJournal(baseline);
      setDraft({ value, wire });
      setBaseline(null);
    });
  }

  function runNova(event: FormEvent) {
    event.preventDefault();
    if (disabled || !context || !proposal || !baseline || !canRunNova || result || !novaConsent || !config.providers[novaProvider]) return;
    setNovaConsent(false);
    void act<NovaResult>("nova", { run_id: context.run_id, plan_sha256: proposal.plan_sha256,
      baseline_sha256: baseline.baseline_sha256, provider: novaProvider, consent: true }, setResult);
  }

  return <section id="repo-reproduction" className={styles.receipt} aria-labelledby="repo-reproduction-title">
    <h3 id="repo-reproduction-title">Generic Python reproduction</h3>
    <p className="panel-description">Use the public issue above to review two typed Python checks against the pinned original source.</p>
    <p id="repo-reproduction-status" role="status" className={styles.status}>{pending ? pendingText[pending] : ""}</p>
    {!context && <form onSubmit={inspect}>
      <p className="panel-description">Inspecting source does not call a model or execute project code.</p>
      <label className="field" htmlFor="repo-reproduction-functional">
        <input id="repo-reproduction-functional" type="checkbox" checked={functional} disabled={disabled}
          onChange={(event) => setFunctional(event.target.checked)} />{" "}
        This is an ordinary functional bug in a public repository, not a security or vulnerability report.
      </label>
      <div className="actions"><button id="repo-reproduction-inspect" className="button" type="submit" disabled={disabled || !functional}>
        {pending === "inspect" ? "Inspecting pinned source…" : "Inspect pinned source"}
      </button></div>
    </form>}
    {context && <section className={styles.receipt} aria-labelledby="repo-reproduction-context">
      <h4 id="repo-reproduction-context" ref={completed === "inspect" ? heading : undefined} tabIndex={-1}>Pinned source evidence</h4>
      <dl className="observations">
        <div><dt>Original commit</dt><dd><code>{context.baseline_commit}</code></dd></div>
        <div><dt>Git tree</dt><dd><code>{context.tree}</code></dd></div>
        <div><dt>Context SHA-256</dt><dd><code>{context.context_sha256}</code></dd></div>
      </dl>
      <details open><summary>Inspected source and context files ({context.context_files.length})</summary>
        <table className="team-observations">
          <thead><tr><th scope="col">Path</th><th scope="col">Kind</th><th scope="col">SHA-256</th></tr></thead>
          <tbody>{context.context_files.map((file) => <tr key={file.path}>
            <th scope="row"><code>{file.path}</code></th><td>{file.kind}</td><td><code>{file.sha256}</code></td>
          </tr>)}</tbody>
        </table>
      </details>
      <p className="field">Python files Nova may edit</p>
      <ul className="alert-lines">{context.editable_paths.map((path) => <li key={path}><code>{path}</code></li>)}</ul>
      {!proposal && <form onSubmit={plan}>
        <ProviderConsent kind="plan" providers={config.providers} provider={planProvider} consent={planConsent} disabled={disabled}
          onProvider={(provider) => { setPlanProvider(provider); setPlanConsent(false); }} onConsent={setPlanConsent} />
        <div className="actions"><button id="repo-reproduction-plan" className="button primary" type="submit"
          disabled={disabled || !planConsent || !config.providers[planProvider]}>
          {pending === "plan" ? "Drafting Python checks…" : "Draft Python checks"}
        </button></div>
      </form>}
    </section>}
    {draft && <section className={styles.receipt} aria-labelledby="repo-reproduction-proposal">
      <h4 id="repo-reproduction-proposal" ref={completed === "plan" ? heading : undefined} tabIndex={-1}>Review the exact proposed plan</h4>
      <p className="panel-description">{draft.value.plan.rationale}</p>
      {previousJournal?.receipt_id && <p className="panel-description">
        The reported case stays the same. Review and approve the replacement control before replay.
        {" "}<DownloadLink href={`${endpoint}/receipts/${encodeURIComponent(previousJournal.receipt_id)}`}
          className="" filename={`patchtrial-reproduction-${previousJournal.receipt_id}.json`}>Download the earlier hold</DownloadLink>
      </p>}
      <p className="field">Python operation</p>
      <CodeBlock label="Proposed Python operation">{json({ kind: draft.value.plan.kind, operation: draft.value.plan.operation }, 2)}</CodeBlock>
      <div className="build-list">{draft.value.plan.checks.map(({ id, input, expected, reported }) => <div className="build-row" key={id}>
        <strong>{checkLabels[id]}</strong>
        <CodeBlock label={`${checkLabels[id]} inputs and outputs`}>{json({ input, expected, reported }, 2)}</CodeBlock>
      </div>)}</div>
      <p className="muted">Plan SHA-256: <code>{draft.value.plan_sha256}</code></p>
      <JsonEvidence label="Planning provider provenance" value={draft.value.provenance} />
      <details><summary>Exact plan response JSON</summary><CodeBlock label="Exact plan response JSON">{draft.wire}</CodeBlock></details>
      {!baseline && <div className="actions"><button id="repo-reproduction-approve" className="button primary" type="button"
        disabled={disabled} onClick={runBaseline}>
        {pending === "baseline" ? "Running baseline…" : "Approve exact plan and run baseline"}
      </button></div>}
    </section>}
    {baseline && <section className={styles.receipt} aria-labelledby="repo-reproduction-baseline">
      <div className="panel-head"><h4 id="repo-reproduction-baseline" ref={completed === "baseline" ? heading : undefined} tabIndex={-1}>Original replay</h4>
        <span className="badge" data-tone={baseline.status}>{baseline.status}</span></div>
      <p className="panel-description">{baseline.reason}</p>
      <ReplayProof replay={result?.baseline ?? baseline.baseline} label="Original build checks" />
      <p className="muted">Baseline SHA-256: <code>{baseline.baseline_sha256}</code></p>
      {!result && baseline.can_revise_control && <form onSubmit={reviseControl}>
        <p className="panel-description">The reported bug reproduced. Choose a simpler healthy control and approve the revised plan.</p>
        <ProviderConsent kind="replan" providers={config.providers} provider={planProvider} consent={controlConsent} disabled={disabled}
          onProvider={(provider) => { setPlanProvider(provider); setControlConsent(false); }} onConsent={setControlConsent} />
        <div className="actions"><button id="repo-reproduction-revise" className="button" type="submit"
          disabled={disabled || !controlConsent || !config.providers[planProvider]}>Revise healthy control</button></div>
      </form>}
      {!result && <form onSubmit={runNova}>
        {canRunNova ? <ProviderConsent kind="nova" providers={config.providers} provider={novaProvider} consent={novaConsent} disabled={disabled}
          onProvider={(provider) => { setNovaProvider(provider); setNovaConsent(false); }} onConsent={setNovaConsent} />
          : <p className="panel-description">Nova is unavailable unless the original reproduces the reported behavior and the healthy control passes.</p>}
        <div className="actions"><button id="repo-reproduction-nova" className="button primary" type="submit"
          disabled={disabled || !canRunNova || !novaConsent || !config.providers[novaProvider]}>
          {pending === "nova" ? "Running Nova repair…" : "Run Nova repair"}
        </button></div>
      </form>}
    </section>}
    {result && <section className={styles.receipt} aria-labelledby="repo-reproduction-result">
      <div className="panel-head"><h4 id="repo-reproduction-result" ref={heading} tabIndex={-1}>Nova result</h4>
        <span className="badge" data-tone={result.status}>{result.status}</span></div>
      <p className="panel-description">{result.reason}</p>
      {result.attempts.length === 0 && <p className="panel-description">No candidate attempts were recorded.</p>}
      {result.attempts.map((attempt, index) => <details key={index} open={attempt.status === "VERIFIED"}>
        <summary>Attempt {index + 1} · {attempt.status}</summary>
        <p className="panel-description">{attempt.reason}</p>
        {attempt.replay && <ReplayProof replay={attempt.replay} label={`Attempt ${index + 1} checks`} />}
        {attempt.files?.map((file) => <div key={file.path}>
          <p className="field"><code>{file.path}</code></p>
          <ReviewedDiff diff={file.diff} />
        </div>)}
        {attempt.provenance != null && <JsonEvidence label={`Attempt ${index + 1} provider provenance`} value={attempt.provenance} />}
      </details>)}
    </section>}
    {journal?.receipt_id && journal.receipt_sha256 && <section id="repo-reproduction-journal" className={styles.receipt} aria-labelledby="repo-reproduction-journal-title">
      <h4 id="repo-reproduction-journal-title">Private reproduction journal</h4>
      <p className="panel-description">Evidence for these checks only, not a signed attestation or a GitHub action.</p>
      <div className="actions"><DownloadLink className="button" href={`${endpoint}/receipts/${encodeURIComponent(journal.receipt_id)}`}
        filename={`patchtrial-reproduction-${journal.receipt_id}.json`}>Download JSON journal</DownloadLink></div>
      <details><summary>Journal SHA-256 checksum</summary><code>{journal.receipt_sha256}</code></details>
    </section>}
    {error && <p className="failure" role="alert">{error}</p>}
  </section>;
}
