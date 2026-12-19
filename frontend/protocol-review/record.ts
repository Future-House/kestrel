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
};

export type AuditFinding = Omit<Finding, "ref" | "observation_ref" | "protocol">;

export type Observation = {
  id: string;
  ref: string;
  kind: string;
  parent_id: string | null;
  failed: boolean | null;
  recorded_at: string | null;
  usage: Usage | null;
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
  experiment?: {title: string; runs: ExperimentRun[]} | null;
  run: {
    mode: "confirm" | "explore" | "draft";
    protocol: (Protocol & {protocol_sha256: string}) | null;
    project: {
      protocol: {requirements: Requirement[]};
      subjects: {id: string; kind: string}[];
      outputs?: string[] | null;
    } | null;
    started_at: string;
    ended_at: string | null;
    exit_code: number | null;
    project_drift_at_exit: boolean | null;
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
    sources?: {ignored_partial_tail: boolean; session_id?: string; source_format?: string}[];
  };
  versions: {
    handoffs: {status: VersionStatus; sender: Capture | null; receiver: Capture | null;
      missing: ("sender" | "receiver")[]}[];
    submissions: SubmissionVersion[];
    deliveries: SubmissionVersion[];
  };
  deliveries: {artifact: string; recorded_at: string}[];
  follow_ups: {findings: AuditFinding[]}[];
  compliance: {
    passed: number; failed: number; unresolved: number; applicable: number;
    accepted_deviations: number; not_applicable: number; percent: number | null;
    requirements: {subject: string; requirement: string; status: Status | "unresolved";
      checks: string[]; workspace_check: string | null; reasons: string[]; accepted_deviation: boolean;
      bindings: ("recorded" | "delivered")[]}[];
  } | null;
  raw: Record<string, Record<string, string>>;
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
};

type Block = {type: string; text?: string; id?: string; arguments?: Record<string, unknown>};
type Message = {content?: string | Block[]};

export const {experiment, run, label, missing_root: missingRoot, record, raw, index, versions, deliveries, compliance, follow_ups}: Payload =
  JSON.parse(document.getElementById("payload")!.textContent!);
export const followUpChecks = new Map(
  (follow_ups ?? []).flatMap((audit, i) =>
    audit.findings.map((finding, j) => ["follow-up/" + i + "/" + j, finding] as const)
  )
);
export const linearSessions = new Set((record.sources ?? []).flatMap(source =>
  source.source_format && source.source_format !== "pi_session/v3" && source.session_id
    ? [source.session_id] : []));
export const observations = new Map(record.observations.map(obs => [obs.ref, obs]));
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
  if (obs.kind === "protocol_draft_requested") return "Protocol draft requested";
  const action = obs.tool_name;
  if (action && ["bash", "run_command", "exec_command", "shell_command"].includes(action)) return "Command";
  if (action === "read" || action === "Read" || action === "read_file") return "Read";
  return statusName(action || obs.kind);
}
export function monitorLabel(obs: Observation) {
  if (obs.monitor_outcome === "unavailable") return "Audit unavailable";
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
  const executionErrors = entries.filter(obs => obs.failed).length;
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
  return {executionErrors, failures, passes, rechecks};
}
export function workerHealth(id: string) {
  const trace = sessions.get(id);
  if (!trace) return {text: "Worker trace missing", style: "failed"};
  if (trace.some(obs => submissionAt.get(obs.ref)?.some(i => versions.submissions[i]?.status === "mismatch"))) {
    return {text: "Submitted version differs", style: "failed"};
  }
  const {executionErrors, failures, passes, rechecks} = checkCounts(trace);
  if (failures) return {text: failures + (failures === 1 ? " failed check" : " failed checks"), style: "failed"};
  if (linearSessions.has(id) && passes + rechecks > 0) {
    const total = passes + rechecks;
    return {text: total + (total === 1 ? " passed check" : " passed checks"), style: "passed"};
  }
  if (executionErrors) return {text: executionErrors + (executionErrors === 1 ? " execution error" : " execution errors"), style: "failed"};
  if (trace.some(obs => obs.monitor_outcome === "unavailable")) return {text: "Audit unavailable", style: "failed"};
  if (trace.some(obs => obs.monitor_outcome === "no_matching_subject")) return {text: "Check missing"};
  if (rechecks) return {text: rechecks + (rechecks === 1 ? " passing recheck" : " passing rechecks"), style: "passed"};
  const results = trace.filter(obs => obs.kind === "tool_result").length;
  return {text: results + (results === 1 ? " tool result" : " tool results")};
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
    const linear = linearSessions.has(session);
    const writes = linear ? ["Write", "Edit", "MultiEdit", "apply_patch", "write_file", "edit_file"]
      : ["write", "edit"];
    if (!writes.includes(target.tool_name ?? "")) continue;
    const entries = sessions.get(session)!;
    const previous = linear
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
  return statusName(finding.status);
}

export function runNodes(id: string): Step[] {
  const entries = sessions.get(id) ?? [];
  let visible = entries.filter(obs => obs.kind === "tool_result" || obs.failed ||
    obs.kind === "protocol_draft_requested" ||
    (obs.kind === "verification" && !toolTargets.has(obs.ref)));
  if (!visible.length) visible = entries.filter(obs => ["user", "assistant"].includes(obs.kind));
  const visibleIds = new Set(visible.map(obs => obs.id));
  return visible.map((obs, index) => {
    // Imported main threads supply saved order, rather than Pi branch ancestry.
    let parent = linearSessions.has(id) ? visible[index - 1]?.id ?? null : null;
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
      check ? checkStatus(check) : obs.failed ? "Execution error" : monitor;
    return {
      key: obs.id, parent, ref: revised ? obs.ref : check?.ref || (monitor ? audit.ref : obs.ref),
      source: obs.ref, title: [obsLabel(obs), command?.slice(0, 90) || path.split("/").at(-1)]
        .filter(Boolean).join(" "),
      detail: text, style: revised ? "failed" : check?.status || (obs.failed || audit.monitor_outcome === "unavailable" ? "failed" : ""),
    };
  });
}

export function workerNodes(stage: Stage, expandedWorkers: ReadonlySet<string>): Step[] {
  const workerKey = (id: string) => "worker/" + id;
  const stepKey = (id: string, key: string) => JSON.stringify([id, key]);
  const paths = new Map(stage.sessions.map(id => [id, runNodes(id)]));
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
      key: workerKey(id), parent, branch: path.length ? id : undefined,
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
