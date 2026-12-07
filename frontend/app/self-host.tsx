"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { browserFetch } from "../lib/browser-session";
import { DownloadLink } from "./download-link";
import styles from "./issue-connect.module.css";
import { RepoReproduction, useRepoReproduction } from "./repo-reproduction";
import { countRichCases, RichReceiptView, RichScenarioList, type RichCases, type RichDownload, type RichReceipt, type RichResult } from "./rich-review";

const endpoint = "/api/self-host";
const github = "https://github.com/simonw/datasette";
const richGithub = "https://github.com/Textualize/rich";
const richBaseline = "3a109ccdffe5b2d0e30684a304fbd388e99ce57b";
type Source = "github_branch" | "local_snapshot";
type DraftProvider = "codex" | "openai";
type Bug = { title: string; description: string } & (
  { kind: "github_issue"; url: string; github_id: number } | { kind: "pasted"; url?: never }
);
type Comparison = { above_three_point_five: number[]; above_negative_two: number[] };
type Observed = { baseline: Comparison; reference: Comparison; control: { above_two: number[] } };
type Plan = { steps: string[]; runtime_comparison?: { kind: string }; expectations: { baseline: Comparison; fixed: Comparison; control: { above_two: number[] } } };
type Preview = {
  status: "PROPOSED" | "NEEDS_RECIPE" | "RICH_READY";
  reason?: string;
  bug: Bug;
  repository: GitHubConnection["repository"];
  baseline: { commit: string; tree: string };
  plan: Plan | null;
  proposal_id: string | null;
  proposal_sha256: string | null;
  draft_id?: string | null;
  draft_sha256?: string | null;
  plan_assistance?: { provider: DraftProvider };
};
type Approval = {
  approval_id: string;
  approval_sha256: string;
  sources: { developer: { available: boolean; reason: string; kinds: Source[] }; model: { available: boolean; reason: string } };
};
type Review = {
  status: "READY_FOR_VERIFICATION" | "NOT_REVIEWED";
  reason: string;
  candidate_id: string | null;
  candidate_sha256: string | null;
  candidate: { kind: Source; branch: string | null; snapshot_id: string | null; commit: string; tree: string };
};
type Result = {
  status: "VERIFIED" | "HOLD";
  reason: string | null;
  observed: Observed | null;
  mcp_calls: number | null;
  receipt_id: string;
  receipt_sha256: string;
};
type Config = { enabled: boolean; github_mode: "anonymous" | "gh" | "app";
  local_snapshots: { id: string }[]; recipe: { verification_available: boolean };
  draft_models: Record<DraftProvider, boolean>; rich_available?: boolean; max_retries?: number; local_folders?: string[] };
type RichPlan = { plan_id: string; plan_sha256: string; cases: RichCases; baseline: RichResult };
type GitHubConnection = {
  mode: Config["github_mode"];
  repository: { id: number; repository: string; url: string; private: boolean; default_branch: string };
  default_revision: { commit: string; tree: string };
  issue_checked: { number: number; url: string } | null;
};
const githubModes = { anonymous: "Public GitHub access", gh: "Existing GitHub CLI sign-in", app: "GitHub App installation" };

function ComparisonTable({ baseline, reference, control }: Observed) {
  function rows(values: number[]) { return values.length ? values.join(", ") : "No rows"; }
  return <table className="team-observations">
    <thead><tr><th scope="col">Filter</th><th scope="col">Original</th><th scope="col">Candidate</th></tr></thead>
    <tbody>
      <tr><th scope="row">Above 3.5</th><td>{rows(baseline.above_three_point_five)}</td><td>{rows(reference.above_three_point_five)}</td></tr>
      <tr><th scope="row">Above −2</th><td>{rows(baseline.above_negative_two)}</td><td>{rows(reference.above_negative_two)}</td></tr>
      <tr><th scope="row">Above 2 (control)</th><td>{rows(control.above_two)}</td><td>{rows(control.above_two)}</td></tr>
    </tbody>
  </table>;
}

