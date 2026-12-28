import {createContext, useContext, useEffect, useRef, useState, type MouseEvent, type ReactNode} from "react";
import {
  agentLinkStyle, defaultExperimentFilters, ExperimentControls, ExperimentOverview, ExperimentRunDetails, includesRun,
  experimentGroupKeys, experimentGroupName,
  revealRun, visibleExperimentRuns, type ExperimentFilters,
} from "./experiment";
import {createRoot} from "react-dom/client";
import {Button} from "@future-house/feathers/components/button";
import {Card, CardContent, CardHeader} from "@future-house/feathers/components/card";
import {Collapsible, CollapsibleContent, CollapsibleTrigger} from "@future-house/feathers/components/collapsible";
import {ChevronDown, ChevronRight, RightPanelClose, RightPanelOpen} from "@future-house/feathers/icons";
import {
  actionPath, assessmentName, bashCommand, callFor, checkCounts, checkedSpans, undeclaredActivity,
  addMarks, coverage, coverageDocument, coverageSummary, evidenceMarks, viewState, type Mark, type ViewState,
  capture, checkStatus, linearSessions, completionFindings,
  earlierFailure, entryRef, experiment, findingGroups, findings,
  compliance, deliveries, findingsAt, followUpChecks, proposalChecks, index, label, laterPass, missingRoot, monitorAt, monitorLabel, observations,
  obsLabel, record, statusName, submissionAt, summaries, versions,
  recordedText, run, runNodes, sessionByRef, sessions, stageBySession, toolTargets,
  sessionTotals, uncheckedCommands, verdictName, workerHealth, workerName, workerNodes, workers, type Finding, type Observation,
  type AuditFinding, type Entry, type Stage, type Step, type SubmissionVersion,
} from "./record";

type Point = {
  data: Step | {key: null};
  parent: Point | null;
  x: number;
  y: number;
  descendants(): Point[];
  links(): {source: Point; target: Point}[];
};

type TreeLayout = {
  (root: Point): Point;
  nodeSize(size: [number, number]): TreeLayout;
  separation(distance: (left: Point, right: Point) => number): TreeLayout;
};

// The vendored d3-hierarchy script loads before this bundle.
declare const d3: {
  hierarchy(data: Point["data"], children: (data: Point["data"]) => Step[] | undefined): Point;
  tree(): TreeLayout;
};

const hrefFor = (id: string) => "#" + encodeURIComponent(id);

function RecordLink({id, children, className}: {id: string | undefined; children: ReactNode; className?: string}) {
  return id ? <p><a href={hrefFor(id)} className={className}>{children}</a></p> : null;
}

// Viewed marks come only from opening a finding's evidence, never from folding or scrolling.
const ReviewMarks = createContext<{marks: readonly Mark[]; open: (marks: Mark[]) => void}>(
  {marks: [], open: () => {}});

const viewNames: Record<ViewState, string> = {
  viewed: "Viewed at the current checksum",
  stale: "Viewed at a different checksum",
  not_viewed: "Not viewed",
};

function Disclosure({id, title, defaultOpen, onOpenChange, children}: {
  id?: string;
  title: string;
  defaultOpen?: boolean;
  onOpenChange?: (open: boolean) => void;
  children: ReactNode;
}) {
  return (
    <Collapsible id={id} defaultOpen={defaultOpen} onOpenChange={onOpenChange} className="disclosure">
      <CollapsibleTrigger asChild>
        <Button type="button" variant="ghost" size="sm" className="disclosure-trigger">
          <ChevronRight aria-hidden="true" />
          {title}
        </Button>
      </CollapsibleTrigger>
      <CollapsibleContent className="disclosure-body">{children}</CollapsibleContent>
    </Collapsible>
  );
}

function RunTitle() {
  if (experiment) return <h1 className="experiment-title">{experiment.title}</h1>;
  if (capture) return <section id="protocol" aria-label="Local session capture">
    <h1>Local harness observation</h1>
    <p>Scanned <time dateTime={capture.observed_at}>{new Date(capture.observed_at).toLocaleString()}</time></p>
    <Disclosure title="Capture coverage">
      <EvidenceTable headings={["Harness", "Sources", "Sessions", "Observations", "Unavailable"]}
        rows={capture.stores.map(row => ({key: row.harness, cells: [
          row.harness, row.stores_found ? row.sources : "Store missing",
          row.sessions, row.observations, row.unavailable,
        ]}))} />
      <p className="muted">Coverage follows records saved by each harness. Reload to view a newer scan.</p>
    </Disclosure>
  </section>;
  const protocol = run?.protocol || record.findings[0]?.protocol;
  const mode = run && {confirm: "confirmation", explore: "exploration", draft: "protocol draft"}[run.mode];
  return (
    <section id="protocol" aria-label="Run and protocol">
      <div className="protocol-line">
        <h1>
          {protocol ? protocol.id + " v" + protocol.version : "Trajectory"}
          {mode && <> <small className="font-normal">({mode})</small></>}
        </h1>
        {label && <small>({label})</small>}
      </div>
    </section>
  );
}

function ProtocolCompliance() {
  if (capture || linearSessions.size) return null;
  if (!compliance) return (
    <section aria-label="Final protocol compliance" className="final-compliance">
      <h2>Final protocol compliance</h2>
      <p className="muted">No protocol receipt to score.</p>
    </section>
  );
  const {passed, failed, unresolved, applicable, not_applicable, accepted_deviations,
    percent, requirements} = compliance;
  const displayPercent = percent == null ? "" : Math.floor(percent * 10) / 10 + "%";
  const awaitingDelivery = !!run?.confirmation_checks && !deliveries.length;
  return (
    <section aria-label="Final protocol compliance" className="final-compliance">
      <h2>Final protocol compliance</h2>
      {percent == null ? <p>No applicable required checks to score.</p> :
        <p><strong>{displayPercent}</strong> ({passed} of {applicable} applicable required checks passed)</p>}
      {applicable > 0 && <p>
        {[failed + " failed", unresolved + " unresolved",
          accepted_deviations ? accepted_deviations + " accepted within failed" : null].filter(Boolean).join(", ")}
      </p>}
      {awaitingDelivery && <p>Delivered bytes await verification.</p>}
      {requirements.length > 0 && <Disclosure title="Compliance evidence">
        <p>Unresolved and failed checks stay in the denominator. Only bound passes earn credit.</p>
        <p>Supported inapplicability is excluded ({not_applicable}). Recommended checks and coverage gaps fall outside the required checks.</p>
        {index.submissions.length > 0 && <p>Recorded submissions identify versions within the run.
          Delivery receipts identify bytes captured separately by the harness.</p>}
        <EvidenceTable headings={["Required check", "Result and reason"]}
          rows={requirements.map(row => ({
            key: JSON.stringify([row.subject, row.requirement]),
            cells: [
              <>{row.requirement}<br /><small>{row.subject}</small></>,
              <><strong>{statusName(row.status)}</strong>
                {row.accepted_deviation && <small className="block">Accepted deviation</small>}
                {row.reasons.map(reason => <small key={reason} className="block">{assessmentName(reason)}</small>)}
                {row.bindings.includes("delivered") && <small className="block">Delivered bytes matched</small>}
                {row.bindings.includes("recorded") && <small className="block">Recorded version matched</small>}
                {row.checks.map((ref, i) =>
                  <RecordLink key={ref} id={ref}>{row.checks.length === 1 ? "View check" : "View check " + (i + 1)}</RecordLink>
                )}
                {row.workspace_check && !row.checks.includes(row.workspace_check) &&
                  <RecordLink id={row.workspace_check}>View workspace check</RecordLink>}
              </>,
            ],
          }))} />
      </Disclosure>}
    </section>
  );
}

function FindingOutcome({finding}: {finding: AuditFinding}) {
  const outcome = finding.outcome;
  return (
    <>
      <span className={finding.status}>{statusName(finding.status)}</span>
      {outcome && outcome.assessment !== "determined" &&
        <small className="block">{assessmentName(outcome.assessment)}</small>}
    </>
  );
}

