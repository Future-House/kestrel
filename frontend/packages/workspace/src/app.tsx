// The workspace: campaigns on the left, their tasks or the code inside one task in the middle, and what is selected on the right.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { App as CodeMap, type Above, type Host } from "@volery/canvas/app";
import { Drawing } from "@volery/canvas/drawing";
import type { Spots } from "@volery/canvas/view";
import { Button } from "@volery/ui/button";
import wordmark from "../../../../src/kestrel/reports/review_assets/futurehouse.svg";
import { api, Unreachable, type Campaign, type Event, type Overview } from "./api.ts";
import { Create } from "./create.tsx";
import { Ask, ProposalPanel } from "./proposal.tsx";
import { CampaignPanel, InvestigationPanel, TaskPanel, type Context, type Shell, type Tab } from "./inspector.tsx";
import { Dialog, Do, Link, Problem, TONE } from "./parts.tsx";
import { count, proposed, researchView, short, usd } from "./research.ts";

/** What is on screen. It lives in the address, so Back works and a reload changes nothing. */
interface Place { c?: string; s?: string; v: "research" | "code"; t: Tab }
const read = (): Place => { const q = new URLSearchParams(location.hash.slice(1)); return { c: q.get("c") ?? undefined, s: q.get("s") ?? undefined, v: q.get("v") === "code" ? "code" : "research", t: (["checks", "files", "details"] as const).find((t) => t === q.get("t")) ?? "activity" }; };

function usePlace(): [Place, (now: Partial<Place>) => void] {
  const [place, set] = useState(read);
  useEffect(() => { const back = () => set(read()); addEventListener("popstate", back); return () => removeEventListener("popstate", back); }, []);
  return [place, useCallback((now) => {
    const next = { ...read(), ...now }, q = new URLSearchParams(Object.entries(next).filter(([, v]) => v !== undefined) as [string, string][]);
    if (`#${q}` !== location.hash) history.pushState(null, "", `#${q}`);
    set(next);
  }, [])];
}

/** Asks again and again while the page is open. Asks less often while it is hidden. */
function usePoll(ask: () => Promise<unknown>, every: number, key: string) {
  const now = useRef<() => Promise<void>>(async () => {});
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout>, over = false, turn = 0;
    const next = async () => { const mine = ++turn; clearTimeout(timer); await ask(); if (!over && mine === turn) timer = setTimeout(next, document.hidden ? every * 10 : every); };
    now.current = next;
    void next();
    const seen = () => { if (!document.hidden) void next(); };
    document.addEventListener("visibilitychange", seen);
    return () => { over = true; clearTimeout(timer); document.removeEventListener("visibilitychange", seen); };
  }, [key]);
  return now;
}

const say = (e: unknown) => (e instanceof Error ? e.message : String(e));

