"use client";

import { useEffect, useRef, useState, type MouseEvent, type ReactNode } from "react";
import { browserFetch } from "../lib/browser-session";
import type { BuildRun, ExpectedState } from "../lib/trial";
import styles from "./patch-lab.module.css";
import { NovaRepair } from "./nova-repair";
import { CodeBlock, ReviewedDiff } from "./reviewed-diff";
import { VariantReview } from "./variant-review";
import { RichReview } from "./rich-review";

const apiPath = "/api/patch-lab";
type Endpoint = "" | "/lock" | "/source" | "/candidate" | "/replay" | `/receipts/${string}`;
type RequestOptions = { payload?: Record<string, string | number | boolean>; signal?: AbortSignal };
type ModelSource = "local" | "codex" | "openai";
type Config = { model: string | null; hosted_models: { codex: boolean; openai: boolean }; expected: ExpectedState; proposal_sha256: string; baseline_handler: string };
type Source = "developer" | "model";
type Observation = Pick<BuildRun, "verdict" | "http_statuses" | "states_after_each_attempt" | "control_passed"> & { reason?: string };
type Run = { run_id: string; expectation_approval_sha256: string; baseline: Observation; source: Source; revision: number };
type SourceSelection = Pick<Run, "source" | "revision">;
type Provenance = { source: Source; provider?: Exclude<ModelSource, "local">; model?: string; completion_id?: string; edit?: string; model_calls: number };
type Review = { review_sha256: string; handler_sha256: string; handler: string; diff: string; provenance: Provenance };
type Candidate = { revision: number } & ({ review: Review } | { status: "HOLD"; reason: string });
type Receipt = {
  status: "VERIFIED" | "HOLD" | "REJECTED";
  case_id: string;
  expectation_approval_sha256: string;
  approval_sha256: string;
  review: Pick<Review, "handler_sha256" | "provenance"> & Partial<Pick<Review, "diff">>;
  baseline: Observation;
  candidate: Observation | null;
  reason?: string;
};
type Replay = { revision: number; receipt_id: string; receipt: Receipt; receipt_sha256: string };

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

async function labRequest(endpoint: Endpoint, { payload, signal }: RequestOptions = {}) {
  const response = await browserFetch(`${apiPath}${endpoint}`, {
    method: payload ? "POST" : "GET",
    headers: payload ? { "Content-Type": "application/json" } : undefined,
    body: payload ? JSON.stringify(payload) : undefined,
    cache: "no-store", mode: "same-origin", redirect: "error", signal,
  });
  if (!response.ok) {
    const body: unknown = await response.json().catch(() => null);
    const detail = isRecord(body) && typeof body.detail === "string" ? body.detail : "";
    throw new Error(detail || `Patch Lab returned HTTP ${response.status}.`);
  }
  return response;
}

async function labJson<T>(endpoint: Exclude<Endpoint, `/receipts/${string}`>, options?: RequestOptions): Promise<T> {
  const response = await labRequest(endpoint, options);
  const data: unknown = await response.json().catch(() => null);
  if (!isRecord(data)) throw new Error("Patch Lab did not return a JSON object.");
  return data as T;
}

export function usePatchLabAvailability() {
  const [config, setConfig] = useState<Config | null>(null);
  useEffect(() => {
    const abort = new AbortController();
    labJson<unknown>("", { signal: abort.signal }).then((data) => {
      if (abort.signal.aborted || !isRecord(data) || data.enabled !== true) return;
      const { model, expected, proposal_sha256, baseline_handler, hosted_models } = data;
      if ((model !== null && typeof model !== "string") || typeof proposal_sha256 !== "string"
        || typeof baseline_handler !== "string" || !isRecord(expected)) return;
      const { activation_id, customer_id, workspace_count, workspace_status } = expected;
      if (typeof activation_id !== "string" || typeof customer_id !== "string" || typeof workspace_status !== "string"
        || typeof workspace_count !== "number" || !Number.isSafeInteger(workspace_count) || workspace_count < 0) return;
      const hosted = hosted_models && typeof hosted_models === "object" ? hosted_models as Record<string, unknown> : {};
      setConfig({ model, proposal_sha256, baseline_handler,
        hosted_models: {codex: hosted.codex === true, openai: hosted.openai === true}, expected: { activation_id, customer_id, workspace_count, workspace_status } });
    }).catch(() => { /* Older and disabled deployments keep the guided console unchanged. */ });
    return () => abort.abort();
  }, []);
  return config;
}

