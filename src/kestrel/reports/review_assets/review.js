"use strict";
const {run, label, missing_root: missingRoot, record, raw, index} =
  JSON.parse(document.getElementById("payload").textContent);
const byId = id => document.getElementById(id);
const observations = new Map(record.observations.map(obs => [obs.ref, obs]));
const findings = new Map(record.findings.map(finding => [finding.ref, finding]));
const sessions = new Map(record.summaries.map(summary => [
  summary.session_id, summary.observation_refs.map(ref => observations.get(ref))
]));
const sessionByRef = new Map([...sessions].flatMap(([id, entries]) => entries.map(entry => [entry.ref, id])));
const stageBySession = new Map(index.stages.flatMap((stage, i) => stage.sessions.map(id => [id, i])));
const workers = new Map(index.workers.map(worker => [worker.child_session_id, worker]));
const entryRef = entry => sessions.get(entry.session_id)?.find(obs => obs.id === entry.observation_id)?.ref;
const findingsByEvent = new Map();
const toolTargets = new Map();
let stageIndex = 0;
let sessionId;

for (const entries of sessions.values()) {
  const results = new Map(entries.filter(obs => obs.kind === "tool_result").map(obs => [obs.id, obs.ref]));
  for (const obs of entries) {
    if (obs.tool_result_id) toolTargets.set(obs.ref, results.get(obs.tool_result_id));
  }
}
for (const finding of findings.values()) {
  const event = toolTargets.get(finding.observation_ref) || finding.observation_ref;
  if (!findingsByEvent.has(event)) findingsByEvent.set(event, []);
  findingsByEvent.get(event).push(finding);
}

function el(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
}
function paragraph(target, text, className) {
  target.append(el("p", text, className));
}
function link(ref, title, className) {
  const a = el("a", title, className);
  a.href = "#" + encodeURIComponent(ref);
  return a;
}
function appendLink(target, ref, title, className) {
  const p = el("p");
  p.append(link(ref, title, className));
  target.append(p);
}
function wrapDetails(target, title, content) {
  const details = el("details");
  details.append(el("summary", title), content);
  target.append(details);
}
function statusName(value) {
  const text = value.replaceAll("_", " ");
  return text[0].toUpperCase() + text.slice(1);
}
function workerName(id) {
  if (!id) return "Pi session";
  if (!/^[a-f0-9-]{30,}$/i.test(id)) return id;
  const stage = index.stages[stageBySession.get(id)];
  const isLead = session => !workers.has(session) &&
    index.workers.some(worker => worker.parent.session_id === session);
  if (isLead(id)) return "Lead";
  const peers = stage.sessions.filter(session => !isLead(session));
  return "Worker " + (peers.indexOf(id) + 1);
}
function obsLabel(obs) {
  return statusName(obs.tool_name || obs.kind);
}
function findingsAt(ref) {
  return findingsByEvent.get(ref) || [];
}
function workerHealth(id) {
  const trace = sessions.get(id);
  if (!trace) return {text: "Trace not supplied", style: "muted"};
  const errors = trace.filter(obs => obs.failed).length;
  const failed = trace.flatMap(obs => obs.audit?.findings || []).filter(f => f.status === "failed").length;
  const failures = errors + failed;
  if (failures) return {text: failures + (failures === 1 ? " failure" : " failures"), style: "failed"};
  return {text: trace.filter(obs => obs.kind === "tool_result").length + " tool results"};
}

function renderProtocol() {
  const target = byId("protocol");
  const line = el("div", undefined, "protocol-line");
  const protocol = run?.protocol || record.findings[0]?.protocol;
  const mode = run && {confirm: "Confirmation", explore: "Exploration", draft: "Protocol draft"}[run.mode];
  line.append(el("h1", protocol ? protocol.id + " v" + protocol.version : "Trajectory"));
  if (mode) line.append(el("small", mode));
  if (label) line.append(el("small", label));
  target.append(line);
  if (run?.exit_code) paragraph(target, "Pi exited with code " + run.exit_code + ".", "failed");
  if (missingRoot) paragraph(target, "Primary Pi trace missing.", "failed");
  if (run?.project_drift_at_exit || (run?.protocol &&
      record.findings.some(f => f.protocol.sha256 !== run.protocol.protocol_sha256))) {
    paragraph(target, "Protocol drift recorded.", "failed");
  }
  if (record.sources.some(source => source.ignored_partial_tail)) {
    paragraph(target, "A Pi trace ends with an incomplete record.", "failed");
  }
}

