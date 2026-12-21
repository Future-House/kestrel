import {useState, type CSSProperties, type MouseEventHandler} from "react";
import {
  experiment, findings, followUpChecks, monitorLabel, sessions, sessionByRef, statusName,
  type ExperimentRun,
} from "./record";

const arms = {"advisory": "Advisory", "record-only": "Record-only", "alone": "Agent alone"};
const armOrder = Object.keys(arms) as ExperimentRun["arm"][];
const allRuns = experiment?.runs ?? [];
const scenarios = [...new Set(allRuns.map(run => run.scenario))];
const agents = [...new Set(allRuns.map(run => run.agent))];

export type ExperimentFilters = {
  group: "arm" | "agent" | "scenario";
  scenario: string;
  agent: string;
  arm: ExperimentRun["arm"] | "";
};
export const defaultExperimentFilters: ExperimentFilters = {
  group: allRuns.length && allRuns.every(run => !run.session) ? "scenario" : "arm", scenario: "", agent: "", arm: "",
};

export function includesRun(filters: ExperimentFilters, run: ExperimentRun) {
  return (!filters.scenario || filters.scenario === run.scenario) &&
    (!filters.agent || filters.agent === run.agent) && (!filters.arm || filters.arm === run.arm);
}

export function revealRun(filters: ExperimentFilters, run: ExperimentRun): ExperimentFilters {
  return {
    group: filters.group,
    scenario: filters.scenario && run.scenario,
    agent: filters.agent && run.agent,
    arm: filters.arm && run.arm,
  };
}

const compareAgents = (a: ExperimentRun, b: ExperimentRun) => agents.indexOf(a.agent) - agents.indexOf(b.agent);
const compareArms = (a: ExperimentRun, b: ExperimentRun) => armOrder.indexOf(a.arm) - armOrder.indexOf(b.arm);

const compareScenarios = (a: ExperimentRun, b: ExperimentRun) =>
  scenarios.indexOf(a.scenario) - scenarios.indexOf(b.scenario);

export function visibleExperimentRuns(filters: ExperimentFilters) {
  const order = {
    arm: [compareAgents, compareScenarios, compareArms],
    agent: [compareArms, compareScenarios, compareAgents],
    scenario: [compareScenarios, compareAgents, compareArms],
  };
  const [first, second, third] = order[filters.group];
  return allRuns.filter(run => includesRun(filters, run)).sort((a, b) =>
    first(a, b) || second(a, b) || third(a, b) || a.replicate - b.replicate);
}

export const experimentGroupName = (key: string) => arms[key as ExperimentRun["arm"]] ?? key;

export function experimentGroupKeys(runs: ExperimentRun[], group: ExperimentFilters["group"]) {
  const keys = {arm: armOrder, agent: agents, scenario: scenarios}[group];
  return keys.filter(key => runs.some(run => run[group] === key));
}
const hash = (ref: string) => "#" + encodeURIComponent(ref);
function runRef(run: ExperimentRun) {
  if (run.session) return "worker/" + run.session;
  return [...followUpChecks].find(([, finding]) => finding.subject_id === run.id)?.[0];
}
const seconds = (value: number | null) => value == null ? "Unavailable" :
  value < 1 ? (value * 1000).toFixed(2) + " ms" : value.toFixed(1) + " s";
const currency = (value: number, code: string, digits = 4) => new Intl.NumberFormat("en", {
  style: "currency", currency: code, maximumFractionDigits: digits,
}).format(value);
type Jump = MouseEventHandler<HTMLAnchorElement>;

export function runEvidence(run: ExperimentRun) {
  const entries = run.session ? sessions.get(run.session) ?? [] : [];
  const checks = run.session
    ? [...findings.values()].filter(f => f.observation_ref &&
      sessionByRef.get(f.observation_ref) === run.session)
    : [...followUpChecks].filter(([, finding]) => finding.subject_id === run.id)
      .map(([ref, finding]) => ({...finding, ref, observation_ref: null}));
  const audits = run.expected_checks.map(expected => {
    const matches = checks.filter(f => f.subject_id === expected.subject &&
      f.requirement.id === expected.requirement);
    return {...expected, matches, missing: matches.length < expected.minimum_events};
  });
  const errors = entries.filter(obs => obs.failed);
  const unavailable = entries.filter(obs => obs.monitor_outcome === "unavailable");
  const advice = entries.filter(obs => obs.advisory).map(obs =>
    checks.find(f => f.observation_ref === obs.ref && f.status === "failed")?.ref ??
    checks.find(f => f.observation_ref === obs.ref)?.ref ?? obs.ref);
  return {
    audits, errors, unavailable, advice,
    failed: checks.filter(f => f.status === "failed"),
    unresolved: checks.filter(f => !["passed", "failed", "not_applicable"].includes(f.status)),
    gaps: audits.filter(audit => audit.missing).length,
  };
}