function CompletionChecks() {
  const completion = run?.confirmation_checks;
  if (!completion) return null;
  const findings = completionFindings;
  const required = findings.filter(item => item.requirement.level === "required");
  const accepted = required.filter(item => item.disposition?.decision === "accepted").length;
  const title = completion.status === "complete" ?
    (accepted ? "Workspace complete with accepted deviations" : "Workspace confirmation complete") :
    "Workspace confirmation incomplete";
  return (
    <Disclosure title={title}>
      {completion.assessment && <p>{assessmentName(completion.assessment)}</p>}
      {completion.detail && <p>{completion.detail}</p>}
      {findings.length > 0 && <EvidenceTable headings={["Workspace check", "Outcome"]}
        rows={findings.map(item => ({
          key: item.ref,
          cells: [<>{item.requirement.id}<small className="block">{item.subject_id}</small></>,
            <><a href={hrefFor(item.ref)}><FindingOutcome finding={item} /></a>
              {item.disposition && <small className="block">{statusName(item.disposition.decision)} deviation</small>}</>],
        }))} />}
    </Disclosure>
  );
}

function ReviewOutcomes({stage}: {stage?: Stage}) {
  const ids = stage?.sessions ?? [];
  const entries = ids.flatMap(id => sessions.get(id) ?? []);
  const {executionErrors, denials, failures, passes, rechecks} = checkCounts(entries);
  const monitorLabels = entries.map(monitorLabel);
  const unresolved = new Map<string, number>();
  for (const item of record.findings.filter(f => f.observation_ref && ids.includes(sessionByRef.get(f.observation_ref) ?? ""))) {
    const outcome = item.outcome;
    if (outcome?.verdict === "undetermined") {
      unresolved.set(outcome.assessment, (unresolved.get(outcome.assessment) ?? 0) + 1);
    }
  }
  const counts = [
    ["Passed checks", passes],
    ["Failed checks", failures],
    ["Passing rechecks", rechecks],
    ["Execution errors", executionErrors],
    ["Actions denied by permissions", denials],
    ...[...unresolved].map(([state, count]) => [assessmentName(state), count] as const),
    ["No check configured", monitorLabels.filter(label => label === "No check configured").length],
    ["No applicable check", monitorLabels.filter(label => label === "No applicable check").length],
    ["No matching check recorded", monitorLabels.filter(label => label === "No matching check recorded").length],
    ["Audits unavailable", monitorLabels.filter(label => label === "Audit unavailable").length],
    ["Worker traces missing", ids.filter(id => !sessions.has(id)).length],
  ] as const;
  const alerts = [
    run?.exit_code ? "Pi exited with code " + run.exit_code + "." : "",
    missingRoot ? "Primary Pi trace missing." : "",
    run && !run.project?.outputs?.length ? "Output coverage was not declared at launch." : "",
    run?.project_drift_at_exit || (run?.protocol &&
      record.findings.some(f => f.protocol.sha256 !== run?.protocol?.protocol_sha256))
      ? "Protocol drift recorded." : "",
    record.sources?.some(source => source.ignored_partial_tail)
      ? "A Pi trace ends with an incomplete record." : "",
  ].filter(Boolean);
  const rows = counts.filter(([, count]) => count > 0)
    .map(([label, count]) => ({key: label, cells: [label, count]}));
  if (!rows.length && !alerts.length && run?.exit_code !== 0) return null;
  return (
    <section className="review-outcomes" aria-label="Recorded outcomes">
      {run?.exit_code === 0 && <p>Pi exited with code 0.</p>}
      {rows.length > 0 && <Disclosure title={index.stages.length > 1 ? "Stage outcomes" : "Recorded outcomes"} defaultOpen>
        <EvidenceTable headings={["Outcome", "Count"]} rows={rows} />
      </Disclosure>}
      {alerts.map(alert => <p className="failed" key={alert}>{alert}</p>)}
    </section>
  );
}

function Tree({nodes, selectedRef, source, worker, expanded, onToggle, onUnfold, onSelect}: {
  nodes: Step[];
  selectedRef: string;
  source?: string;
  worker?: string;
  expanded: ReadonlySet<string>;
  onToggle: (id: string) => void;
  onUnfold: (id: string) => void;
  onSelect: (event: MouseEvent<HTMLAnchorElement>) => void;
}) {
  if (!nodes.length) return <p className="muted">No recorded steps.</p>;
  const width = 174, height = 58, row = 90;
  const children = new Map<string | null, Step[]>();
  for (const step of nodes) {
    if (!children.has(step.parent)) children.set(step.parent, []);
    children.get(step.parent)!.push(step);
  }
  const root = d3.hierarchy({key: null}, data => children.get(data.key));
  // Use the same minimum distance across branches as between siblings.
  d3.tree().nodeSize([width + 22, row]).separation(() => 1)(root);
  const points = root.descendants().slice(1) as (Point & {data: Step})[];
  const min = Math.min(...points.map(point => point.x));
  const max = Math.max(...points.map(point => point.x));
  const y = (point: Point) => point.y - row + 12;
  const x = (point: Point) => point.x - min + width / 2 + 8;
  const selected = points.find(point => point.data.ref === selectedRef || point.data.source === source) ??
    points.find(point => point.data.branch && point.data.branch === worker);
  const active = new Set<string | null>();
  for (let point: Point | null | undefined = selected; point?.parent; point = point.parent) {
    active.add(point.data.key);
  }
  return (
    <svg width={max - min + width + 16} height={Math.max(...points.map(y)) + height + 12}
      aria-label="Recorded branches">
      {root.links().filter(edge => edge.source !== root).map(({source, target}) => {
        const top = y(source) + height, bottom = y(target), middle = (top + bottom) / 2;
        return <path key={target.data.key}
          d={`M${x(source)} ${top} V${middle} H${x(target)} V${bottom}`}
          className={active.has(source.data.key) && active.has(target.data.key) ? "active" : undefined} />;
      })}
      {points.map(point => {
        const {data} = point;
        const branch = data.branch;
        const open = branch ? expanded.has(branch) : false;
        const props = {
          className: active.has(data.key) ? "step active" : "step",
          title: data.title,
          "aria-current": point === selected ? true : undefined,
        };
        const text = <><strong>{data.title}</strong>{data.detail && <small className={data.style}>{data.detail}</small>}</>;
        return (
          <foreignObject key={data.key} x={x(point) - width / 2} y={y(point)} width={width} height={height}>
            {data.fold ? (
              <Button type="button" variant="outline" {...props} className={props.className + " folded"}
                aria-expanded={false} onClick={() => onUnfold(data.fold!.id)}>
                <ChevronRight aria-hidden="true" className="branch-toggle" />
                {text}
              </Button>
            ) : branch ? (
              <Button type="button" variant="outline" {...props} data-worker={branch}
                aria-expanded={open} onClick={() => onToggle(branch)}>
                {open ? <ChevronDown aria-hidden="true" className="branch-toggle" /> :
                  <ChevronRight aria-hidden="true" className="branch-toggle" />}
                {text}
              </Button>
            ) : (
              <Button asChild variant="outline" {...props}>
                <a href={hrefFor(data.ref)} onClick={onSelect}
                  style={agentLinkStyle(experimentRunsBySession.get(sessionByRef.get(data.source) ?? "")?.agent)}>
                  {text}
                </a>
              </Button>
            )}
          </foreignObject>
        );
      })}
    </svg>
  );
}

function Related({id}: {id: string}) {
  return (
    <>
      {index.handoffs.map((handoff, i) =>
        [entryRef(handoff.sender), entryRef(handoff.receiver)].includes(id) &&
          <RecordLink key={i} id={"handoff/" + i}>{handoff.artifact} handoff</RecordLink>
      )}
      {index.workers.filter(worker => entryRef(worker.parent) === id).map(worker =>
        <RecordLink key={worker.child_session_id} id={"worker/" + worker.child_session_id}>
          {workerName(worker.child_session_id)}
        </RecordLink>
      )}
      {(submissionAt.get(id) ?? []).map(i => <SubmissionDetails key={i} number={i} />)}
    </>
  );
}