function runNodes(id) {
  const entries = sessions.get(id) || [];
  const byNative = new Map(entries.map(obs => [obs.id, obs]));
  let visible = entries.filter(obs => obs.kind === "tool_result" || obs.failed ||
    (obs.kind === "verification" && !toolTargets.has(obs.ref)));
  if (!visible.length) visible = entries.filter(obs => ["user", "assistant"].includes(obs.kind));
  const visibleIds = new Set(visible.map(obs => obs.id));
  const attached = new Map();
  const calls = new Map();
  for (const obs of entries) {
    if (obs.tool_result_id && (obs.monitor_outcome || obs.audit)) attached.set(obs.tool_result_id, obs);
    if (obs.tool_calls?.length) {
      const chunks = JSON.parse(raw[id][obs.id]).message?.content || [];
      for (const block of chunks) if (block.type === "toolCall") calls.set(block.id, block.arguments);
    }
  }
  return visible.map(obs => {
    let parent = obs.parent_id;
    while (parent && !visibleIds.has(parent)) parent = byNative.get(parent)?.parent_id;
    const checks = findingsAt(obs.ref);
    const check = checks.find(f => f.status === "failed") || checks.find(f => f.status !== "passed") || checks[0];
    const audit = attached.get(obs.id);
    const monitor = audit?.monitor_outcome || obs.monitor_outcome;
    const args = calls.get(obs.tool_call_id);
    const path = audit?.audit?.changed_path || (typeof args?.path === "string" ? args.path : "");
    const text = check ? statusName(check.status) : obs.failed ? "Failed" :
      monitor === "unavailable" ? "Audit unavailable" : "";
    return {
      key: obs.id, parent, ref: check?.ref || (monitor === "unavailable" && audit ? audit.ref : obs.ref),
      source: obs.ref, title: [obsLabel(obs), path.split("/").at(-1)].filter(Boolean).join(" "),
      detail: text, style: check?.status || (obs.failed || monitor === "unavailable" ? "failed" : ""),
    };
  });
}

function workerNodes(stage) {
  return stage.sessions.map(id => {
    const worker = workers.get(id);
    const parent = worker?.parent.session_id;
    const health = workerHealth(id);
    return {
      key: id, parent: stage.sessions.includes(parent) ? parent : null,
      ref: "worker/" + id, source: "worker/" + id, title: workerName(id),
      detail: health.text, style: health.style,
    };
  });
}

function svgEl(tag, attributes) {
  const element = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, value);
  return element;
}
function drawTree(nodes, selected, source) {
  const target = byId("canvas");
  target.replaceChildren();
  if (!nodes.length) {
    paragraph(target, "No recorded steps.", "muted");
    return;
  }
  const width = 174, height = 58, row = 90;
  const children = new Map();
  for (const data of nodes) {
    const key = data.parent || null;
    if (!children.has(key)) children.set(key, []);
    children.get(key).push(data);
  }
  const root = d3.hierarchy({key: null}, data => children.get(data.key));
  d3.tree().nodeSize([width + 22, row])(root);
  const points = root.descendants().slice(1);
  const min = Math.min(...points.map(p => p.x));
  const max = Math.max(...points.map(p => p.x));
  const y = point => point.y - row + 12;
  const x = point => point.x - min + width / 2 + 8;
  const svg = svgEl("svg", {
    width: max - min + width + 16, height: Math.max(...points.map(y)) + height + 12,
    "aria-label": "Recorded branches",
  });
  const active = new Set();
  for (let point = points.find(p => p.data.ref === selected || p.data.source === source);
    point?.parent; point = point.parent) active.add(point.data.key);
  for (const edge of root.links().filter(edge => edge.source !== root)) {
    const top = y(edge.source) + height, bottom = y(edge.target), middle = (top + bottom) / 2;
    svg.append(svgEl("path", {
      d: `M${x(edge.source)} ${top} V${middle} H${x(edge.target)} V${bottom}`,
      class: active.has(edge.source.data.key) && active.has(edge.target.data.key) ? "active" : "",
    }));
  }
  for (const point of points) {
    const data = point.data;
    const frame = svgEl("foreignObject", {x: x(point) - width / 2, y: y(point), width, height});
    const a = link(data.ref, undefined, active.has(data.key) ? "step active" : "step");
    a.title = data.title;
    a.setAttribute("aria-current", String(data.ref === selected || data.source === source));
    a.append(el("strong", data.title));
    if (data.detail) a.append(el("small", data.detail, data.style));
    frame.append(a);
    svg.append(frame);
  }
  target.append(svg);
}