function Links({refs, name}: {refs: string[]; name: string}) {
  if (!refs.length) return <>0</>;
  return <div className="experiment-links">{refs.map((ref, i) =>
    <a key={ref} href={hash(ref)}>
      {name}{refs.length > 1 && " " + (i + 1)}
    </a>
  )}</div>;
}

function runTokens(run: ExperimentRun) {
  const {input_tokens, output_tokens, cache_read_input_tokens, cache_creation_input_tokens,
    cache_read_tokens} = run.tokens;
  // Claude and Antigravity report these cached inputs outside the input count.
  // Codex's cached_input_tokens is already part of its input_tokens.
  const input = input_tokens == null ? undefined : input_tokens +
    (cache_read_input_tokens ?? 0) + (cache_creation_input_tokens ?? 0) + (cache_read_tokens ?? 0);
  const total = input != null && output_tokens != null ? input + output_tokens : undefined;
  return {input, output: output_tokens, total};
}

function tokenBreakdown({input, output}: ReturnType<typeof runTokens>) {
  return [
    input == null ? undefined : input.toLocaleString("en") + " input tokens",
    output == null ? undefined : output.toLocaleString("en") + " output tokens",
  ].filter(Boolean).join(", ");
}

function runCostText(run: ExperimentRun) {
  if (!run.cost) return "Unavailable";
  return currency(run.cost.amount, run.cost.currency) +
    (run.cost.kind === "estimated" ? " est." : " measured");
}

function scopeFor(runs: ExperimentRun[]) {
  const costs = runs.flatMap(run => run.cost ? [run.cost] : []);
  const scopes = new Set(costs.map(cost => JSON.stringify([cost.currency, cost.comparison_group])));
  return costs.length && scopes.size === 1 && costs[0].comparison_group ? costs[0] : undefined;
}

function RunRow({run, selectRun, selected}: {
  run: ExperimentRun; selectRun: (session: string) => void; selected: boolean;
}) {
  const evidence = runEvidence(run);
  const audited = run.arm !== "alone" && !!runRef(run);
  const tokens = runTokens(run);
  const minimum = evidence.audits.reduce((sum, audit) => sum + audit.minimum_events, 0);
  const observed = evidence.audits.reduce((sum, audit) =>
    sum + Math.min(audit.matches.length, audit.minimum_events), 0);
  const coverage = run.arm === "alone" ? "No audits by design" :
    evidence.gaps ? "Coverage gap (" + observed + "/" + minimum + ")" : minimum ?
    observed + " of " + minimum + " observed" : "No checks declared";
  const session = run.session;
  const ref = runRef(run);
  const activate = session ? () => selectRun(session) : ref ? () => { location.hash = hash(ref); } : undefined;
  const unresolved = evidence.unresolved.length + evidence.unavailable.length;
  return <tr data-run={run.id} data-selected={selected || undefined} data-has-trace={!!session}
    style={agentLinkStyle(run.agent)} tabIndex={activate ? 0 : undefined}
    aria-current={selected || undefined} aria-keyshortcuts={activate ? "Enter Space" : undefined}
    onClick={activate ? event => {
      if (!event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey &&
        window.getSelection()?.isCollapsed !== false) activate();
    } : undefined}
    onKeyDown={activate ? event => {
      if (event.key !== "Enter" && event.key !== " ") return;
      event.preventDefault();
      activate();
    } : undefined}>
    <th scope="row">
      {run.agent}
      {run.replicate > 1 && <small>Run {run.replicate}</small>}
    </th>
    <td>{run.scenario}</td>
    <td>{arms[run.arm]}</td>
    <td>{statusName(run.status)}
      {!!evidence.errors.length && <small className="table-evidence">
        {evidence.errors.length === 1 ? "Error" : evidence.errors.length + " errors"}
      </small>}
      {run.error && <small>{run.error}</small>}
    </td>
    <td><span className={run.final_check}>{statusName(run.final_check)}</span></td>
    <td className={evidence.failed.length ? "table-evidence" : undefined}>
      {audited ? evidence.failed.length : "—"}
      {run.inputs_unchanged === false && <small className="failed">Staged input changed</small>}
    </td>
    <td className={unresolved ? "table-evidence" : undefined}>{audited ? unresolved : "—"}</td>
    <td className={audited ? "table-evidence" : undefined}>{coverage}
      {run.trace_issue && <small>{run.trace_issue}</small>}
    </td>
    <td className={evidence.advice.length ? "table-evidence" : undefined}>{audited && session ? evidence.advice.length : "—"}</td>
    <td className="measure" title={tokenBreakdown(tokens) || undefined}>
      {tokens.total?.toLocaleString("en") ?? "Unavailable"}
    </td>
    <td className="measure">{seconds(run.wall_seconds)}</td>
    <td className="measure" title={run.cost?.source}>{runCostText(run)}</td>
  </tr>;
}