export function App() {
  const [place, go] = usePlace(), [overview, setOverview] = useState<Overview | null>(null), [lost, setLost] = useState<string | null>(null);
  const [shown, setShown] = useState<{ campaign: Campaign; events: Event[] } | null>(null), [missing, setMissing] = useState<string | null>(null);
  const [dialog, setDialog] = useState<"ask" | "create" | "run" | null>(null), [context, setContext] = useState<Context | null>(null), [read_, setRead] = useState<ReadonlySet<string>>(new Set());
  const events = useRef<{ id: string; list: Event[] }>({ id: "", list: [] });

  const list = usePoll(async () => { try { setOverview(await api.overview()); setLost(null); } catch (e) { setLost(say(e)); } }, 3000, "");
  const wanted = place.c;
  const campaign = usePoll(async () => {
    if (!wanted) return;
    if (events.current.id !== wanted) events.current = { id: wanted, list: [] };
    const held = events.current;
    try {
      const answer = await api.campaign(wanted, held.list.at(-1)?.seq ?? 0), from = held.list.at(-1)?.seq ?? 0;
      if (events.current !== held) return; // another campaign was opened meanwhile
      const fresh = answer.events.filter((e) => e.seq > from);
      if (fresh.length) events.current = { id: wanted, list: [...held.list, ...fresh] };
      setShown({ campaign: answer, events: events.current.list }); setMissing(null); setLost(null);
    } catch (e) { if (e instanceof Unreachable) setLost(e.message); else setMissing(say(e)); }
  }, 1000, wanted ?? "");
  useEffect(() => { if (!wanted && overview?.campaigns.length) go({ c: overview.campaigns.at(-1)!.id }); }, [wanted, overview]);

  const act = async (action: string, fields: object) => { const answer = await api.act(action, fields); await Promise.all([campaign.current(), list.current()]); return answer; };
  const c = shown && shown.campaign.id === wanted ? shown.campaign : null, log = shown?.events ?? [];
  const task = c?.tasks.find((t) => t.id === place.s), item = c?.investigations.find((i) => i.id === place.s);
  const coding = place.v === "code" && (!!task || !place.s), project = coding && !task, [bar, setBar] = useState<HTMLElement | null>(null);
  const target = useRef<{ file: string; n: number } | null>(null), [jump, setJump] = useState(0);
  const shell: Shell | null = c && { campaign: c, events: log, act, context, setContext, select: (s) => go({ s, v: "research" }), codeOpen: coding,
    showCode: (s, file) => { if (file) { target.current = { file, n: jump + 1 }; setJump(jump + 1); } go({ s, v: "code" }); } };
  /** A second click on a task opens its code, as a second click on a file opens the file. */
  const pick = (s: string) => { const again = read().s === s && c?.tasks.some((t) => t.id === s); go({ s, v: again ? "code" : "research" }); };
  const open = (id: string) => go({ c: id, s: undefined, v: "research" }), [chosen, choose] = useState<string | null>(null);
  const versions = (c?.proposal?.versions ?? []).filter((x) => x.plan || x.problem), version = versions.find((x) => x.attempt === chosen) ?? versions.at(-1);
  const drawn = c?.proposal ? (version?.plan ? proposed(c, version.plan, version.models, version.model) : null) : c;
  const view = useMemo(() => drawn && researchView(drawn, c?.proposal ? [] : log, place.s), [c, log, place.s, version?.attempt]);
  const [campaigns, proposals] = [overview?.campaigns.filter((x) => !x.proposal) ?? [], overview?.campaigns.filter((x) => x.proposal && x.proposal.decision?.outcome !== "approved") ?? []];
  const failed = c?.launches.findLast((l) => l.refused && !read_.has(l.id));
  const ready = c?.tasks.filter((t) => t.status === "ready") ?? [], stopped = c?.investigations.filter((i) => i.abandoned) ?? [];
  const nav = "hover:bg-accent focus-visible:ring-ring/50 aria-[current]:bg-accent flex w-full flex-col rounded-md px-2 py-1 text-left text-sm outline-none focus-visible:ring-[3px] aria-[current]:font-semibold";

  return <div className={`grid min-h-full grid-rows-[auto_auto_70vh_auto] lg:h-full lg:grid-rows-[auto_minmax(0,1fr)] ${project ? "lg:grid-cols-[210px_minmax(0,1fr)]" : "lg:grid-cols-[210px_minmax(0,1fr)_390px]"}`}>
    <header className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 border-b px-4 py-1.5 lg:col-span-full lg:flex-nowrap">
      <h1 className="flex shrink-0 items-center gap-2 text-base font-semibold"><img src={wordmark} alt="FutureHouse" width="122" height="18" className="dark:invert" /><span aria-hidden>/</span>Kestrel</h1>
      <div ref={setBar} className="flex min-w-0 flex-1 items-center gap-2">{!coding && <p className="text-muted-foreground truncate text-sm" title={c?.objective}>{c?.objective}</p>}</div>
      {c && !c.proposal && !project && <>
        <Do act={() => act("pause", { campaign: c.id, paused: !c.paused })}>{c.paused ? "Allow new attempts" : "Pause"}</Do>
        <Button type="button" size="sm" variant="brand" disabled={c.running || c.paused || !ready.length} onClick={() => setDialog("run")}>{c.running ? "Running" : "Run"}</Button>
      </>}
    </header>
    <nav aria-label="Campaigns" className="bg-secondary flex flex-col gap-4 overflow-auto border-r p-3">
      <div>{campaigns.map((x) => <button key={x.id} type="button" className={nav} aria-current={x.id === wanted && !project ? "true" : undefined} onClick={() => open(x.id)}>
        <span className="truncate">{x.id}</span><span className={`text-xs font-normal ${x.running ? TONE.blue : "text-muted-foreground"}`}>{x.running ? "Running" : `${x.statuses.filter((s) => s === "succeeded").length} of ${count(x.statuses.length, "task")} finished`}</span></button>)}
        {overview && <Button type="button" size="sm" variant="outline" className="mt-2 w-full" onClick={() => setDialog("ask")}>New campaign</Button>}
      </div>
      {proposals.length > 0 && <div><h2 className="text-muted-foreground px-2 pb-1 text-xs">Proposals</h2>{proposals.map((x) => <button key={x.id} type="button" className={nav} aria-current={x.id === wanted ? "true" : undefined} onClick={() => open(x.id)}>
        <span className="truncate">{x.proposal!.question}</span><span className={`text-xs font-normal ${x.running ? TONE.blue : "text-muted-foreground"}`}>{x.running ? "Planning" : x.proposal!.decision ? "Rejected" : "Waiting for you"}</span></button>)}</div>}
      {c && !c.proposal && !project && <div><h2 className="text-muted-foreground px-2 pb-1 text-xs">Investigations</h2>{c.investigations.filter((i) => !i.abandoned).map((i) => <button key={i.id} type="button" className={nav} aria-current={i.id === place.s ? "true" : undefined} onClick={() => go({ s: i.id, v: "research" })}>{short(i.id)}</button>)}</div>}
      {stopped.length > 0 && !project && <div><h2 className="text-muted-foreground px-2 pb-1 text-xs">Abandoned</h2>{stopped.map((i) => <button key={i.id} type="button" className={nav} aria-current={i.id === place.s ? "true" : undefined} onClick={() => go({ s: i.id, v: "research" })}>{short(i.id)}</button>)}</div>}
      {overview?.code && <div><h2 className="text-muted-foreground px-2 pb-1 text-xs">Project code</h2><button type="button" className={nav} title={overview.code} aria-current={project ? "true" : undefined} onClick={() => go({ s: undefined, v: "code" })}><span className="truncate">{folder(overview.code)}</span></button></div>}
      {c && !project && <p className="text-muted-foreground mt-auto px-2 text-xs">{usd(c.charged_usd)} charged{c.limits.max_usd !== null && ` of ${usd(c.limits.max_usd)}`}{c.attempts_without_cost > 0 && <span className="block">Cost unknown for {count(c.attempts_without_cost, "attempt")}</span>}</p>}
    </nav>
    <main className="flex min-h-0 min-w-0 flex-col">
      {lost && <div role="alert" className="bg-card text-signal-red border-b px-3 py-2 text-sm">{lost}{c && " This page shows the last state it read."}</div>}
      {c?.paused && <div className="bg-card border-b px-3 py-2 text-sm">Paused. No new attempt starts, and running attempts continue.</div>}
      {failed && <div role="alert" className="bg-card flex items-start justify-between gap-3 border-b px-3 py-2 text-sm"><span className="text-signal-red whitespace-pre-wrap wrap-anywhere">{failed.subject} did not start. {failed.output.trim()}</span><Link className="shrink-0" onClick={() => setRead(new Set([...read_, failed.id]))}>Dismiss</Link></div>}
      {coding ? <Code key={task?.id ?? ""} task={task?.id ?? ""} root={task ? task.workspace : overview?.code ?? null} target={target} jump={jump} bar={bar} above={task && c ? { kind: "Campaign", name: c.id, title: short(task.id), leave: () => go({ v: "research" }) } : undefined}
        give={async (name, text) => { if (!task?.retryable) throw new Error("Select a task that failed, was cancelled or is held. Kestrel can send context only with a new message to its agent."); setContext({ name, text }); }} />
        : missing && !c ? <div className="flex-1 p-6">{missing !== lost && <Problem>{missing}</Problem>}</div>
        : c && view ? <><Drawing view={view} at={c.proposal ? `${c.id} ${version?.attempt}` : c.id} go={pick} onBackground={() => go({ s: undefined, v: "research" })}
          hint={({ go }) => c.proposal ? undefined : go === place.s ? "Click again to open its code." : "Double-click to open its code."}><p role="status" className="sr-only">{view.hint}</p></Drawing>{c.proposal ? <p className="text-muted-foreground border-t px-3 py-1.5 text-xs">Proposed by an agent. Nothing here has run.</p> : <Legend />}</>
        : c?.proposal ? <p className="m-auto max-w-md p-6 text-center text-sm">{c.running ? "The agent is planning. Its plan will be drawn here." : "There is no plan to draw yet."}</p>
        : overview && !overview.campaigns.length && !wanted ? <div className="m-auto flex max-w-md flex-col items-center gap-3 p-6 text-center"><h2 className="text-base font-semibold">No campaigns yet</h2><p className="text-sm">A campaign holds a research question, the investigations that compete to answer it, and the tasks that agents do for each.</p><Button type="button" variant="brand" size="sm" onClick={() => setDialog("ask")}>New campaign</Button></div> : <div className="flex-1" />}
    </main>
    {!project && <aside aria-label="Selected" className="bg-background min-h-0 overflow-auto border-l">
      {shell && (c?.proposal ? <ProposalPanel key={c.id} shell={shell} version={version} versions={versions} pick={choose} selected={place.s} open={open} /> : task ? <TaskPanel key={task.id} task={task} tab={place.t} setTab={(t) => go({ t })} shell={shell} /> : item ? <InvestigationPanel key={item.id} item={item} shell={shell} /> : <CampaignPanel shell={shell} open={open} />)}
    </aside>}
    {dialog === "ask" && overview && <Ask agents={overview.agents} act={act} close={() => setDialog(null)} byHand={() => setDialog("create")} done={(id) => { setDialog(null); open(id); }} />}
    {dialog === "create" && overview && <Create agents={overview.agents} act={act} close={() => setDialog(null)} done={(id) => { setDialog(null); open(id); }} />}
    {dialog === "run" && c && <Dialog title={`Run ${c.id}`} close={() => setDialog(null)}><div className="flex flex-col gap-3 text-sm">
      <p>This starts {count(ready.length, "ready task")}, up to {c.limits.max_parallel} at once, and then the tasks that depend on them. Agents act as you on this computer and can spend money.</p>
      <ul>{ready.map((t) => <li key={t.id}>{short(t.investigation)}/{short(t.id)} with {t.agent}, {t.model ? `model ${t.model}` : "on its default model"}</li>)}</ul>
      <p>{c.limits.max_usd === null ? "This campaign has no spending limit." : `${usd(Math.max(0, c.limits.max_usd - c.charged_usd))} of ${usd(c.limits.max_usd)} is left. An agent can pass its reservation before Kestrel stops it.`}</p>
      <div className="flex flex-wrap justify-end gap-2"><Button type="button" size="sm" variant="ghost" onClick={() => setDialog(null)}>Cancel</Button><Do variant="brand" act={async () => { await act("run", { campaign: c.id }); setDialog(null); }}>Start agents</Do></div>
    </div></Dialog>}
  </div>;
}

