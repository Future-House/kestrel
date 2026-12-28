// Fields used by the browser from the existing run receipt, research record and stage index.
type Requirement = {
  id: string;
  obligation: string;
  applies_to: string;
  level?: "required" | "recommended";
  verifier: string;
};

type Protocol = {id: string; version: number};
type Status = "passed" | "failed" | "unverified" | "pending" | "not_applicable" |
  "requires_review" | "error";

type Assessment = "determined" | "missing_evidence" | "inconclusive" | "outstanding" |
  "human_review" | "technical_error" | "unspecified";

export type Finding = {
  ref: string;
  observation_ref: string | null;
  protocol: Protocol & {sha256: string};
  subject_id: string;
  requirement: Requirement;
  status: Status;
  outcome?: {verdict: "meets" | "violates" | "inapplicable" | "undetermined"; assessment: Assessment};
  disposition?: {
    decision: "pending" | "accepted" | "rejected";
    impact: string; rationale: string; reviewer: string; decided_at: string;
    amendment?: {version: number; change: string} | null;
  } | null;
  detail: string;
  limitation: string;
  verifier_method: string;
  next_action: string | null;
  comparisons?: {name: string; reported: number; reproduced: number;
    absolute_tolerance: number; within_tolerance: boolean}[] | null;
  evidence: Record<string, {path: string | null; state: string; sha256: string | null; detail: string | null}>;
  spans?: {role: string; start: number; end: number; line: number}[] | null;
};

export type AuditFinding = Omit<Finding, "ref" | "observation_ref" | "protocol">;

export type Observation = {
  id: string;
  ref: string;
  kind: string;
  parent_id: string | null;
  failed: boolean | null;
  tool_denial?: string;
  recorded_at: string | null;
  usage: Usage | null;
  model_telemetry?: {
    requested_provider: string | null; requested_model: string | null;
    reported_provider: string | null; reported_model: string | null;
    fallback_model: string | null; stop_reason: string | null;
    explicit_refusal: string | null; truncated: boolean | null;
  } | null;
  tool_name: string | null;
  tool_command?: string;
  tool_path?: string;
  tool_exit_code?: number;
  workspace_path?: string;
  tool_call_id: string | null;
  tool_result_id: string | null;
  tool_calls: {id: string; name: string}[];
  monitor_outcome: string | null;
  monitor_reason: string | null;
  monitor_path: string | null;
  probe_elapsed_seconds: number | null;
  artifact: {path: string; operation: string; sha256: string} | null;
  advisory?: {message: string; recorded_at: string | null};
  audit: {elapsed_seconds: number; changed_path: string | null; findings: {status: Status}[]} | null;
};

type Tokens = {input: number | null; output: number | null; total: number | null;
  cached: number | null; reasoning: number | null};
