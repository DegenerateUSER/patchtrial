type RecordValue = Record<string, unknown>;
type Role = "baseline" | "reference";

export type KanboardOutcome = { estimate_hours?: number; task_moved?: boolean; timer_started?: boolean };
export type KanboardComparison = Record<Role, KanboardOutcome>;
type RehearsalRow = { label: string; category: string; baseline: string; reference: string };

const roles = ["baseline", "reference"] as const;
const roleNames = { baseline: "Old commit", reference: "Fixed commit" };
const upstream = {
  "kanboard-5376": { repository: "kanboard/kanboard", issue: 5376, title: "Kanboard #5376: Estimated time disappears" },
  "datasette-1681": { repository: "simonw/datasette", issue: 1681, title: "Datasette #1681: Decimal filters" },
  "datasette-1980": { repository: "simonw/datasette", issue: 1980, title: "Datasette #1980: Sort menu" },
} as const;

const checkNames = [
  ["app_observations_valid", "App output agreed with recorded observations", "readback"],
  ["baseline_reproduces", "Old commit reproduced the reported behavior", "readback"],
  ["reference_matches", "Fixed commit matched the reviewed outcome", "readback"],
  ["baseline_control_matches", "Old commit left control state as expected", "readback"],
  ["reference_control_matches", "Fixed commit left control state as expected", "readback"],
  ["provenance_matches", "Pinned inputs and provenance matched", "provenance"],
  ["tool_calls_match", "Recorded tool calls matched the reviewed sequence", "provenance"],
  ["approved_catalog_matches", "Live catalog matched the approved catalog", "provenance"],
  ["generated_tool_called", "Generated MCP tool ran", "provenance"],
] as const;

const holdReasons: Readonly<Record<string, string>> = {
  REFERENCE_OUTCOME_MISMATCH: "The fixed commit did not match the reviewed outcome.",
  REFERENCE_OUTCOME_INCOMPLETE: "The fixed commit did not record all required observations.",
  EXPECTED_FAILURE_NOT_REPRODUCED: "The old commit did not reproduce the reported behavior.",
  CONTROL_MISMATCH: "A control changed unexpectedly, so the comparison could not verify the fix.",
  APP_OBSERVATION_MISMATCH: "The app output did not agree with the independent observations.",
  PROVENANCE_MISMATCH: "The captured inputs did not match the pinned replay.",
  TOOL_CALL_MISMATCH: "The recorded tool calls did not match the reviewed replay.",
  SERVER_RESTARTED: "The service restarted before recording a verdict.",
  SERVER_SHUTDOWN: "The service stopped before recording a verdict.",
  STALE_SYNAPSE_CATALOG: "The Synapse tool catalog changed after approval. No app replay ran. Review the refreshed catalog to continue.",
  SYNAPSE_DISCOVERY_UNAVAILABLE: "The live Synapse catalog could not be read. No app replay ran.",
};

function record(value: unknown): RecordValue {
  return value !== null && typeof value === "object" && !Array.isArray(value) ? value as RecordValue : {};
}

function identifier(value: unknown): value is string {
  return typeof value === "string" && value.length === 32 && /^[a-f0-9]+$/.test(value);
}

export function receiptHref(value: unknown): string | null {
  return identifier(value) ? `/?receipt=${value}` : null;
}

export type ReceiptLocation = { kind: "workspace" } | { kind: "invalid" } | { kind: "receipt"; id: string };

export function receiptLocation(search: string): ReceiptLocation {
  const ids = new URLSearchParams(search).getAll("receipt");
  if (ids.length === 0) return { kind: "workspace" };
  return ids.length === 1 && identifier(ids[0]) ? { kind: "receipt", id: ids[0] } : { kind: "invalid" };
}

function outcome(value: unknown): KanboardOutcome {
  const item = record(value);
  const found: KanboardOutcome = {};
  if (typeof item.estimate_hours === "number" && Number.isFinite(item.estimate_hours)) found.estimate_hours = item.estimate_hours;
  if (typeof item.task_moved === "boolean") found.task_moved = item.task_moved;
  if (typeof item.timer_started === "boolean") found.timer_started = item.timer_started;
  return found;
}

export function hoursText(hours: number): string {
  return `${hours} ${hours === 1 ? "hour" : "hours"}`;
}

function commitId(value: unknown): string | null {
  return typeof value === "string" && value.length === 40 && /^[a-f0-9]+$/.test(value) ? value : null;
}

function traceLabel(value: unknown): string | null {
  return typeof value === "string" && /^[a-z0-9_.-]{1,80}$/i.test(value) ? value : null;
}