const plotMetrics = {tokens: "Tokens", cost: "Cost", time: "Wall time"};
type PlotMetric = keyof typeof plotMetrics;

const agentColors = new Map([
  ["Claude Code", "#b45235"],
  ["Codex", "#202123"],
  ["Antigravity", "#1a5fd0"],
]);
const agentColor = (agent: string) => agentColors.get(agent) ?? "#52657b";

export function agentLinkStyle(agent: string | undefined): CSSProperties | undefined {
  return agent ? {"--agent-link": agentColor(agent)} as CSSProperties : undefined;
}

function plotTicks(largest: number) {
  if (largest === 0) return [0];
  // Round the interval to a power of ten times 1, 2, or 5.
  const approx = largest / 5 || largest;
  const power = 10 ** Math.floor(Math.log10(approx)) || approx;
  const ratio = approx / power;
  const step = power * (ratio >= Math.sqrt(50) ? 10 : ratio >= Math.sqrt(10) ? 5 : ratio >= Math.SQRT2 ? 2 : 1);
  const intervals = Math.ceil(largest / step);
  if (!Number.isFinite(intervals * step)) return [0, largest / 4, largest / 2, largest * .75, largest];
  return Array.from({length: intervals + 1}, (_, index) => index * step);
}

function RunPlot({runs, group, selected, jump, metric, setMetric}: {
  runs: ExperimentRun[]; group: ExperimentFilters["group"]; selected?: string; jump: Jump;
  metric: PlotMetric; setMetric: (metric: PlotMetric) => void;
}) {
  const cost = metric === "cost";
  const scope = cost ? scopeFor(runs) : undefined;
  const points = runs.flatMap(run => {
    const value = cost ? scope && run.cost?.amount :
      metric === "tokens" ? runTokens(run).total : run.wall_seconds;
    return value == null ? [] : [{run, value}];
  });
  const kinds = new Set(points.map(({run}) => run.cost?.kind));
  const plottedAgents = new Set(points.map(({run}) => run.agent));
  const title = metric === "tokens" ? "Input + output tokens" :
    !cost ? "Run wall time" : kinds.has("estimated") ?
    (kinds.has("measured") ? "Measured and estimated run cost" : "Estimated run cost") : "Run cost";
  const lanes = experimentGroupKeys(runs, group);
  const ticks = plotTicks(points.reduce((largest, point) => Math.max(largest, point.value), 0));
  const max = ticks.at(-1)!;
  const height = (value: number) => (max ? value / max * 100 : 0) + "%";
  const digits = ticks.length > 1 ? Math.max(0, Math.min(20, -Math.floor(Math.log10(ticks[1])))) : 0;
  const tickLabel = (value: number) => cost && scope ?
    currency(value, scope.currency, Math.max(2, digits)) :
    value.toLocaleString("en", {maximumFractionDigits: digits}) + (metric === "time" ? " s" : "");
  return <section className="experiment-plot" aria-label={title}>
    <div className="experiment-plot-heading">
      <h2>{title}</h2>
      <div className="experiment-options" aria-label="Plot measure">
        {(Object.keys(plotMetrics) as PlotMetric[]).map(option =>
          <button key={option} type="button" aria-pressed={metric === option}
            onClick={() => setMetric(option)}>{plotMetrics[option]}</button>
        )}
      </div>
    </div>
    {points.length ? <>
      <div className="experiment-chart">
        <div className="chart-scale" aria-hidden="true">
          {ticks.map(value => <span key={value} style={{bottom: height(value)}}>{tickLabel(value)}</span>)}
        </div>
        <div className="chart-columns">
          <div className="chart-grid" aria-hidden="true">
            {ticks.map(value => <span key={value} style={{bottom: height(value)}} />)}
          </div>
          {lanes.map(lane => <div className="chart-lane" key={lane}>
            <div className="chart-track">
              {points.filter(point => point.run[group] === lane).map(({run, value}) => {
                const measurement = cost ? runCostText(run) : metric === "tokens" ?
                  tokenBreakdown(runTokens(run)) : seconds(value);
                const description = [run.scenario, run.agent, arms[run.arm], measurement].join(", ");
                const ref = runRef(run);
                const props = {
                  title: description, "aria-label": description, "data-point-run": run.id,
                  "aria-current": !!selected && (selected === run.session || selected === ref) || undefined,
                  className: "chart-point",
                  style: {bottom: height(value), backgroundColor: agentColor(run.agent)},
                };
                return ref ? <a key={run.id} {...props} href={hash(ref)} onClick={jump} /> :
                  <span key={run.id} {...props} />;
              })}
            </div>
            <span className="chart-category">{experimentGroupName(lane)}</span>
          </div>)}
        </div>
      </div>
      <ul className="chart-legend" aria-label="Agents in plot">
        {agents.filter(agent => plottedAgents.has(agent)).map(agent => <li key={agent}>
          <span aria-hidden="true" style={{backgroundColor: agentColor(agent)}} />{agent}
        </li>)}
      </ul>
    </> : <p className="muted">{cost ? (runs.some(run => run.cost) ?
      "Costs use different currencies or billing bases." : "Cost unavailable.") :
      metric === "tokens" ? "Token totals unavailable." : "Wall time unavailable."}</p>}
  </section>;
}