function baselineReproduced(baseline: Observation) {
  return baseline.verdict === "REPRODUCED" && baseline.control_passed;
}

function Digests({ children }: { children: ReactNode }) {
  return <dl className={styles.digests}>{children}</dl>;
}

function Digest({ label, value }: { label: string; value: string }) {
  return <div><dt>{label}</dt><dd><code>{value}</code></dd></div>;
}

function Attribution({ provenance }: { provenance: Provenance }) {
  return <p className={`panel-description ${styles.wrap}`}>
    {provenance.source === "developer" ? "Developer patch" : <>{provenance.provider === "codex" ? "Codex subscription" : provenance.provider === "openai" ? "OpenAI API key" : "PatchTrial model"}{provenance.model && <>: <code>{provenance.model}</code></>}</>}
    {` · ${provenance.model_calls} model ${provenance.model_calls === 1 ? "call" : "calls"}`}
    {provenance.edit && <> · Edit <code>{provenance.edit}</code></>}
    {provenance.completion_id && <> · Completion <code>{provenance.completion_id}</code></>}
  </p>;
}

function ReplayEvidence({ title, observation }: { title: string; observation: Observation }) {
  const { verdict, http_statuses, states_after_each_attempt, control_passed, reason } = observation;
  return <div className="build-list">
    <article className="build-row" data-verdict={verdict}>
      <div className="build-line">
        <h3>{title}</h3><span className="badge" data-tone={verdict}>{verdict.replaceAll("_", " ")}</span>
      </div>
      <dl className="observations"><div><dt>Healthy control</dt><dd>{control_passed ? "Pass" : "Fail"}</dd></div></dl>
      <table className={styles.attempts}>
        <caption>Database state after each attempt</caption>
        <thead><tr><th scope="col">Attempt</th><th scope="col">HTTP</th><th scope="col">Workspaces saved</th>
          <th scope="col">Active</th><th scope="col">Correct owner</th></tr></thead>
        <tbody>{[0, 1].map((index) => {
          const state = states_after_each_attempt[index];
          return <tr key={index}>
            <th scope="row">{index + 1}</th><td>{http_statuses[index] ?? "—"}</td><td>{state?.workspace_count ?? "—"}</td>
            <td>{state?.active_count ?? "—"}</td><td>{state?.correct_owner_count ?? "—"}</td>
          </tr>;
        })}</tbody>
      </table>
      {reason && <p>{reason}</p>}
    </article>
  </div>;
}

function WorkspaceCount({ count }: { count: number | undefined }) {
  if (count === undefined) return "No result recorded";
  return `${count} ${count === 1 ? "workspace" : "workspaces"} saved`;
}

