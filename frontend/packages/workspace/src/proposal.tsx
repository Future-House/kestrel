// An agent proposes a campaign here. A person approves, revises or rejects it.
import { useState } from "react";
import { Button } from "@volery/ui/button";
import { api, type Campaign, type Event, type Overview, type Version } from "./api.ts";
import { Resolve, type Shell } from "./inspector.tsx";
import { Area, Dialog, Do, Facts, Field, Input, Link, Problem, Section, Text, Time, useName } from "./parts.tsx";
import { active, conversation, filesOf, last, modelName, permissionsOf, usd, withoutPlan } from "./research.ts";

const kept = (key: string, other: string) => { try { return localStorage.getItem(key) ?? other; } catch { return other; } };
const keep = (key: string, value: string) => { try { localStorage.setItem(key, value); } catch { /* asked again next time */ } };

/** Asks for a question. The agent works out the rest. */
export function Ask({ agents, act, done, byHand, close }: { agents: Overview["agents"]; act(action: string, fields: object): Promise<any>; done(campaign: string): void; byHand(): void; close(): void }) {
  const [question, setQuestion] = useState(""), [folder, setFolder] = useState(() => kept("kestrel-folder", "")), [command, setCommand] = useState(() => kept("kestrel-agent", agents[0]?.command.join(" ") ?? ""));
  const [limit, setLimit] = useState("1"), [env, setEnv] = useState(() => kept("kestrel-env", "")), [more, setMore] = useState(!command);
  const send = async () => {
    const answer = await act("propose", { question, folder, command: command.trim().split(/\s+/).filter(Boolean), env: env.split(",").map((s) => s.trim()).filter(Boolean), max_usd: Number(limit) });
    keep("kestrel-folder", folder); keep("kestrel-agent", command); keep("kestrel-env", env);
    done(answer.campaign);
  };
  return <Dialog title="New campaign" close={close}><div className="flex flex-col gap-4">
    <Field label="What do you want to find out?" note="Say what you know, what you doubt, and which files matter. The agent proposes investigations, tasks and limits for you to review."><Area rows={6} value={question} onChange={(e) => setQuestion(e.target.value)} /></Field>
    <Field label="Folder" note="Full path. The agent can read it while planning, and tasks get their own folders inside it."><Input value={folder} onChange={(e) => setFolder(e.target.value)} /></Field>
    {more ? <div className="grid gap-3 sm:grid-cols-2">
      <div className="sm:col-span-2"><Field label="Agent command" note="A program that speaks the Agent Client Protocol. It plans the campaign and does its tasks."><Input list="agents" value={command} onChange={(e) => setCommand(e.target.value)} /><datalist id="agents">{agents.map((a) => <option key={a.name} value={a.command.join(" ")} />)}</datalist></Field></div>
      <Field label="Variables to pass" note="Names only, separated by commas."><Input value={env} onChange={(e) => setEnv(e.target.value)} /></Field>
      <Field label="Planning limit, USD" note="For the proposal and its revisions."><Input type="number" min="0.01" step="0.01" value={limit} onChange={(e) => setLimit(e.target.value)} /></Field>
    </div> : <p className="text-sm wrap-anywhere">Planned by <code className="font-mono text-xs">{command}</code>, for up to {usd(Number(limit))}. <Link onClick={() => setMore(true)}>Change</Link></p>}
    <div className="flex flex-wrap items-center gap-2"><Link className="flex-1" onClick={byHand}>Write the plan yourself</Link><Button type="button" size="sm" variant="ghost" onClick={close}>Cancel</Button>
      <Do variant="brand" act={send} disabled={!question.trim() || !folder.trim() || !command.trim() || !(Number(limit) > 0)}>Propose a plan</Do></div>
    <p className="text-muted-foreground text-xs">This starts one agent, which can spend money. No research task starts until you approve a plan and run it. Claude Code can only read while it plans. Any other agent follows its own settings.</p>
  </div></Dialog>;
}