function sha256Text(value: unknown) {
  return typeof value === "string" && /^[a-f0-9]{64}$/.test(value) ? value : null;
}

const adaptedMoveTool = "move_task_and_capture_estimate";
function approvedMoveArguments(value: unknown) {
  const args = record(value);
  return Object.keys(args).length === 2 && args.task_id === 1 && args.column_id === 2
    ? { task_id: 1, column_id: 2 } : null;
}

function adaptedToolProvenance(value: RecordValue) {
  const { synapse_sha256: generated, synapse_contract_sha256: contract, synapse_adapter_sha256: adapter } = value;
  const sha256 = (v: unknown): v is string => typeof v === "string" && /^[a-f0-9]{64}$/.test(v);
  return value.synapse_type_binding === "strict-mcp-adapter/v1" && sha256(generated) && sha256(contract) && sha256(adapter)
    ? { generated, contract, adapter } : null;
}

export function presentExecutionScope(value: unknown) {
  const review = record(value);
  const scope = record(review.execution_scope);
  const tool = traceLabel(scope.tool);
  const { steps, operation } = scope;
  if (!tool || !Array.isArray(steps) || !steps.length || !steps.every((step): step is string => traceLabel(step) !== null) ||
      typeof operation !== "string" || !operation.trim()) return null;
  if (tool === adaptedMoveTool) {
    const args = approvedMoveArguments(scope.arguments);
    const discovery = record(review.discovery);
    if (args && review.case_id === "kanboard-5376" && discovery.case_id === review.case_id &&
        sha256Text(discovery.catalog_sha256) && sha256Text(discovery.contract_sha256) && sha256Text(discovery.generated_sha256)) {
      return { tool, steps, operation, arguments: args };
    }
    const provenance = adaptedToolProvenance(scope);
    if (!args || !provenance) return null;
    return { tool, steps, operation, arguments: args, provenance };
  }
  return { tool, steps, operation };
}

export function isRecordedProjection(value: unknown): boolean {
  const receipt = record(value);
  return record(receipt.presentation).kind === "recorded-redacted-projection" && record(receipt.case).id === "kanboard-5376" &&
    receipt.status === "VERIFIED";
}

export function presentRecordedControl(value: unknown, input: unknown) {
  const control = record(input);
  const hash = control.input_sha256;
  if (!isRecordedProjection(value) || control.schema !== "patchtrial-functional-verdict/v1" || control.case_id !== "kanboard-5376" ||
      control.verdict !== "REJECTED" || control.reason !== "REFERENCE_OUTCOME_MISMATCH" || record(control.checks).reference_matches !== false ||
      typeof hash !== "string" || hash.length !== 64 || !/^[a-f0-9]+$/.test(hash)) return null;
  const observed = presentTeamReceipt(value).outcomes?.reference.estimate_hours;
  const reconstructed = control.hash_matched_estimate_hours;
  return { verdict: control.verdict, failedCheck: "reference_matches", reason: control.reason, inputHash: hash,
    savedByKnownFix: observed === undefined ? null : hoursText(observed),
    savedInControl: typeof reconstructed === "number" && Number.isFinite(reconstructed) ? hoursText(reconstructed) : null };
}

function rehearsalRows({ baseline, reference }: KanboardComparison): RehearsalRow[] {
  function row(label: string, old: boolean | undefined, fixed: boolean | undefined): RehearsalRow {
    const display = (value: boolean | undefined) => value === undefined ? "Not recorded" : value ? "Yes" : "No";
    const category = old === undefined || fixed === undefined ? "Not fully recorded"
      : old && fixed ? "Stayed working" : "Did not stay working";
    return { label, category, baseline: display(old), reference: display(fixed) };
  }
  const old = baseline.estimate_hours;
  const fixed = reference.estimate_hours;
  return [
    { label: "Saved estimate", category: old === undefined || fixed === undefined ? "Not fully recorded" : old === fixed ? "No change" : "What changed",
      baseline: old === undefined ? "Not recorded" : `${old} h`, reference: fixed === undefined ? "Not recorded" : `${fixed} h` },
    row("Automatic timer started", baseline.timer_started, reference.timer_started),
    row("Task moved", baseline.task_moved, reference.task_moved),
  ];
}

