"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import { checkBrowserSession, endBrowserSession, sessionExpired } from "../lib/browser-session";
import { fetchApi, plannerLabel, type Approval, type CaseCatalog, type Proposal, type Trial } from "../lib/trial";
import { receiptLocation, type ReceiptLocation } from "../lib/team-receipt";
import { IssueConnect, useIssueConnect } from "./issue-connect";
import { SelfHost, useSelfHost } from "./self-host";
import { PatchLab, usePatchLabAvailability } from "./patch-lab";
import { TrialEvidence } from "./trial-evidence";
import { getTeam, SavedTeamReceipt, TeamWorkspace, type Team } from "./team-workspace";
import { SignIn } from "./sign-in";

const ready = "Choose a synthetic incident to start.";

function Wordmark() {
  return <div className="wordmark">
    <svg viewBox="0 0 36 36" width="36" height="36" aria-hidden="true">
      <rect width="36" height="36" rx="9" fill="currentColor" />
      <path d="M7 19h7l2.5-9 4 15 2.5-6H29" fill="none" stroke="#192214" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
    <span>PatchTrial<small>Incident verification</small></span>
  </div>;
}

export default function ConsolePage() {
  const [session, setSession] = useState<"checking" | "sign-in" | "private" | "demo" | "unavailable">("checking");
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    const requireSignIn = () => setSession("sign-in");
    window.addEventListener(sessionExpired, requireSignIn);
    checkBrowserSession(controller.signal).then(({ required, signedIn }) => {
      if (!controller.signal.aborted) setSession(required ? signedIn ? "private" : "sign-in" : "demo");
    }).catch(() => {
      if (!controller.signal.aborted) setSession("unavailable");
    });
    return () => {
      controller.abort();
      window.removeEventListener(sessionExpired, requireSignIn);
    };
  }, [attempt]);

  if (session === "sign-in") return <SignIn brand={<Wordmark />} onSuccess={() => setSession("private")} />;
  if (session === "checking" || session === "unavailable") return <main className="console">
    <header className="topbar"><Wordmark /></header>
    {session === "checking" ? <p className="status-line" role="status">Opening PatchTrial…</p>
      : <div className="failure" role="alert">
        <p>Could not check your sign-in.</p>
        <button className="button" type="button" onClick={() => { setSession("checking"); setAttempt(attempt + 1); }}>Retry</button>
      </div>}
  </main>;
  return <ConsoleWorkspace sessionControl={session === "private" ? <SignOut onSuccess={() => setSession("sign-in")} /> : null} />;
}

function SignOut({ onSuccess }: { onSuccess: () => void }) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState(false);
  async function signOut() {
    setPending(true);
    setError(false);
    try {
      await endBrowserSession();
      onSuccess();
    } catch {
      setError(true);
    } finally {
      setPending(false);
    }
  }
  return <>
    <button className="button small" type="button" onClick={signOut} disabled={pending}>{pending ? "Signing out…" : "Sign out"}</button>
    {error && <span className="failure" role="alert">Could not sign out. Try again.</span>}
  </>;
}

function ConsoleWorkspace({ sessionControl }: { sessionControl: ReactNode }) {
  const [team, setTeam] = useState<Team | null>(null);
  const [demo, setDemo] = useState(false);
  const [route, setRoute] = useState<ReceiptLocation | null>(null);
  useEffect(() => {
    const current = receiptLocation(window.location.search);
    setRoute(current);
    if (current.kind !== "workspace") return;
    const abort = new AbortController();
    getTeam(abort.signal).then(setTeam).catch(() => { /* The fixture console also works without team setup. */ });
    return () => abort.abort();
  }, []);
  if (!route) return <main className="console" aria-busy="true"><header className="topbar"><Wordmark /></header></main>;
  if (route.kind !== "workspace") return <SavedTeamReceipt id={route.kind === "receipt" ? route.id : null}
    brand={<Wordmark />} sessionControl={sessionControl} />;
  if (team && !demo) return <TeamWorkspace initial={team} brand={<Wordmark />} openDemo={() => setDemo(true)} sessionControl={sessionControl} />;
  return <DemoConsole openTeam={team ? () => setDemo(false) : undefined} sessionControl={sessionControl} />;
}