export function ProposalPanel({ shell, version, versions, pick, selected, open }: { shell: Shell; version: Version | undefined; versions: Version[]; pick(attempt: string): void; selected: string | undefined; open(campaign: string): void }) {
  const { campaign: c, events, act, select } = shell, { question, folder, decision, grants } = c.proposal!, task = c.tasks[0]!, latest = last(task), working = c.running || active(task.status), plan = version?.plan;
  const newest = versions.at(-1), old = version !== newest, chosen = plan?.investigations.flatMap((i) => i.tasks.map((t) => ({ ...t, at: `${plan.id}/${i.id}/${t.id}`, in: i.id }))).find((t) => t.at === selected), item = plan?.investigations.find((i) => `${plan.id}/${i.id}` === selected);
  return <div className="flex flex-col gap-4 p-4">
    <div><h2 className="text-base font-semibold wrap-anywhere">{plan ? plan.id : "Proposal"}</h2>
      <p className={working ? "text-signal-blue" : undefined}>{decision ? (decision.outcome === "approved" ? `Approved by ${decision.by}` : `Rejected by ${decision.by}`) : working ? "The agent is planning" : task.status === "unknown" ? "Outcome unknown" : task.status === "failed" ? "The agent failed" : task.status === "cancelled" ? "Stopped" : version?.problem ? "This plan needs changes" : plan ? "Ready for your review" : "The agent needs an answer"}</p>
      {decision?.reason && <p className="text-sm wrap-anywhere">{decision.reason}</p>}
      {decision?.created && <Link onClick={() => open(decision.created!)}>Open {decision.created}</Link>}
      {latest?.explanation && <p className="text-muted-foreground text-sm wrap-anywhere">{latest.explanation}</p>}
    </div>
    {chosen ? <section className="flex flex-col gap-2 border-b pb-4"><div className="flex justify-between gap-3"><h3 className="font-semibold">{chosen.in}/{chosen.id}</h3><Link onClick={() => select(undefined)}>Back to the plan</Link></div>
      <Text>{chosen.prompt}</Text><Facts rows={[["Model", modelName(chosen.model, version!.models, version!.model)], ["Needs", chosen.depends_on.join(", ") || "Nothing"], ["Produces", chosen.outputs.join(", ") || "No declared files"], ["Check", chosen.check ?? "None"], ["Reserves", usd(chosen.reserve_usd)], ...permissionsOf(chosen)]} /></section>
      : plan && <section className="flex flex-col gap-3 border-b pb-4"><p className="font-semibold">{plan.objective}</p>{item && <p className="text-sm">{item.id}: {item.objective}</p>}<Section title="Why this plan"><p className="text-sm whitespace-pre-wrap wrap-anywhere">{plan.rationale}</p></Section>
        {plan.questions.length > 0 && <Section title="Please confirm"><ul className="ml-4 list-disc text-sm">{plan.questions.map((q) => <li key={q}>{q}</li>)}</ul></Section>}
        <Section title="Files"><Facts rows={filesOf(plan)} /><p className="text-muted-foreground text-xs">A task fails without a required file. A file that you asked for but do not see here is not part of the plan.</p></Section>
        <Facts rows={[["Limit", usd(plan.max_usd)], ["At once", `Up to ${plan.max_parallel}`], ["Folder", `${folder}/${plan.id}`]]} /></section>}
    {plan && !decision && <Section title={grants ? "Approval allows" : "Permissions to allow first"}>
      <p className="text-sm">{grants ? "Approving gives each task these permissions in Claude Code, and lets it read and write in its own folder. Everything else that asks is denied, unless your own Claude Code settings allow it." : "Kestrel cannot set permissions for this agent, and denies every request while a task runs. Allow these in the agent's own settings before you run the campaign. Those settings also decided what it could do while it planned."}</p>
      {grants && plan.investigations.some((i) => i.tasks.some((t) => t.permissions?.run.length)) && <><p className="text-sm wrap-anywhere">Claude Code runs these commands in its sandbox, or not at all. There they can write only in the task's folder and a temporary folder, and contact only the hosts listed. They can read only what is listed from {Object.values(version?.sandboxes ?? {})[0]?.hidden.join(", ") ?? "your home folder"}, and other files as you can. Your own Claude Code settings can widen these limits.</p>
        <p className="text-signal-violet text-sm">These limits were tested only on macOS, and Claude Code does not call its sandbox a security boundary. Treat a listed command as if it can do anything that your account can, including using the network.</p></>}
      {plan.investigations.flatMap((i) => i.tasks.map((t) => <div key={`${i.id}/${t.id}`} className="border-b pb-2"><Link onClick={() => select(`${plan.id}/${i.id}/${t.id}`)}>{t.id}</Link><Facts rows={[["Model", modelName(t.model, version!.models, version!.model)], ["Reserves", usd(t.reserve_usd)], ...(permissionsOf(t).length ? permissionsOf(t) : [["Nothing", "It only answers in text"] as [string, string]]), ...(version?.sandboxes?.[`${i.id}/${t.id}`]?.programs.length ? [["Its programs read", version.sandboxes[`${i.id}/${t.id}`]!.programs.join(", ")] as [string, string]] : [])]} /></div>))}
      <p className="text-muted-foreground text-xs">The planning agent wrote this list, and it can be incomplete.</p>
    </Section>}
    {version?.problem && <Problem>{`Kestrel cannot create this plan. ${version.problem}`}</Problem>}
    {versions.length > 1 && <p className="flex flex-wrap gap-x-3 text-sm">Versions {versions.map((v, i) => <Link key={v.attempt} aria-pressed={v === version} className="aria-pressed:text-foreground aria-pressed:font-semibold" onClick={() => pick(v.attempt)}>{i + 1}</Link>)}</p>}
    {working && <div className="flex flex-wrap gap-2"><Do act={() => act("cancel", { task: task.id })} disabled={!active(task.status) || !!latest?.cancel_requested}>{latest?.cancel_requested ? "Asked to stop" : "Stop"}</Do></div>}
    {!decision && !working && (task.status === "unknown" ? <Resolve attempt={latest!} shell={shell} /> : <Decide key={task.attempts.length} shell={shell} version={old ? undefined : version} old={old} />)}
    <Talk events={events} c={c} question={question} />
  </div>;
}