type Usage = {
  provider: string | null; model: string | null; tokens: Tokens;
  cost: {amount: number | null; currency: string | null; kind: string} | null;
  completeness?: string;
};
type Summary = {
  assistant_messages: number;
  assistant_tokens: Tokens | null;
  messages_with_token_total: number;
  assistant_messages_without_cost: number;
  provider_reported_usd_subtotal: number | null;
  catalog_estimated_usd_subtotal: number | null;
};
type Capture = [ref: string | null, digest: string];
type VersionStatus = "match" | "mismatch" | "unknown";
export type SubmissionVersion = {
  status: VersionStatus; reason?: string; submitted?: Capture | null;
  check?: string; checked_digest?: string | null; verdict?: Status; handoffs?: number[];
  change?: string | null;
};
export type Entry = {session_id: string; observation_id: string};
export type Stage = {name: string; sessions: string[]};
export type RunCost = {
  amount: number; currency: string; kind: "measured" | "estimated";
  source: string; comparison_group: string | null;
};
export type ExperimentRun = {
  id: string; scenario: string; agent: string; arm: "advisory" | "record-only" | "alone";
  session: string | null; replicate: number; status: "completed" | "unfinished" | "not started";
  final_check: "passed" | "failed" | "unavailable";
  scientific_acceptance: "pending" | "accepted" | "rejected";
  inputs_unchanged: boolean | null; wall_seconds: number | null;
  error: string | null; trace_issue: string | null;
  expected_checks: {subject: string; requirement: string; minimum_events: number}[];
  tokens: Record<string, number>; cost: RunCost | null;
};
export type Payload = {
  capture?: {observed_at: string; stores: {
    harness: string; stores_found: number; sources: number; sessions: number;
    observations: number; unavailable: number;
  }[]} | null;
  experiment?: {title: string; runs: ExperimentRun[]} | null;
  run: {
    mode: "confirm" | "explore" | "draft";
    protocol: (Protocol & {protocol_sha256: string}) | null;
    approval?: {gates?: string[]} | null;
    preflight?: {status: string; detail: string | null} | null;
    project: {
      protocol: {requirements: Requirement[]; analysis_boundaries?: {
        id: string; scope: string; handoff: "approval" | "delivery"; checks: string[];
      }[]};
      subjects: {id: string; kind: string; evidence?: Record<string, string>}[];
      outputs?: string[] | null;
    } | null;
    started_at: string;
    ended_at: string | null;
    exit_code: number | null;
    project_drift_at_exit: boolean | null;
    proposal_reviews?: {
      harness: "codex" | "claude-code" | "antigravity";
      checks: {status: string; detail: string | null; audit: {findings: AuditFinding[]} | null};
      feedback: "emitted" | "unchanged" | "budget" | "unavailable";
      context_bytes: number;
      delivery?: "unverified" | "recorded" | "missing";
    }[];
    confirmation_checks?: {
      status: "complete" | "incomplete";
      detail: string | null;
      assessment?: Assessment | null;
      audit: {protocol_id: string; protocol_version: number; protocol_sha256: string;
        findings: AuditFinding[]} | null;
    } | null;
  } | null;
  label: string | null;
  missing_root: boolean;
  record: {
    observations: Observation[];
    findings: Finding[];
    summaries: {session_id: string; observation_refs: string[]; summary: Summary}[];
    sources?: {ignored_partial_tail: boolean; session_id?: string; source_format?: string;
      parent_session_id?: string}[];
  };
  versions: {
    handoffs: {status: VersionStatus; sender: Capture | null; receiver: Capture | null;
      missing: ("sender" | "receiver")[]}[];
    submissions: SubmissionVersion[];
    deliveries: SubmissionVersion[];
  };
  deliveries: {artifact: string; recorded_at: string; rejection?: string | null; scoped_decision?: {
    disposition: "accepted" | "review_required" | "failed"; reason: string; artifact_sha256: string;
    request?: {settings: {system: string; perturbation?: string; control?: string};
      proposal: {claim: {id: string; context: string; outcome: string}; value: string};
      evidence: {id: string; source: {uri: string; sha256: string}; context: string;
        outcome: string; value: string; group: string; quote: string; start: number;
        attributed_to?: string | null}[]} | null;
    audit?: {findings: AuditFinding[]} | null;
    assessment?: {engine: string; status: string; reason: string;
      supporting_groups: Record<string, string[]>;
      conflicting_groups: Record<string, string[]>; excluded: string[]} | null;
  } | null}[];
  follow_ups: {findings: AuditFinding[]}[];
  compliance: {
    passed: number; failed: number; unresolved: number; applicable: number;
    accepted_deviations: number; not_applicable: number; percent: number | null;
    requirements: {subject: string; requirement: string; status: Status | "unresolved";
      checks: string[]; workspace_check: string | null; reasons: string[]; accepted_deviation: boolean;
      bindings: ("recorded" | "delivered")[]}[];
  } | null;
  raw: Record<string, Record<string, string>>;
  coverage?: {
    viewed: Mark[];
    dispositions: Record<string, {status: ViewState; evidence: Record<string, ViewState>}>;
  } | null;
  index: {
    stages: Stage[];
    session_labels: Record<string, string>;
    workers: {parent: Entry; child_session_id: string; label: string | null}[];
    handoffs: {sender: Entry; receiver: Entry; artifact: string;
      sender_path?: string; receiver_path?: string}[];
    submissions: {source: Entry; measurement: string; artifact: string | null}[];
  };
};

export type Step = {
  key: string;
  parent: string | null;
  ref: string;
  source: string;
  title: string;
  detail?: string;
  style?: string;
  branch?: string;
  /** Present on a node that stands in for consecutive folded steps. */
  fold?: {id: string; keys: string[]};
};

type Block = {type: string; text?: string; id?: string; arguments?: Record<string, unknown>};
type Message = {content?: string | Block[]};

export const {experiment, capture, run, label, missing_root: missingRoot, record, raw, index, versions, deliveries, compliance, follow_ups, coverage}: Payload =
  JSON.parse(document.getElementById("payload")!.textContent!);
export const proposalChecks = new Map(
  (run?.proposal_reviews ?? []).flatMap((review, i) =>
    (review.checks.audit?.findings ?? []).map((finding, j) =>
      ["proposal/" + i + "/" + j, finding] as const))
);
export const followUpChecks = new Map(
  (follow_ups ?? []).flatMap((audit, i) =>
    audit.findings.map((finding, j) => ["follow-up/" + i + "/" + j, finding] as const)
  )
);
export const linearSessions = new Set((record.sources ?? []).flatMap(source =>
  source.source_format && source.source_format !== "pi_session/v3" && source.session_id
    ? [source.session_id] : []));