export function ExperimentControls({filters, changeFilters}: {
  filters: ExperimentFilters; changeFilters: (filters: ExperimentFilters) => void;
}) {
  const {group, scenario, agent, arm} = filters;
  return (
    <div className="experiment-toolbar" role="group" aria-label="Experiment comparison controls">
      <div className="experiment-options" aria-label="Compare by">
        <span>Compare by</span>
        <button type="button" aria-pressed={group === "arm"} onClick={() => changeFilters({...filters, group: "arm"})}>Arm</button>
        <button type="button" aria-pressed={group === "agent"} onClick={() => changeFilters({...filters, group: "agent"})}>Agent</button>
        <button type="button" aria-pressed={group === "scenario"} onClick={() => changeFilters({...filters, group: "scenario"})}>Scenario</button>
      </div>
      <div className="experiment-filters">
        <label>Scenario <select value={scenario} onChange={event => changeFilters({...filters, scenario: event.target.value})}>
          <option value="">All scenarios</option>
          {scenarios.map(name => <option key={name}>{name}</option>)}
        </select></label>
        <label>Agent <select value={agent} onChange={event => changeFilters({...filters, agent: event.target.value})}>
          <option value="">All agents</option>
          {agents.map(name => <option key={name}>{name}</option>)}
        </select></label>
        <label>Arm <select value={arm} onChange={event =>
          changeFilters({...filters, arm: event.target.value as ExperimentFilters["arm"]})}>
          <option value="">All arms</option>
          {armOrder.filter(value => allRuns.some(run => run.arm === value)).map(value =>
            <option key={value} value={value}>{arms[value]}</option>)}
        </select></label>
      </div>
    </div>
  );
}