function DemoConsole({ openTeam, sessionControl }: { openTeam?: () => void; sessionControl: ReactNode }) {
  const patchLab = usePatchLabAvailability();
  const issueConnect = useIssueConnect();
  const selfHost = useSelfHost();
  const [selfHostOpen, setSelfHostOpen] = useState(false);
  const [issueOpen, setIssueOpen] = useState(false);
  const [labOpen, setLabOpen] = useState(false);
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    if (patchLab && (params.has("richReceipt") || params.has("richPlan"))) setLabOpen(true);
    if (selfHost && params.has("bugReceipt")) setSelfHostOpen(true);
  }, [patchLab, selfHost]);
  const [catalog, setCatalog] = useState<CaseCatalog | null>(null);
  const [caseId, setCaseId] = useState("");
  const [alertDraft, setAlertDraft] = useState("");
  const [proposal, setProposal] = useState<Proposal | null>(null);
  const [approval, setApproval] = useState<Approval | null>(null);
  const [trial, setTrial] = useState<Trial | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("Reading the local case catalog…");
  const [error, setError] = useState<string | null>(null);
  const [loadAttempt, setLoadAttempt] = useState(0);
  const locked = useRef(false);

  useEffect(() => {
    const abort = new AbortController();
    fetchApi<CaseCatalog>("cases", undefined, abort.signal).then((data) => {
      if (abort.signal.aborted) return;
      setCatalog(data);
      setCaseId(data.cases[0]?.id ?? "");
      setNotice(data.cases.length ? ready : "No supported incident fixtures were found.");
    }).catch((failure: unknown) => {
      if (!abort.signal.aborted) {
        setError(failure instanceof Error ? failure.message : "Local API did not respond.");
        setNotice("Could not load incidents.");
      }
    });
    return () => abort.abort();
  }, [loadAttempt]);

  const selected = catalog?.cases.find((record) => record.id === caseId);
  const mode = trial?.mode ?? proposal?.mode ?? catalog?.mode ?? "";

  function clearReview() {
    setProposal(null);
    setApproval(null);
    setTrial(null);
  }

  function updateAlertDraft(draft: string) {
    setAlertDraft(draft);
    clearReview();
    setError(null);
    setNotice(draft.trim() ? "Review the pasted alert before approving." : ready);
  }

  async function perform(start: string, apply: () => Promise<string>) {
    if (locked.current) return;
    locked.current = true;
    setBusy(true);
    setError(null);
    setNotice(start);
    try {
      setNotice(await apply());
    } catch (failure: unknown) {
      setError(failure instanceof Error ? failure.message : "Unexpected local error.");
      setNotice("Action stopped. Review the error and try again.");
    } finally {
      locked.current = false;
      setBusy(false);
    }
  }

  function requestProposal() {
    if (!selected) return;
    void perform("Preparing the replay…", async () => {
      clearReview();
      const next = await fetchApi<Proposal>("proposals", { case_id: selected.id });
      setProposal(next);
      return "Review the expected outcome before approving the test.";
    });
  }

  function importAlert() {
    if (!alertDraft.trim()) return;
    void perform("Checking the pasted alert against the demo fixtures…", async () => {
      clearReview();
      const next = await fetchApi<Proposal>("alert-proposals", alertDraft);
      setCaseId(next.case.id);
      setAlertDraft("");
      setProposal(next);
      return "Demo alert matched. Verify its references and expected outcome before approving.";
    });
  }

  function lockApproval() {
    if (!proposal || approval) return;
    void perform("Locking the reviewed expectation…", async () => {
      const token = await fetchApi<Approval>("approvals", {
        proposal_id: proposal.proposal_id,
        proposal_sha256: proposal.proposal_sha256,
      });
      setApproval(token);
      return "Expectation locked. The local synthetic trial can run.";
    });
  }

  function runTrial() {
    if (!approval) return;
    void perform("Replaying the case on disposable app copies through Synapse…", async () => {
      setTrial(null);
      setApproval(null);
      const result = await fetchApi<Trial>("trials", { approval_id: approval.approval_id });
      setTrial(result);
      return result.status === "VERIFIED" ? "Trial finished. Read the persisted-state evidence." : "Trial on hold. No candidate was verified.";
    });
  }

  function reset() {
    void perform("Resetting the console…", async () => {
      await fetchApi<{ status: "RESET" }>("reset", {});
      clearReview();
      setAlertDraft("");
      return "Console reset. The previous approval is invalid.";
    });
  }

  return (
    <main className="console">
      <header className="topbar">
        <Wordmark />
        <div className="topbar-end">
          {openTeam && <button className="button small" type="button" onClick={openTeam}>Team inbox</button>}
          {selfHost && <button className="button small" type="button" aria-controls="self-host-review" aria-expanded={selfHostOpen}
            onClick={() => { setLabOpen(false); setIssueOpen(false); setSelfHostOpen(!selfHostOpen); }}>{selfHostOpen ? "Back to guided demo" : "Review a bug"}</button>}
          {issueConnect && <button className="button small" type="button" aria-controls="issue-connect" aria-expanded={issueOpen}
            onClick={() => { setSelfHostOpen(false); setLabOpen(false); setIssueOpen(!issueOpen); }}>{issueOpen ? "Back to guided demo" : "Connect a GitHub issue"}</button>}
          {patchLab && <button className="button small" type="button" aria-controls="workspace-patch-lab" aria-expanded={labOpen}
            onClick={() => { setSelfHostOpen(false); setIssueOpen(false); setLabOpen(!labOpen); }}>{labOpen ? "Back to guided demo" : "Workspace Patch Lab"}</button>}
          {!labOpen && !issueOpen && !selfHostOpen && <>
            <span id="mode" className="mode" title={mode}><i aria-hidden="true" />{plannerLabel(mode)}</span>
            <button id="reset" className="button small" type="button" disabled={!catalog || busy} onClick={reset}>Reset console</button>
          </>}
          {sessionControl}
        </div>
      </header>
      {selfHost && <SelfHost config={selfHost} hidden={!selfHostOpen} />}
      {patchLab && <PatchLab config={patchLab} hidden={!labOpen} />}
      {issueConnect && <IssueConnect hidden={!issueOpen}
        openNova={patchLab ? () => { setIssueOpen(false); setLabOpen(true); } : null} />}
      <div hidden={labOpen || issueOpen || selfHostOpen}>
      <div className="intro">
        <p className="eyebrow">Operator console <span aria-hidden="true">/</span> Local sandbox</p>
        <h1>Incident replay</h1>
        <p>Verify what the app saved, not just what it returned.</p>
      </div>
      <div className="workspace">
        <div className="controls">
          <section className="panel" aria-labelledby="incident-heading">
            <p className="eyebrow">01 / Source</p><h2 id="incident-heading">Choose an incident</h2>
            <label className="field" htmlFor="case-select">Synthetic incident</label>
            <select id="case-select" value={caseId} disabled={!catalog || busy || catalog.cases.length === 0} onChange={(event) => {
              setCaseId(event.currentTarget.value);
              clearReview();
              setError(null);
              setNotice(ready);
            }}>
              {!selected && <option value="">No incident selected</option>}
              {catalog?.cases.map((record) => <option key={record.id} value={record.id}>{record.title}</option>)}
            </select>
            {selected && <p className="panel-description">{selected.summary}</p>}
            <button id="propose" className="button" type="button" disabled={!selected || busy} onClick={requestProposal}>Propose replay</button>
            <details id="alert-importer" className="alert-importer">
              <summary>Import a demo alert</summary>
              <p className="muted" id="alert-import-help">Paste one firing demo notification. Do not paste production data. Messages and links are ignored.</p>
              <form onSubmit={(event) => { event.preventDefault(); importAlert(); }}>
                <label className="field" htmlFor="alert-json">Grafana-format JSON</label>
                <textarea id="alert-json" aria-describedby="alert-import-help" maxLength={16_384} rows={7} spellCheck={false}
                  value={alertDraft} disabled={!catalog || busy} onChange={(event) => updateAlertDraft(event.currentTarget.value)} />
                <div className="actions">
                  <button className="button" type="button" disabled={!catalog || busy} onClick={() => {
                    if (catalog) updateAlertDraft(JSON.stringify(catalog.alert_example, null, 2));
                  }}>Use demo alert</button>
                  <button id="import-alert" className="button" type="submit" disabled={!catalog || busy || !alertDraft.trim()}>Review pasted alert</button>
                </div>
              </form>
            </details>
          </section>
          <section className="panel" aria-labelledby="approval-heading">
            <div className="panel-head"><div><p className="eyebrow">02 / Approval</p><h2 id="approval-heading">Lock the outcome</h2></div>
              {approval && <span className="badge" data-tone="VERIFIED">LOCKED</span>}
            </div>
            {!proposal ? <p className="panel-description">The expected outcome appears here before any candidate runs.</p> : <>
              <p className="alert-title">{proposal.alert.title}</p>
              <p id="alert-source" className="muted">{proposal.alert.source}</p>
              <ul className="alert-lines">{proposal.alert.lines.map((line, index) => <li key={index}>{line}</li>)}</ul>
              <p className="panel-description">
                {proposal.mode.startsWith("LOCAL MODEL") && "Local model (demo fixture only): "}{proposal.explanation}
              </p>
              <div className="expectation">
                <strong>After each attempt</strong>
                <p>Exactly {proposal.expected.workspace_count} {proposal.expected.workspace_status} workspace for <code>{proposal.expected.customer_id}</code>.</p>
              </div>
              <details><summary>Reviewed proposal digest</summary><code>{proposal.proposal_sha256}</code></details>
            </>}
            <div className="actions">
              <button id="approve" className="button" type="button" disabled={!proposal || !!approval || busy} onClick={lockApproval}>Approve test</button>
              <button id="run-trial" className="button primary" type="button" disabled={!approval || busy} onClick={runTrial}>Run trial <span aria-hidden="true">→</span></button>
            </div>
            <p className="muted">This approves the test, not a merge or deployment.</p>
          </section>
          <p id="status" className="status-line" role="status">{notice}</p>
          {error && <div className="failure" role="alert"><p>{error}</p>{!catalog && <button className="button small" type="button" onClick={() => {
            setError(null);
            setNotice("Reading the local case catalog…");
            setLoadAttempt((number) => number + 1);
          }}>Reload incidents</button>}</div>}
        </div>
        <TrialEvidence result={trial} />
      </div>
      <footer>Synapse-generated MCP tools · Independent SQLite verification · No production writes</footer>
      </div>
    </main>
  );
}