/** Transcripts saved by subagents, whose requests the root session's recorded total covers. */
export const subagents = new Set((record.sources ?? []).flatMap(source =>
  source.parent_session_id && source.session_id ? [source.session_id] : []));
export const observations = new Map(record.observations.map(obs => [obs.ref, obs]));
const writeTools = (session: string) => linearSessions.has(session)
  ? ["Write", "Edit", "MultiEdit", "NotebookEdit", "apply_patch", "write_file", "edit_file"] : ["write", "edit"];
const completion = run?.confirmation_checks?.audit;
export const completionFindings: Finding[] = completion?.findings.map((finding, i) => ({
  ...finding,
  ref: "completion/finding/" + i,
  observation_ref: null,
  protocol: {id: completion.protocol_id, version: completion.protocol_version,
    sha256: completion.protocol_sha256},
})) ?? [];
export const findings = new Map([...record.findings, ...completionFindings]
  .map(finding => [finding.ref, finding]));
export const sessions = new Map(record.summaries.map(summary => [
  summary.session_id, summary.observation_refs.map(ref => observations.get(ref)!)
]));
export const sessionByRef = new Map([...sessions].flatMap(([id, entries]) =>
  entries.map(entry => [entry.ref, id] as const)
));
const sessionsByNative = new Map([...sessions].map(([id, entries]) => [
  id, new Map(entries.map(entry => [entry.id, entry]))
]));
export const stageBySession = new Map(index.stages.flatMap((stage, i) =>
  stage.sessions.map(id => [id, i] as const)
));
export const workers = new Map(index.workers.map(worker => [worker.child_session_id, worker]));
export const entryRef = (entry: Entry) =>
  sessionsByNative.get(entry.session_id)?.get(entry.observation_id)?.ref;

export const summaries = new Map(record.summaries.map(item => [item.session_id, item.summary]));
export const monitorAt = new Map<string, Observation[]>();
export const submissionAt = new Map<string, number[]>();
for (const [i, submission] of index.submissions.entries()) {
  const ref = entryRef(submission.source);
  if (ref) submissionAt.set(ref, [...(submissionAt.get(ref) ?? []), i]);
}

const findingsByEvent = new Map<string, Finding[]>();
export const toolTargets = new Map<string, string>();
for (const entries of sessions.values()) {
  const results = new Map(entries.filter(obs => obs.kind === "tool_result").map(obs => [obs.id, obs.ref]));
  for (const obs of entries) {
    const target = obs.tool_result_id && results.get(obs.tool_result_id);
    if (!target) continue;
    toolTargets.set(obs.ref, target);
    if (obs.monitor_outcome) monitorAt.set(target, [...(monitorAt.get(target) ?? []), obs]);
  }
}
for (const finding of record.findings) {
  const ref = finding.observation_ref!;
  const event = toolTargets.get(ref) ?? ref;
  if (!findingsByEvent.has(event)) findingsByEvent.set(event, []);
  findingsByEvent.get(event)!.push(finding);
}

export function statusName(value: string) {
  const text = value.replaceAll("_", " ");
  return text[0].toUpperCase() + text.slice(1);
}
export function assessmentName(value: string) {
  const labels: Record<string, string> = {
    determined: "Assessment complete",
    outstanding: "Work outstanding",
    human_review: "Human review needed",
    unspecified: "Reason unspecified in record",
    no_bound_check: "No check bound to submitted evidence",
    incomplete_evidence_binding: "Evidence binding incomplete",
    version_mismatch: "Submitted bytes differ from checked bytes",
    conflicting_verdicts: "Conflicting designated verdicts",
    workspace_audit_incomplete: "Workspace audit incomplete",
  };
  return labels[value] ?? statusName(value);
}

export function verdictName(finding: AuditFinding) {
  return finding.outcome && {
    meets: "Meets criterion",
    violates: "Violates criterion",
    inapplicable: "Criterion does not apply",
    undetermined: "Verdict undetermined",
  }[finding.outcome.verdict];
}