function replayedKanboard(value: unknown): KanboardComparison | null {
  function build(input: unknown) {
    const { moved_task: task, timers } = record(record(input).outcome);
    if (!Array.isArray(task) || task.length !== 6 || task[0] !== 1 ||
        typeof task[5] !== "number" || !Number.isFinite(task[5]) || !Array.isArray(timers)) return null;
    const expected = [1, 1, 1, 1, 1];
    return { estimate_hours: task[5], task_moved: task[2] === 2,
      timer_started: timers.some((row: unknown) => Array.isArray(row) && row.length === expected.length &&
        expected.every((cell, index) => row[index] === cell)) };
  }
  const builds = record(value);
  const baseline = build(builds.baseline), reference = build(builds.reference);
  return baseline && reference ? { baseline, reference } : null;
}

const datasetteFilters = [
  ["control", "above_two", "Greater than 2"],
  ["outcome", "above_three_point_five", "Greater than 3.5"],
  ["outcome", "above_negative_two", "Greater than −2"],
] as const;

function isRowIds(value: unknown): value is number[] {
  if (!Array.isArray(value)) return false;
  for (const id of value) if (!Number.isSafeInteger(id)) return false;
  return true;
}

function datasetteRehearsalRows(value: unknown): RehearsalRow[] {
  const builds = record(value);
  const baseline = record(builds.baseline);
  const reference = record(builds.reference);
  const rows: RehearsalRow[] = [];
  for (const [section, key, label] of datasetteFilters) {
    const oldIds = record(baseline[section])[key];
    const fixedIds = record(reference[section])[key];
    if (!isRowIds(oldIds) || !isRowIds(fixedIds)) return [];
    const unchanged = oldIds.length === fixedIds.length && oldIds.every((id, index) => id === fixedIds[index]);
    const category = section === "control" ? (unchanged ? "Unchanged control" : "Control changed")
      : unchanged ? "No change" : "What changed";
    rows.push({ label, category, baseline: oldIds.join(", ") || "No rows", reference: fixedIds.join(", ") || "No rows" });
  }
  return rows;
}

function httpStatus(value: unknown): number | null {
  return typeof value === "number" && Number.isInteger(value) && value >= 100 && value <= 599 ? value : null;
}

function recordedTimestamp(value: unknown): string | null {
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}T/.test(value)) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date.toISOString();
}

