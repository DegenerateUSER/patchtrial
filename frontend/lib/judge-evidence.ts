import type { presentTeamReceipt } from "./team-receipt";

const publicTree = "https://github.com/DegenerateUSER/patchtrial/blob/763582cd74669009f2e436918c6547612cf04abc";
const sampleNames = {
  "kanboard-fixed": { caseId: "kanboard-5376", verdict: "VERIFIED", toolFile: "kanboard_move_server.py" },
  "kanboard-noop": { caseId: "kanboard-5376", verdict: "HOLD", toolFile: "kanboard_move_server.py" },
  "datasette-fixed": { caseId: "datasette-1681", verdict: "VERIFIED", toolFile: "benchmark_step_server.py" },
} as const;

export type JudgeSampleId = keyof typeof sampleNames;
type ReceiptView = ReturnType<typeof presentTeamReceipt>;

function record(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
}

/** Accept only the checked-in, fictitious examples. Never use this to publish a live receipt. */
export function judgeProof(id: JudgeSampleId, receipt: unknown, view: ReceiptView, item: unknown) {
  const expected = sampleNames[id];
  const raw = record(receipt);
  const source = record(raw.source);
  const { id: manifestId, sha256, file, verdict, markdown } = record(item);
  const referenceCheck = view.checks.find(({ key }) => key === "reference_matches");
  if (raw.schema !== "patchtrial-team-run/v1" || record(raw.case).id !== expected.caseId ||
      source.kind !== "local-retained-capture-fixture" || typeof source.url !== "string" ||
      !/^https:\/\/(?:[a-z0-9-]+\.)*example\.invalid\//.test(source.url) ||
      typeof source.title !== "string" || !/synthetic/i.test(source.title) ||
      record(raw.presentation).kind === "recorded-redacted-projection" ||
      manifestId !== id || file !== `${id}.json` || typeof sha256 !== "string" || !/^[a-f0-9]{64}$/.test(sha256) ||
      verdict !== expected.verdict || view.status !== verdict || typeof markdown !== "string" ||
      !markdown.startsWith("## PatchTrial verification\n") || !markdown.includes("**Evidence:** Retained-capture fixture\n") ||
      view.rehearsal.length !== 3 || view.checks.length !== 7 ||
      !view.source || view.pins.some(({ href }) => !href) || referenceCheck?.passed !== (verdict === "VERIFIED") ||
      view.checks.some(({ key, passed }) => !passed && (verdict === "VERIFIED" || key !== "reference_matches"))) {
    throw new Error(`Unexpected static judge sample: ${id}`);
  }
  const referenceCall = view.trace.find(({ role }) => role === "reference")?.calls[0];
  if (!referenceCall || (expected.caseId === "kanboard-5376" &&
      (referenceCall.bridgeHttp !== 200 || referenceCall.cliExit !== 0 || referenceCall.appHttp !== null ||
        referenceCall.output?.moved !== true))) {
    throw new Error(`Missing successful tool response in judge sample: ${id}`);
  }
  return {
    id, verdict, file, sha256, markdown: `> Synthetic sample — not a live run.\n\n${markdown}`, rows: view.rehearsal, checks: view.checks,
    passed: view.checks.filter(({ passed }) => passed).length,
    failedCheck: verdict === "HOLD" ? referenceCheck.key : null,
    source: view.source, pins: view.pins, trace: view.trace, provenance: view.provenance, reason: view.reason,
    synapseVersion: view.synapseVersion,
    toolSource: `${publicTree}/generated/${expected.toolFile}`,
    typeAdapter: expected.caseId === "kanboard-5376" ? `${publicTree}/generated/kanboard_move_adapter.py` : null,
    download: `/judge-samples/${file}`,
    command: `python -m patchtrial verify-receipt frontend/public/judge-samples/${file} --sha256 ${sha256} --format markdown`,
  };
}

export type JudgeProof = ReturnType<typeof judgeProof>;