function renderStageControls() {
  const target = byId("stages");
  target.replaceChildren();
  const stage = index.stages[stageIndex];
  if (!stage) return;
  const absent = stage.sessions.filter(id => !sessions.has(id)).length;
  const entries = stage.sessions.flatMap(id => sessions.get(id) || []);
  const failures = entries.filter(obs => obs.failed).length + entries
    .flatMap(obs => obs.audit?.findings || []).filter(f => f.status === "failed").length;
  const unavailable = entries.filter(obs => obs.monitor_outcome === "unavailable").length;
  if (index.stages.length > 1) {
    for (const [i, item] of index.stages.entries()) {
      const button = el("button", item.name);
      button.setAttribute("aria-pressed", String(stageIndex === i));
      button.onclick = () => { location.hash = "stage/" + i; };
      target.append(button);
    }
  }
  if (stage.sessions.length > 1 && sessionId) {
    const breadcrumb = el("nav", undefined, "breadcrumb");
    breadcrumb.setAttribute("aria-label", "Trajectory breadcrumb");
    const current = el("span", workerName(sessionId));
    current.setAttribute("aria-current", "location");
    const separator = el("span", "/");
    separator.setAttribute("aria-hidden", "true");
    breadcrumb.append(link("stage/" + stageIndex, stage.name), separator, current);
    target.append(breadcrumb);
  } else if (stage.sessions.length > 1 && index.stages.length === 1) {
    target.append(el("strong", stage.name));
  }
  const counts = [];
  if (stage.sessions.length > 1) counts.push(stage.sessions.length + " sessions");
  if (absent) counts.push(absent + (absent === 1 ? " trace not supplied" : " traces not supplied"));
  if (failures || stage.sessions.length > 1) counts.push(failures + (failures === 1 ? " failure" : " failures"));
  if (unavailable) counts.push(unavailable + (unavailable === 1 ? " audit unavailable" : " audits unavailable"));
  if (counts.length) target.append(el("small", counts.join(", "), "stage-count"));
}

function indexFindings() {
  const target = byId("findings");
  const protocols = new Map();
  function version(digest, id, version) {
    if (!protocols.has(digest)) protocols.set(digest, {id, version, requirements: new Map()});
    return protocols.get(digest).requirements;
  }
  function group(requirements, subject, requirement) {
    const key = JSON.stringify([subject, requirement.id]);
    if (!requirements.has(key)) requirements.set(key, {subject, requirement, events: []});
    return requirements.get(key);
  }
  if (run?.protocol && run.project) {
    const requirements = version(run.protocol.protocol_sha256, run.protocol.id, run.protocol.version);
    for (const subject of run.project.subjects) {
      for (const requirement of run.project.protocol.requirements.filter(r => r.applies_to === subject.kind)) {
        group(requirements, subject.id, requirement);
      }
    }
    paragraph(target, run.project.objective);
    if (run.approval) paragraph(target, "Approval attested by " + run.approval.approved_by, "muted");
  }
  for (const finding of findings.values()) {
    const protocol = finding.protocol;
    group(version(protocol.sha256, protocol.id, protocol.version),
      finding.subject_id, finding.requirement).events.push(finding);
  }
  byId("finding-index").hidden = !protocols.size;
  for (const [digest, protocol] of protocols) {
    const heading = el("div", undefined, "finding-group");
    heading.append(el("h3", protocol.id + " v" + protocol.version));
    paragraph(heading, "SHA-256 " + digest, "muted");
    target.append(heading);
    for (const {subject, requirement, events} of protocol.requirements.values()) {
      const criteria = el("div", undefined, "finding-group");
      criteria.append(el("h3", requirement.id));
      paragraph(criteria, requirement.obligation);
      paragraph(criteria, subject + " / " + requirement.verifier, "muted");
      if (!events.length) paragraph(criteria, "No finding recorded", "muted");
      for (const finding of events) {
        appendLink(criteria, finding.ref, statusName(finding.status) + " (line " +
          observations.get(finding.observation_ref).record.line + ")", finding.status);
      }
      target.append(criteria);
    }
  }
}