export function ExperimentOverview({group, visible, selected, selectRun, selectPoint}: {
  group: ExperimentFilters["group"]; visible: ExperimentRun[]; selected?: string;
  selectRun: (session: string) => void; selectPoint: Jump;
}) {
  const [metric, setMetric] = useState<PlotMetric>(
    allRuns.some(run => runTokens(run).total != null) ? "tokens" :
      allRuns.some(run => run.cost) ? "cost" : "time",
  );
  const values = experimentGroupKeys(visible, group);
  const recorded = visible.filter(run => run.scientific_acceptance !== "pending");
  return <section className="experiment-overview" aria-label="Experiment results">
    <div className="experiment-statline">
      <span><strong>{visible.filter(run => run.status === "completed").length}/{visible.length}</strong> finished</span>
      <span><strong>{visible.filter(run => run.final_check === "passed").length}/{visible.length}</strong> passed final machine checks</span>
      {recorded.length > 0 && <span>Scientific acceptance
        <strong> {recorded.filter(run => run.scientific_acceptance === "accepted").length} accepted / {recorded.length} reviewed</strong>
      </span>}
    </div>
    {visible.length ? <>
      <RunPlot runs={visible} group={group} selected={selected} jump={selectPoint}
        metric={metric} setMetric={setMetric} />
      <div className="experiment-aggregates" aria-label="Final machine checks by comparison group">
        {values.map(key => {
          const rows = visible.filter(row => row[group] === key);
          return rows.length > 0 && <span key={key}>
            {experimentGroupName(key)} <strong>{rows.filter(row => row.final_check === "passed").length}/{rows.length}</strong>
          </span>;
        })}
        <small>Final machine checks passed</small>
      </div>
      <div className="experiment-table-scroll" tabIndex={0} role="region" aria-label="Run results">
        <table className="experiment-table">
          <thead><tr>{["Agent", "Scenario", "Arm", "Completion", "Final machine check", "Observed deviations", "Unresolved checks",
            "Audit coverage", "Advice", "Tokens", "Wall time", "Cost"].map(heading => <th key={heading} scope="col">{heading}</th>)}</tr></thead>
          <tbody>
            {visible.map(row => <RunRow key={row.id} run={row} selectRun={selectRun}
              selected={!!selected && (selected === row.session || selected === runRef(row))} />)}
          </tbody>
        </table>
      </div>
    </> : <p className="muted">No runs match these filters.</p>}
    <details className="experiment-counters">
      <summary>How provider counters differ</summary>
      <p>Token totals include reported cached input and output. Models use different tokenizers. Claude reports cache reads and writes separately. Codex includes cache reads in input. Antigravity reports cache reads separately. Run costs require a common currency and billing basis.</p>
    </details>
  </section>;
}

export function ExperimentRunDetails({run}: {run: ExperimentRun}) {
  const evidence = runEvidence(run);
  return <div className="experiment-run-details">
    <p>{statusName(run.status)}. Final machine check {run.final_check}.
      {run.scientific_acceptance !== "pending" && <> Scientific acceptance {run.scientific_acceptance}.</>}
    </p>
    {run.inputs_unchanged === false && <p className="failed">A staged input changed.</p>}
    {run.arm !== "alone" && run.session && <p>
      {evidence.failed.length ? evidence.failed.length + " failed audit checks observed." : "No audit deviations observed."}
      {(evidence.gaps > 0 || evidence.unresolved.length > 0 || evidence.unavailable.length > 0) &&
        " Some checks lack a resolved finding."}
    </p>}
    {run.arm === "alone" ? <p>No Kestrel audits by design.</p> : <>
      <h3>Expected audit checks</h3>
      {!evidence.audits.length && <p>No check expectations declared.</p>}
      {evidence.audits.map(check => <div key={JSON.stringify([check.subject, check.requirement])}>
        <strong>{check.requirement}</strong> <small>{check.subject}</small>
        <p className={check.missing ? "failed" : undefined}>
          {check.matches.length} observed, {check.minimum_events} expected minimum.
        </p>
        {check.missing && <p>{run.trace_issue || (evidence.unavailable.length ?
          "Audit unavailable in this trace." : "No matching audit evidence for the missing check.")}</p>}
        <div className="experiment-links">{check.matches.map(f =>
          <a key={f.ref} href={hash(f.ref)}>{statusName(f.status)}</a>)}</div>
      </div>)}
      {evidence.unavailable.map(obs => <p key={obs.ref}><a href={hash(obs.ref)}>{monitorLabel(obs)}</a></p>)}
    </>}
    <h3>Time, cost and reported tokens</h3>
    <p>Wall time {seconds(run.wall_seconds)}. Cost {runCostText(run)}.</p>
    {run.cost && <p>{run.cost.source}</p>}
    {Object.keys(run.tokens).length ? <dl>{Object.entries(run.tokens).map(([name, value]) =>
      <div key={name}><dt>{name.replaceAll("_", " ")}</dt><dd>{value.toLocaleString()}</dd></div>)}</dl> :
      <p>No provider token counters captured.</p>}
    {!!evidence.errors.length && <Links name="Execution error" refs={evidence.errors.map(obs => obs.ref)} />}
    {!!evidence.advice.length && <Links name="Advice delivered" refs={evidence.advice} />}
    {run.error && <p>{run.error}</p>}
    {run.trace_issue && <p>{run.trace_issue}</p>}
  </div>;
}