export function workerName(id: string) {
  const label = index.session_labels[id] ?? workers.get(id)?.label;
  if (label) return label;
  if (!/^[a-f0-9-]{30,}$/i.test(id)) return id;
  const stage = index.stages[stageBySession.get(id)!];
  if (stage.sessions.length === 1 && !workers.has(id)) return "Pi session";
  const isLead = (session: string) => !workers.has(session) &&
    index.workers.some(worker => worker.parent.session_id === session);
  if (isLead(id)) return "Lead";
  const peers = stage.sessions.filter(session => !isLead(session));
  return "Worker " + (peers.indexOf(id) + 1);
}
export function obsLabel(obs: Observation) {
  if (obs.kind === "verification" && obs.id.startsWith("codex-handoff:")) return "Codex handoff audit";
  if (obs.kind === "model_reroute") return "Observed model fallback";
  if (obs.model_telemetry?.explicit_refusal) return "Provider refusal";
  if (obs.model_telemetry?.truncated) return "Truncated response";
  if (obs.kind === "protocol_draft_requested") return "Protocol draft requested";
  const action = obs.tool_name;
  if (action && ["bash", "run_command", "exec_command", "shell_command"].includes(action)) return "Command";
  if (action === "read" || action === "Read" || action === "read_file") return "Read";
  return statusName(action || obs.kind);
}
export function monitorLabel(obs: Observation) {
  if (obs.monitor_outcome === "unavailable") {
    return obs.monitor_reason?.startsWith("codex_handoff_") ? "Verification incomplete" : "Audit unavailable";
  }
  if (obs.monitor_outcome === "no_matching_subject") {
    if (obs.monitor_reason === "path_undeclared") return "No check configured";
    if (obs.monitor_reason === "no_applicable_check") return "No applicable check";
    return "No matching check recorded";
  }
  return "";
}
export function findingsAt(ref: string) {
  return findingsByEvent.get(ref) ?? [];
}
export function checkCounts(entries: Observation[]) {
  const executionErrors = entries.filter(obs => obs.failed && !obs.tool_denial).length;
  const denials = entries.filter(obs => obs.tool_denial).length;
  let failures = 0;
  let passes = 0;
  let rechecks = 0;
  for (const obs of entries) {
    for (const [i, finding] of (obs.audit?.findings ?? []).entries()) {
      const ref = obs.ref + "/finding/" + i;
      if (finding.status === "passed" && !earlierFailure.has(ref)) passes++;
      if (finding.status === "failed") {
        if (laterPass.has(ref)) rechecks++;
        else failures++;
      }
    }
  }
  return {executionErrors, denials, failures, passes, rechecks};
}
export function workerHealth(id: string) {
  const trace = sessions.get(id);
  if (!trace) return {text: "Worker trace missing", style: "failed"};
  if (trace.some(obs => submissionAt.get(obs.ref)?.some(i => versions.submissions[i]?.status === "mismatch"))) {
    return {text: "Submitted version differs", style: "failed"};
  }
  const {executionErrors, denials, failures, passes, rechecks} = checkCounts(trace);
  if (failures) return {text: failures + (failures === 1 ? " failed check" : " failed checks"), style: "failed"};
  if (linearSessions.has(id) && passes + rechecks > 0) {
    const total = passes + rechecks;
    return {text: total + (total === 1 ? " passed check" : " passed checks"), style: "passed"};
  }
  if (executionErrors) return {text: executionErrors + (executionErrors === 1 ? " execution error" : " execution errors"), style: "failed"};
  if (trace.some(obs => obs.monitor_outcome === "unavailable")) return {text: "Audit unavailable", style: "failed"};
  if (denials) return {text: denials + (denials === 1 ? " denied action" : " denied actions")};
  if (trace.some(obs => obs.monitor_outcome === "no_matching_subject")) return {text: "Check missing"};
  if (rechecks) return {text: rechecks + (rechecks === 1 ? " passing recheck" : " passing rechecks"), style: "passed"};
  const results = trace.filter(obs => obs.kind === "tool_result").length;
  return {text: results + (results === 1 ? " tool result" : " tool results")};
}

/** Claude Code shell results. Kestrel does not infer which files a command changed. */
export function uncheckedCommands(id: string) {
  const claude = record.sources?.some(source =>
    source.session_id === id && source.source_format === "claude_jsonl/v1");
  return claude ? (sessions.get(id) ?? []).filter(obs =>
    obs.kind === "tool_result" && obs.tool_name === "Bash" && !obs.tool_denial).length : 0;
}

/** Rows for the session's own recorded total, with unreadable values stated. */
export function sessionTotals(id: string): [string, string][] {
  if (subagents.has(id)) return [["Session cost at list prices", "Included in the parent session total"]];
  const total = (sessions.get(id) ?? []).find(obs => obs.kind === "session_usage")?.usage;
  if (!total) return linearSessions.has(id) && summaries.get(id)!.assistant_messages > 0
    ? [["Session cost at list prices", "Not recorded in this transcript"]] : [];
  const unavailable = "Unavailable (unrecognized record format)";
  return [
    ["Session tokens", total.tokens.total?.toLocaleString() ?? unavailable],
    ["Session cost at list prices", total.cost?.amount != null ?
      total.cost.currency + " " + total.cost.amount.toFixed(4) : unavailable],
  ];
}