function FindingDetails({finding, obs}: {finding: Finding; obs?: Observation}) {
  const source = obs && toolTargets.get(obs.ref);
  const before = earlierFailure.get(finding.ref);
  const after = laterPass.get(finding.ref);
  return (
    <>
      {!obs && <p className="muted">Workspace check at completion</p>}
      <p><FindingOutcome finding={finding} /></p>
      {verdictName(finding) && <p>{verdictName(finding)}</p>}
      <p>{finding.requirement.obligation}</p>
      <p>{finding.detail}</p>
      <CheckedSpans finding={finding} />
      {run?.protocol && finding.protocol.sha256 !== run.protocol.protocol_sha256 &&
        <p className="failed">Checked against a different protocol from the one at launch.</p>}
      {source && observations.has(source) && <ActionDetails action={observations.get(source)!} />}
      {source && <RecordLink id={source}>View audited action</RecordLink>}
      <ScientificDisposition finding={finding} />
      <MetricComparison finding={finding} />
      <CheckEvidence id={finding.ref} finding={finding} />
      {obs?.advisory && <Disclosure title="Advice delivered" defaultOpen>
        <p>{obs.advisory.message.replace(/^Kestrel verification \(advisory\):\n/, "")}</p>
        {!after && <small>No passing recheck recorded.</small>}
      </Disclosure>}
      {obs && <EventMeasurements obs={obs} />}
      {versions.submissions.map((result, i) => result.check === finding.ref &&
        <RecordLink key={i} id={entryRef(index.submissions[i].source)}>View linked submission</RecordLink>)}
      {before && <RecordLink id={before}>Inspect earlier failure</RecordLink>}
      {after && <RecordLink id={after}>Inspect passing recheck</RecordLink>}
      {finding.next_action && !after && <p>{finding.next_action}</p>}
      {obs && <Related id={source ?? obs.ref} />}
    </>
  );
}

function CheckedSpans({finding}: {finding: AuditFinding}) {
  // Only byte ranges tied to fingerprinted evidence are shown; the evidence table is unchanged.
  return checkedSpans(finding).map(span =>
    <p key={[span.role, span.start, span.end].join("/")} className="checked-span">
      Checked span: <code>{span.path}</code>, line {span.line}, bytes {span.start}–{span.end}
      <small className="block" title={"sha256 " + span.sha256}>Captured version {span.sha256.slice(0, 12)}</small>
    </p>);
}

function UndeclaredActivity({stage}: {stage?: Stage}) {
  if (!stage) return null;
  const {writes, between} = undeclaredActivity(stage.sessions);
  if (!writes.length && !between.length) return null;
  return (
    <Disclosure id="undeclared-activity" title="Undeclared activity">
      <p className="muted">Observations from the trace, not inferred agent decisions.</p>
      {writes.length > 0 && <EvidenceTable headings={["Write outside declared evidence", "Record"]}
        rows={writes.map(write => ({key: write.ref, cells: [
          <code>{write.path || "Path not recorded"}</code>,
          <><a href={hrefFor(write.ref)}>View write</a>
            <small className="block">{write.basis === "monitor"
              ? "Monitor recorded no check for this path."
              : "No saved audit; path absent from the evidence of saved checks."}</small></>,
        ]}))} />}
      {between.length > 0 && <EvidenceTable headings={["Between failure and recheck", "Recorded actions"]}
        rows={between.map(item => ({key: item.failure, cells: [
          <><a href={hrefFor(item.failure)}>Failed check</a>{" → "}<a href={hrefFor(item.recheck)}>Recheck</a></>,
          item.actions.length ? item.actions.map(ref => {
            const obs = observations.get(ref)!;
            return <RecordLink key={ref} id={ref}>{[obsLabel(obs), obs.workspace_path].filter(Boolean).join(" ")}</RecordLink>;
          }) : <small>No tool result recorded between them.</small>,
        ]}))} />}
    </Disclosure>
  );
}

function ScientificDisposition({finding}: {finding: Finding}) {
  const disposition = finding.disposition;
  if (!disposition) return null;
  const views = coverage?.dispositions[finding.ref];
  return (
    <EvidenceTable headings={["Scientific disposition", "Record"]} rows={[
      {key: "decision", cells: ["Decision", statusName(disposition.decision)]},
      {key: "impact", cells: ["Scientific impact", disposition.impact]},
      {key: "rationale", cells: ["Rationale", disposition.rationale]},
      {key: "reviewer", cells: ["Reviewer", disposition.reviewer]},
      {key: "protocol", cells: ["Original protocol", finding.protocol.id + " v" + finding.protocol.version]},
      ...(disposition.amendment ? [{key: "amendment", cells: ["Amendment",
        <>v{disposition.amendment.version} {disposition.amendment.change}</>]}] : []),
      ...(views ? [{key: "viewed", cells: ["Evidence in supplied coverage", <>{viewNames[views.status]}
        {Object.entries(views.evidence).map(([role, state]) =>
          <small key={role} className="block">{statusName(role)}: {viewNames[state]}</small>)}</>]}] : []),
    ]} />
  );
}

function MetricComparison({finding}: {finding: AuditFinding}) {
  if (!finding.comparisons?.length) return null;
  return (
    <EvidenceTable headings={["Measure", "Reported", "Rerun", "Result"]} rows={finding.comparisons.map(row => ({
      key: row.name,
      cells: [row.name, row.reported.toPrecision(5), row.reproduced.toPrecision(5),
        <span title={"Absolute tolerance " + row.absolute_tolerance}
          className={row.within_tolerance ? "passed" : "failed"}>
          {row.within_tolerance ? "Agrees" : "Differs"}
        </span>],
    }))} />
  );
}

function CheckEvidence({id, finding}: {id: string; finding: AuditFinding}) {
  const {marks, open} = useContext(ReviewMarks);
  const views = viewState(id, finding, marks).evidence;
  return (
    <Disclosure title="Evidence and limits" onOpenChange={opened => opened && open(evidenceMarks(id, finding))}>
      <EvidenceTable headings={["Input", "File"]} rows={Object.entries(finding.evidence).map(([role, item]) => ({
        key: role,
        cells: [statusName(role), item.path ?
          <>{item.path}{item.state !== "read" && <> ({statusName(item.state)})</>}
            {item.sha256 && <small className="block">SHA-256 {item.sha256}</small>}
            {item.detail && <small className="block">{item.detail}</small>}
            {views[role] && <small className="block">{viewNames[views[role]]}</small>}</> :
          statusName(item.state)],
      }))} />
      <p className="muted">{finding.limitation}</p>
    </Disclosure>
  );
}

function ReviewCoverage() {
  const {marks} = useContext(ReviewMarks);
  const {total, viewed, stale} = coverageSummary(marks);
  if (!total) return null;
  function download() {
    const blob = new Blob([JSON.stringify(coverageDocument(marks), null, 2) + "\n"], {type: "application/json"});
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = "review-coverage.json";
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 0);
  }
  return (
    <section aria-label="Review coverage" className="review-coverage">
      <p>Evidence viewed for {viewed} of {total} {total === 1 ? "finding" : "findings"}
        {stale > 0 && <>; {stale} viewed only at a different checksum</>}</p>
      <Button type="button" variant="outline" size="sm" onClick={download}>Download review coverage</Button>
    </section>
  );
}

function AnalysisBoundaries() {
  const boundaries = run?.project?.protocol.analysis_boundaries;
  if (!boundaries?.length) return null;
  const required = new Set(run?.project?.protocol.requirements
    .filter(requirement => requirement.level === "required").map(requirement => requirement.id));
  const selected = new Set(run?.approval?.gates);
  return (
    <Disclosure title="Analysis boundaries" defaultOpen>
      <EvidenceTable headings={["Scope and handoff", "Independent checks"]} rows={boundaries.map(boundary => ({
        key: boundary.id,
        cells: [<><strong>{boundary.handoff === "approval" ? "Scientist approval" : "Delivery"}</strong>
          <div>{boundary.scope}</div></>,
          <>{boundary.checks.map(check => <div key={check}>
            {check} <small>{selected.has(boundary.id) ? "Selected gate" :
              required.has(check) ? "Required by protocol" : "Advisory"}</small>
          </div>)}</>],
      }))} />
      {run?.preflight?.detail && <p>{run.preflight.detail}</p>}
    </Disclosure>
  );
}

