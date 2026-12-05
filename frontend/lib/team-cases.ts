export type TeamWorker = { status: "READY" | "UNAVAILABLE"; reason?: string | null };

const labels = {
  "datasette-1681": "Datasette #1681 · Decimal filters",
  "kanboard-5376": "Kanboard #5376 · Saved estimate",
} as const;

type ReviewedCase = {
  issue_number: number;
  case_id: keyof typeof labels;
  label: string;
  worker: TeamWorker;
};

function record(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
}

export function reviewedCases(value: unknown): ReviewedCase[] | null {
  if (value === undefined) return null; // Server v1 has no per-case information.
  if (!Array.isArray(value) || !value.length || value.length > 2) return [];
  const cases: ReviewedCase[] = [];
  for (const raw of value) {
    const { issue_number, case_id, worker } = record(raw);
    const { status, reason } = record(worker);
    if (typeof issue_number !== "number" || !Number.isSafeInteger(issue_number) || issue_number < 1 ||
        (case_id !== "datasette-1681" && case_id !== "kanboard-5376") ||
        (status !== "READY" && status !== "UNAVAILABLE") ||
        cases.some((item) => item.issue_number === issue_number || item.case_id === case_id)) return [];
    cases.push({ issue_number, case_id, label: labels[case_id],
      worker: { status, reason: typeof reason === "string" ? reason : null } });
  }
  return cases;
}

export function selectedWorker(legacy: TeamWorker, cases: ReviewedCase[] | null, issue: number | null) {
  return cases === null ? legacy : cases.find(({ issue_number }) => issue_number === issue)?.worker ?? null;
}