function nativeMessage(obs: Observation): Message | undefined {
  const line = raw[sessionByRef.get(obs.ref)!]?.[obs.id];
  return line ? JSON.parse(line).message : undefined;
}
function savedText(obs: Observation) {
  const content = nativeMessage(obs)?.content;
  if (typeof content === "string") return content;
  const blocks = Array.isArray(content) ? content.flatMap(block =>
    block?.type === "text" && typeof block.text === "string" ? [block.text] : []) : [];
  return blocks.length ? blocks.join("\n") : null;
}
export function recordedText(obs: Observation) {
  return savedText(obs) ?? "";
}
function* ancestors(obs: Observation) {
  const byNative = sessionsByNative.get(sessionByRef.get(obs.ref)!)!;
  for (let parent = obs.parent_id; parent;) {
    const entry = byNative.get(parent);
    if (!entry) break;
    yield entry;
    parent = entry.parent_id;
  }
}
export function callFor(obs: Observation) {
  if (!obs.tool_call_id) return;
  for (const parent of ancestors(obs)) {
    if (!parent.tool_calls?.some(call => call.id === obs.tool_call_id)) continue;
    const content = nativeMessage(parent)?.content;
    if (Array.isArray(content)) {
      return content.find(block => block.type === "toolCall" && block.id === obs.tool_call_id);
    }
  }
}
export function bashCommand(obs: Observation) {
  if (obs.tool_command) return obs.tool_command;
  const command = callFor(obs)?.arguments?.command;
  return typeof command === "string" ? command : null;
}
export function actionPath(obs: Observation) {
  const path = callFor(obs)?.arguments?.path;
  return obs.workspace_path ?? obs.tool_path ?? (typeof path === "string" ? path : undefined);
}
export function bashOutputPreview(obs: Observation) {
  const text = savedText(obs);
  const limit = 8000;
  return {text: text?.slice(0, limit) ?? null, truncated: (text?.length ?? 0) > limit};
}
export const earlierFailure = new Map<string, string>();
export const laterPass = new Map<string, string>();

function relateRechecks() {
  for (const finding of record.findings) {
    if (finding.status !== "passed") continue;
    const audit = observations.get(finding.observation_ref!)!;
    const target = observations.get(toolTargets.get(audit.ref) ?? "");
    const path = audit.audit?.changed_path;
    if (!path || !target) continue;
    const session = sessionByRef.get(target.ref)!;
    const writes = writeTools(session);
    if (!writes.includes(target.tool_name ?? "")) continue;
    const entries = sessions.get(session)!;
    const previous = linearSessions.has(session)
      ? entries.slice(0, entries.indexOf(target)).reverse().filter(obs => obs.kind === "tool_result")
      : ancestors(target);
    for (const candidate of previous) {
      if (!writes.includes(candidate.tool_name ?? "")) continue;
      const prior = findingsAt(candidate.ref).find(item =>
        finding.protocol.sha256 === item.protocol.sha256 &&
        finding.subject_id === item.subject_id && finding.requirement.id === item.requirement.id &&
        observations.get(item.observation_ref!)?.audit?.changed_path === path
      );
      if (!prior) continue;
      if (prior.status === "failed") {
        earlierFailure.set(finding.ref, prior.ref);
        if (!laterPass.has(prior.ref)) laterPass.set(prior.ref, finding.ref);
      }
      break;
    }
  }
}
relateRechecks();

export function checkStatus(finding: Finding) {
  if (earlierFailure.has(finding.ref)) return "Passed on recheck";
  if (laterPass.has(finding.ref)) return "Failed, later passed";
  return statusName(finding.status);
}

/** One evidence role of one finding, opened by the reviewer at a recorded sha256. */
export type Mark = {finding: string; role: string; path: string; sha256: string};
export type ViewState = "viewed" | "stale" | "not_viewed";

/** Marks for the read, fingerprinted evidence of a finding the reviewer opened. */
export function evidenceMarks(ref: string, finding: AuditFinding): Mark[] {
  return Object.entries(finding.evidence).flatMap(([role, item]) =>
    item.state === "read" && item.path && item.sha256 ? [{finding: ref, role, path: item.path, sha256: item.sha256}] : []);
}

