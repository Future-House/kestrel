"use strict";
const {run, label, missing_root: missingRoot, record, raw, index} =
  JSON.parse(document.getElementById("payload").textContent);
const byId = id => document.getElementById(id);
const observations = new Map(record.observations.map(observation => [observation.ref, observation]));
const findings = new Map(record.findings.map(finding => [finding.ref, finding]));
const sessions = new Map(record.summaries.map(session => [
  session.session_id, session.observation_refs.map(ref => observations.get(ref))
]));
const sessionByRef = new Map([...sessions].flatMap(([id, entries]) => entries.map(entry => [entry.ref, id])));
const stageBySession = new Map(index.stages.flatMap((stage, i) => stage.sessions.map(id => [id, i])));
const entryRef = entry => sessions.get(entry.session_id)?.find(obs => obs.id === entry.observation_id)?.ref;
const workerById = new Map(index.workers.map(worker => [worker.child_session_id, worker]));
let openStage = null;
let openSession = null;
let active = new Set();

function node(tag, content, className) {
  const el = document.createElement(tag);
  if (content !== undefined) el.textContent = content;
  if (className) el.className = className;
  return el;
}
function note(target, content, className = "muted") {
  target.append(node("p", content, className));
}
function row(title, caption, action) {
  const button = node("button", undefined, "row");
  button.type = "button";
  button.append(node("strong", title), node("small", caption));
  button.addEventListener("click", action);
  return button;
}
function link(ref, title) {
  const a = node("a", title);
  a.href = '#' + encodeURIComponent(ref);
  return a;
}
function observationLabel(obs) {
  const tools = obs.tool_calls?.map(call => call.name).join(", ");
  return [obs.kind.replaceAll("_", " "), obs.tool_name || tools, obs.monitor_outcome,
    obs.failed ? "failed" : null].filter(Boolean).join(" / ");
}
function appendLink(target, ref, title) {
  const p = node("p");
  p.append(link(ref, title));
  target.append(p);
}
function linksFor(target, ref) {
  for (const [i, handoff] of index.handoffs.entries()) {
    if ([entryRef(handoff.sender), entryRef(handoff.receiver)].includes(ref)) {
      appendLink(target, "handoff/" + i, "Handoff · " + handoff.artifact);
    }
  }
  for (const worker of index.workers) {
    if (entryRef(worker.parent) === ref) {
      appendLink(target, "worker/" + worker.child_session_id, "Worker · " + worker.child_session_id);
    }
  }
  for (const submission of index.submissions.filter(item => entryRef(item.source) === ref)) {
    note(target, "Submitted measurement · " + submission.measurement, "");
  }
}
function renderProtocol() {
  const target = byId("protocol");
  if (label) note(target, label, "status");
  target.append(node("h1", run?.project?.objective || "Run review"));
  if (run) {
    const status = run.exit_code === null ? "Exit unrecorded" : "Pi exit " + run.exit_code;
    note(target, {confirm: "Confirmation", draft: "Protocol drafting", explore: "Exploration"}[run.mode] + " · " + status);
    if (run.protocol) {
      note(target, run.protocol.id + " v" + run.protocol.version + " · " + run.protocol.protocol_sha256, "");
    } else {
      note(target, "No protocol snapshot at launch.");
    }
    note(target, run.approval
      ? "Operator approval recorded for " + run.approval.approved_by + " · " + run.approval.approved_at +
        ". The launcher checked the reviewed digest. The operator identity is self-attested."
      : "No scientist approval recorded for this run.");
  } else {
    note(target, "No launcher receipt. Protocol identity is taken from the saved audits.");
    const versions = new Map(record.findings.map(f => [f.protocol.sha256, f.protocol]));
    for (const version of versions.values()) {
      note(target, version.id + " v" + version.version + " · " + version.sha256, "");
    }
  }
  if (run?.project_drift_at_exit) {
    note(target, "The project manifest at Pi exit differed from the launch snapshot or was unavailable.", "status failed");
  }
  if (missingRoot) note(target, "The primary Pi trace is missing.", "status failed");
  if (record.sources.some(source => source.ignored_partial_tail)) {
    note(target, "A Pi trace ends with an incomplete record.", "status failed");
  }
  if (run?.protocol && record.findings.some(f => f.protocol.sha256 !== run.protocol.protocol_sha256)) {
    note(target, "A saved audit used a protocol digest different from the launch digest.", "status failed");
  }
}