const Legend = () => <ul aria-label="Legend" className="text-muted-foreground flex flex-wrap gap-x-5 gap-y-1 border-t px-3 py-1.5 text-xs">
  <li className="flex items-center gap-2"><svg width="28" height="6" aria-hidden><path d="M2 3H26" className="stroke-muted-foreground [stroke-dasharray:0.5_6] [stroke-linecap:round] [stroke-width:2.5]" /></svg>Declared in the plan</li>
  <li className="flex items-center gap-2"><svg width="28" height="6" aria-hidden><path d="M2 3H26" className="stroke-signal-green [stroke-width:1.6]" /></svg>Files were handed over</li>
</ul>;

const folder = (path: string) => path.slice(path.lastIndexOf("/") + 1);

/** The code map of the selected task's workspace, or of the folder given at startup. */
function Code({ task, root, target, jump, bar, above, give }: { bar: HTMLElement | null; above?: Above; task: string; root: string | null; target: { current: { file: string; n: number } | null }; jump: number; give: Host["addToChat"] }) {
  const show = useRef<((file: string) => void) | null>(null), changed = useRef<(() => void)[]>([]), giving = useRef(give), spots = useRef<Record<string, Spots>>({});
  giving.current = give;
  const open = () => { if (target.current && show.current) { show.current(target.current.file); target.current = null; } };
  const host = useMemo((): Host => ({
    api: { workspace: () => api.code(task, "workspace"), project: (r) => api.code(task, "project", r), file: (r, id) => api.code(task, "file", r, id), symbol: (r, id) => api.code(task, "symbol", r, id) },
    onChange: (l) => { changed.current.push(l); }, onShow: (l) => { show.current = l; open(); }, chatLabel: "Give to agent",
    addToChat: (name, text) => giving.current(name, text), spots: { read: () => spots.current, write: (all) => { spots.current = all; } },
  }), [task]);
  useEffect(open, [jump]);
  const version = useRef<number | null>(null);
  usePoll(async () => {
    if (!root) return;
    try { const now = await api.code(task, "version"); if (version.current !== null && now !== version.current) changed.current.forEach((l) => l()); version.current = now; } catch { /* the map reports it */ }
  }, 2000, task);
  if (!root) return <p className="m-auto max-w-md p-6 text-center text-sm">Open a task to map the code in its workspace, or start the workspace with --code FOLDER to map a project.</p>;
  return <><CodeMap host={host} above={above} bar={(path) => bar && createPortal(path, bar)} />
    <div className="text-muted-foreground flex flex-wrap gap-x-5 border-t px-3 py-1.5 text-xs"><p>Current files. Links are read from the source and were not observed while it ran.</p><p className="min-w-40 flex-1 truncate" title={root}>{root}</p></div></>;
}