export function addMarks(marks: readonly Mark[], more: readonly Mark[]) {
  const key = (mark: Mark) => JSON.stringify([mark.finding, mark.role, mark.path, mark.sha256]);
  const known = new Set(marks.map(key));
  return [...marks, ...more.filter(mark => !known.has(key(mark)) && known.add(key(mark)))];
}

/** A role is viewed at its current sha256, stale if marked only at another version, or not viewed. */
export function viewState(ref: string, finding: AuditFinding, marks: readonly Mark[]) {
  const evidence: Record<string, ViewState> = {};
  for (const current of evidenceMarks(ref, finding)) {
    const same = marks.filter(mark => mark.finding === ref && mark.role === current.role);
    evidence[current.role] = same.some(mark => mark.path === current.path && mark.sha256 === current.sha256)
      ? "viewed" : same.length ? "stale" : "not_viewed";
  }
  const states = new Set(Object.values(evidence));
  const status: ViewState = states.size === 1 && states.has("viewed") ? "viewed" :
    states.has("stale") ? "stale" : "not_viewed";
  return {status, evidence};
}

/** Findings with read evidence, counted whether or not their tree rows are folded. */
export function coverageSummary(marks: readonly Mark[]) {
  const all = [...findings, ...followUpChecks].filter(([ref, finding]) => evidenceMarks(ref, finding).length);
  const states = all.map(([ref, finding]) => viewState(ref, finding, marks).status);
  return {total: all.length, viewed: states.filter(state => state === "viewed").length,
    stale: states.filter(state => state === "stale").length};
}

export function coverageDocument(marks: readonly Mark[]) {
  return {schema_version: "kestrel.review_coverage/v1", viewed: marks.map(
    ({finding, role, path, sha256}) => ({finding, role, path, sha256}))};
}

/** Checked byte ranges whose role names read, fingerprinted evidence; others are ignored. */
export function checkedSpans(finding: AuditFinding) {
  const spans: unknown = finding.spans;
  if (!Array.isArray(spans)) return [];
  return spans.flatMap(span => {
    if (!span || typeof span.role !== "string" || !Object.hasOwn(finding.evidence, span.role)) return [];
    const {path, state, sha256} = finding.evidence[span.role];
    const {start, end, line} = span;
    const valid = state === "read" && typeof path === "string" && /^[0-9a-f]{64}$/.test(sha256 ?? "") &&
      [start, end, line].every(Number.isSafeInteger) && 0 <= start && start <= end && line >= 1;
    return valid ? [{role: span.role as string, start: start as number, end: end as number,
      line: line as number, path, sha256: sha256 as string}] : [];
  });
}

const plainPath = (path: string) => path.replace(/^(\.\/)+/, "");

/**
 * Saved observations outside the declared checks: writes to paths with no declared evidence,
 * and tool results recorded between a failed check and its passing recheck.
 */
export function undeclaredActivity(ids: readonly string[]) {
  const declared = new Set((run?.project
    ? run.project.subjects.flatMap(subject => Object.values(subject.evidence ?? {}))
    : [...findings.values()].flatMap(finding =>
      Object.values(finding.evidence).flatMap(item => item.path ? [item.path] : []))
  ).map(plainPath));
  const writes: {ref: string; path: string; basis: "monitor" | "unaudited"}[] = [];
  for (const id of ids) {
    for (const obs of sessions.get(id) ?? []) {
      if (obs.monitor_reason === "path_undeclared") {
        writes.push({ref: toolTargets.get(obs.ref) ?? obs.ref, path: obs.monitor_path ?? "", basis: "monitor"});
      } else if (linearSessions.has(id) && declared.size && obs.kind === "tool_result" &&
        obs.failed !== true && writeTools(id).includes(obs.tool_name ?? "") && obs.workspace_path &&
        !findingsAt(obs.ref).length && !declared.has(plainPath(obs.workspace_path))) {
        writes.push({ref: obs.ref, path: obs.workspace_path, basis: "unaudited"});
      }
    }
  }
  const between = [...laterPass].flatMap(([failure, recheck]) => {
    const target = (ref: string) => {
      const audit = findings.get(ref)?.observation_ref;
      return audit ? observations.get(toolTargets.get(audit) ?? audit) : undefined;
    };
    const failed = target(failure), passed = target(recheck);
    const session = failed && sessionByRef.get(failed.ref);
    if (!failed || !passed || !session || !ids.includes(session)) return [];
    const entries = sessions.get(session)!;
    let actions: Observation[] = [];
    if (linearSessions.has(session)) {
      actions = entries.slice(entries.indexOf(failed) + 1, entries.indexOf(passed));
    } else {
      for (const entry of ancestors(passed)) {
        if (entry === failed) break;
        actions.unshift(entry);
      }
    }
    return [{failure, recheck, actions: actions.filter(obs => obs.kind === "tool_result").map(obs => obs.ref)}];
  });
  return {writes, between};
}