export function PatchLab({ config, hidden }: { config: Config; hidden: boolean }) {
  const [run, setRun] = useState<Run | null>(null);
  const [draft, setDraft] = useState("");
  const [modelSource, setModelSource] = useState<ModelSource>(config.model ? "local" : "codex");
  const [consent, setConsent] = useState(false);
  const [candidate, setCandidate] = useState<Candidate | null>(null);
  const [replay, setReplay] = useState<Replay | null>(null);
  const [pending, setPending] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState<string | null>(null);
  const actionLock = useRef(false);
  const receiptHeading = useRef<HTMLHeadingElement>(null);

  const { expected, model, proposal_sha256, baseline_handler, hosted_models } = config;
  const modelReady = modelSource === "local" ? model !== null : hosted_models[modelSource] && consent;
  const baselineReady = run !== null && baselineReproduced(run.baseline);
  const reviewed = candidate && "review" in candidate ? candidate : null;
  const hold = candidate && "status" in candidate ? candidate : null;
  const receipt = replay?.receipt;
  const canReplay = baselineReady && reviewed !== null && reviewed.revision === run?.revision && !replay;
  const receiptFileId = replay ? encodeURIComponent(replay.receipt_id) : null;
  const receiptEndpoint = receiptFileId ? `/receipts/${receiptFileId}` as const : null;

  useEffect(() => {
    if (replay) receiptHeading.current?.focus();
  }, [replay]);

  function clearCandidate() {
    setCandidate(null);
    setReplay(null);
  }

  async function perform(message: string, apply: () => Promise<string>) {
    if (actionLock.current) return;
    actionLock.current = true;
    setPending(true);
    setNotice(message);
    setError(null);
    try {
      setNotice(await apply());
    } catch (failure: unknown) {
      setError(failure instanceof Error ? failure.message : "Patch Lab could not complete the action.");
      setNotice("");
    } finally {
      actionLock.current = false;
      setPending(false);
    }
  }

  function lockExpectation() {
    void perform("Locking the expectation and replaying the baseline…", async () => {
      setRun(null);
      setDraft("");
      setConsent(false);
      clearCandidate();
      const next = await labJson<Run & { source: "developer"; revision: 0 }>("/lock", { payload: { proposal_sha256 } });
      setRun(next);
      return baselineReproduced(next.baseline) ? "Baseline reproduced. Choose a patch source."
        : "Patch staging is blocked because the baseline did not reproduce with a healthy control.";
    });
  }

  function selectSource(source: Source) {
    if (!run || !baselineReady || source === run.source) return;
    void perform("Switching patch source…", async () => {
      clearCandidate();
      if (run.source === "developer") setDraft("");
      setConsent(false);
      const next = await labJson<SourceSelection>("/source", { payload: { run_id: run.run_id, revision: run.revision, source } });
      setRun({ ...run, revision: next.revision, source: next.source });
      return next.source === "developer" ? "Developer patch selected." : "PatchTrial model selected.";
    });
  }

  function editDraft(value: string) {
    if (actionLock.current) return;
    setDraft(value);
    clearCandidate();
    setNotice("");
    setError(null);
  }

  function stageCandidate() {
    if (!run || !baselineReady || (run.source === "developer" ? !draft.trim() : !modelReady)) return;
    const payload: Record<string, string | number | boolean> = { run_id: run.run_id, revision: run.revision };
    if (run.source === "developer") payload.handler = draft;
    else if (modelSource !== "local") {
      payload.model_provider = modelSource;
      payload.consent = consent;
    }
    void perform(run.source === "developer" ? "Preparing the developer patch for review…" : "Generating a patch for review…", async () => {
      clearCandidate();
      const next = await labJson<Candidate>("/candidate", { payload });
      setRun({ ...run, revision: next.revision });
      setCandidate(next);
      return "review" in next ? "Review the exact candidate before replaying it." : "Candidate on hold. Nothing was replayed.";
    });
  }

  function replayCandidate() {
    if (!run || !reviewed || !canReplay) return;
    void perform("Replaying the reviewed patch and checking saved state…", async () => {
      const next = await labJson<Replay>("/replay", {
        payload: { run_id: run.run_id, revision: run.revision, review_sha256: reviewed.review.review_sha256 },
      });
      setRun({ ...run, revision: next.revision });
      setReplay(next);
      return `Replay finished: ${next.receipt.status}.`;
    });
  }

  function downloadReceipt(event: MouseEvent<HTMLAnchorElement>) {
    event.preventDefault();
    if (!receiptEndpoint) return;
    void perform("Downloading the JSON receipt…", async () => {
      const response = await labRequest(receiptEndpoint);
      const url = URL.createObjectURL(await response.blob());
      try {
        const link = document.createElement("a");
        link.href = url;
        link.download = `patchtrial-${receiptFileId}.json`;
        link.click();
      } finally {
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      }
      return "Receipt download ready.";
    });
  }

  const reviewDetails = reviewed && <>
    <Attribution provenance={reviewed.review.provenance} />
    <Digests>
      <Digest label="Handler SHA-256" value={reviewed.review.handler_sha256} />
      <Digest label="Review SHA-256" value={reviewed.review.review_sha256} />
    </Digests>
    <p className="field">Normalized handler diff</p>
    <CodeBlock label="Normalized handler diff">{reviewed.review.diff}</CodeBlock>
    <details>
      <summary>Full candidate handler</summary>
      <CodeBlock label="Full candidate handler">{reviewed.review.handler}</CodeBlock>
    </details>
  </>;

  return <div id="workspace-patch-lab" hidden={hidden}>
    <div className="intro">
      <p className="eyebrow">Operator console <span aria-hidden="true">/</span> Opt-in sandbox</p>
      <h1>Workspace Patch Lab</h1>
      <p>Verify a reproduction and review the patch and its test results.</p>
    </div>
    <RichReview />
    <VariantReview />
    <NovaRepair />
    {replay && receipt && receiptEndpoint && <section className={`panel ${styles.receipt}`} aria-labelledby="patch-lab-receipt">
      <div className="panel-head">
        <h2 id="patch-lab-receipt" ref={receiptHeading} tabIndex={-1}>Workspace activation receipt</h2>
        <span className="badge" data-tone={receipt.status}>{receipt.status === "HOLD" ? "ON HOLD" : receipt.status}</span>
      </div>
      <p className={styles.receiptOutcome}>
        {receipt.status === "VERIFIED" ? "The fix worked in the sandbox."
          : receipt.status === "REJECTED" ? "The patch failed the workspace check."
            : "PatchTrial could not confirm the fix."}
      </p>
      {receipt.status === "VERIFIED" && <p className="panel-description">
        The workspace was active and belonged to the right customer. Trying again created no duplicate.
      </p>}
      <dl className={styles.receiptChecks}>
        <div><dt>Before the fix</dt><dd><WorkspaceCount count={receipt.baseline.states_after_each_attempt[0]?.workspace_count} /></dd></div>
        <div><dt>After the patch</dt><dd><WorkspaceCount count={receipt.candidate?.states_after_each_attempt[0]?.workspace_count} /></dd></div>
        <div><dt>After trying again</dt><dd><WorkspaceCount count={receipt.candidate?.states_after_each_attempt[1]?.workspace_count} /></dd></div>
      </dl>
      {receipt.reason && <p className={`panel-description ${styles.wrap}`}>{receipt.reason}</p>}
      <section className={styles.receiptDiff} aria-labelledby="patch-lab-receipt-diff">
        <h3 id="patch-lab-receipt-diff">Code changes</h3>
        {receipt.review.diff && <p className="panel-description">Line numbers refer to the normalized sandbox file.</p>}
        <ReviewedDiff diff={receipt.review.diff} />
      </section>
      <div className={styles.receiptActions}>
        <details>
          <summary>Test details and checksums</summary>
          <p className="panel-description">Case <code>{receipt.case_id}</code></p>
          <ReplayEvidence title="Original replay" observation={receipt.baseline} />
          {receipt.candidate && <ReplayEvidence title="Candidate replay" observation={receipt.candidate} />}
          <Attribution provenance={receipt.review.provenance} />
          <Digests>
            <Digest label="Receipt SHA-256" value={replay.receipt_sha256} />
            <Digest label="Expectation approval SHA-256" value={receipt.expectation_approval_sha256} />
            <Digest label="Approval SHA-256" value={receipt.approval_sha256} />
            <Digest label="Handler SHA-256" value={receipt.review.handler_sha256} />
          </Digests>
        </details>
        <a className={`button ${styles.download}`} href={pending ? undefined : `${apiPath}${receiptEndpoint}`}
          aria-disabled={pending || undefined} download={`patchtrial-${receiptFileId}.json`} onClick={downloadReceipt}>Download JSON receipt</a>
      </div>
    </section>}
    <div className="workspace">
      <div className="controls">
        <section className="panel" aria-labelledby="patch-lab-expectation">
          <div className="panel-head">
            <div><p className="eyebrow">01 / Approval</p><h2 id="patch-lab-expectation">Lock the expected outcome</h2></div>
            {run && <span className="badge" data-tone="VERIFIED">LOCKED</span>}
          </div>
          <div className="expectation">
            <strong>After each activation attempt</strong>
            <p>Exactly {expected.workspace_count} {expected.workspace_status} {expected.workspace_count === 1 ? "workspace" : "workspaces"} for <code>{expected.customer_id}</code>.</p>
            <p>Activation <code>{expected.activation_id}</code></p>
          </div>
          <details>
            <summary>Expectation digests</summary>
            <Digests>
              <Digest label="Proposal SHA-256" value={proposal_sha256} />
              {run && <Digest label="Expectation approval SHA-256" value={run.expectation_approval_sha256} />}
            </Digests>
          </details>
          <div className="actions">
            <button className={baselineReady ? "button" : "button primary"} type="button" disabled={pending} onClick={lockExpectation}>
              {baselineReady ? "Start a new run" : run ? "Retry baseline" : "Lock expectation and replay baseline"}
            </button>
          </div>
        </section>
        {run && baselineReady && <section className="panel" aria-labelledby="patch-lab-source">
          <p className="eyebrow">02 / Source</p><h2 id="patch-lab-source">Choose a patch source</h2>
          <fieldset className={styles.sources} disabled={pending}>
            <legend className="field">Fix source</legend>
            <label className={styles.source} data-selected={run.source === "developer"}>
              <input type="radio" name="patch-lab-source" checked={run.source === "developer"} onChange={() => selectSource("developer")} />
              Use a developer’s patch
            </label>
            <label className={styles.source} data-selected={run.source === "model"}>
              <input type="radio" name="patch-lab-source" checked={run.source === "model"} onChange={() => selectSource("model")} />
              Generate a patch with PatchTrial
            </label>
          </fieldset>
          <form onSubmit={(event) => { event.preventDefault(); stageCandidate(); }}>
            {run.source === "developer" ? <>
              <label className="field" htmlFor="patch-lab-handler">Workspace handler</label>
              <p className="muted" id="patch-lab-handler-help">Paste the full function. Leave out credentials and production data.</p>
              <textarea className={styles.editor} id="patch-lab-handler" aria-describedby="patch-lab-handler-help"
                value={draft} onChange={(event) => editDraft(event.currentTarget.value)} disabled={pending} rows={9}
                spellCheck={false} autoComplete="off" autoCapitalize="off" wrap="off" />
            </> : <>
              <label className="field" htmlFor="patch-lab-model">Model connection</label>
              <select id="patch-lab-model" value={modelSource} disabled={pending} onChange={(event) => {
                setModelSource(event.target.value as ModelSource); setConsent(false); clearCandidate();
              }}>
                <option value="codex">Use my Codex subscription</option>
                <option value="openai">Bring an OpenAI API key</option>
                {model && <option value="local">Configured local demo model</option>}
              </select>
              {modelSource === "local" && <p className="muted">Available model <code>{model}</code></p>}
              {modelSource === "codex" && !hosted_models.codex && <p className="panel-description">Sign into Codex CLI on the runner and set <code>PATCHTRIAL_CODEX_HOME</code>.</p>}
              {modelSource === "openai" && !hosted_models.openai && <p className="panel-description">Set <code>PATCHTRIAL_OPENAI_API_KEY</code> and <code>PATCHTRIAL_OPENAI_MODEL</code> on the runner.</p>}
              {modelSource !== "local" && hosted_models[modelSource] && <label className="field">
                <input type="checkbox" checked={consent} disabled={pending} onChange={(event) => { setConsent(event.target.checked); clearCandidate(); }} />
                {" "}Send this reviewed sample to the selected provider for one generation request.
              </label>}
            </>}
            <div className="actions">
              <button className={reviewed ? "button" : "button primary"} type="submit"
                disabled={pending || (run.source === "developer" ? !draft.trim() : !modelReady)}>
                {run.source === "developer" ? "Review developer patch" : "Generate candidate"}
              </button>
            </div>
          </form>
        </section>}
        <p className="status-line" role="status">{notice}</p>
        {error && <div className={`failure ${styles.wrap}`} role="alert">{error}</div>}
      </div>
      <section className="panel evidence" aria-labelledby="patch-lab-evidence">
        <p className="eyebrow">03 / Evidence</p><h2 id="patch-lab-evidence">Review and replay evidence</h2>
        <p className="panel-description">Two activation attempts and a healthy control. The database decides the result.</p>
        {!receipt && (run ? <ReplayEvidence title="Original baseline" observation={run.baseline} /> : <p className="panel-description">Lock the expectation to run the original handler.</p>)}
        <details>
          <summary>Original handler (read-only)</summary>
          <CodeBlock label="Original handler">{baseline_handler}</CodeBlock>
        </details>
        {hold && <section className={styles.subsection} aria-label="Candidate on hold">
          <span className="badge" data-tone="HOLD">HOLD</span><p className={`panel-description ${styles.wrap}`}>{hold.reason}</p>
        </section>}
        {reviewed && !receipt && <section className={styles.subsection} aria-labelledby="patch-lab-review">
          <h3 id="patch-lab-review">Candidate review</h3>
          {reviewDetails}
          <div className="actions">
            <button className="button primary" type="button" disabled={pending || !canReplay} onClick={replayCandidate}>Approve review and replay</button>
          </div>
        </section>}
        {reviewed && receipt && <details><summary>Candidate review</summary>{reviewDetails}</details>}
      </section>
    </div>
    <footer>Isolated workspace replay · Independent database checks · No production writes</footer>
  </div>;
}
