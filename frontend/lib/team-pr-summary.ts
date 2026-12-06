function record(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
}

function isRunId(value: unknown): value is string {
  return typeof value === "string" && value.length === 32 && !/[^a-f0-9]/.test(value);
}

// A visibility gate only: the server checks the saved receipt and owns the Markdown.
export function prSummarySource(input: unknown) {
  const receipt = record(input);
  const { run_id: runId, status } = receipt;
  const caseId = record(receipt.case).id;
  if (receipt.schema !== "patchtrial-team-run/v1" || receipt.scope !== "team-curated-functional" ||
      record(receipt.presentation).kind === "recorded-redacted-projection" ||
      (caseId !== "datasette-1681" && caseId !== "kanboard-5376") || !isRunId(runId) ||
      (status !== "VERIFIED" && status !== "HOLD") || typeof receipt.finished_at !== "string" || !receipt.finished_at) return null;

  const result = record(receipt.result);
  const evidence = record(result.evidence);
  const comparison = record(evidence.comparison);
  if (result.run_id !== runId || result.status !== status ||
      evidence.schema !== "patchtrial-team-verification-evidence/v1" || evidence.case_id !== caseId ||
      comparison.schema !== "patchtrial-functional-comparison/v1" || comparison.case_id !== caseId ||
      (caseId === "kanboard-5376" && evidence.synapse_type_binding !== "strict-mcp-adapter/v1")) return null;

  const captures = record(evidence.captures);
  for (const role of ["baseline", "reference"]) {
    const { calls } = record(captures[role]);
    if (!Array.isArray(calls) || !calls.length) return null;
  }
  return { caseId, runId };
}

export type PrSummaryLoad = { kind: "ready"; markdown: string } | { kind: "error" | "insufficient" };

export async function loadPrSummary(runId: string, signal: AbortSignal,
  fetcher: (path: string, init: RequestInit) => Promise<Response> = fetch): Promise<PrSummaryLoad | null> {
  if (signal.aborted) return null;
  let result: PrSummaryLoad = { kind: "error" };
  if (!isRunId(runId)) return result;
  try {
    const response = await fetcher(`/api/team/runs/${runId}/pr-summary`, {
      method: "GET", credentials: "same-origin", mode: "same-origin", redirect: "error", cache: "no-store", signal,
    });
    if (signal.aborted) return null;
    if (response.status === 409) result = { kind: "insufficient" };
    else if (response.ok) {
      const { markdown } = record(await response.json());
      if (typeof markdown === "string" && markdown.trim()) result = { kind: "ready", markdown };
    }
  } catch {
    // Do not expose network errors or server error bodies in this public-facing text.
  }
  return signal.aborted ? null : result;
}

export async function copyPrMarkdown(
  field: Pick<HTMLTextAreaElement, "value" | "focus" | "select">,
  writeText: (markdown: string) => Promise<void>,
  signal: AbortSignal,
): Promise<"copied" | "manual" | null> {
  if (signal.aborted) return null;
  try {
    await writeText(field.value);
  } catch {
    if (signal.aborted) return null;
    field.focus();
    field.select();
    return "manual";
  }
  return signal.aborted ? null : "copied";
}