/**
 * Replace runs of consecutive plain steps with one counted node. A plain step has no check
 * other than a first-time pass, no recheck, no error and no monitor label. Steps in `keep`,
 * and with recorded branch ancestry the ancestors of every other step, stay expanded.
 */
export function foldSteps(steps: Step[], keep: ReadonlySet<string>, unfolded: ReadonlySet<string>,
  ancestry: boolean): Step[] {
  const byKey = new Map(steps.map(step => [step.key, step]));
  const childCount = new Map<string | null, number>();
  for (const step of steps) childCount.set(step.parent, (childCount.get(step.parent) ?? 0) + 1);
  const plain = (step: Step) => ["", "Passed"].includes(step.detail ?? "") &&
    ["", "passed"].includes(step.style ?? "") && !keep.has(step.source) && !keep.has(step.ref);
  const pinned = new Set<string>();
  if (ancestry) {
    for (const step of steps.filter(step => !plain(step))) {
      for (let parent = step.parent; parent && !pinned.has(parent); parent = byKey.get(parent)?.parent ?? null) {
        pinned.add(parent);
      }
    }
  }
  const foldable = (step: Step) => plain(step) && !pinned.has(step.key);
  const group = new Map<string, string>();
  for (const step of steps) {
    if (!foldable(step)) continue;
    const parent = step.parent ? byKey.get(step.parent) : undefined;
    group.set(step.key, parent && group.has(parent.key) && childCount.get(parent.key) === 1
      ? group.get(parent.key)! : step.key);
  }
  const members = new Map<string, Step[]>();
  for (const step of steps) {
    const first = group.get(step.key);
    if (first) members.set(first, [...(members.get(first) ?? []), step]);
  }
  const result: Step[] = [];
  const replaced = new Map<string, string>();
  for (const step of steps) {
    const first = group.get(step.key);
    const chain = first ? members.get(first)! : [];
    const id = first ? JSON.stringify([sessionByRef.get(byKey.get(first)!.source) ?? "", first]) : "";
    if (chain.length < 2 || unfolded.has(id)) {
      result.push(step.parent && replaced.has(step.parent) ? {...step, parent: replaced.get(step.parent)!} : step);
      continue;
    }
    const key = "fold/" + first;
    replaced.set(step.key, key);
    if (step.key !== first) continue;
    result.push({
      key, parent: step.parent, ref: key, source: key, title: chain.length + " results folded",
      detail: "No failure or recheck recorded", fold: {id, keys: chain.map(item => item.key)},
    });
  }
  return result;
}

