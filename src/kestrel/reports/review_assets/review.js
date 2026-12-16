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
const sessionsByNative = new Map([...sessions].map(([id, entries]) => [
  id, new Map(entries.map(entry => [entry.id, entry]))
]));
const stageBySession = new Map(index.stages.flatMap((stage, i) => stage.sessions.map(id => [id, i])));
const workers = new Map(index.workers.map(worker => [worker.child_session_id, worker]));
const entryRef = entry => sessions.get(entry.session_id)?.find(obs => obs.id === entry.observation_id)?.ref;
const findingsByEvent = new Map();
const toolTargets = new Map();
let stageIndex = 0;
const expandedWorkers = new Set();
let treeSelection = {};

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
  const label = workers.get(id)?.label;
  if (label) return label;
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
function checkCounts(entries) {
  let failures = entries.filter(obs => obs.failed).length;
  let rechecks = 0;
  for (const obs of entries) {
    for (const [i, finding] of (obs.audit?.findings || []).entries()) {
      if (finding.status !== "failed") continue;
      if (laterPass.has(obs.ref + "/finding/" + i)) rechecks++;
      else failures++;
    }
  }
  return {failures, rechecks};
}
function workerHealth(id) {
  const trace = sessions.get(id);
  const {failures, rechecks} = checkCounts(trace);
  if (failures) return {text: failures + (failures === 1 ? " failure" : " failures"), style: "failed"};
  if (rechecks) return {text: rechecks + (rechecks === 1 ? " passing recheck" : " passing rechecks"), style: "passed"};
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

function nativeMessage(obs) {
  return JSON.parse(raw[sessionByRef.get(obs.ref)][obs.id]).message;
}
function textFrom(message) {
  if (!message) return "";
  if (typeof message.content === "string") return message.content;
  return (message.content || []).filter(block => block.type === "text")
    .map(block => block.text).join("\n");
}
function callFor(obs) {
  if (!obs.tool_call_id) return undefined;
  const byNative = sessionsByNative.get(sessionByRef.get(obs.ref));
  for (let parent = byNative.get(obs.parent_id); parent; parent = byNative.get(parent.parent_id)) {
    if (!parent.tool_calls?.some(call => call.id === obs.tool_call_id)) continue;
    return nativeMessage(parent)?.content?.find(block =>
      block.type === "toolCall" && block.id === obs.tool_call_id);
  }
}
function sameCheck(a, b) {
  return a.protocol.sha256 === b.protocol.sha256 && a.subject_id === b.subject_id &&
    a.requirement.id === b.requirement.id;
}
const earlierFailure = new Map();
const laterPass = new Map();

function relateRechecks() {
  for (const finding of findings.values()) {
    if (finding.status !== "passed") continue;
    const audit = observations.get(finding.observation_ref);
    const target = observations.get(toolTargets.get(audit.ref));
    const path = audit.audit?.changed_path;
    if (!path || !["write", "edit"].includes(target?.tool_name)) continue;
    const byNative = sessionsByNative.get(sessionByRef.get(audit.ref));
    for (let candidate = byNative.get(target.parent_id); candidate; candidate = byNative.get(candidate.parent_id)) {
      const prior = findingsAt(candidate.ref).find(item => sameCheck(finding, item));
      if (!prior) continue;
      const priorAudit = observations.get(prior.observation_ref);
      if (priorAudit.audit?.changed_path !== path) continue;
      if (prior.status === "failed" && ["write", "edit"].includes(candidate.tool_name)) {
        earlierFailure.set(finding.ref, prior.ref);
        if (!laterPass.has(prior.ref)) laterPass.set(prior.ref, finding.ref);
      }
      break;
    }
  }
}
relateRechecks();

function runNodes(id) {
  const entries = sessions.get(id) || [];
  const byNative = sessionsByNative.get(id);
  let visible = entries.filter(obs => obs.kind === "tool_result" || obs.failed ||
    (obs.kind === "verification" && !toolTargets.has(obs.ref)));
  if (!visible.length) visible = entries.filter(obs => ["user", "assistant"].includes(obs.kind));
  const visibleIds = new Set(visible.map(obs => obs.id));
  const attached = new Map();
  for (const obs of entries) {
    if (obs.tool_result_id && (obs.monitor_outcome || obs.audit)) attached.set(obs.tool_result_id, obs);
  }
  return visible.map(obs => {
    let parent = obs.parent_id;
    while (parent && !visibleIds.has(parent)) parent = byNative.get(parent)?.parent_id;
    const checks = findingsAt(obs.ref);
    const check = checks.find(f => f.status === "failed") || checks.find(f => f.status !== "passed") || checks[0];
    const audit = attached.get(obs.id);
    const monitor = audit?.monitor_outcome || obs.monitor_outcome;
    const args = callFor(obs)?.arguments;
    const path = audit?.audit?.changed_path || (typeof args?.path === "string" ? args.path : "");
    const text = check ? checkStatus(check) : obs.failed ? "Failed" :
      monitor === "unavailable" ? "Audit unavailable" : "";
    return {
      key: obs.id, parent, ref: check?.ref || (monitor === "unavailable" && audit ? audit.ref : obs.ref),
      source: obs.ref, title: [obsLabel(obs), path.split("/").at(-1)].filter(Boolean).join(" "),
      detail: text, style: check?.status || (obs.failed || monitor === "unavailable" ? "failed" : ""),
    };
  });
}

function workerNodes(stage) {
  const recorded = new Set(stage.sessions.filter(id => sessions.has(id)));
  const workerKey = id => "worker/" + id;
  const stepKey = (id, key) => JSON.stringify([id, key]);
  const paths = new Map([...recorded].map(id => [id, runNodes(id)]));
  const result = [];
  for (const [id, path] of paths) {
    const worker = workers.get(id);
    const parentId = worker?.parent.session_id;
    let parent = recorded.has(parentId) ? workerKey(parentId) : null;
    if (parent && expandedWorkers.has(parentId)) {
      const dispatch = paths.get(parentId).find(step => step.key === worker.parent.observation_id);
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

function renderTree() {
  const stage = index.stages[stageIndex];
  const nodes = stage?.sessions.length === 1 ? runNodes(stage.sessions[0]) :
    stage ? workerNodes(stage) : [];
  drawTree(nodes, treeSelection);
}

function toggleWorker(id) {
  if (expandedWorkers.has(id)) expandedWorkers.delete(id);
  else expandedWorkers.add(id);
  renderTree();
  const toggle = [...byId("canvas").querySelectorAll("button[data-worker]")]
    .find(button => button.dataset.worker === id);
  toggle?.focus({preventScroll: true});
}

function svgEl(tag, attributes) {
  const element = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, value);
  return element;
}
function drawTree(nodes, {ref, source, worker}) {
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
  const selected = points.find(p => p.data.ref === ref || p.data.source === source) ||
    points.find(p => p.data.branch && p.data.branch === worker);
  for (let point = selected; point?.parent; point = point.parent) active.add(point.data.key);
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
    const style = active.has(data.key) ? "step active" : "step";
    const control = data.branch ? el("button", undefined, style) : link(data.ref, undefined, style);
    control.title = data.title;
    if (point === selected) control.setAttribute("aria-current", "true");
    if (data.branch) {
      const expanded = expandedWorkers.has(data.branch);
      control.type = "button";
      control.dataset.worker = data.branch;
      control.setAttribute("aria-expanded", String(expanded));
      control.onclick = () => toggleWorker(data.branch);
      const indicator = el("span", expanded ? "−" : "+", "branch-toggle");
      indicator.setAttribute("aria-hidden", "true");
      control.append(indicator);
    }
    control.append(el("strong", data.title));
    if (data.detail) control.append(el("small", data.detail, data.style));
    frame.append(control);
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
  const {failures, rechecks} = checkCounts(entries);
  const unavailable = entries.filter(obs => obs.monitor_outcome === "unavailable").length;
  if (index.stages.length > 1) {
    for (const [i, item] of index.stages.entries()) {
      const button = el("button", item.name);
      button.setAttribute("aria-pressed", String(stageIndex === i));
      button.onclick = () => { location.hash = "stage/" + i; };
      target.append(button);
    }
  }
  if (stage.sessions.length > 1 && index.stages.length === 1) {
    target.append(el("strong", stage.name));
  }
  const counts = [];
  const available = stage.sessions.length - absent;
  if (stage.sessions.length > 1) counts.push(available + (available === 1 ? " trace" : " traces"));
  if (absent) counts.push(absent + (absent === 1 ? " worker listed without a trace" : " workers listed without traces"));
  if (failures) counts.push(failures + (failures === 1 ? " failure" : " failures"));
  if (rechecks) counts.push(rechecks + (rechecks === 1 ? " passing recheck" : " passing rechecks"));
  if (unavailable) counts.push(unavailable + (unavailable === 1 ? " audit unavailable" : " audits unavailable"));
  if (counts.length) target.append(el("small", counts.join(", "), "stage-count"));
}

function checkStatus(finding) {
  if (earlierFailure.has(finding.ref)) return "Passed on recheck";
  if (laterPass.has(finding.ref)) return "Failed, later passed";
  return statusName(finding.status);
}

function indexFindings(selected) {
  const target = byId("findings");
  target.replaceChildren();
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

  }
  for (const finding of findings.values()) {
    const protocol = finding.protocol;
    group(version(protocol.sha256, protocol.id, protocol.version),
      finding.subject_id, finding.requirement).events.push(finding);
  }
  const details = byId("finding-index");
  details.querySelector("summary").textContent = selected ? "Other protocol checks" : "Protocol checks";
  for (const [digest, protocol] of protocols) {
    const requirements = [...protocol.requirements.values()].filter(({subject, requirement}) =>
      !(selected?.protocol.sha256 === digest && selected.subject_id === subject &&
        selected.requirement.id === requirement.id));
    if (!requirements.length) continue;
    const heading = el("div", undefined, "finding-group");
    heading.append(el("h3", protocol.id + " v" + protocol.version));
    target.append(heading);
    for (const {subject, requirement, events} of requirements) {
      const criteria = el("div", undefined, "finding-group");
      criteria.append(el("h3", requirement.id));
      paragraph(criteria, requirement.obligation);
      paragraph(criteria, subject + " / " + requirement.verifier, "muted");
      if (!events.length) paragraph(criteria, "No finding recorded", "muted");
      for (const finding of events) {
        appendLink(criteria, finding.ref, checkStatus(finding), finding.status);
      }
      target.append(criteria);
    }
  }
  details.hidden = !target.childElementCount;
}

function indexHandoffs() {
  const target = byId("handoffs");
  const details = byId("handoff-index");
  details.hidden = !index.handoffs.length && !index.submissions.length;
  details.open = index.handoffs.length > 0;
  details.querySelector("summary").textContent = index.handoffs.length ? "Handoffs" : "Agent-reported results";
  for (const [i, handoff] of index.handoffs.entries()) {
    appendLink(target, "handoff/" + i, handoff.artifact + " (" +
      workerName(handoff.sender.session_id) + " → " + workerName(handoff.receiver.session_id) + ")");
  }
  if (index.handoffs.length && index.submissions.length) {
    target.append(el("h3", "Agent-reported results", "finding-group"));
  }
  for (const submission of index.submissions) {
    paragraph(target, submission.measurement);
    const source = observations.get(entryRef(submission.source));
    const path = callFor(source)?.arguments?.path;
    if (!findingsAt(source.ref).length) paragraph(target, "No check linked to this report.", "muted");
    appendLink(target, source.ref, path ? "View " + path.split("/").at(-1) : "View source");
  }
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
    paragraph(target, "Agent reported " + submission.measurement);
  }
}
function artifactPreview(target, title, text) {
  if (!text) return;
  const max = 8000;
  const preview = el("div");
  preview.append(el("pre", text.slice(0, max)));
  if (text.length > max) paragraph(preview, "Preview truncated.", "muted");
  wrapDetails(target, title, preview);
  target.lastElementChild.open = true;
}
function showFinding(target, finding, obs) {
  target.append(el("h2", finding.requirement.id));
  paragraph(target, checkStatus(finding), finding.status);
  paragraph(target, finding.requirement.obligation);
  paragraph(target, finding.detail);
  if (run?.protocol && finding.protocol.sha256 !== run.protocol.protocol_sha256) {
    paragraph(target, "Checked against a different protocol from the one at launch.", "failed");
  }
  const source = toolTargets.get(obs.ref);
  for (const item of Object.values(finding.evidence)) {
    if (!item.path) continue;
    if (source && obs.audit?.changed_path === item.path) {
      appendLink(target, source, "View recorded " + item.path);
    } else {
      paragraph(target, item.path + (item.state === "read" ? "" : " (" + item.state + ")"), "muted");
    }
  }
  const before = earlierFailure.get(finding.ref);
  const after = laterPass.get(finding.ref);
  if (before) appendLink(target, before, "Inspect earlier failure");
  if (after) appendLink(target, after, "Inspect passing recheck");
  if (finding.next_action && !after) paragraph(target, finding.next_action);
  paragraph(target, finding.limitation, "muted");
  related(target, source || obs.ref);
}
function showObservation(target, obs) {
  const action = observations.get(toolTargets.get(obs.ref)) || obs;
  const call = callFor(action);
  const args = call?.arguments;
  const file = typeof args?.path === "string" ? args.path : "";
  target.append(el("h2", file ? obsLabel(action) + " " + file.split("/").at(-1) : obsLabel(action)));
  if (obs.monitor_outcome === "unavailable") {
    paragraph(target, "Audit unavailable", "muted");
    const reason = run && !run.project && run.mode !== "draft"
      ? "No readable protocol at launch."
      : "The audit did not complete. The trace has no failure reason.";
    paragraph(target, reason, "muted");
  }
  if (obs.failed) paragraph(target, "Failed", "failed");
  const checks = findingsAt(obs.ref);
  for (const finding of checks) appendLink(target, finding.ref, checkStatus(finding), finding.status);
  related(target, action.ref);

  if (typeof args?.content === "string") {
    artifactPreview(target, "Written content", args.content);
  } else if (typeof args?.oldText === "string" && typeof args?.newText === "string") {
    artifactPreview(target, "Text replaced", args.oldText);
    artifactPreview(target, "Replacement text", args.newText);
  } else {
    if (typeof args?.command === "string") artifactPreview(target, "Command", args.command);
    const output = textFrom(nativeMessage(action));
    if (output) artifactPreview(target, action.kind === "tool_result" ? "Tool output" : "Message text", output);
  }
  for (const call of obs.tool_calls || []) {
    const results = sessions.get(sessionByRef.get(obs.ref))
      .filter(item => item.kind === "tool_result" && item.tool_call_id === call.id);
    if (results.length === 1) appendLink(target, results[0].ref, "View " + call.name + " result");
  }
  if (!target.querySelector("p, details")) paragraph(target, "No content recorded for this event.", "muted");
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
    ref = ([...steps].reverse().find(step => earlierFailure.has(step.ref)) ||
      steps.find(step => step.style === "failed") || steps[0])?.ref || "";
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
  if (stageInfo?.sessions.length > 1 && sessions.has(selectedSession)) {
    expandedWorkers.add(selectedSession);
    if (obs && !handoff) target.append(el("small", workerName(selectedSession)));
  }
  if (finding) showFinding(target, finding, obs);
  else if (handoff) {
    target.append(el("h2", handoff.artifact));
    appendLink(target, entryRef(handoff.sender), "Sent by " + workerName(handoff.sender.session_id));
    appendLink(target, entryRef(handoff.receiver), "Received by " + workerName(handoff.receiver.session_id));
  } else if (obs) showObservation(target, obs);
  else if (requestedWorker && stageBySession.has(requestedWorker)) {
    target.append(el("h2", workerName(requestedWorker)));
    if (sessions.has(requestedWorker)) {
      const health = workerHealth(requestedWorker);
      paragraph(target, health.text, health.style);
    } else {
      paragraph(target, "Listed in the stage index. This export contains no session record for this worker.", "muted");
    }
    const worker = workers.get(requestedWorker);
    if (worker) appendLink(target, entryRef(worker.parent), "Recorded parent event");
    const handoffs = index.handoffs.filter(h => [h.sender.session_id, h.receiver.session_id].includes(requestedWorker));
    for (const handoff of handoffs) appendLink(target, "handoff/" + index.handoffs.indexOf(handoff), handoff.artifact);
  } else {
    target.append(el("h2", stageInfo?.sessions.length > 1 ? "Workers" : "Trajectory"));
  }
  renderStageControls();
  treeSelection = {ref, source: obs && (toolTargets.get(obs.ref) || obs.ref), worker: selectedSession};
  renderTree();
  indexFindings(finding);
}

const inspectorToggle = byId("inspector-toggle");
inspectorToggle.addEventListener("click", () => {
  const inspector = byId("inspector");
  inspector.hidden = !inspector.hidden;
  inspectorToggle.setAttribute("aria-expanded", String(!inspector.hidden));
  inspectorToggle.textContent = inspector.hidden ? "Show details" : "Hide details";
});

renderProtocol();
indexHandoffs();
window.addEventListener("hashchange", select);
select();
