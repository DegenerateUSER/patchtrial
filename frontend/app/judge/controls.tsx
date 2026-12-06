"use client";

import { useRef, useState, useSyncExternalStore, type ReactNode } from "react";

const changeEvent = "patchtrial:judge-control";
const initial = () => false;
function isNoOp() { return new URLSearchParams(window.location.search).get("kanboard") === "noop"; }
function subscribe(onChange: () => void) {
  window.addEventListener("popstate", onChange);
  window.addEventListener(changeEvent, onChange);
  return () => {
    window.removeEventListener("popstate", onChange);
    window.removeEventListener(changeEvent, onChange);
  };
}
function selectControl(noOp: boolean) {
  const url = new URL(window.location.href);
  if (noOp) url.searchParams.set("kanboard", "noop");
  else url.searchParams.delete("kanboard");
  window.history.replaceState(window.history.state, "", url);
  window.dispatchEvent(new Event(changeEvent));
}

export function KanboardControl({ fixed, noOp }: { fixed: ReactNode; noOp: ReactNode }) {
  const showingControl = useSyncExternalStore(subscribe, isNoOp, initial);
  return <>
    <fieldset className="walk-switch" aria-describedby="kanboard-control-scope">
      <legend>Compare saved examples</legend>
      <label><input type="radio" name="kanboard-example" checked={!showingControl}
        onChange={() => selectControl(false)} /> Known fix</label>
      <label><input type="radio" name="kanboard-example" checked={showingControl}
        onChange={() => selectControl(true)} /> No-op control</label>
    </fieldset>
    <p id="kanboard-control-scope" className="walk-hint">Both examples report a successful tool call. Switch the saved evidence, not the worker.</p>
    <p role="status" className="walk-sr-only">{showingControl ? "No-op control: HOLD, zero hours saved." : "Known fix: VERIFIED, five hours saved."}</p>
    <div id="kanboard-example-proof">{showingControl ? noOp : fixed}</div>
  </>;
}

export function CopyBox({ label, value, multiline = false }: { label: string; value: string; multiline?: boolean }) {
  const field = useRef<HTMLTextAreaElement>(null);
  const [message, setMessage] = useState("");
  async function copy() {
    try {
      await navigator.clipboard.writeText(value);
      setMessage("Copied.");
    } catch {
      field.current?.focus();
      field.current?.select();
      setMessage("Selected. Use your device’s Copy command.");
    }
  }
  return <div className="walk-copy">
    <label>{label}<textarea ref={field} value={value} readOnly spellCheck={false} rows={multiline ? 7 : 3} /></label>
    <div><button className="button" type="button" onClick={copy}>Copy {multiline ? "PR summary" : "verify command"}</button>
      <span role="status">{message}</span></div>
  </div>;
}