export function runNodes(id: string, fold?: {keep: ReadonlySet<string>; unfolded: ReadonlySet<string>}): Step[] {
  // Session totals describe the whole trace and belong in its usage panel.
  const entries = (sessions.get(id) ?? []).filter(obs => obs.kind !== "session_usage");
  const visible = entries.filter(obs => obs.kind === "tool_result" || obs.failed ||
    obs.kind === "protocol_draft_requested" ||
    (obs.kind === "verification" && !toolTargets.has(obs.ref)));
  const actions = new Set(visible.map(obs => obs.id));
  const signals = new Set(entries.filter(obs => obs.kind === "model_reroute" ||
    obs.model_telemetry?.explicit_refusal || obs.model_telemetry?.truncated).map(obs => obs.ref));
  const stepsToShow = entries.filter(obs => capture || actions.has(obs.id) || signals.has(obs.ref) ||
    (!visible.length && ["user", "assistant"].includes(obs.kind)));
  const visibleIds = new Set(stepsToShow.map(obs => obs.id));
  const steps = stepsToShow.map((obs, index): Step => {
    // Imported main threads supply saved order, rather than Pi branch ancestry.
    let parent = linearSessions.has(id) ? stepsToShow[index - 1]?.id ?? null : null;
    for (const entry of ancestors(obs)) {
      if (visibleIds.has(entry.id)) {
        parent = entry.id;
        break;
      }
    }
    const checks = findingsAt(obs.ref);
    const check = checks.find(f => f.status === "failed") || checks.find(f => f.status !== "passed") || checks[0];
    const audit = (monitorAt.get(obs.ref) ?? []).find(item => monitorLabel(item)) ??
      monitorAt.get(obs.ref)?.[0] ?? obs;
    const monitor = monitorLabel(audit);
    const revised = submissionAt.get(obs.ref)?.some(i => versions.submissions[i]?.status === "mismatch");
    const path = audit?.audit?.changed_path || actionPath(obs) || "";
    const command = bashCommand(obs)?.split("\n", 1)[0]?.replace(/^\/bin\/(?:ba|z)?sh -lc ['"]?/, "");
    const text = revised ? "Submitted version differs" :
      check ? checkStatus(check) : obs.tool_denial ? "Permission denied" : obs.failed ? "Execution error" : monitor;
    return {
      key: obs.id, parent, ref: revised ? obs.ref : check?.ref || (monitor ? audit.ref : obs.ref),
      source: obs.ref, title: [obsLabel(obs), command?.slice(0, 90) || path.split("/").at(-1)]
        .filter(Boolean).join(" "),
      detail: text, style: revised ? "failed" : check?.status || ((obs.failed && !obs.tool_denial) || audit.monitor_outcome === "unavailable" ? "failed" : ""),
    };
  });
  if (!fold) return steps;
  const {writes, between} = undeclaredActivity([id]);
  // Indexed dispatches, handoffs and submissions anchor other parts of the review.
  const anchors = [...index.workers.map(worker => worker.parent),
    ...index.handoffs.flatMap(handoff => [handoff.sender, handoff.receiver]),
    ...index.submissions.map(submission => submission.source)].flatMap(entry => entryRef(entry) ?? []);
  const messages = capture ? entries.filter(obs =>
    ["user", "assistant_message", "extension_activity"].includes(obs.kind)).map(obs => obs.ref) : [];
  const keep = new Set([...fold.keep, ...anchors, ...signals, ...messages, ...writes.map(item => item.ref),
    ...between.flatMap(item => item.actions)]);
  return foldSteps(steps, keep, fold.unfolded, !linearSessions.has(id));
}

export function workerNodes(stage: Stage, expandedWorkers: ReadonlySet<string>,
  fold?: {keep: ReadonlySet<string>; unfolded: ReadonlySet<string>}): Step[] {
  const workerKey = (id: string) => "worker/" + id;
  const stepKey = (id: string, key: string) => JSON.stringify([id, key]);
  const paths = new Map(stage.sessions.map(id => [
    id, capture && !expandedWorkers.has(id) ? [] : runNodes(id, fold),
  ]));
  const result: Step[] = [];
  for (const [id, path] of paths) {
    const worker = workers.get(id);
    const parentId = worker?.parent.session_id;
    let parent = parentId && paths.has(parentId) ? workerKey(parentId) : null;
    if (worker && parentId && parent && expandedWorkers.has(parentId)) {
      const dispatch = paths.get(parentId)!.find(step => step.key === worker.parent.observation_id);
      if (dispatch) parent = stepKey(parentId, dispatch.key);
    }
    const health = workerHealth(id);
    result.push({
      key: workerKey(id), parent, branch: (capture ? sessions.get(id)?.length : path.length) ? id : undefined,
      ref: workerKey(id), source: workerKey(id), title: workerName(id),
      detail: health.text, style: health.style,
    });
    if (!expandedWorkers.has(id)) continue;
    for (const step of path) {
      result.push({
        ...step, key: stepKey(id, step.key),
        parent: step.parent ? stepKey(id, step.parent) : workerKey(id),
      });
    }
  }
  return result;
}

export function findingGroups() {
  type Group = {subject: string; requirement: Requirement; events: Finding[]};
  const protocols = new Map<string, Protocol & {requirements: Map<string, Group>}>();
  function group(digest: string, protocol: Protocol, subject: string, requirement: Requirement) {
    if (!protocols.has(digest)) {
      protocols.set(digest, {id: protocol.id, version: protocol.version, requirements: new Map()});
    }
    const requirements = protocols.get(digest)!.requirements;
    const key = JSON.stringify([subject, requirement.id]);
    if (!requirements.has(key)) requirements.set(key, {subject, requirement, events: []});
    return requirements.get(key)!;
  }
  if (run?.protocol && run.project) {
    for (const subject of run.project.subjects) {
      for (const requirement of run.project.protocol.requirements.filter(r => r.applies_to === subject.kind)) {
        group(run.protocol.protocol_sha256, run.protocol, subject.id, requirement);
      }
    }
  }
  for (const finding of findings.values()) {
    group(finding.protocol.sha256, finding.protocol, finding.subject_id, finding.requirement).events.push(finding);
  }

  return [...protocols].flatMap(([digest, {id, version, requirements}]) => {
    const groups = [...requirements.values()];
    return groups.length ? [{digest, id, version, groups}] : [];
  });
}
