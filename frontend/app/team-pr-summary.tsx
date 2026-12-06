"use client";

import { useEffect, useId, useRef, useState } from "react";
import { browserFetch } from "../lib/browser-session";
import { copyPrMarkdown, loadPrSummary, type PrSummaryLoad } from "../lib/team-pr-summary";

type State = PrSummaryLoad | { kind: "closed" | "loading" };
const copyMessages = {
  idle: "",
  copying: "Copying…",
  copied: "PR Markdown copied.",
  manual: "Clipboard unavailable. Copy the selected Markdown manually (Ctrl+C or Command+C).",
};

export function TeamPrSummary({ runId }: { runId: string }) {
  const panelId = useId();
  const markdownId = `${panelId}-markdown`;
  const [state, setState] = useState<State>({ kind: "closed" });
  const [copyStatus, setCopyStatus] = useState<keyof typeof copyMessages>("idle");
  const request = useRef<AbortController | null>(null);
  const field = useRef<HTMLTextAreaElement>(null);
  useEffect(() => () => request.current?.abort(), []);

  async function openSummary() {
    request.current?.abort();
    const next = new AbortController();
    request.current = next;
    setState({ kind: "loading" });
    setCopyStatus("idle");
    const result = await loadPrSummary(runId, next.signal, browserFetch);
    if (result && !next.signal.aborted) setState(result);
  }

  const open = state.kind !== "closed";
  function toggleSummary() {
    if (!open) {
      void openSummary();
    } else {
      request.current?.abort();
      request.current = null;
      setState({ kind: "closed" });
      setCopyStatus("idle");
    }
  }

  async function copy() {
    const textbox = field.current;
    const signal = request.current?.signal;
    if (!textbox || !signal || signal.aborted || copyStatus === "copying") return;
    setCopyStatus("copying");
    const result = await copyPrMarkdown(textbox, (markdown) => navigator.clipboard.writeText(markdown), signal);
    if (result && !signal.aborted) setCopyStatus(result);
  }

  return <>
    <button type="button" className="button" aria-expanded={open} aria-controls={panelId} onClick={toggleSummary}>PR summary</button>
    <div id={panelId} hidden={!open} style={{ flexBasis: "100%", minWidth: 0 }}>
      {state.kind === "loading" && <p role="status" className="status-line">Loading PR summary…</p>}
      {state.kind === "insufficient" && <p role="status" className="status-line">The saved receipt has insufficient offline evidence for a PR summary.</p>}
      {state.kind === "error" && <div className="actions judge-actions">
        <p role="alert" className="status-line">Could not load the PR summary.</p>
        <button type="button" className="button" onClick={openSummary}>Retry PR summary</button>
      </div>}
      {state.kind === "ready" && <>
        <label className="field" htmlFor={markdownId}>PR Markdown</label>
        <textarea id={markdownId} ref={field} value={state.markdown} readOnly spellCheck={false} rows={10}
          style={{ display: "block", width: "100%", resize: "vertical", fontFamily: "var(--mono)" }} />
        <div className="actions judge-actions">
          <button type="button" className="button" aria-disabled={copyStatus === "copying"} onClick={copy}>Copy PR Markdown</button>
          <p role="status" className="status-line">{copyMessages[copyStatus]}</p>
        </div>
      </>}
    </div>
  </>;
}