function treeFor(entries) {
  const tree = node("div", undefined, "tree");
  const children = new Map();
  for (const entry of entries) {
    const siblings = children.get(entry.parent_id) || [];
    siblings.push(entry);
    children.set(entry.parent_id, siblings);
  }
  const root = d3.hierarchy({id: null}, entry => children.get(entry.id));
  d3.tree().nodeSize([195, 24])(root);
  const positions = root.descendants();
  let min = 0;
  let max = 0;
  let depth = 0;
  for (const position of positions) {
    min = Math.min(min, position.x);
    max = Math.max(max, position.x);
    depth = Math.max(depth, position.y);
  }
  const svgNode = (tag, attributes) => {
    const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [name, value] of Object.entries(attributes)) el.setAttribute(name, value);
    return el;
  };
  const svg = svgNode("svg", {width: max - min + 215, height: depth + 42, "aria-label": "Recorded Pi branches"});
  const x = point => point.x - min + 12;
  const y = point => point.y + 3;
  for (const {source, target} of root.links().filter(edge => edge.source.data.id !== null)) {
    svg.append(svgNode("path", {
      d: `M${x(source)},${y(source)} C${x(source)},${y(source) + 12} ${x(target)},${y(target) - 12} ${x(target)},${y(target)}`,
      class: active.has(source.data.ref) && active.has(target.data.ref) ? "active" : ""
    }));
  }
  for (const point of positions.slice(1)) {
    const entry = point.data;
    const a = svgNode("a", {href: "#" + encodeURIComponent(entry.ref)});
    const title = svgNode("title", {});
    title.textContent = observationLabel(entry) + " · line " + entry.record.line;
    const text = svgNode("text", {x: x(point) + 8, y: y(point) + 4});
    text.textContent = observationLabel(entry).slice(0, 28);
    a.append(title, svgNode("circle", {
      cx: x(point), cy: y(point), r: 4, class: active.has(entry.ref) ? "active" : ""
    }), text);
    svg.append(a);
  }
  tree.append(svg);
  return tree;
}

function renderStages() {
  const target = byId("stages");
  target.replaceChildren();
  if (!index.stages.length) note(target, "No worker traces available.");
  for (const [i, stage] of index.stages.entries()) {
    const entries = stage.sessions.flatMap(id => sessions.get(id) || []);
    const absent = stage.sessions.filter(id => !sessions.has(id)).length;
    const errors = entries.filter(obs => obs.failed || obs.usage?.stop_reason === "error").length;
    const failures = entries.flatMap(obs => obs.audit?.findings || []).filter(f => f.status === "failed").length;
    const unavailable = entries.filter(obs => obs.monitor_outcome === "unavailable").length;
    const actions = new Map();
    for (const event of entries.filter(obs => obs.kind === "tool_result" && obs.tool_name)) {
      actions.set(event.tool_name, (actions.get(event.tool_name) || 0) + 1);
    }
    const summary = row(stage.name,
      `${stage.sessions.length} worker(s) · ${absent} missing trace(s) · ${errors} failed event(s) · ${failures} failed check(s) · ${unavailable} unavailable audit(s)`,
      () => {
        openStage = openStage === i ? null : i;
        openSession = null;
        renderStages();
        byId("stage-" + i).focus();
      });
    if (actions.size) {
      const toolSummary = [...actions].sort((a, b) => b[1] - a[1]).slice(0, 5)
        .map(([name, count]) => name + " × " + count).join(", ");
      summary.append(node("small", "Recorded tools: " + toolSummary +
        (actions.size > 5 ? " and " + (actions.size - 5) + " more" : ""), "tools"));
    }
    summary.id = "stage-" + i;
    summary.setAttribute("aria-expanded", String(openStage === i));
    target.append(summary);
    if (openStage !== i) continue;
    const details = node("div", undefined, "stage-detail");
    for (const id of stage.sessions) {
      const trace = sessions.get(id);
      const button = row(id, trace ? trace.length + " recorded events" : "Missing child trace", () => {
        openSession = openSession === id ? null : id;
        renderStages();
        byId("worker-" + id).focus();
      });
      button.id = "worker-" + id;
      button.setAttribute("aria-expanded", String(openSession === id));
      details.append(button);
      if (id !== openSession) continue;
      const worker = workerById.get(id);
      if (worker) appendLink(details, entryRef(worker.parent), "Recorded parent event");
      if (!trace) continue;
      if (trace.length) details.append(treeFor(trace));
      const list = node("details");
      list.append(node("summary", "Record index (" + trace.length + ")"));
      for (const obs of trace) {
        appendLink(list, obs.ref, "Line " + obs.record.line + " · " + observationLabel(obs));
      }
      details.append(list);
    }
    target.append(details);
  }
}

