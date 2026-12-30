// Shows one task, investigation or campaign, and what can be done with it.
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Button } from "@volery/ui/button";
import { api, type Attempt, type Campaign, type Event, type Finding, type Investigation, type Task } from "./api.ts";
import { Area, Do, Facts, Field, Input, Link, Problem, Section, Select, Tabs, Text, Time, TONE, useAnswer, useName } from "./parts.tsx";
import { active, checkOf, conversation, count, last, modelName, sentence, short, statusOf, usd } from "./research.ts";

export interface Context { name: string; text: string }
export type Tab = "activity" | "checks" | "files" | "details";
export interface Shell {
  campaign: Campaign; events: Event[];
  /** Sends an action, then reads the campaign again. */
  act(action: string, fields: object): Promise<unknown>;
  select(id: string | undefined): void;
  /** Opens the code in a task's workspace, at one file if it is named. */
  showCode(task: string, file?: string): void;
  codeOpen: boolean;
  context: Context | null;
  setContext(context: Context | null): void;
}

const Body = ({ children }: { children: ReactNode }) => <div className="flex flex-col gap-4 p-4">{children}</div>;
const Names = ({ ids, select }: { ids: string[]; select(id: string): void }) => ids.length ? <>{ids.map((id) => <Link key={id} className="mr-3" onClick={() => select(id)}>{short(id)}</Link>)}</> : <>None</>;