function indexHandoffs() {
  const target = byId("handoffs");
  const details = byId("handoff-index");
  details.hidden = !index.handoffs.length && !index.submissions.length;
  details.open = index.handoffs.length > 0;
  details.querySelector("summary").textContent = index.handoffs.length ? "Handoffs" : "Submitted measurements";
  for (const [i, handoff] of index.handoffs.entries()) {
    appendLink(target, "handoff/" + i, handoff.artifact + " (" +
      workerName(handoff.sender.session_id) + " → " + workerName(handoff.receiver.session_id) + ")");
  }
  if (index.handoffs.length && index.submissions.length) {
    target.append(el("h3", "Submitted measurements", "finding-group"));
  }
  for (const submission of index.submissions) {
    appendLink(target, entryRef(submission.source), submission.measurement);
  }
}
function indexRecords() {
  const details = byId("record-index");
  const entries = sessions.get(sessionId);
  details.hidden = !entries?.length;
  details.querySelector("summary").textContent = entries?.length ? "Full trace (" + entries.length + ")" : "Full trace";
  const target = byId("records");
  target.replaceChildren();
  const populate = () => {
    if (!details.open || !entries || target.childNodes.length) return;
    for (const obs of entries) {
      appendLink(target, obs.ref, "Line " + obs.record.line + ": " + obsLabel(obs));
    }
  };
  details.ontoggle = populate;
  populate();
}
function related(target, ref) {
  for (const [i, handoff] of index.handoffs.entries()) {
    if ([entryRef(handoff.sender), entryRef(handoff.receiver)].includes(ref)) {
      appendLink(target, "handoff/" + i, handoff.artifact + " handoff");
    }
  }
  for (const worker of workers.values()) {
    if (entryRef(worker.parent) === ref) appendLink(target, "worker/" + worker.child_session_id, workerName(worker.child_session_id));
  }
  for (const submission of index.submissions.filter(item => entryRef(item.source) === ref)) {
    paragraph(target, "Submitted: " + submission.measurement);
  }
}
function showFinding(target, finding, obs) {
  target.append(el("h2", finding.requirement.id));
  paragraph(target, statusName(finding.status), finding.status);
  paragraph(target, finding.detail);
  if (finding.next_action) paragraph(target, finding.next_action);
  const evidence = el("div");
  paragraph(evidence, finding.requirement.obligation);
  paragraph(evidence, statusName(finding.verifier_method) + ": " + finding.limitation);
  paragraph(evidence, finding.protocol.id + " v" + finding.protocol.version);
  paragraph(evidence, finding.protocol.sha256, "muted");
  for (const [role, item] of Object.entries(finding.evidence)) {
    paragraph(evidence, role + ": " + (item.path || "No path") + " (" + item.state + ")");
    if (item.sha256) paragraph(evidence, item.sha256, "muted");
    if (item.detail) paragraph(evidence, item.detail, "muted");
  }
  appendLink(evidence, obs.ref, "Audit record");
  const source = toolTargets.get(obs.ref);
  if (source) appendLink(evidence, source, "Triggering tool result");
  wrapDetails(target, "Criterion and evidence", evidence);
  related(target, source || obs.ref);
}
function showObservation(target, obs) {
  target.append(el("h2", obsLabel(obs)));
  if (obs.monitor_outcome === "unavailable") {
    paragraph(target, "Audit unavailable", "muted");
    const reason = run && !run.project && run.mode !== "draft"
      ? "No readable protocol at launch."
      : "The audit did not complete. The trace has no failure reason.";
    paragraph(target, reason, "muted");
  }
  for (const finding of findingsAt(obs.ref)) appendLink(target, finding.ref, statusName(finding.status), finding.status);
  const source = toolTargets.get(obs.ref);
  if (source) appendLink(target, source, "Triggering tool result");
  related(target, obs.ref);
  const block = el("div");
  paragraph(block, "Line " + obs.record.line + " / SHA-256 " + obs.record.sha256, "muted");
  block.append(el("pre", raw[sessionId][obs.id]));
  wrapDetails(target, "Raw record", block);
}

