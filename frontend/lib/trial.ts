import { browserFetch } from "./browser-session";

export type Incident = {
  id: string;
  title: string;
  summary: string;
  activation_id: string;
  customer_id: string;
};

export type CaseCatalog = { cases: Incident[]; mode: string; alert_example: Record<string, unknown> };
export type ExpectedState = {
  activation_id: string;
  customer_id: string;
  workspace_count: number;
  workspace_status: string;
};
export type Proposal = {
  proposal_id: string;
  proposal_sha256: string;
  mode: string;
  case: Incident;
  expected: ExpectedState;
  alert: { title: string; source: string; lines: string[] };
  explanation: string;
};
export type Approval = { approval_id: string; status: "APPROVED" };
export type State = { workspace_count: number; active_count: number; correct_owner_count: number };
export type ToolCall = { tool: string; method: string; path: string; status: number };
export type BuildRun = {
  build: "original" | "fake" | "corrected";
  verdict: "REPRODUCED" | "NOT_REPRODUCED" | "REJECTED" | "PASSED" | "HOLD";
  http_statuses: number[];
  state: State;
  states_after_each_attempt: State[];
  control_passed: boolean;
  reason: string;
  tool_calls: ToolCall[];
  build_sha256: string;
  seed_sha256: string;
};
export type RecoveryJob = {
  job_id: string;
  decision: "LEAVE_ALONE" | "CANDIDATE_FOR_RETRY" | "NEEDS_REVIEW";
  reason: string;
};
export type Trial = {
  run_id: string;
  case_id: string;
  approval_sha256: string;
  mode: string;
  status: "VERIFIED" | "HOLD";
  runs: BuildRun[];
  triage: RecoveryJob[];
  notes: string[];
};

type Endpoint = "cases" | "proposals" | "alert-proposals" | "approvals" | "trials" | "reset";

export async function fetchApi<T>(endpoint: Endpoint, payload?: Record<string, string> | string, signal?: AbortSignal): Promise<T> {
  const body = typeof payload === "string" ? payload : JSON.stringify(payload);
  const response = await browserFetch(`/api/${endpoint}`, {
    method: body === undefined ? "GET" : "POST",
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body,
    cache: "no-store",
    signal,
  });
  const data: unknown = await response.json().catch(() => null);
  if (response.ok && data !== null) return data as T;
  const detail = data !== null && typeof data === "object" && "detail" in data ? data.detail : null;
  throw new Error(typeof detail === "string" ? detail : `Local API returned HTTP ${response.status}.`);
}

export function plannerLabel(mode: string) {
  if (mode.startsWith("GUIDED")) return "Guided · no model";
  if (mode.startsWith("LOCAL MODEL")) return "Local model";
  return "Connecting";
}