export function TaskPanel({ task, tab, setTab, shell }: { task: Task; tab: Tab; setTab(tab: Tab): void; shell: Shell }) {
  const { campaign: c, act, select } = shell, status = statusOf(task, c.tasks), check = checkOf(task), latest = last(task);
  const [picked, pick] = useState<string | null>(null), attempt = task.attempts.find((a) => a.id === picked) ?? latest;
  const denied = shell.events.filter((e) => e.kind === "permission_denied" && e.subject === latest?.id);
  const after = c.tasks.filter((t) => t.needs.includes(task.id)), stopping = !!latest?.cancel_requested && active(task.status);
  return <Body>
    <div>
      <div className="flex justify-between gap-3 text-xs"><Link onClick={() => select(task.investigation)}>{short(task.investigation)}</Link>
        <Link className="shrink-0" onClick={() => (shell.codeOpen ? select(task.id) : shell.showCode(task.id))}>{shell.codeOpen ? "Back to tasks" : "Open code"}</Link></div>
      <h2 className="text-base font-semibold wrap-anywhere">{short(task.id)}</h2>
      <p className={TONE[status.tone]}>{status.text}</p>
      <p className={TONE[check.tone]}>{check.text}</p>
      {latest?.explanation && <p className="text-muted-foreground mt-1 text-sm wrap-anywhere">{latest.explanation}</p>}
      {denied.length > 0 && <p className="text-signal-violet mt-1 text-sm wrap-anywhere">Kestrel denied {count(denied.length, "permission request")}: {[...new Set(denied.map((e) => e.data.title ?? "untitled"))].join(", ")}. If the task needs this, allow it in the agent's own settings, then retry.</p>}
      {task.status === "held" && after.length > 0 && <p className="mt-1 text-sm">Holding back <Names ids={after.map((t) => t.id)} select={select} /></p>}
    </div>
    {(active(task.status) || task.status === "ready" || task.status === "blocked") && <div className="flex flex-wrap gap-2">
      <Do act={() => act("cancel", { task: task.id })} disabled={stopping}>{active(task.status) ? (stopping ? "Asked to stop" : "Stop") : "Withdraw"}</Do>
    </div>}
    {task.retryable && <Retry key={task.attempts.length} task={task} shell={shell} />}
    {task.status === "unknown" && latest && <Resolve attempt={latest} shell={shell} />}
    <div className="flex flex-wrap items-end justify-between gap-2 border-b">
      <Tabs label="Task" now={tab} go={setTab} all={[["activity", "Activity"], ["checks", "Checks"], ["files", "Files"], ["details", "Details"]]} />
      {task.attempts.length > 1 && <Select aria-label="Attempt" className="mb-1 w-auto!" value={attempt!.id} onChange={(e) => pick(e.target.value)}>
        {task.attempts.map((a) => <option key={a.id} value={a.id}>Attempt {a.id.split("#")[1]}{a.id === latest!.id ? " (latest)" : ""}</option>)}
      </Select>}
    </div>
    <div role="tabpanel" className="flex flex-col gap-4">
      {tab === "activity" && (attempt ? <Activity task={task} attempt={attempt} events={shell.events} /> : <><p className="text-muted-foreground text-sm">No agent has worked on this yet. It will receive:</p><Text>{task.prompt}</Text></>)}
      {tab === "checks" && <Checks task={task} attempt={attempt} />}
      {tab === "files" && <Files task={task} attempt={attempt} shell={shell} />}
      {tab === "details" && <Details task={task} attempt={attempt} after={after.map((t) => t.id)} shell={shell} />}
    </div>
  </Body>;
}

function Retry({ task, shell: { campaign: c, events, act, context, setContext } }: { task: Task; shell: Shell }) {
  const latest = last(task), [message, setMessage] = useState(""), [agent, setAgent] = useState(latest?.agent ?? task.agent);
  const session = events.findLast((e) => e.kind === "session" && e.subject === latest?.id)?.data;
  const why = !latest?.session_id ? "There is no agent session to continue." : session?.can_resume === false ? "This agent cannot continue an earlier session." : agent !== latest.agent ? "Only the agent that started a session can continue it." : null;
  const whole = [message.trim(), context ? `Context, ${context.name}:\n\n${context.text}` : ""].filter(Boolean).join("\n\n") || null;
  const send = (resume: boolean) => act("retry", { task: task.id, resume, set_aside: !resume, message: whole, agent: agent === task.agent ? null : agent }).then(() => { setMessage(""); setContext(null); });
  return <div className="bg-card flex flex-col gap-2 rounded-lg border p-3">
    <Field label="What should the agent correct?"><Area value={message} onChange={(e) => setMessage(e.target.value)} /></Field>
    {context && <p className="flex items-center justify-between gap-2 text-sm"><span className="min-w-0 truncate">With {context.name}</span><Link onClick={() => setContext(null)}>Remove</Link></p>}
    {c.agents.length > 1 && <Field label="Agent"><Select value={agent} onChange={(e) => setAgent(e.target.value)}>{c.agents.map((a) => <option key={a}>{a}</option>)}</Select></Field>}
    <div className="flex flex-wrap gap-2">
      <Do variant="brand" act={() => send(true)} disabled={!!why || !whole}>Continue session</Do>
      <Do act={() => send(false)}>Start over</Do>
    </div>
    <p className="text-muted-foreground text-xs">{why ?? "Continue session sends only your message."} Start over uses a new session with the task's prompt and moves old output files into the campaign store.{task.reserve_usd !== null && ` Either one reserves ${usd(task.reserve_usd)}.`}</p>
  </div>;
}

export function Resolve({ attempt, shell: { act } }: { attempt: Attempt; shell: Shell }) {
  const [by, setBy] = useName(), [reason, setReason] = useState("");
  const settle = (outcome: string) => act("resolve", { attempt: attempt.id, outcome, by, reason });
  return <div className="bg-card flex flex-col gap-2 rounded-lg border p-3">
    <p className="text-sm">Work may have happened. Look at the activity and files, then record what you found.</p>
    <Field label="Your name"><Input value={by} onChange={(e) => setBy(e.target.value)} /></Field>
    <Field label="What did you find?"><Area value={reason} onChange={(e) => setReason(e.target.value)} /></Field>
    <div className="flex flex-wrap gap-2"><Do act={() => settle("succeeded")} disabled={!by.trim() || !reason.trim()}>It finished</Do><Do act={() => settle("failed")} disabled={!by.trim() || !reason.trim()}>It failed</Do></div>
  </div>;
}

function Activity({ task, attempt, events }: { task: Task; attempt: Attempt; events: Event[] }) {
  const lines = conversation(events, attempt.id, task.prompt), end = useRef<HTMLDivElement>(null), follow = active(attempt.state);
  const reply = attempt.reply_sha256 && !lines.some((l) => l.who === "agent") ? attempt.reply_sha256 : null; // recorded before the log kept messages
  const [log, setLog] = useState(false);
  useEffect(() => { if (follow) end.current?.scrollIntoView({ block: "nearest" }); }, [lines.length, follow]);
  return <>
    <ol aria-label="Activity" className="flex flex-col gap-3">{lines.map((l) => <li key={l.seq} className="text-sm">
      <div className="text-muted-foreground flex justify-between gap-2 text-xs"><span>{l.who === "person" ? "Sent to the agent" : l.who === "agent" ? "Agent" : l.who === "tool" ? "Action" : "Kestrel"}</span><Time at={l.at} /></div>
      {l.who === "tool" ? <div className="flex justify-between gap-3"><code className="min-w-0 font-mono text-xs wrap-anywhere">{l.text}</code><span className="text-muted-foreground shrink-0 text-xs">{l.status?.replaceAll("_", " ") ?? "status not reported"}</span></div>
        : <p className={`whitespace-pre-wrap wrap-anywhere ${l.who === "person" ? "bg-card rounded-md border p-2" : ""}`}>{l.text}</p>}
    </li>)}</ol>
    {reply && <Opened sha256={reply} title="Reply" />}
    {follow && <p className="text-signal-blue text-sm">Working since {new Date(attempt.started_at).toLocaleTimeString()}</p>}
    <div ref={end} />
    <Link onClick={() => setLog(!log)}>{log ? "Hide the agent's log" : "Show the agent's log"}</Link>
    {log && <Log attempt={attempt.id} />}
  </>;
}

function Log({ attempt }: { attempt: string }) {
  const { value, error } = useAnswer(attempt, () => api.log(attempt));
  return error ? <Problem>{error}</Problem> : value && (value.text ? <Text>{value.text}</Text> : <p className="text-muted-foreground text-sm">The agent logged nothing.</p>);
}

const OUTCOME: Record<string, [string, string]> = { passed: ["Passed", TONE.green], failed: ["Failed", TONE.red], error: ["Could not run", TONE.red], unverified: ["Not verified", TONE.violet], pending: ["Pending", TONE.violet], requires_review: ["Needs review", TONE.violet], not_applicable: ["Does not apply", ""] };

function Checks({ task, attempt }: { task: Task; attempt?: Attempt }) {
  const digest = attempt?.checked?.report_sha256 ?? null, [open, setOpen] = useState<string | null>(null);
  const report = useAnswer(digest, () => api.artifact(digest!)), gate = task.gate;
  if (!gate) return <p className="text-muted-foreground text-sm">The plan declares no check for this task, so Kestrel only confirmed that its required files exist.</p>;
  let findings: Finding[] = [], problem = report.error;
  if (report.value) try { findings = JSON.parse(report.value.text ?? "").findings; } catch { problem = "The check report is too large or cannot be read."; }
  const required = gate.project.protocol.requirements.flatMap((r) => gate.project.subjects.filter((s) => s.kind === r.applies_to).map((s) => ({ r, s })));
  return <>
    <p className="text-sm">{gate.project.objective} <span className="text-muted-foreground">{gate.blocks ? "Tasks that need this one wait until the required checks pass." : "The result is recorded and holds nothing back."}</span></p>
    {problem && <Problem>{problem}</Problem>}
    {attempt?.checked && !digest && <Problem>{attempt.checked.unsettled.join("; ")}</Problem>}
    {required.map(({ r, s }) => {
      const f = findings.find((x) => x.requirement.id === r.id && x.subject_id === s.id), [word, tone] = f ? OUTCOME[f.status] ?? [f.status, ""] : ["No result", ""];
      return <article key={`${r.id} ${s.id}`} className="flex flex-col gap-1.5 border-b pb-3 text-sm">
        <div className="flex justify-between gap-3"><h3 className="font-semibold">{r.obligation}</h3><span className={`shrink-0 ${tone}`}>{word}</span></div>
        {f && <p className="wrap-anywhere">{f.detail}</p>}
        <Facts rows={[["Checks", s.id], ["Level", r.level], ["Method", r.verifier],
          ...(f ? [["Limitation", f.limitation] as [string, ReactNode]] : []),
          ...Object.entries(f?.evidence ?? {}).map(([role, e]): [string, ReactNode] => [role, e.sha256 ? <Link onClick={() => setOpen(open === e.sha256 ? null : e.sha256)}>{e.path ?? "file"}, version {e.sha256.replace("sha256:", "").slice(0, 12)}</Link> : <span className={TONE.violet}>{e.path ?? "file"} is {e.state}</span>])]} />
      </article>;
    })}
    {open && <Opened sha256={open} title="Evidence that the check read" />}
    {task.attempts.length > 1 && <Section title="All attempts"><Facts rows={task.attempts.map((a) => [`Attempt ${a.id.split("#")[1]}`, a.checked ? (a.checked.status === "complete" ? "Required checks passed" : a.checked.unsettled.join("; ")) : "Not checked"])} /></Section>}
  </>;
}

/** A version kept in the campaign store. The text is shown as text and never run. */
function Opened({ sha256, title }: { sha256: string; title: string }) {
  const { value, error } = useAnswer(sha256, () => api.artifact(sha256));
  return <Section title={title}>
    {error && <Problem>{error}</Problem>}
    {value && !value.intact && <Problem>The archived bytes no longer match their hash.</Problem>}
    {value && (value.text === null ? <p className="text-sm">{value.bytes.toLocaleString()} bytes that are not text.</p> : <Text>{value.text || "(empty)"}</Text>)}
    {value?.truncated && <p className="text-muted-foreground text-xs">Only the first part of {value.bytes.toLocaleString()} bytes is shown.</p>}
  </Section>;
}

function Files({ task, attempt, shell }: { task: Task; attempt?: Attempt; shell: Shell }) {
  const [open, setOpen] = useState<string | null>(null), { value: now } = useAnswer(`${task.id} ${attempt?.id} ${attempt?.state}`, () => api.files(task.id));
  const given = shell.events.find((e) => e.kind === "starting" && e.subject === attempt?.id)?.data.inputs as Record<string, string> | undefined;
  const from = (name: string, sha: string) => shell.campaign.tasks.find((t) => task.needs.includes(t.id) && t.attempts.some((a) => a.handoff?.outputs.some((o) => o.name === name && o.sha256 === sha)));
  const row = (name: string, sha: string | undefined, note: ReactNode) => <li key={name} className="flex flex-col gap-0.5 border-b pb-2 text-sm">
    <div className="flex justify-between gap-3">{sha ? <Link onClick={() => setOpen(open === sha ? null : sha)}>{name}</Link> : <span>{name}</span>}{name.endsWith(".py") && now?.[name] && <Link className="shrink-0" onClick={() => shell.showCode(task.id, name)}>Show on code map</Link>}</div>
    <span className="text-muted-foreground text-xs">{note}{sha && ` Version ${sha.replace("sha256:", "").slice(0, 12)}.`}</span>
    {open === sha && sha && <Opened sha256={sha} title="Archived version" />}
  </li>;
  const inputs = Object.entries(given ?? {});
  return <>
    <Section title="Received">{inputs.length ? <ul className="flex flex-col gap-2">{inputs.map(([name, sha]) => { const source = from(name, sha); return row(name, sha, source ? <>From <Link onClick={() => shell.select(source.id)}>{short(source.id)}</Link>.</> : "Source not found."); })}</ul> : <p className="text-muted-foreground text-sm">{attempt ? "Nothing from other tasks." : "This task has not started."}</p>}</Section>
    <Section title="Produced">{task.outputs.length + task.optional_outputs.length ? <ul className="flex flex-col gap-2">{[...task.outputs, ...task.optional_outputs].map((name) => {
      const sha = attempt?.handoff?.outputs.find((o) => o.name === name)?.sha256;
      return row(name, sha, !sha ? task.optional_outputs.includes(name) ? attempt?.handoff ? <span className={TONE.violet}>Missing. The plan allowed for this.</span> : "The plan says that this file may be missing." : "Declared. This attempt archived no version of it." : !now ? "" : now[name] === null ? "Archived. It is no longer in the workspace." : now[name] === sha ? "Archived, and unchanged in the workspace." : "Archived. The workspace now holds a different version.");
    })}</ul> : <p className="text-muted-foreground text-sm">The plan declares no output files.</p>}</Section>
  </>;
}

function Details({ task, attempt, after, shell: { select, events } }: { task: Task; attempt?: Attempt; after: string[]; shell: Shell }) {
  const session = events.findLast((e) => e.kind === "session" && e.subject === attempt?.id)?.data;
  return <>
    <Facts rows={[["Needs", <Names ids={task.needs} select={select} />], ["Needed by", <Names ids={after} select={select} />], ["Agent", attempt?.agent ?? task.agent], ["Planned model", task.model ?? "The agent's default"], ["Workspace", task.workspace], ["Reserved", task.reserve_usd === null ? "Nothing" : usd(task.reserve_usd)],
      ...(attempt ? [["Attempt", attempt.id], ["Program", session?.agent_name ? `${session.agent_name} ${session.agent_version ?? ""}` : "Not reported"], ["Model", session?.models ? (session.model ? modelName(session.model, session.models, session.model) : "Not reported by the agent") : "Not recorded"], ["Permission mode", session?.permission_mode ?? "Not reported by the agent"], ["Session", attempt.session_id ?? "None"], ["Continues", attempt.resumes ?? "No earlier attempt"],
        ["Can continue", session ? (session.can_resume === undefined ? "Not recorded" : session.can_resume ? "Yes" : "No") : "Not known"],
        ["Started", new Date(attempt.started_at).toLocaleString()], ["Ended", attempt.ended_at ? new Date(attempt.ended_at).toLocaleString() : "Not yet"],
        ["Cost", attempt.cost_usd === null ? "Not reported by the agent" : `${attempt.cost_at_most ? "At most " : ""}${usd(attempt.cost_usd)}${attempt.cost_final ? "" : " so far"}${attempt.cost_at_most ? ", because the agent's total may include the attempt it continues" : ""}`], ["Tokens", attempt.session_tokens?.toLocaleString() ?? "Not reported by the agent"]] as [string, ReactNode][] : [])]} />
    <Section title="Prompt"><Text>{task.prompt}</Text></Section>
  </>;
}

export function InvestigationPanel({ item, shell }: { item: Investigation; shell: Shell }) {
  const { campaign: c, events, act, select } = shell, tasks = c.tasks.filter((t) => t.investigation === item.id), attempts = tasks.flatMap((t) => t.attempts).filter((a) => a.sent_at);
  const known = attempts.filter((a) => a.cost_usd !== null), decisions = events.filter((e) => e.subject === item.id), gone = item.abandoned;
  const [by, setBy] = useName(), [reason, setReason] = useState(""), [when, setWhen] = useState(""), [open, setOpen] = useState(false);
  const busy = tasks.some((t) => active(t.status)), clear = () => { setReason(""); setWhen(""); setOpen(false); };
  return <Body>
    <div><h2 className="text-base font-semibold">{short(item.id)}</h2><p className="text-sm">{item.objective}</p></div>
    {gone && <Section title="Why it stopped"><p className="text-sm wrap-anywhere">{gone.reason}</p><p className="text-muted-foreground text-xs">{gone.by}, {new Date(gone.at).toLocaleString()}. Stopping work is not evidence against the hypothesis.</p></Section>}
    {gone && <Section title="Reopen when"><p className="text-sm wrap-anywhere">{gone.reopen_when}</p></Section>}
    <Section title="Tasks"><Facts rows={tasks.map((t) => [short(t.id), <><Link onClick={() => select(t.id)}>{statusOf(t, c.tasks).text}</Link>{t.gate && <div className={TONE[checkOf(t).tone]}>{checkOf(t).text}</div>}</>])} /></Section>
    <Facts rows={[["Attempts", String(attempts.length)], ["Reported cost", known.length ? `${known.some((a) => a.cost_at_most) ? "At most " : ""}${usd(known.reduce((sum, a) => sum + a.cost_usd!, 0))}` : "None reported"], ["Without cost", count(attempts.length - known.length, "attempt")], ["Conclusion", "None recorded. Finished tasks do not answer the question by themselves."]]} />
    {decisions.length > 0 && <Section title="Decisions"><ol className="flex flex-col gap-2 text-sm">{decisions.map((e) => <li key={e.seq}><span className="text-muted-foreground text-xs">{new Date(e.at).toLocaleString()}</span><p className="wrap-anywhere">{sentence(e)}</p>{e.kind === "abandoned" && <p className="wrap-anywhere">Reopen when: {e.data.reopen_when}</p>}</li>)}</ol></Section>}
    {!open ? <div><Button type="button" size="sm" variant="outline" onClick={() => setOpen(true)} disabled={!gone && busy}>{gone ? "Reopen" : "Abandon"}</Button>{!gone && busy && <p className="text-muted-foreground mt-1 text-xs">Stop its running tasks first.</p>}</div>
      : <div className="bg-card flex flex-col gap-2 rounded-lg border p-3">
        <Field label="Your name"><Input value={by} onChange={(e) => setBy(e.target.value)} /></Field>
        <Field label={gone ? "What changed?" : "Why stop?"}><Area value={reason} onChange={(e) => setReason(e.target.value)} /></Field>
        {!gone && <Field label="What would justify reopening it?"><Area value={when} onChange={(e) => setWhen(e.target.value)} /></Field>}
        <div className="flex flex-wrap gap-2">
          <Do variant="brand" disabled={!by.trim() || !reason.trim() || (!gone && !when.trim())} act={() => (gone ? act("reopen", { investigation: item.id, by, reason }) : act("abandon", { investigation: item.id, by, reason, reopen_when: when })).then(clear)}>{gone ? "Reopen investigation" : "Abandon investigation"}</Do>
          <Button type="button" size="sm" variant="ghost" onClick={clear}>Cancel</Button>
        </div>
      </div>}
  </Body>;
}

export function CampaignPanel({ shell: { campaign: c, events, select }, open }: { shell: Shell; open(campaign: string): void }) {
  const from = events.find((e) => e.kind === "created")?.data.approves as { campaign: string } | undefined;
  const history = events.flatMap((e) => { const text = sentence(e); return text ? [{ ...e, text }] : []; }).slice(-60).reverse();
  const attempts = c.tasks.flatMap((t) => t.attempts).filter((a) => a.sent_at || active(a.state)).length;
  return <Body>
    <div><h2 className="text-base font-semibold">{c.id}</h2><p className="text-sm">{c.objective}</p>{from && <Link onClick={() => open(from.campaign)}>See how it was planned</Link>}</div>
    <Facts rows={[["Charged", `${usd(c.charged_usd)}${c.limits.max_usd === null ? ", with no spending limit" : ` of ${usd(c.limits.max_usd)}`}`],
      ["Unknown cost", c.attempts_without_cost ? `${count(c.attempts_without_cost, "attempt")} reported no cost, so the charge counts what was reserved` : "None"],
      ["Attempts", `${attempts}${c.limits.max_attempts === null ? "" : ` of ${c.limits.max_attempts}`}`], ["At once", `Up to ${count(c.limits.max_parallel, "attempt")}`], ["Time limit", `${c.limits.attempt_seconds} seconds for each attempt`]]} />
    <Section title="History"><ol className="flex flex-col gap-2 text-sm">{history.map((e) => <li key={e.seq} className="flex gap-3"><span className="text-muted-foreground shrink-0 text-xs leading-5"><Time at={e.at} /></span>{e.subject === c.id ? <span>{e.text}</span> : <Link className="text-foreground!" onClick={() => select(e.subject.split("#")[0])}>{e.text}</Link>}</li>)}</ol></Section>
  </Body>;
}