function ProposalReviews() {
  const reviews = run?.proposal_reviews;
  if (!reviews?.length) return null;
  const harness = {codex: "Codex", "claude-code": "Claude Code", antigravity: "Antigravity App"};
  const feedback = {
    emitted: "Returned by hook", unchanged: "Unchanged", budget: "Context allowance used",
    unavailable: "Feedback unavailable",
  };
  return (
    <Disclosure title="Desktop proposal reviews" defaultOpen>
      <EvidenceTable headings={["Harness", "Audit", "Model context"]} rows={reviews.map((row, i) => ({
        key: String(i),
        cells: [
          harness[row.harness],
          <>
            {row.checks.detail ?? (row.checks.status === "complete" ? "Complete" : "Incomplete")}
            {row.checks.audit?.findings.map((finding, j) =>
              <div key={j}><a href={hrefFor("proposal/" + i + "/" + j)}>
                {finding.requirement.obligation}
              </a> <span className={finding.status}>{statusName(finding.status)}</span></div>
            )}
          </>,
          <>{feedback[row.feedback]} ({row.context_bytes} bytes)
            {row.delivery === "recorded" && <div>Recorded in native trace</div>}
            {row.delivery === "missing" && <div>Missing from supplied native trace</div>}
          </>,
        ],
      }))} />
    </Disclosure>
  );
}

function FollowUpChecks() {
  if (!followUpChecks.size) return null;
  return (
    <Disclosure title="Additional checks" defaultOpen>
      <EvidenceTable headings={["Check and subject", "Result"]} rows={[...followUpChecks].map(([ref, finding]) => ({
        key: ref,
        cells: [<><a href={hrefFor(ref)}>{finding.requirement.obligation}</a>
          <small className="block">{finding.subject_id}</small></>,
          <span className={finding.status}>{statusName(finding.status)}</span>],
      }))} />
    </Disclosure>
  );
}

function Preview({title, text}: {title: string; text: string}) {
  if (!text) return null;
  const max = 8000;
  return (
    <Disclosure title={title}>
      <pre>{text.slice(0, max).replace(/\b[0-9a-f]{64}\b/gi, "[fingerprint omitted]")}</pre>
      {text.length > max && <p className="muted">Preview truncated.</p>}
    </Disclosure>
  );
}