function renderFindings() {
  const target = byId("findings");
  const groups = new Map();
  for (const subject of run?.project?.subjects || []) {
    for (const requirement of run.project.protocol.requirements.filter(r => r.applies_to === subject.kind)) {
      groups.set(JSON.stringify([subject.id, requirement.id, run.protocol.protocol_sha256]),
        {subject: subject.id, requirement, events: []});
    }
  }
  for (const finding of findings.values()) {
    const key = JSON.stringify([finding.subject_id, finding.requirement.id, finding.protocol.sha256]);
    if (!groups.has(key)) {
      groups.set(key, {subject: finding.subject_id, requirement: finding.requirement, events: []});
    }
    groups.get(key).events.push(finding);
  }
  if (!groups.size) note(target, "No protocol findings available. Inspect the trace for audit coverage.");
  for (const {subject, requirement, events} of groups.values()) {
    const group = node("div", undefined, "finding-group");
    group.append(node("h3", subject + " / " + requirement.id));
    if (!events.length) note(group, "No recorded evidence · " + requirement.obligation);
    for (const finding of events) {
      const id = sessionByRef.get(finding.observation_ref);
      const p = node("p");
      const a = link(finding.ref, finding.status.replaceAll("_", " "));
      a.className = "status " + finding.status;
      p.append(a, document.createTextNode(" · " + index.stages[stageBySession.get(id)].name +
        " · line " + observations.get(finding.observation_ref).record.line));
      group.append(p);
    }
    target.append(group);
  }
}

function selectFromHash() {
  let ref;
  try { ref = decodeURIComponent(location.hash.slice(1)); }
  catch { return; }
  active = new Set();
  const target = byId("selection");
  target.replaceChildren();
  const finding = findings.get(ref);
  const worker = ref.startsWith("worker/") && workerById.get(ref.slice(7));
  const handoff = ref.startsWith("handoff/") && index.handoffs[ref.slice(8)];
  const obs = observations.get(finding?.observation_ref || (worker ? entryRef(worker.parent) :
    handoff ? entryRef(handoff.sender) : ref));
  if (obs) {
    openSession = sessionByRef.get(obs.ref);
    openStage = stageBySession.get(openSession);
    const byNativeId = new Map(sessions.get(openSession).map(entry => [entry.id, entry]));
    for (const start of [obs, byNativeId.get(obs.tool_result_id)]) {
      for (let step = start; step && !active.has(step.ref); step = byNativeId.get(step.parent_id)) {
        active.add(step.ref);
      }
    }
  }
  if (finding) {
    target.append(node("h3", "Kestrel check · " + finding.status.replaceAll("_", " ")));
    note(target, finding.requirement.obligation, "");
    note(target, finding.detail, "");
    if (finding.next_action) note(target, "Inspect next · " + finding.next_action, "");
    note(target, finding.verifier_method + " · " + finding.limitation);
    note(target, "Audit protocol " + finding.protocol.id + " v" + finding.protocol.version +
      " · " + finding.protocol.sha256);
    for (const [role, evidence] of Object.entries(finding.evidence)) {
      note(target, role + " · " + (evidence.path || "No path") + " · " + evidence.state +
        (evidence.sha256 ? " · SHA-256 " + evidence.sha256 : "") +
        (evidence.detail ? " · " + evidence.detail : ""), "");
    }
    appendLink(target, obs.ref, "Audit record");
    if (obs.tool_result_id) {
      const result = sessions.get(openSession).find(entry => entry.id === obs.tool_result_id);
      appendLink(target, result.ref, "Triggering tool result");
    }
    linksFor(target, obs.ref);
  } else if (handoff) {
    target.append(node("h3", handoff.artifact));
    appendLink(target, entryRef(handoff.sender), "Sender · " + handoff.sender.session_id);
    appendLink(target, entryRef(handoff.receiver), "Receiver · " + handoff.receiver.session_id);
  } else if (worker) {
    note(target, "Worker · " + worker.child_session_id, "");
    appendLink(target, entryRef(worker.parent), "Recorded parent event");
    const trace = sessions.get(worker.child_session_id);
    if (trace?.length) appendLink(target, trace[0].ref, "Child trace");
    else note(target, trace ? "Child trace contains no events." : "Missing child trace.");
  } else if (obs) {
    target.append(node("h3", observationLabel(obs)));
    const source = record.sources.find(item => item.session_id === openSession);
    note(target, source.source_path + " · line " + obs.record.line);
    note(target, "SHA-256 " + obs.record.sha256);
    if (obs.monitor_outcome === "unavailable") note(target, "Inspect the configured manifest and audit availability.");
    linksFor(target, obs.ref);
    target.append(node("pre", raw[openSession][obs.id]));
  } else {
    note(target, "Select a finding, handoff, or trace record.");
  }
  for (const a of byId("findings").querySelectorAll("a")) {
    a.setAttribute("aria-current", String(a.hash === location.hash));
  }
  renderStages();
}

renderProtocol();
renderFindings();
const handoffs = byId("handoffs");
if (!index.handoffs.length) note(handoffs, "No cross-agent handoffs recorded.");
for (const [i, handoff] of index.handoffs.entries()) {
  appendLink(handoffs, "handoff/" + i, handoff.artifact + " · " +
    handoff.sender.session_id + " → " + handoff.receiver.session_id);
}
if (index.submissions.length) {
  handoffs.append(node("h3", "Submitted measurements"));
  for (const submission of index.submissions) {
    appendLink(handoffs, entryRef(submission.source), submission.measurement);
  }
}
window.addEventListener("hashchange", selectFromHash);
selectFromHash();
