export type TeamWorker = { status: "READY" | "UNAVAILABLE"; reason?: string | null };

const reviewedPrNames = { "datasette-1980": "Datasette #1980", "kanboard-5376": "Kanboard #5376" } as const;
const labels = {
  "datasette-1980": `${reviewedPrNames["datasette-1980"]} · Sort menu`,
  "datasette-1681": "Datasette #1681 · Decimal filters",
  "kanboard-5376": `${reviewedPrNames["kanboard-5376"]} · Saved estimate`,
} as const;
const controlNames = { fix: "Fix", noop: "No-op", stale: "Stale catalog" } as const;

const datasetteSnapshot = {
  issue_number: 1980,
  case_id: "datasette-1980",
  source: "github-issue-snapshot",
  repository: "simonw/datasette",
  repository_id: 107914493,
  url: "https://github.com/simonw/datasette/issues/1980",
} as const;

type CaseDetails = {
  issue_number: number;
  case_id: keyof typeof labels;
  label: string;
  worker: TeamWorker;
};

export type ReviewedCase = CaseDetails & ({ source: "github-issues" } | typeof datasetteSnapshot);

export type CaseSource = ReviewedCase["source"];
export type Candidate = "fix" | "noop";
export type RecentRun = {
  run_id: string; issue_number: number; status: string; started_at: string;
  case_id?: unknown; control?: unknown;
};

function record(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
}

export function reviewedCases(value: unknown): ReviewedCase[] | null {
  if (value === undefined) return null; // Server v1 has no per-case information.
  if (!Array.isArray(value) || value.length > 3) return [];
  const cases: ReviewedCase[] = [];
  for (const raw of value) {
    const { issue_number, case_id, worker, source = "github-issues", repository, repository_id, url } = record(raw);
    const { status, reason } = record(worker);
    if (typeof issue_number !== "number" || !Number.isSafeInteger(issue_number) || issue_number < 1 ||
        (case_id !== "datasette-1681" && case_id !== "datasette-1980" && case_id !== "kanboard-5376") ||
        (status !== "READY" && status !== "UNAVAILABLE") ||
        (reason !== undefined && reason !== null && typeof reason !== "string") ||
        cases.some((item) => (item.source === source && item.issue_number === issue_number) || item.case_id === case_id)) return [];
    const entry: CaseDetails = { issue_number, case_id, label: labels[case_id], worker: { status, reason: reason ?? null } };
    if (source === datasetteSnapshot.source) {
      if (issue_number !== datasetteSnapshot.issue_number || case_id !== datasetteSnapshot.case_id ||
          repository !== datasetteSnapshot.repository || repository_id !== datasetteSnapshot.repository_id ||
          url !== datasetteSnapshot.url) return [];
      cases.push({ ...entry, ...datasetteSnapshot });
    } else if (source === "github-issues") {
      if (repository !== undefined || repository_id !== undefined || url !== undefined ||
          (case_id === datasetteSnapshot.case_id && issue_number !== datasetteSnapshot.issue_number) ||
          cases.filter((item) => item.source === source).length >= 2) return [];
      cases.push({ ...entry, source });
    } else return [];
  }
  return cases;
}

function findReviewedCase(cases: ReviewedCase[] | null, issue: number | null, source: CaseSource) {
  return cases?.find((item) => item.source === source && item.issue_number === issue) ?? null;
}

export function selectedWorker(legacy: TeamWorker, cases: ReviewedCase[] | null, issue: number | null,
  source: CaseSource = "github-issues") {
  return cases === null && source === "github-issues" ? legacy : findReviewedCase(cases, issue, source)?.worker ?? null;
}

export function supportsCandidate(caseId: unknown): caseId is keyof typeof reviewedPrNames {
  return caseId === "datasette-1980" || caseId === "kanboard-5376";
}

export function prepareProposal(cases: ReviewedCase[] | null,
  selection: { number: number; source: CaseSource; case_id?: string }, candidate: Candidate) {
  const { number, source, case_id } = selection;
  if (!Number.isSafeInteger(number) || number < 1) return null;
  const picked = findReviewedCase(cases, number, source);
  if (!picked && (cases !== null || source !== "github-issues")) return null;
  if (picked && case_id !== undefined && picked.case_id !== case_id) return null;
  const caseId = picked?.case_id ?? case_id;
  const snapshot = picked?.source === "github-issue-snapshot" ? picked : null;
  return { caseId, snapshot, payload: { issue_number: number,
    // The server selects the pinned URL from this source; it does not accept a URL in the POST.
    ...(snapshot ? { source: snapshot.source } : {}),
    ...(supportsCandidate(caseId) ? { candidate } : {}),
  } };
}

export function proposalMatchesSelection(value: unknown, expected: NonNullable<ReturnType<typeof prepareProposal>>,
  trackingRepository: string) {
  const proposal = record(value);
  const source = record(proposal.source);
  const review = record(proposal.review);
  const { caseId, snapshot, payload } = expected;
  if (source.number !== payload.issue_number || typeof source.title !== "string" || typeof source.state !== "string" ||
      (caseId !== undefined && review.case_id !== caseId) ||
      ((snapshot || review.discovery) && review.candidate !== (payload.candidate ?? "fix"))) return false;
  if (snapshot) {
    return source.kind === snapshot.source && source.repository === snapshot.repository &&
      source.repository_id === snapshot.repository_id && source.url === snapshot.url;
  }
  return (source.kind === "github-issue" || source.kind === "local-qa-fixture") &&
    source.repository === trackingRepository && source.url === `https://github.com/${trackingRepository}/issues/${payload.issue_number}`;
}

export function recentRunLabels({ issue_number, case_id, control }: RecentRun) {
  const sourceIssue = `Issue #${issue_number}`;
  if (!supportsCandidate(case_id) || (control !== "fix" && control !== "noop" && control !== "stale")) {
    return { title: sourceIssue, sourceIssue: null };
  }
  return { title: `${reviewedPrNames[case_id]} · ${controlNames[control]}`, sourceIssue };
}