function ExecutionError({output}: {output: string}) {
  const missingModule = output.match(/ModuleNotFoundError: No module named ['"]([\w.-]+)['"]/);
  const exitCode = output.match(/Command exited with code (\d+)/);
  if (missingModule) return <p>Python could not import <code>{missingModule[1]}</code>.</p>;
  if (exitCode) return <p>The command exited with code {exitCode[1]}.</p>;
  return null;
}

function ActionDetails({action}: {action: Observation}) {
  const command = bashCommand(action);
  const path = actionPath(action);
  return <>
    {command && <pre className="action-command" aria-label="Executed command">{command}</pre>}
    {path && <p className="action-path">File <code>{path}</code></p>}
    {action.tool_exit_code != null && <p>Exit code {action.tool_exit_code}</p>}
  </>;
}

function ObservationDetails({obs, action}: {obs: Observation; action: Observation}) {
  const args = callFor(action)?.arguments;
  const output = recordedText(action);
  const checks = findingsAt(obs.ref);
  const results = (obs.tool_calls ?? []).flatMap(call => {
    const entries = sessions.get(sessionByRef.get(obs.ref)!) ?? [];
    const matching = entries.filter(item => item.kind === "tool_result" && item.tool_call_id === call.id);
    return matching.length === 1 ? [{ref: matching[0].ref, name: call.name}] : [];
  });
  const path = actionPath(action) ?? "";
  const command = bashCommand(action);
  const prose = /\.(md|txt)$/i.test(path);
  const preview = prose && action.tool_name === "write" && typeof args?.content === "string"
    ? args.content : (action.tool_name === "read" && prose) || ["assistant", "user"].includes(action.kind)
      ? output : "";
  const monitors = obs.monitor_outcome ? [obs] : monitorAt.get(action.ref) ?? [];
  return (
    <>
      <ActionDetails action={action} />
      {action.kind === "tool_result" && !path && !command && action.tool_exit_code == null &&
        !obs.failed && !obs.artifact && !checks.length && !monitors.length &&
        <p className="muted">Command and file details unavailable for this step.</p>}
      {monitors.map(monitor => monitorLabel(monitor) && (
        <div key={monitor.ref}>
          <p className={monitor.monitor_outcome === "unavailable" ? "failed" : "muted"}>{monitorLabel(monitor)}</p>
          <p className="muted">{monitorReason(monitor)}</p>
          {monitor.ref === obs.ref && action.ref !== obs.ref && <RecordLink id={action.ref}>View monitored action</RecordLink>}
        </div>
      ))}
      {obs.tool_denial && <p>Permission denied. The action did not run. The harness recorded <code>{obs.tool_denial}</code>.</p>}
      {obs.failed && !obs.tool_denial && <p className="failed">Execution error</p>}
      {obs.failed && !obs.tool_denial && action.kind === "tool_result" && action.tool_exit_code == null &&
        <ExecutionError output={output} />}
      {command && <Preview title="Command output" text={output} />}
      {checks.map(finding => <RecordLink key={finding.ref} id={finding.ref} className={finding.status}>{checkStatus(finding)}</RecordLink>)}
      <Related id={action.ref} />
      <Preview title={prose ? "Document excerpt" : "Message"} text={preview} />
      {obs.artifact && <p>Version captured after {obs.artifact.operation} of {obs.artifact.path}.</p>}
      {obs.artifact && <RecordLink id={action.ref}>View tool result</RecordLink>}
      <EventMeasurements obs={obs} />
      {results.map(result => <RecordLink key={result.ref} id={result.ref}>View {result.name} result</RecordLink>)}

    </>
  );
}

function WorkerDetails({id}: {id: string}) {
  const experimentRun = experiment?.runs.find(row => row.session === id);
  if (experimentRun) return <ExperimentRunDetails run={experimentRun} />;
  const worker = workers.get(id);
  const health = sessions.has(id) ? workerHealth(id) : undefined;
  return (
    <>
      {health ? <p className={health.style}>{health.text}</p> :
        <p className="muted">Listed in the stage index. This export contains no session record for this worker.</p>}
      {worker && <RecordLink id={entryRef(worker.parent)}>Recorded parent event</RecordLink>}
      <Coverage id={id} />
      <SessionUsage id={id} />
      {index.handoffs.map((handoff, i) =>
        [handoff.sender.session_id, handoff.receiver.session_id].includes(id) &&
          <RecordLink key={i} id={"handoff/" + i}>{handoff.artifact}</RecordLink>
      )}
    </>
  );
}

function FindingIndex() {
  const protocols = findingGroups();
  if (!protocols.length) return null;
  return (
    <Disclosure id="finding-index" title="Protocol checks">
      {protocols.map(({digest, id, version, groups}) => (
        <div key={digest} className="finding-group">
          <h3>{id} v{version}</h3>
          {groups.map(({subject, requirement, events}) => (
            <div key={JSON.stringify([subject, requirement.id])} className="finding-group">
              <h3>{requirement.id}</h3>
              <p>{requirement.obligation}</p>
              <p className="muted">{subject} / {requirement.verifier}</p>
              {!events.length && <p className="muted">No finding recorded</p>}
              {events.map(finding => <RecordLink key={finding.ref} id={finding.ref} className={finding.status}>{checkStatus(finding)}</RecordLink>)}
            </div>
          ))}
        </div>
      ))}
    </Disclosure>
  );
}

const handoffStatus = {
  match: "Captured endpoint versions match.",
  mismatch: "Captured endpoint versions differ.",
  unknown: "One or both endpoint captures are unavailable.",
};

function HandoffIndex() {
  if (!index.handoffs.length) return null;
  return (
    <Disclosure id="handoff-index" title="Handoffs">
      {index.handoffs.map(({artifact, sender, receiver}, i) =>
        <RecordLink key={i} id={"handoff/" + i}>
          {artifact} ({workerName(sender.session_id)} → {workerName(receiver.session_id)})
          {" "}{handoffStatus[versions.handoffs[i].status]}
        </RecordLink>
      )}
    </Disclosure>
  );
}

function ScopedDecisionDetails({decision}: {
  decision: NonNullable<(typeof deliveries)[number]["scoped_decision"]>;
}) {
  const {disposition, reason, request, assessment, audit} = decision;
  const outcome = {accepted: "Accepted for downstream use", review_required: "Review required",
    failed: "Submission failed"}[disposition];
  const scopedReasons: Record<string, string> = {
    applicable_supporting_evidence: "Applicable evidence supports the claim.",
    applicable_conflicting_evidence: "Applicable evidence conflicts with the claim.",
    only_out_of_scope_evidence: "Relevant evidence comes from outside the declared context.",
    no_active_relevant_evidence: "The selected snapshot contains no relevant evidence.",
  };
  const proposal = request?.proposal;
  return <div className="submission-check">
    <h5>{outcome}</h5>
    <p>{scopedReasons[reason] ?? reason}</p>
    <p>Proposed artifact <code>{decision.artifact_sha256}</code></p>
    {proposal && <p>{proposal.claim.id} reports {proposal.claim.outcome} as {proposal.value}
      {" "}in {proposal.claim.context}.</p>}
    {request && <p>{request.settings.system}
      {request.settings.perturbation && <> under {request.settings.perturbation}</>}
      {request.settings.control && <> compared with {request.settings.control}</>}.</p>}
    {assessment && <p>{assessment.engine} found {Object.keys(assessment.supporting_groups).length}
      {" "}supporting and {Object.keys(assessment.conflicting_groups).length} conflicting independent groups.</p>}
    {request?.evidence.map(item => {
      const check = audit?.findings.find(finding => finding.subject_id === item.id);
      const supports = Object.values(assessment?.supporting_groups ?? {}).some(ids => ids.includes(item.id));
      const conflicts = Object.values(assessment?.conflicting_groups ?? {}).some(ids => ids.includes(item.id));
      const relation = supports ? "Supports" : conflicts ? "Conflicts" :
        assessment?.excluded.includes(item.id) ? "Excluded from assessment" : "Assessment unavailable";
      return <details key={item.id}>
        <summary>{item.id} — {relation}</summary>
        <p>{item.outcome} reported as {item.value} in {item.context}. Group {item.group}.</p>
        {item.attributed_to && <p>Interpretation by {item.attributed_to}</p>}
        <p>{item.source.uri} <code>{item.source.sha256}</code> at byte {item.start}</p>
        <blockquote>{item.quote}</blockquote>
        {check && <p>{check.detail}</p>}
      </details>;
    })}
  </div>;
}

function SubmissionIndex() {
  if (!index.submissions.length && !deliveries.length) return null;
  return (
    <section aria-labelledby="submission-heading" className="submission-index">
      <h3 id="submission-heading">Submissions</h3>
      {index.submissions.map((_, i) => <Card key={i} className="submission-card">
        <CardContent><SubmissionDetails number={i} /></CardContent>
      </Card>)}
      {deliveries.map((delivery, i) => <Card key={"delivery/" + i} className="submission-card">
        <CardContent>
          <h4>{delivery.artifact}</h4>
          <p>Receipt recorded <time>{delivery.recorded_at}</time></p>
          {delivery.rejection && <p className="failed">{delivery.rejection}</p>}
          {delivery.scoped_decision && <ScopedDecisionDetails decision={delivery.scoped_decision} />}
          <SubmissionEvidence result={versions.deliveries[i]} />
        </CardContent>
      </Card>)}
    </section>
  );
}

const monitorReasons: Record<string, string> = {
  manifest_unreadable: "The configured manifest could not be read at the time of the audit.",
  manifest_invalid: "The configured manifest could not be parsed.",
  path_undeclared: "The run protocol named no check for this file.",
  no_applicable_check: "No declared criterion applied to this change.",
  audit_launch_failed: "The audit process could not be launched or completed.",
  audit_nonzero_exit: "The audit process exited with an error.",
  audit_interrupted: "The audit process was interrupted or timed out.",
  audit_output_truncated: "The audit output exceeded the capture limit.",
  invalid_audit_record: "The audit returned an invalid record.",
  codex_handoff_receipt_missing: "Kestrel could not link a usable handoff receipt to this completed turn.",
  codex_handoff_evidence_missing: "At least one handoff check lacks readable evidence or a conclusive result.",
};

function monitorReason(obs: Observation) {
  return monitorReasons[obs.monitor_reason ?? ""] ?? (obs.monitor_outcome === "no_matching_subject"
    ? "No matching protocol check was recorded."
    : "The audit did not complete. This trace has no recorded reason.");
}

function ModelEvidence({obs}: {obs: Observation}) {
  const signal = obs.model_telemetry;
  const identity = (provider?: string | null, model?: string | null) =>
    provider || model ? `${provider ?? "Provider unrecorded"} / ${model ?? "Model unrecorded"}` : "Unrecorded";
  return <EvidenceTable headings={["Model telemetry", "Saved trace"]} rows={[
    {key: "request", cells: ["Requested or selected", identity(signal?.requested_provider, signal?.requested_model)]},
    {key: "response", cells: ["Reported response identity", identity(
      signal?.reported_provider ?? obs.usage?.provider, signal?.reported_model ?? obs.usage?.model,
    )]},
    {key: "fallback", cells: ["Observable fallback", signal?.fallback_model ?? "Unknown"]},
    {key: "refusal", cells: ["Explicit provider refusal", signal?.explicit_refusal ?? "Unknown"]},
    {key: "truncation", cells: ["Output truncation", signal?.truncated == null ? "Unknown" :
      (signal.truncated ? "Recorded" : "Length limit not indicated")]},
    {key: "stop", cells: ["Stop reason", signal?.stop_reason ?? "Unrecorded"]},
  ]} />;
}

function SessionModelEvidence({stage}: {stage?: Stage}) {
  const entries = (stage?.sessions ?? []).flatMap(id => (sessions.get(id) ?? []).filter(
    obs => obs.kind === "assistant" || obs.kind === "model_reroute",
  ));
  if (!entries.length) return null;
  return <Disclosure title="Model telemetry">
    <p className="muted">Saved harness records can omit identity and routing metadata.</p>
    {entries.map((obs, i) => <Disclosure key={obs.ref} title={
      obs.kind === "model_reroute" ? "Observed fallback" :
      `Response ${i + 1}${obs.model_telemetry?.explicit_refusal ? " (refusal)" :
        obs.model_telemetry?.truncated ? " (truncated)" : ""}`
    }><ModelEvidence obs={obs} /><RecordLink id={obs.ref}>View record</RecordLink></Disclosure>)}
  </Disclosure>;
}

function EventMeasurements({obs}: {obs: Observation}) {
  const usage = obs.usage;
  const measurements = [
    [usage?.provider, usage?.model].filter(Boolean).join(" / "),
    usage?.tokens.total != null ? usage.tokens.total.toLocaleString() + " tokens" : "",
    usage?.cost?.amount != null ?
      `${usage.cost.currency} ${usage.cost.amount} (${usage.cost.kind === "provider_observed" ? "provider-reported" : "estimated"})` : "",
  ].filter(Boolean);
  return <>
    {obs.probe_elapsed_seconds != null && <p>Audit probe {obs.probe_elapsed_seconds.toFixed(3)} s</p>}
    {obs.audit && <p>Verifier run {obs.audit.elapsed_seconds.toFixed(3)} s</p>}
    {measurements.length > 0 && <p>{measurements.join(", ")}</p>}
    {(obs.kind === "assistant" || obs.kind === "model_reroute") && <ModelEvidence obs={obs} />}
  </>;
}

function SubmissionDetails({number}: {number: number}) {
  const item = index.submissions[number];
  return (
    <>
      {item.artifact && <h4>{item.artifact}</h4>}
      <p>Agent reported {item.measurement}</p>
      <SubmissionEvidence result={versions.submissions[number]} />
      <RecordLink id={entryRef(item.source)}>View indexed submission event</RecordLink>
    </>
  );
}

function SubmissionEvidence({result}: {result: SubmissionVersion}) {
  const finding = result.check ? findings.get(result.check) : undefined;
  const status = {
    match: "Submitted version matches checked version",
    mismatch: "Submitted version differs from checked version",
    unknown: "Submission comparison unknown",
  }[result.status];
  return (
    <>
      <p className={result.status === "mismatch" ? "failed" : undefined}>{status}</p>
      {result.reason && <p>{result.reason}</p>}
      {finding && <p><FindingOutcome finding={finding} /> <small>{finding.requirement.id}</small></p>}
      {result.check && <RecordLink id={result.check}>View designated check</RecordLink>}
      {result.change && <RecordLink id={result.change}>View recorded content-changing action</RecordLink>}
      {result.status === "mismatch" && !result.change && <p>Content-changing action unknown.</p>}
      {result.handoffs?.map(i => <RecordLink key={i} id={"handoff/" + i}>
        View {index.handoffs[i].artifact} handoff
        {!!versions.handoffs[i].missing.length && " (trace unavailable)"}
      </RecordLink>)}
    </>
  );
}

function EvidenceTable({headings, rows}: {
  headings: string[];
  rows: {key: string; cells: ReactNode[]}[];
}) {
  return (
    <table className="evidence-table">
      <thead><tr>{headings.map(heading => <th key={heading} scope="col">{heading}</th>)}</tr></thead>
      <tbody>{rows.map(({key, cells}) =>
        <tr key={key}>{cells.map((cell, i) => <td key={headings[i]}>{cell}</td>)}</tr>
      )}</tbody>
    </table>
  );
}

function Coverage({id}: {id: string}) {
  const entries = sessions.get(id);
  if (!entries) return null;
  const commands = uncheckedCommands(id);
  const rows = entries.flatMap(obs => {
    const status = monitorLabel(obs);
    if (!status && !obs.audit?.findings.length) return [];
    const target = observations.get(toolTargets.get(obs.ref) ?? "");
    const path = obs.audit?.changed_path ?? obs.monitor_path ??
      (target && callFor(target)?.arguments?.path);
    const artifact = typeof path === "string" ? path : "Project";
    if (status) return [{key: obs.ref, cells: [artifact, <a href={hrefFor(obs.ref)}>{status}</a>]}];
    return findingsAt(target?.ref ?? obs.ref).filter(f => f.observation_ref === obs.ref).map(f =>
      ({key: f.ref, cells: [
        artifact,
        <a href={hrefFor(f.ref)} className={f.status}>{f.requirement.id} ({checkStatus(f)})</a>,
      ]})
    );
  });
  return (
    <Disclosure title="Audit coverage">
      {rows.length ? <EvidenceTable headings={["Artifact", "Coverage"]} rows={rows} /> :
        <p>No audit record in this trace.</p>}
      {commands > 0 && <p className="muted">
        {commands} Bash {commands === 1 ? "command" : "commands"} ran. Kestrel does not check files changed by commands.
      </p>}
    </Disclosure>
  );
}

function SessionUsage({id}: {id: string}) {
  const summary = summaries.get(id);
  if (!summary) return null;
  const entries = sessions.get(id) ?? [];
  const models = [...new Set(entries.flatMap(obs => obs.usage?.model
    ? [[obs.usage.provider, obs.usage.model].filter(Boolean).join(" / ")] : []))];
  const times = entries.map(obs => Date.parse(obs.recorded_at ?? "")).filter(Number.isFinite);
  const span = times.length > 1 ?
    (times.reduce((a, b) => Math.max(a, b)) - times.reduce((a, b) => Math.min(a, b))) / 1000 : null;
  const total = summary.assistant_tokens?.total;
  const measured = summary.messages_with_token_total;
  const messages = summary.assistant_messages;
  const session = entries.find(obs => obs.kind === "session_usage")?.usage;
  const rows = [
    ...sessionTotals(id),
    ["Recorded span", span != null ? span.toFixed(2) + " s" : ""],
    ["Model", models.join(", ")],
    ["Assistant tokens", total != null ? total.toLocaleString() +
      (measured < messages ? " (" + measured + " of " + messages + " messages)" : "") : ""],
    ["Provider-reported cost", summary.provider_reported_usd_subtotal != null ?
      "USD " + summary.provider_reported_usd_subtotal : ""],
    ["Catalog estimate", summary.catalog_estimated_usd_subtotal != null ?
      "USD " + summary.catalog_estimated_usd_subtotal.toPrecision(4) : ""],
  ].filter(([, value]) => value);
  if (!rows.length) return null;
  return (
    <Disclosure title="Timing and recorded counters">
      <EvidenceTable headings={["Measure", "Recorded value"]}
        rows={rows.map(cells => ({key: cells[0], cells}))} />
      {session?.completeness === "partial" &&
        <p className="muted">Later responses or unpriced models are missing from the session totals.</p>}
      {session?.completeness === "unknown" &&
        <p className="muted">The saved session total has an unrecognized format and may be incomplete.</p>}
      {summary.assistant_messages_without_cost > 0 && summary.assistant_messages_without_cost < messages &&
        <p className="muted">Cost recorded for {messages - summary.assistant_messages_without_cost} of {messages} messages.</p>}
    </Disclosure>
  );
}

function StageEvidence({stage}: {stage?: Stage}) {
  if (!stage) return null;
  const relevant = new Set(stage.sessions);
  const events = new Map<string, {ref: string; title: string; time: string | null}>();
  function add(ref: string | undefined, title: string) {
    if (!ref) return;
    const obs = observations.get(ref);
    if (obs) events.set(JSON.stringify([ref, title]), {ref, title, time: obs.recorded_at});
  }
  for (const worker of index.workers.filter(w => relevant.has(w.child_session_id))) {
    add(entryRef(worker.parent), "Indexed dispatch to " + workerName(worker.child_session_id));
  }
  for (const handoff of index.handoffs.filter(h => relevant.has(h.sender.session_id) || relevant.has(h.receiver.session_id))) {
    const sender = entryRef(handoff.sender);
    const operation = sender ? observations.get(sender)?.tool_name : undefined;
    add(sender, workerName(handoff.sender.session_id) +
      (operation === "write" ? " wrote " : operation === "edit" ? " edited " : " provided ") +
      (handoff.sender_path ?? handoff.artifact));
    const receiver = entryRef(handoff.receiver);
    add(receiver, workerName(handoff.receiver.session_id) +
      (receiver && observations.get(receiver)?.tool_name === "read" ? " read " : " received ") +
      (handoff.receiver_path ?? handoff.artifact));
  }
  for (const id of stage.sessions) {
    for (const obs of sessions.get(id) ?? []) {
      if (obs.kind === "agent_settled") add(obs.ref, workerName(id) + (obs.failed ? " ended unsuccessfully" : " agent settled"));
    }
  }
  const timeline = [...events.values()].sort((a, b) =>
    (Date.parse(a.time ?? "") || Infinity) - (Date.parse(b.time ?? "") || Infinity));
  const multiDay = new Set(timeline.flatMap(event => event.time ? [event.time.slice(0, 10)] : [])).size > 1;
  const reports = stage.sessions.flatMap(id => (sessions.get(id) ?? []).flatMap(obs => {
    if (obs.kind !== "assistant" || obs.failed || obs.tool_calls?.length) return [];
    const text = recordedText(obs).trim();
    return text ? [{id, obs, text}] : [];
  }).slice(-1));
  return (
    <>
      {timeline.length > 0 && <Disclosure title="Recorded timeline">
        <EvidenceTable headings={["Event", "Time (UTC)"]} rows={timeline.map(({ref, title, time}) => {
          const date = Date.parse(time ?? "");
          const utc = Number.isFinite(date) ? new Date(date).toISOString() : null;
          return {key: JSON.stringify([ref, title]), cells: [
            <a href={hrefFor(ref)}>{title}</a>,
            utc && <time dateTime={utc} title={utc}>{utc.slice(multiDay ? 0 : 11, -1).replace("T", " ")}</time>,
          ]};
        })} />
      </Disclosure>}
      <Disclosure title="Worker evidence and timing">
        {stage.sessions.map(id => <div className="finding-group" key={id}>
          <h3>{workerName(id)}</h3>
          {sessions.has(id) ? <><Coverage id={id} /><SessionUsage id={id} /></> :
            <RecordLink id={"worker/" + id}>Worker trace missing</RecordLink>}
        </div>)}
      </Disclosure>
      {reports.length > 0 && <Disclosure title="Agent summaries">
        {reports.map(({id, obs, text}) => <div className="finding-group" key={obs.ref}>
          <RecordLink id={obs.ref}>{workerName(id)} summary</RecordLink>
          <Preview title="Agent-reported text" text={text} />
        </div>)}
      </Disclosure>}
    </>
  );
}

function selectionFor(hash: string, currentStage: number) {
  let ref = hash;
  const stageLink = /^stage\/(\d+)$/.exec(ref);
  let stageIndex = stageLink && index.stages[Number(stageLink[1])] ? Number(stageLink[1]) : currentStage;
  const stage = index.stages[stageIndex];
  const first = stage?.sessions[0];
  const claude = first !== undefined && linearSessions.has(first);
  if (!experiment && first && (claude || stage?.sessions.length === 1) && (!ref || (stageLink && claude))) {
    const steps = runNodes(first);
    const failed = steps.find(step => step.style === "failed");
    const recheck = [...steps].reverse().find(step => earlierFailure.has(step.ref));
    const checkFailure = claude ? steps.find(step => findings.get(step.ref)?.status === "failed") : undefined;
    const checkPass = claude ? steps.find(step => findings.get(step.ref)?.status === "passed") : undefined;
    ref = ((claude ? checkFailure ?? recheck ?? checkPass ?? failed : recheck ?? failed) ?? steps[0])?.ref ?? "";
  }
  const finding = findings.get(ref);
  const handoff = /^handoff\/\d+$/.test(ref) ? index.handoffs[Number(ref.slice(8))] : undefined;
  const worker = ref.startsWith("worker/") ? ref.slice(7) : undefined;
  const eventRef = finding?.observation_ref ??
    (handoff ? entryRef(handoff.sender) ?? entryRef(handoff.receiver) : ref);
  const obs = eventRef ? observations.get(eventRef) : undefined;
  const session = obs ? sessionByRef.get(obs.ref) : worker;
  if (session) stageIndex = stageBySession.get(session) ?? stageIndex;
  return {ref, stageIndex, finding, handoff, worker, obs, session};
}

function readHash() {
  try {
    return decodeURIComponent(location.hash.slice(1));
  } catch {
    return "";
  }
}

function openSelection(expanded: ReadonlySet<string>, selection: ReturnType<typeof selectionFor>) {
  const next = new Set(expanded);
  const first = selection.worker ? workers.get(selection.worker)?.parent.session_id : selection.session;
  for (let id = first; id && stageBySession.get(id) === selection.stageIndex;
    id = workers.get(id)?.parent.session_id) {
    if (sessions.has(id)) next.add(id);
  }
  return next;
}

function showScrollbarWhileScrolling(target: EventTarget, scroller: HTMLElement) {
  let timeout: number | undefined;
  function show() {
    scroller.classList.add("is-scrolling");
    window.clearTimeout(timeout);
    timeout = window.setTimeout(() => scroller.classList.remove("is-scrolling"), 650);
  }
  target.addEventListener("scroll", show, {passive: true});
  return () => {
    target.removeEventListener("scroll", show);
    window.clearTimeout(timeout);
    scroller.classList.remove("is-scrolling");
  };
}

const experimentRunsBySession = new Map(experiment?.runs.flatMap(run =>
  run.session ? [[run.session, run] as const] : []) ?? []);

function filtersForSelection(filters: ExperimentFilters, selection: ReturnType<typeof selectionFor>) {
  const run = experimentRunsBySession.get(selection.session ?? "");
  if (run && !includesRun(filters, run)) return revealRun(filters, run);
  if (experiment && selection.ref.startsWith("stage/")) {
    const stage = index.stages[selection.stageIndex];
    const firstRun = stage && experimentRunsBySession.get(stage.sessions[0]);
    if (firstRun) return {...defaultExperimentFilters, group: filters.group, scenario: firstRun.scenario};
  }
  return filters;
}

function Review() {
  const [navigation, setNavigation] = useState(() => {
    const selection = selectionFor(readHash(), 0);
    const stage = index.stages[selection.stageIndex];
    const compare = !experiment && stage?.sessions.every(id => linearSessions.has(id));
    return {
      selection,
      expanded: openSelection(new Set(compare ? stage.sessions.slice(0, 2) : []), selection),
      filters: filtersForSelection(defaultExperimentFilters, selection),
    };
  });
  const receiptOnly = !!experiment && experiment.runs.every(run => !run.session) && followUpChecks.size > 0;
  const [inspectorOpen, setInspectorOpen] = useState(receiptOnly || !experiment ||
    !!navigation.selection.session || followUpChecks.has(navigation.selection.ref));
  const [folding, setFolding] = useState(true);
  const [unfolded, setUnfolded] = useState<ReadonlySet<string>>(new Set());
  const [marks, setMarks] = useState<readonly Mark[]>(() => coverage?.viewed ?? []);
  const inspectorBodyRef = useRef<HTMLDivElement>(null);
  const treePaneRef = useRef<HTMLElement>(null);
  const {selection, expanded, filters} = navigation;
  const {ref, stageIndex, finding, handoff, worker, obs, session} = selection;
  const visible = visibleExperimentRuns(filters);

  useEffect(() => showScrollbarWhileScrolling(window, document.documentElement), []);
  useEffect(() => {
    const canvases = treePaneRef.current?.querySelectorAll<HTMLElement>(".canvas") ?? [];
    const stop = Array.from(canvases, canvas => showScrollbarWhileScrolling(canvas, canvas));
    return () => stop.forEach(cleanup => cleanup());
  }, [filters.scenario, filters.agent, filters.arm]);
  useEffect(() => {
    function select() {
      const hash = readHash();
      if (hash && !hash.startsWith("stage/")) setInspectorOpen(true);
      setNavigation(previous => {
        const selection = selectionFor(hash, previous.selection.stageIndex);
        return {
          selection, expanded: openSelection(previous.expanded, selection),
          filters: filtersForSelection(previous.filters, selection),
        };
      });
    }
    window.addEventListener("hashchange", select);
    return () => window.removeEventListener("hashchange", select);
  }, []);

  function changeFilters(next: ExperimentFilters) {
    const run = experimentRunsBySession.get(session ?? "");
    if (run && !includesRun(next, run)) {
      history.replaceState(history.state, "", location.href.split("#")[0]);
      setInspectorOpen(false);
      setNavigation(previous => ({...previous, selection: selectionFor("", 0), filters: next}));
    } else {
      setNavigation(previous => ({...previous, filters: next}));
    }
  }

  function toggleWorker(id: string) {
    setInspectorOpen(true);
    setNavigation(previous => {
      const expanded = new Set(previous.expanded);
      if (expanded.has(id)) expanded.delete(id);
      else expanded.add(id);
      return {...previous, expanded};
    });
    location.hash = hrefFor("worker/" + id);
  }

  function selectTreeNode(event: MouseEvent<HTMLAnchorElement>) {
    if (!event.defaultPrevented && event.button === 0 &&
      !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey) {
      setInspectorOpen(true);
    }
  }

  function selectRunFromTable(id: string) {
    setInspectorOpen(true);
    const target = selectionFor("worker/" + id, stageIndex);
    setNavigation(previous => ({
      ...previous, expanded: openSelection(new Set([...previous.expanded, id]), target),
    }));
    location.hash = hrefFor(target.ref);
  }

  const proposal = proposalChecks.get(ref);
  const followUp = proposal ?? followUpChecks.get(ref);
  useEffect(() => {
    if (inspectorBodyRef.current) inspectorBodyRef.current.scrollTop = 0;
    if (receiptOnly && followUpChecks.has(ref)) document.getElementById("selection")?.scrollIntoView();
  }, [ref, receiptOnly]);
  useEffect(() => {
    const active = treePaneRef.current?.querySelector(".step[aria-current=true]");
    const canvas = active?.closest(".canvas");
    if (experiment && canvas && active) {
      const viewport = canvas.getBoundingClientRect();
      const node = active.getBoundingClientRect();
      if (node.left < viewport.left) canvas.scrollLeft += node.left - viewport.left - 12;
      else if (node.right > viewport.right) canvas.scrollLeft += node.right - viewport.right + 12;
    }
  }, [ref, expanded, inspectorOpen, filters]);
  const stage = index.stages[stageIndex];
  const team = !!stage && (stage.sessions.length > 1 || !sessions.has(stage.sessions[0]));
  const source = obs && (toolTargets.get(obs.ref) ?? obs.ref);
  const fold = folding ? {keep: new Set([ref, source ?? ""]), unfolded} : undefined;
  const unfold = (id: string) => setUnfolded(previous => new Set([...previous, id]));
  const experimentTrees = experimentGroupKeys(visible, filters.group).map(key => {
    const matching = visible.filter(run => run[filters.group] === key);
    const recorded = matching.filter(run => run.session);
    const subgroups = filters.group === "scenario" ? [key] : experimentGroupKeys(recorded, "scenario");
    const groups = subgroups.map(scenario => {
      const group = {
        name: scenario,
        sessions: recorded.flatMap(run => run.scenario === scenario && run.session ? [run.session] : []),
      };
      return {...group, nodes: workerNodes(group, expanded, fold)};
    });
    return {name: experimentGroupName(key), count: matching.length, recorded: recorded.length, groups};
  });
  const nodes = experiment || !stage ? [] : team ? workerNodes(stage, expanded, fold) : runNodes(stage.sessions[0], fold);
  // Counts every folded saved result in the trees currently shown.
  const foldedCount = [...nodes, ...experimentTrees.flatMap(tree => tree.groups.flatMap(group => group.nodes))]
    .reduce((total, step) => total + (step.fold?.keys.length ?? 0), 0);
  let title = "Selected node";
  let details: ReactNode;
  if (followUp) {
    title = proposal ? "Desktop proposal check" : followUp.requirement.id;
    details = <>
      <p><FindingOutcome finding={followUp} /></p>
      <p>{followUp.requirement.obligation}</p>
      <p>{followUp.detail}</p>
      {followUp.next_action && <p>{followUp.next_action}</p>}
      <CheckedSpans finding={followUp} />
      <MetricComparison finding={followUp} />
      <CheckEvidence id={ref} finding={followUp} />
    </>;
  } else if (finding) {
    title = finding.requirement.id;
    details = <FindingDetails finding={finding} obs={obs} />;
  } else if (handoff) {
    const version = versions.handoffs[Number(ref.slice(8))];
    title = handoff.artifact;
    details = (
      <>
        <RecordLink id={entryRef(handoff.sender)}>Source from {workerName(handoff.sender.session_id)}</RecordLink>
        <RecordLink id={entryRef(handoff.receiver)}>Destination for {workerName(handoff.receiver.session_id)}</RecordLink>
        <p className={version.status === "mismatch" ? "failed" : undefined}>{handoffStatus[version.status]}</p>
        {version.missing.map(side => {
          const endpoint: Entry = handoff[side];
          return <p key={side}>
            {workerName(endpoint.session_id)} trace missing.
          </p>;
        })}
        <Disclosure title="Handoff timing and versions">
          {(["sender", "receiver"] as const).map(side => {
            const event = entryRef(handoff[side]);
            const path = handoff[`${side}_path`] ?? handoff.artifact;
            const capture = version[side];
            return <div key={side}>
              <h4>{statusName(side)}</h4>
              <p><code>{path}</code></p>
              <p>{(event && observations.get(event)?.recorded_at) || "Time unavailable"}</p>
              {capture ? <>
                <RecordLink id={capture[0] ?? undefined}>View {side} version capture</RecordLink>
              </> : <p>Version capture unavailable.</p>}
            </div>;
          })}
        </Disclosure>
      </>
    );
  } else if (obs) {
    const action = observations.get(source ?? "") ?? obs;
    const file = actionPath(action)?.split("/").at(-1);
    title = [obsLabel(action), file].filter(Boolean).join(" ");
    details = obs.kind === "protocol_draft_requested"
      ? <p>The startup hook requested a draft for scientist review before analysis.</p>
      : <ObservationDetails obs={obs} action={action} />;
  } else if (worker && stageBySession.has(worker)) {
    title = workerName(worker);
    details = <WorkerDetails id={worker} />;
  }

  return (
    <ReviewMarks.Provider value={{marks, open: more => setMarks(previous => addMarks(previous, more))}}>
    <main>
      <div className="run-bar">
        <RunTitle />
      </div>
      {experiment && <>
        <ExperimentControls filters={filters} changeFilters={changeFilters} />
        <ExperimentOverview group={filters.group} visible={visible} selected={session ?? ref}
          selectRun={selectRunFromTable} selectPoint={selectTreeNode} />
        {!receiptOnly && <h2 id="trajectory-heading">Recorded trajectory</h2>}
      </>}
      {!experiment && index.stages.length > 1 && (
        <nav id="stages" aria-label="Recorded stages">
          {index.stages.map((stage, i) => (
            <Button key={i} asChild variant="outline" size="sm">
              <a href={"#stage/" + i} aria-current={stageIndex === i ? "true" : undefined}>{stage.name}</a>
            </Button>
          ))}
        </nav>
      )}
      <div className={receiptOnly ? "workspace receipt-review" : "workspace"}
        data-inspector={inspectorOpen ? "open" : "closed"}>
        {!receiptOnly && <section aria-label="Recorded trajectory" className="tree-pane" ref={treePaneRef}>
          {(foldedCount > 0 || !folding || unfolded.size > 0) && <div className="fold-bar">
            {foldedCount > 0 && <small>{foldedCount} passing {foldedCount === 1 ? "result" : "results"} folded</small>}
            <Button type="button" variant="ghost" size="sm" onClick={() => {
              setUnfolded(new Set());
              setFolding(!(folding && foldedCount > 0));
            }}>{folding && foldedCount > 0 ? "Show all results" : "Fold passing results"}</Button>
          </div>}
          {experiment ? <>
            {!experimentTrees.length && <p className="muted">No matching runs to show in the tree.</p>}
            {experimentTrees.length > 0 && experimentTrees.every(tree => !tree.recorded) &&
              <p className="muted">These runs contain handoff receipts. Select a plot point to inspect its check.</p>}
            {(experimentTrees.some(tree => tree.recorded) ? experimentTrees : []).map(tree => <section className="experiment-tree"
              aria-label={tree.name} key={tree.name}>
              <h3>{tree.name}</h3>
              {tree.recorded !== tree.count && <p className="muted">
                {tree.recorded} of {tree.count} runs have recorded traces.
              </p>}
              {tree.recorded > 0 && <div className="canvas">
                <div className="experiment-tree-groups">
                  {tree.groups.map(group => <div key={group.name} className="experiment-tree-group">
                    {filters.group !== "scenario" && <h4>{group.name}</h4>}
                    <Tree nodes={group.nodes} selectedRef={ref} source={source} worker={session}
                      expanded={expanded} onToggle={toggleWorker} onSelect={selectTreeNode}
                      onUnfold={unfold} />
                  </div>)}
                </div>
              </div>}
            </section>)}
          </> : <div className="canvas" id="canvas">
            <Tree nodes={nodes} selectedRef={ref} source={source} worker={session}
              expanded={expanded} onToggle={toggleWorker} onSelect={selectTreeNode}
              onUnfold={unfold} />
          </div>}
        </section>}
        <Collapsible asChild open={inspectorOpen} onOpenChange={setInspectorOpen}>
          <aside className="inspector" aria-label="Review inspector"
            style={agentLinkStyle(experimentRunsBySession.get(session ?? "")?.agent)}>
            <Card className="inspector-card">
              <CardHeader className="inspector-header">
                <div className="inspector-overview">
                  {experiment ? <h2>Run evidence</h2> : <>
                    <ProtocolCompliance />
                    <CompletionChecks />
                    <ReviewOutcomes stage={stage} />
                  </>}
                  <ReviewCoverage />
                </div>
                {!receiptOnly && <CollapsibleTrigger asChild>
                  <Button id="inspector-toggle" type="button"
                    variant={inspectorOpen ? "ghost" : "outline"} size={inspectorOpen ? "icon" : "sm"}
                    aria-label={inspectorOpen ? "Close sidebar" : undefined}
                    title={inspectorOpen ? "Close sidebar" : undefined}>
                    {inspectorOpen ? <RightPanelClose aria-hidden="true" /> :
                      <><RightPanelOpen aria-hidden="true" /><span>Open sidebar</span></>}
                  </Button>
                </CollapsibleTrigger>}
              </CardHeader>
              <CollapsibleContent className="inspector-body" ref={inspectorBodyRef} forceMount>
                <CardContent id="selection" aria-live="polite">
                  {(experiment || team) && obs && session && !handoff && <small>{workerName(session)}</small>}
                  <h2 tabIndex={experiment ? -1 : undefined}>{title}</h2>
                  <div key={ref} className="selection-detail">
                    {details ?? <p className="muted">Select a node to see its details.</p>}
                  </div>
                </CardContent>
                <AnalysisBoundaries />
                <SessionModelEvidence stage={stage} />
                <ProposalReviews />
                <FollowUpChecks />
                <SubmissionIndex />
                {!experiment && <FindingIndex />}
                <HandoffIndex />
                <UndeclaredActivity stage={stage} />
                {!experiment && <StageEvidence stage={stage} />}
              </CollapsibleContent>
            </Card>
          </aside>
        </Collapsible>
      </div>
    </main>
    </ReviewMarks.Provider>
  );
}

createRoot(document.getElementById("review")!).render(<Review />);