export function presentTeamReceipt(input: unknown) {
  const receipt = record(input);
  const review = record(receipt.review);
  const result = record(receipt.result);
  const evidence = record(result.evidence);
  const linuxReceipt = receipt.schema === "patchtrial-synapse-pr-run/v2";
  const synapseReceipt = receipt.schema === "patchtrial-synapse-pr-run/v1" || linuxReceipt;
  const comparison = record(synapseReceipt ? result.comparison : evidence.comparison);
  const caseId = record(receipt.case).id ?? review.case_id ?? evidence.case_id;
  const tracked = caseId === "kanboard-5376" || caseId === "datasette-1681" || caseId === "datasette-1980" ? upstream[caseId] : null;
  const discovery = record(review.discovery);
  const call = record(evidence.call);
  const liveReview = synapseReceipt ? {
    approved: sha256Text(discovery.catalog_sha256), live: sha256Text(record(evidence.live_catalog).catalog_sha256),
    appDispatches: typeof evidence.dispatch_count === "number" && Number.isSafeInteger(evidence.dispatch_count) &&
      evidence.dispatch_count >= 0 ? evidence.dispatch_count : null,
    tool: traceLabel(call.tool), localFixture: record(receipt.source).kind === "local-qa-fixture",
    candidate: review.candidate === "fix" || review.candidate === "noop" ? review.candidate : null,
    version: traceLabel(discovery.synapse_cli_version),
    ...(linuxReceipt ? { vendorTreeSha256: sha256Text(record(review.worker).vendor_tree_sha256) } : {}),
  } : null;
  const source = tracked ? { title: tracked.title, href: `https://github.com/${tracked.repository}/issues/${tracked.issue}` } : null;
  const pins = roles.map((role) => {
    const key = `${role}_commit`;
    const pin = commitId(review[key] ?? (role === "baseline" ? review.base_commit : null));
    const captured = liveReview ? null : commitId(comparison[key]);
    const commit = pin && captured && pin !== captured ? null : pin ?? captured;
    const localNoOp = role === "reference" && liveReview?.candidate === "noop";
    return { role, label: localNoOp ? "Same-tree no-op" : roleNames[role], commit,
      href: tracked && commit && !localNoOp ? `https://github.com/${tracked.repository}/commit/${commit}` : null };
  });
  const actual = record(evidence.kanboard);
  const outcomes = caseId !== "kanboard-5376" ? null : liveReview ? replayedKanboard(comparison.builds)
    : { baseline: outcome(actual.baseline), reference: outcome(actual.reference) };
  const rehearsal = outcomes ? rehearsalRows(outcomes) : caseId === "datasette-1681" ? datasetteRehearsalRows(comparison.builds) : [];
  const rehearsalCaption = outcomes ? "What SQLite saved after moving the task" : rehearsal.length ? "Observed row IDs returned by Datasette" : null;
  const trace = roles.flatMap((role) => {
    const calls = record(record(evidence.captures)[role]).calls;
    if (!Array.isArray(calls)) return [];
    const entries = calls.flatMap((value, index) => {
      const row = record(value);
      const tool = traceLabel(row.tool);
      const step = traceLabel(row.step);
      if (!tool || !step) return [];
      const elapsed = row.duration_ms;
      const exit = record(row.cli).exit_code;
      const args = tool === adaptedMoveTool ? approvedMoveArguments(row.arguments) : null;
      const response = record(row.output);
      const savedEstimate = response.time_estimated;
      const output = args && response.task_id === args.task_id && response.column_id === args.column_id &&
        typeof response.moved === "boolean" && typeof savedEstimate === "number" && Number.isFinite(savedEstimate)
        ? { moved: response.moved, task_id: args.task_id, column_id: args.column_id, time_estimated: savedEstimate } : null;
      return [{ order: index + 1, tool, step, bridgeHttp: httpStatus(row.bridge_http),
        cliExit: typeof exit === "number" && Number.isSafeInteger(exit) ? exit : null,
        appHttp: httpStatus(record(row.app).status),
        durationMs: typeof elapsed === "number" && Number.isFinite(elapsed) && elapsed >= 0 ? elapsed : null,
        arguments: args, output }];
    });
    return entries.length ? [{ role, label: roleNames[role], calls: entries }] : [];
  });
  const savedChecks = record(receipt.checks);
  const verifiedChecks = record(result.checks);
  const checks = checkNames.flatMap(([key, label, group]) => {
    const current = verifiedChecks[key];
    const passed = typeof current === "boolean" ? current : savedChecks[key];
    return typeof passed === "boolean" ? [{ key, label, group, passed }] : [];
  });
  const status = receipt.status === "VERIFIED" || receipt.status === "HOLD" || receipt.status === "RUNNING" || receipt.status === "INTERRUPTED"
    ? receipt.status : "UNKNOWN";
  const reason = traceLabel(result.reason) ?? traceLabel(receipt.reason);
  const before = outcomes?.baseline.estimate_hours;
  const after = outcomes?.reference.estimate_hours;
  const matchedControls = outcomes?.baseline.task_moved === true && outcomes.reference.task_moved === true &&
    outcomes.baseline.timer_started === true && outcomes.reference.timer_started === true;
  let explanation: string;
  if (status === "VERIFIED") {
    explanation = before !== undefined && after !== undefined
      ? `The old build saved ${hoursText(before)} after the move; the fixed build saved ${hoursText(after)}.${matchedControls ? " The task moved and the timer started on both builds." : ""}`
      : "The receipt records a verified outcome. Detailed estimate observations may be unavailable in earlier receipts.";
    if (!outcomes) explanation = "The recorded replay verified that the fixed commit met the reviewed expectation.";
  } else if (status === "HOLD" || status === "INTERRUPTED") {
    const fallback = status === "HOLD" ? "The recorded checks did not establish that the fix worked." : "No verdict was recorded for this interrupted replay.";
    const detail = reason && Object.hasOwn(holdReasons, reason) ? holdReasons[reason] : fallback;
    explanation = liveReview?.candidate === "noop" && reason === "REFERENCE_OUTCOME_MISMATCH"
      ? "The same-tree no-op did not restore the reviewed outcome." + (before !== undefined && after !== undefined
        ? ` The old build saved ${hoursText(before)}; the no-op saved ${hoursText(after)}.` : "")
      : before !== undefined && after !== undefined && status === "HOLD"
      ? `${detail} The old build saved ${hoursText(before)}; the proposed fix saved ${hoursText(after)}.` : detail;
  } else {
    explanation = status === "RUNNING" ? "The isolated replay has not finished. Reload this receipt to check for a verdict." : "The receipt does not contain a recognized decision.";
  }
  const finished = recordedTimestamp(receipt.finished_at);
  const began = recordedTimestamp(receipt.started_at);
  return { source, pins, outcomes, rehearsal, rehearsalCaption, trace, checks, explanation, status, reason, liveReview,
    recordedAt: finished ?? began, recordedDateLabel: finished ? "Finished" : "Started",
    synapseVersion: traceLabel(evidence.synapse_cli_version), provenance: adaptedToolProvenance(evidence),
    id: identifier(receipt.run_id) ? receipt.run_id : null };
}