async function api<T>(path: string, body?: object) {
  const response = await browserFetch(endpoint + path, {
    method: body ? "POST" : "GET", cache: "no-store", redirect: "error",
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  const value = await response.json();
  if (!response.ok) throw new Error(typeof value.detail === "string" ? value.detail : "The review step could not finish.");
  return value as T;
}

export function useSelfHost() {
  const [config, setConfig] = useState<Config | null>(null);
  useEffect(() => {
    let active = true;
    void api<Config>("").then((value) => { if (active && value.enabled) setConfig(value); }).catch(() => {});
    return () => { active = false; };
  }, []);
  return config;
}

export function SelfHost({ config, hidden }: { config: Config; hidden: boolean }) {
  const reproduction = useRepoReproduction();
  const [repository, setRepository] = useState("");
  const [connection, setConnection] = useState<GitHubConnection | null>(null);
  const [baseline, setBaseline] = useState("");
  const [issueMode, setIssueMode] = useState<"github" | "manual">("github");
  const [issueUrl, setIssueUrl] = useState("");
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [preview, setPreview] = useState<Preview | null>(null);
  const [draftProvider, setDraftProvider] = useState<DraftProvider>("codex");
  const [draftConsent, setDraftConsent] = useState(false);
  const [approval, setApproval] = useState<Approval | null>(null);
  const [source, setSource] = useState<Source>("github_branch");
  const [branch, setBranch] = useState("");
  const [snapshot, setSnapshot] = useState(config.local_snapshots[0]?.id ?? "");
  const [review, setReview] = useState<Review | null>(null);
  const [result, setResult] = useState<Result | null>(null);
  const [savedReview, setSavedReview] = useState<RichDownload | null>(null);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const locked = useRef(false);
  const planHeading = useRef<HTMLHeadingElement>(null);
  const fixHeading = useRef<HTMLHeadingElement>(null);
  const receiptHeading = useRef<HTMLHeadingElement>(null);

  useEffect(() => { if (preview) planHeading.current?.focus(); }, [preview]);
  useEffect(() => { if (approval) fixHeading.current?.focus(); }, [approval]);
  useEffect(() => { if (result) receiptHeading.current?.focus(); }, [result]);

  useEffect(() => {
    let active = true;
    void api<{ connection: GitHubConnection | null }>("/github-connect").then(({ connection: selected }) => {
      if (!active || !selected) return;
      setConnection(selected);
      setRepository((value) => value || selected.repository.url);
      setBaseline((value) => value || selected.repository.default_branch);
      if (selected.issue_checked) setIssueUrl((value) => value || selected.issue_checked?.url || "");
    }).catch(() => {});
    return () => { active = false; };
  }, []);

  useEffect(() => {
    const id = new URLSearchParams(window.location.search).get("bugReceipt");
    if (!id || !/^[a-f0-9]{32}$/.test(id)) return;
    const controller = new AbortController();
    void browserFetch(`${endpoint}/receipts/${id}`, { signal: controller.signal, cache: "no-store" })
      .then(async (response) => {
        if (!response.ok) throw new Error("The saved bug receipt could not be opened.");
        const receipt = await response.json() as RichReceipt;
        if (receipt.schema !== "patchtrial-rich-nova/v1") throw new Error("This saved review uses another receipt format.");
        if (!controller.signal.aborted) setSavedReview({ receipt, receipt_sha256: response.headers.get("X-Receipt-Sha256") ?? "" });
      }).catch((failure) => { if (!controller.signal.aborted) setError(failure.message); });
    return () => controller.abort();
  }, []);

  function resetEvidence() {
    setPreview(null); setApproval(null); setReview(null); setResult(null); setSavedReview(null); setError(""); setDraftConsent(false);
  }
  async function act(label: string, task: () => Promise<void>) {
    if (locked.current) return;
    locked.current = true;
    setError(""); setNotice(label);
    try { await task(); }
    catch (failure) { setError(failure instanceof Error ? failure.message : "The review step failed."); }
    finally { locked.current = false; setNotice(""); }
  }
  function connectGitHub() {
    if (!repository.trim()) return;
    void act("Checking repository and branch access on GitHub…", async () => {
      const selected = await api<GitHubConnection>("/github-connect", {
        repository_url: repository.trim(),
        ...(issueMode === "github" && issueUrl.trim() ? { issue_url: issueUrl.trim() } : {}),
      });
      resetEvidence();
      setConnection(selected);
      setBaseline((value) => value || selected.repository.default_branch);
    });
  }
  function disconnectGitHub() {
    void act("Removing the local repository connection…", async () => {
      await api("/github-connect/disconnect", {});
      setConnection(null);
      resetEvidence();
    });
  }

  function inspect(event: FormEvent) {
    event.preventDefault();
    resetEvidence();
    void act("Reading GitHub and resolving the original commit…", async () => {
      const ref = baseline.trim();
      setPreview(await api<Preview>("/intake", {
        repository_url: repository.trim(), baseline: { kind: /^[a-f0-9]{40}$/.test(ref) ? "commit" : "branch", value: ref },
        bug: issueMode === "github" ? { kind: "github_issue", url: issueUrl.trim() }
          : { kind: "pasted", title: title.trim(), description: description.trim() },
      }));
    });
  }
  function suggestPlan() {
    if (!preview?.draft_id || !preview.draft_sha256 || !draftConsent) return;
    const { draft_id, draft_sha256 } = preview;
    setDraftConsent(false);
    setPreview({ ...preview, draft_id: null, draft_sha256: null });
    void act("Asking the selected model to match a reviewed recipe…", async () => {
      setPreview(await api<Preview>("/draft-plan", { draft_id, draft_sha256, provider: draftProvider, consent: true }));
    });
  }
  function approve() {
    if (!preview?.proposal_id || !preview.proposal_sha256) return;
    const { proposal_id, proposal_sha256 } = preview;
    void act("Locking the original commit and approved test…", async () => {
      setApproval(await api("/approve", { proposal_id, proposal_sha256 }));
    });
  }
  function stage(event: FormEvent) {
    event.preventDefault();
    if (!approval) return;
    setReview(null); setResult(null);
    const developer = source === "github_branch" ? { kind: source, branch: branch.trim() } : { kind: source, snapshot_id: snapshot };
    const { approval_id, approval_sha256 } = approval;
    void act("Resolving the exact candidate…", async () => {
      setReview(await api<Review>("/candidate", { approval_id, approval_sha256, source: "developer", developer }));
    });
  }
  function replay() {
    if (!approval || !review?.candidate_id || !review.candidate_sha256) return;
    const { approval_id, approval_sha256 } = approval;
    const { candidate_id, candidate_sha256 } = review;
    void act("Running the approved comparison…", async () => setResult(await api<Result>("/verify", {
      approval_id, approval_sha256, candidate_id, candidate_sha256,
    })));
  }

  const busy = Boolean(notice);
  const connectedHere = connection !== null && connection.repository.url.toLowerCase() === repository.trim().toLowerCase();
  const needsConnection = config.github_mode !== "anonymous" && !connectedHere;
  return <div id="self-host-review" hidden={hidden}>
    <div className="intro"><h1>Review a bug</h1><p>Connect GitHub, review the test, and choose who supplies the fix.</p></div>
    <div className="workspace">
      <div className="controls">
        <section className="panel" aria-labelledby="self-host-project">
          <h2 id="self-host-project">Repository and bug</h2>
          <form onSubmit={inspect}>
            <label className="field" htmlFor="self-host-repo">GitHub repository URL</label>
            <input id="self-host-repo" className={styles.urlInput} type="url" value={repository} required maxLength={200} disabled={busy}
              onChange={(event) => { resetEvidence(); setRepository(event.target.value); }} />
            <div className={styles.receipt}>
              <div className="panel-head"><h3>GitHub connection</h3>
                {connectedHere && <span className="badge" data-tone="VERIFIED">Connected</span>}</div>
              <p className="panel-description">{githubModes[config.github_mode]}</p>
              {connectedHere && connection && <p className="muted">
                {connection.repository.private ? "Private repository" : "Public repository"} · {connection.repository.repository}<br />
                Branch read verified{connection.issue_checked && <> · Issue #{connection.issue_checked.number} checked</>}
              </p>}
              <div className="actions">
                <button className="button" type="button" onClick={connectGitHub} disabled={busy || !repository.trim()}>
                  {connectedHere ? "Recheck GitHub access" : "Connect GitHub"}</button>
                {connectedHere && <button className="button" type="button" onClick={disconnectGitHub} disabled={busy}>Disconnect</button>}
              </div>
              <details><summary className="field">Connection setup</summary>
                <p className="panel-description">For GitHub CLI, run <code>gh auth login</code> on your runner and start PatchTrial with <code>--self-host-github gh</code>.</p>
                <p className="panel-description">For a GitHub App, install it on the chosen repo with read access to Contents and Issues and configure the installation on your runner.</p>
              </details>
            </div>
            <label className="field" htmlFor="self-host-baseline">Original GitHub branch or commit</label>
            <input id="self-host-baseline" className={styles.urlInput} value={baseline} required placeholder="main" maxLength={128} disabled={busy}
              onChange={(event) => { resetEvidence(); setBaseline(event.target.value); }} />
            <label className="field" htmlFor="self-host-input">Bug source</label>
            <select id="self-host-input" value={issueMode} disabled={busy} onChange={(event) => { resetEvidence(); setIssueMode(event.target.value as typeof issueMode); }}>
              <option value="github">GitHub issue</option><option value="manual">Enter a bug</option>
            </select>
            {issueMode === "github" ? <>
              <label className="field" htmlFor="self-host-issue">GitHub issue URL</label>
              <input id="self-host-issue" className={styles.urlInput} type="url" value={issueUrl} required maxLength={200} disabled={busy}
                onChange={(event) => { resetEvidence(); setIssueUrl(event.target.value); }} />
            </> : <>
              <label className="field" htmlFor="self-host-title">Bug title</label>
              <input id="self-host-title" className={styles.urlInput} value={title} required maxLength={160} disabled={busy}
                onChange={(event) => { resetEvidence(); setTitle(event.target.value); }} />
              <label className="field" htmlFor="self-host-description">What happened and what did you expect?</label>
              <textarea id="self-host-description" className={styles.urlInput} value={description} required rows={4} maxLength={3600} disabled={busy}
                onChange={(event) => { resetEvidence(); setDescription(event.target.value); }} />
            </>}
            <div className="actions">
              <button className="button primary" disabled={busy || needsConnection}>Review reproduction plan</button>
              <button className="button" type="button" disabled={busy} onClick={() => {
                resetEvidence(); setRepository(github); setBaseline("f40d838429f0c3ef963bb1561024b630f5f24804");
                setIssueMode("github"); setIssueUrl(github + "/issues/1681");
              }}>Use Datasette example</button>
              {config.rich_available && <button className="button" type="button" disabled={busy} onClick={() => {
                resetEvidence(); setRepository(richGithub); setBaseline(richBaseline);
                setIssueMode("github"); setIssueUrl(richGithub + "/issues/4260");
              }}>Use Rich #4260</button>}
            </div>
          </form>
          <p role="status" className={styles.status}>{notice}</p>
          {error && <p role="alert" className="failure">{error}</p>}
        </section>
        {approval && <section className="panel">
          <h2 ref={fixHeading} tabIndex={-1}>Fix source</h2>
          <form onSubmit={stage}>
            <label className="field" htmlFor="self-host-source">Who supplies the fix?</label>
            <select id="self-host-source" value={source} disabled={busy} onChange={(event) => {
              setSource(event.target.value as Source); setReview(null); setResult(null);
            }}>
              <option value="github_branch">Developer · GitHub branch</option>
              <option value="local_snapshot" disabled={!approval.sources.developer.kinds.includes("local_snapshot")}>Developer · Local folder</option>
            </select>
            {source === "github_branch" && <><label className="field" htmlFor="self-host-branch">Patched GitHub branch</label>
              <input id="self-host-branch" className={styles.urlInput} value={branch} required maxLength={128} disabled={busy}
                onChange={(event) => { setBranch(event.target.value); setReview(null); setResult(null); }} /></>}
            {source === "local_snapshot" && <><label className="field" htmlFor="self-host-folder">Patched folder on this runner</label>
              <select id="self-host-folder" value={snapshot} disabled={busy} onChange={(event) => { setSnapshot(event.target.value); setReview(null); setResult(null); }}>
                {config.local_snapshots.map(({id}) => <option value={id} key={id}>{id}</option>)}
              </select></>}
            <div className="actions"><button className="button primary" disabled={busy || !approval.sources.developer.available}>Review developer candidate</button></div>
            {!approval.sources.developer.available && <p className="panel-description">{approval.sources.developer.reason}</p>}

          </form>
        </section>}
      </div>
      <section className={`panel ${styles.evidence}`}>
        <h2 ref={planHeading} tabIndex={-1}>Reproduction plan</h2>
        {!preview && !savedReview && <p className="panel-description">Select the original commit and a bug to start.</p>}
        {savedReview && <SelfHostRichReceipt run={savedReview} />}
        {preview && <>
          <h3>{preview.bug.url ? <a href={preview.bug.url} target="_blank" rel="noreferrer">{preview.bug.title}</a> : preview.bug.title}</h3>
          <p className="panel-description">Original <code>{preview.baseline.commit}</code></p>
          {preview.bug.description && <details><summary>Bug description</summary><p className={styles.issueText}>{preview.bug.description}</p></details>}
          {preview.plan ? <>
            {preview.plan.runtime_comparison?.kind === "canonical-upstream-tree-equivalent" && <p className="panel-description">
              Both private Git trees match the reviewed Datasette snapshots. The worker tests the equivalent source already staged locally.
            </p>}
            {preview.plan_assistance && <p className="panel-description">Suggested by {preview.plan_assistance.provider === "codex" ? "Codex" : "OpenAI"}. Review the steps before approving.</p>}
            <ol>{preview.plan.steps.map((step) => <li key={step}>{step}</li>)}</ol>
            <ComparisonTable baseline={preview.plan.expectations.baseline} reference={preview.plan.expectations.fixed} control={preview.plan.expectations.control} />
            <div className="actions"><button className="button" type="button" onClick={approve} disabled={busy || Boolean(approval)}>
              {approval ? "Reproduction plan approved" : "Approve reproduction plan"}</button></div>
          </> : preview.status === "RICH_READY" && preview.draft_id && preview.draft_sha256
            ? <RichBugFlow key={preview.draft_id} config={config} draftId={preview.draft_id} draftSha={preview.draft_sha256}
                act={act} busy={busy} />
            : <>
            <p className="panel-description">{preview.reason}</p>
            {preview.draft_id && <details>
              <summary>Ask a model to match a recipe</summary>
              <label className="field" htmlFor="self-host-draft-model">Model connection for this draft</label>
              <select id="self-host-draft-model" value={draftProvider} disabled={busy} onChange={(event) => {
                setDraftProvider(event.target.value as DraftProvider); setDraftConsent(false);
              }}>
                <option value="codex">Use my Codex subscription</option><option value="openai">Bring an OpenAI API key</option>
              </select>
              {config.draft_models[draftProvider] ? <label className="field">
                <input type="checkbox" checked={draftConsent} disabled={busy} onChange={(event) => setDraftConsent(event.target.checked)} />
                {" "}Send this report title and description to the selected model provider.
              </label> : <p className="panel-description">{draftProvider === "codex"
                ? "Sign into Codex CLI on the runner and configure PATCHTRIAL_CODEX_HOME."
                : "Set PATCHTRIAL_OPENAI_API_KEY and PATCHTRIAL_OPENAI_MODEL on the runner."}</p>}
              <div className="actions"><button className="button" type="button" onClick={suggestPlan}
                disabled={busy || !draftConsent || !config.draft_models[draftProvider]}>Suggest a reproduction plan</button></div>
            </details>}
            {reproduction && preview.status === "NEEDS_RECIPE" && issueMode === "github" &&
              preview.repository?.private === false && preview.bug.kind === "github_issue" && preview.bug.url &&
              <RepoReproduction
                key={JSON.stringify([preview.repository.id, preview.repository.url, preview.bug.github_id, preview.bug.url,
                  preview.baseline.commit, preview.draft_id, preview.draft_sha256])}
                config={reproduction} repositoryUrl={preview.repository.url} issueUrl={preview.bug.url}
                baselineCommit={preview.baseline.commit} busy={busy} />}
          </>}
        </>}
        {review && <section className={styles.receipt}>
          <h3>Candidate review</h3>
          <p className="panel-description">{review.reason}</p>
          <dl className="observations"><div><dt>Commit</dt><dd><code>{review.candidate.commit}</code></dd></div>
            <div><dt>Source tree</dt><dd><code>{review.candidate.tree}</code></dd></div></dl>
          {review.status === "READY_FOR_VERIFICATION" && <div className="actions"><button className="button primary" type="button" onClick={replay}
            disabled={busy || Boolean(result)}>Approve candidate and run test</button></div>}
        </section>}
        {result && <section className={styles.receipt}>
          <h3 ref={receiptHeading} tabIndex={-1}>Replay receipt <span className="badge" data-tone={result.status}>{result.status}</span></h3>
          {result.status === "VERIFIED" ? <p className="panel-description">The candidate restored the expected results.</p>
            : result.reason && <p className="panel-description">{result.reason}</p>}
          {result.observed && <ComparisonTable {...result.observed} />}
          {result.mcp_calls !== null && <p className="muted">{result.mcp_calls} recorded Synapse calls</p>}
          <div className="actions"><DownloadLink className="button" href={`${endpoint}/receipts/${encodeURIComponent(result.receipt_id)}`} filename={`patchtrial-${result.receipt_id}.json`}>Download JSON receipt</DownloadLink></div>
          <details><summary>Receipt checksum</summary><code>{result.receipt_sha256}</code></details>
        </section>}
      </section>
    </div>
  </div>;
}

function SelfHostRichReceipt({ run }: { run: RichDownload }) {
  const id = run.receipt.receipt_id;
  return <RichReceiptView key={id} run={run} downloadUrl={`${endpoint}/receipts/${id}`} savedUrl={`?bugReceipt=${id}`} />;
}

function RichBugFlow({ config, draftId, draftSha, act, busy }: {
  config: Config; draftId: string; draftSha: string; busy: boolean;
  act: (notice: string, work: () => Promise<void>) => Promise<void>;
}) {
  const model = config.draft_models.codex ? "codex" : config.draft_models.openai ? "openai" : null;
  const [planning, setPlanning] = useState<DraftProvider | "reviewed">(model ?? "reviewed");
  const [planningConsent, setPlanningConsent] = useState(false);
  const [plan, setPlan] = useState<RichPlan | null>(null);
  const [source, setSource] = useState<Source | "nova">(model ? "nova" : "github_branch");
  const [provider, setProvider] = useState<DraftProvider>(model ?? "codex");
  const [consent, setConsent] = useState(false);
  const [retries, setRetries] = useState(2);
  const [branch, setBranch] = useState("");
  const folders = config.local_folders ?? [];
  const [folder, setFolder] = useState(folders[0] ?? "");
  const [run, setRun] = useState<RichDownload | null>(null);

  function verifyPlan(event: FormEvent) {
    event.preventDefault();
    const provider = planning === "reviewed" ? null : planning;
    void act("Synapse is replaying Rich #4260 on the original commit…", async () => {
      setPlan(await api<RichPlan>("/rich/plan", { draft_id: draftId, draft_sha256: draftSha,
        provider, consent: provider !== null && planningConsent }));
    });
  }

  function verifyPatch(event: FormEvent) {
    event.preventDefault();
    if (!plan) return;
    const candidate = source === "nova" ? { source, provider, consent, max_retries: retries } :
      { source: "developer", developer: source === "github_branch" ? { kind: source, branch: branch.trim() }
        : { kind: source, snapshot_id: folder } };
    setRun(null);
    void act(source === "nova" ? "Nova is proposing a fix and Synapse is checking it…"
      : "Synapse is checking the selected developer fix…", async () => {
      setRun(await api<RichDownload>("/rich/run", { plan_id: plan.plan_id, plan_sha256: plan.plan_sha256, candidate }));
    });
  }

  return <>
    {!plan ? <form className={styles.receipt} onSubmit={verifyPlan}>
      <h3>Test the original commit</h3>
      <label className="field" htmlFor="self-host-rich-planning">Test plan</label>
      <select id="self-host-rich-planning" value={planning} disabled={busy} onChange={(event) => {
        setPlanning(event.target.value as typeof planning); setPlanningConsent(false);
      }}>
        <option value="reviewed">Use the reviewed issue reproduction</option>
        <option value="codex" disabled={!config.draft_models.codex}>Draft with my Codex subscription</option>
        <option value="openai" disabled={!config.draft_models.openai}>Draft with my OpenAI API key</option>
      </select>
      {planning !== "reviewed" && <label className="field"><input type="checkbox" checked={planningConsent} disabled={busy}
        onChange={(event) => setPlanningConsent(event.target.checked)} />{" "}Send the public reproduction and reviewed repository context to the model.</label>}
      <div className="actions"><button className="button primary" disabled={busy || (planning !== "reviewed" && !planningConsent)}>Verify original reproduction</button></div>
    </form> : <section className={styles.receipt} aria-label="Locked reproduction">
      <div className="panel-head"><h3>Verified reproduction</h3><span className="badge" data-tone="VERIFIED">LOCKED</span></div>
      <p className="panel-description">Synapse reproduced the original crash. The same {plan.baseline.checks} checks across {countRichCases(plan.cases)} scenarios will run on the patch.</p>
      <RichScenarioList cases={plan.cases} />
      <form onSubmit={verifyPatch}>
        <fieldset disabled={busy} className={styles.sources}>
          <legend className="field">Approve the locked plan and choose a fix</legend>
          <label className="field" htmlFor="self-host-rich-source">Who supplies the fix?</label>
          <select id="self-host-rich-source" value={source} onChange={(event) => {
            setSource(event.target.value as typeof source); setConsent(false);
          }}>
            <option value="nova" disabled={!model}>Nova</option>
            <option value="github_branch">Developer · GitHub branch</option>
            <option value="local_snapshot" disabled={!folders.length}>Developer · Local folder</option>
          </select>
          {source === "nova" && <>
            <label className="field" htmlFor="self-host-rich-provider">Nova model connection</label>
            <select id="self-host-rich-provider" value={provider} onChange={(event) => {
              setProvider(event.target.value as DraftProvider); setConsent(false);
            }}>
              <option value="codex" disabled={!config.draft_models.codex}>Use my Codex subscription</option>
              <option value="openai" disabled={!config.draft_models.openai}>Use my OpenAI API key</option>
            </select>
            <label className="field" htmlFor="self-host-rich-retries">Max retries</label>
            <select id="self-host-rich-retries" value={retries} onChange={(event) => setRetries(Number(event.target.value))}>
              {Array.from({ length: (config.max_retries ?? 0) + 1 }, (_, index) => <option key={index}>{index}</option>)}
            </select>
            <label className="field"><input type="checkbox" checked={consent}
              onChange={(event) => setConsent(event.target.checked)} />{" "}Send reviewed public source and locked test observations to the model.</label>
          </>}
          {source === "github_branch" && <>
            <label className="field" htmlFor="self-host-rich-branch">Patched GitHub branch</label>
            <input id="self-host-rich-branch" className={styles.urlInput} value={branch} required maxLength={120}
              onChange={(event) => setBranch(event.target.value)} />
            <p className="panel-description">Stage the branch in the enrolled local Git checkout before running.</p>
          </>}
          {source === "local_snapshot" && <>
            <label className="field" htmlFor="self-host-rich-folder">Patched folder on this runner</label>
            <select id="self-host-rich-folder" value={folder} onChange={(event) => setFolder(event.target.value)}>
              {folders.map((name) => <option key={name}>{name}</option>)}
            </select>
          </>}
          <div className="actions"><button className="button primary"
            disabled={busy || (source === "nova" ? !consent || !config.draft_models[provider] :
              source === "github_branch" ? !branch.trim() : !folder)}>
            {source === "nova" ? "Approve plan and run Nova" : "Approve plan and test developer patch"}
          </button></div>
        </fieldset>
      </form>
    </section>}
    {run && <SelfHostRichReceipt run={run} />}
  </>;
}