function Decide({ shell: { campaign: c, act }, version, old }: { shell: Shell; version: Version | undefined; old: boolean }) {
  const [message, setMessage] = useState(version?.problem ? `Kestrel cannot create this plan. ${version.problem}` : ""), [by, setBy] = useName(), [rejecting, setRejecting] = useState(false), [reason, setReason] = useState("");
  const ready = version?.plan && !version.problem;
  return <div className="bg-card flex flex-col gap-3 rounded-lg border p-3">
    {old && <p className="text-sm">This is an earlier version. Only the newest one can be approved. To go back, ask the agent for it.</p>}
    {rejecting ? <><Field label="Your name"><Input value={by} onChange={(e) => setBy(e.target.value)} /></Field><Field label="Why reject it?"><Area value={reason} onChange={(e) => setReason(e.target.value)} /></Field>
      <div className="flex flex-wrap gap-2"><Do variant="brand" disabled={!by.trim() || !reason.trim()} act={() => act("reject", { campaign: c.id, by, reason })}>Reject proposal</Do><Button type="button" size="sm" variant="ghost" onClick={() => setRejecting(false)}>Cancel</Button></div></>
      : <>{ready && <><Field label="Your name"><Input value={by} onChange={(e) => setBy(e.target.value)} /></Field>
        <div className="flex flex-wrap items-center gap-2"><Do variant="brand" disabled={!by.trim()} act={() => act("approve", { campaign: c.id, by, reply_sha256: version.reply_sha256 })}>Approve plan</Do><span className="text-muted-foreground text-xs">{c.proposal!.grants ? "Creates the campaign and allows the permissions above." : "Creates the campaign."} Nothing starts until you run it.</span></div></>}
        <Field label={version?.plan ? "Or ask for changes" : "Reply to the agent"}><Area value={message} onChange={(e) => setMessage(e.target.value)} /></Field>
        <div className="flex flex-wrap gap-2"><Do disabled={!message.trim()} act={() => act("revise", { campaign: c.id, message })}>{version?.plan ? "Revise" : "Send"}</Do><Button type="button" size="sm" variant="ghost" onClick={() => setRejecting(true)}>Reject</Button></div></>}
  </div>;
}

/** The whole conversation, over every attempt. The first request is shown as the person wrote it. */
function Talk({ events, c, question }: { events: Event[]; c: Campaign; question: string }) {
  const [log, setLog] = useState<string | null>(null), latest = last(c.tasks[0]!);
  const lines = c.tasks[0]!.attempts.flatMap((a, i) => conversation(events, a.id, "").map((l) => (l.who === "person" && i === 0 ? { ...l, text: question } : l)));
  return <Section title="Conversation"><ol className="flex flex-col gap-3">{lines.map((l) => <li key={l.seq} className="text-sm">
    <div className="text-muted-foreground flex justify-between gap-2 text-xs"><span>{l.who === "person" ? "You" : l.who === "agent" ? "Agent" : l.who === "tool" ? "Action" : "Kestrel"}</span><Time at={l.at} /></div>
    {l.who === "tool" ? <code className="font-mono text-xs wrap-anywhere">{l.text}</code> : <p className={`whitespace-pre-wrap wrap-anywhere ${l.who === "person" ? "bg-card rounded-md border p-2" : ""}`}>{l.who === "agent" ? withoutPlan(l.text) : l.text}</p>}
  </li>)}</ol>
    {latest && <Link onClick={() => void api.log(latest.id).then((x) => setLog(log === null ? x.text || "The agent logged nothing." : null), (e: Error) => setLog(e.message))}>{log === null ? "Show the agent's log" : "Hide the agent's log"}</Link>}
    {log !== null && <Text>{log}</Text>}
  </Section>;
}