function select() {
  let ref;
  try { ref = decodeURIComponent(location.hash.slice(1)); }
  catch { return; }
  const stage = /^stage\/(\d+)$/.exec(ref);
  if (stage && index.stages[Number(stage[1])]) stageIndex = Number(stage[1]);
  let stageInfo = index.stages[stageIndex];
  if (!ref && stageInfo?.sessions.length === 1) {
    const steps = runNodes(stageInfo.sessions[0]);
    ref = (steps.find(step => step.style === "failed") || steps[0])?.ref || "";
  }
  const target = byId("selection");
  target.replaceChildren();
  const finding = findings.get(ref);
  const handoff = /^handoff\/\d+$/.test(ref) && index.handoffs[Number(ref.slice(8))];
  const requestedWorker = ref.startsWith("worker/") && ref.slice(7);
  const obs = observations.get(finding?.observation_ref || (handoff ? entryRef(handoff.sender) : ref));
  const selectedSession = obs ? sessionByRef.get(obs.ref) : requestedWorker || undefined;
  if (stageBySession.has(selectedSession)) stageIndex = stageBySession.get(selectedSession);
  stageInfo = index.stages[stageIndex];
  sessionId = stageBySession.has(selectedSession) ? selectedSession :
    (stageInfo?.sessions.length === 1 ? stageInfo.sessions[0] : undefined);
  if (finding) showFinding(target, finding, obs);
  else if (handoff) {
    target.append(el("h2", handoff.artifact));
    appendLink(target, entryRef(handoff.sender), "Sent by " + workerName(handoff.sender.session_id));
    appendLink(target, entryRef(handoff.receiver), "Received by " + workerName(handoff.receiver.session_id));
  } else if (obs) showObservation(target, obs);
  else if (requestedWorker && stageBySession.has(requestedWorker)) {
    target.append(el("h2", workerName(requestedWorker)));
    const health = workerHealth(requestedWorker);
    paragraph(target, health.text, health.style);
    if (!sessions.has(requestedWorker)) paragraph(target, "The stage records this worker. Its Pi session was not included.", "muted");
    const worker = workers.get(requestedWorker);
    if (worker) appendLink(target, entryRef(worker.parent), "Recorded parent event");
    const handoffs = index.handoffs.filter(h => [h.sender.session_id, h.receiver.session_id].includes(requestedWorker));
    for (const handoff of handoffs) appendLink(target, "handoff/" + index.handoffs.indexOf(handoff), handoff.artifact);
  } else {
    target.append(el("h2", stageInfo?.sessions.length > 1 ? "Workers" : "Trajectory"));
  }
  renderStageControls();
  const source = obs && (toolTargets.get(obs.ref) || obs.ref);
  drawTree(sessionId && sessions.has(sessionId) ? runNodes(sessionId) : stageInfo ? workerNodes(stageInfo) : [], ref, source);
  indexRecords();
}

renderProtocol();
indexFindings();
indexHandoffs();
window.addEventListener("hashchange", select);
select();
