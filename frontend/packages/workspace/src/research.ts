// Turns a campaign into blocks and links to draw, and into words. No React here.
import { layout } from "@volery/canvas/layout";
import type { Block, Group, Tone, View, Wire } from "@volery/canvas/view";
import type { Attempt, Campaign, Event, Model, Plan, Status, Task } from "./api.ts";

export const short = (id: string) => id.slice(id.lastIndexOf("/") + 1);
export const last = (task: Task): Attempt | undefined => task.attempts.at(-1);
export const active = (status: Status) => status === "starting" || status === "running";
/** A cost too small for two decimals is not shown as nothing. */
export const usd = (n: number) => (n > 0 && n < 0.01 ? "under $0.01" : `$${n.toFixed(2)}`);
export const count = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/** The optional files that the last attempt ended without. None are missing before it delivers its files. */
export function missing(task: Task): string[] {
  const made = last(task)?.handoff?.outputs.map((o) => o.name);
  return made ? task.optional_outputs.filter((name) => !made.includes(name)) : [];
}

/** What happened to the work. It says nothing about the science. `all` holds the campaign's tasks. */
export function statusOf(task: Task, all: Task[]): { text: string; tone: Tone } {
  switch (task.status) {
    case "ready": return { text: "Ready to start", tone: "plain" };
    case "blocked": return { text: `Waiting for ${all.filter((t) => task.needs.includes(t.id) && t.status !== "succeeded").map((t) => short(t.id)).join(", ")}`, tone: "plain" };
    case "starting": return { text: "Starting", tone: "blue" };
    case "running": return { text: last(task)?.cancel_requested ? "Stopping" : "Running", tone: "blue" };
    case "succeeded": { const n = missing(task).length; return n ? { text: `Finished, ${count(n, "file")} missing`, tone: "violet" } : { text: "Finished", tone: "plain" }; }
    case "held": return { text: "Finished, held by a check", tone: "red" };
    case "failed": return { text: "Failed", tone: "red" };
    case "cancelled": return { text: "Cancelled", tone: "plain" };
    case "unknown": return { text: "Outcome unknown", tone: "violet" };
    case "abandoned": return { text: "Not started", tone: "plain" };
    case "proposed": return { text: "Proposed", tone: "plain" };
  }
}

/** What the declared checks found in the last finished attempt. */
export function checkOf(task: Task): { text: string; tone: Tone } {
  if (!task.gate) return { text: "No check declared", tone: "plain" };
  const checked = last(task)?.checked;
  if (!checked) return { text: "Not checked yet", tone: "plain" };
  return checked.status === "complete" ? { text: "Required checks passed", tone: "green" } : { text: "Required checks not passed", tone: "red" };
}

/** Tasks whose files a later task was given, as `<from> <to>`. Read from what each attempt received, not from the plan. */
export function deliveries(tasks: Task[], events: Event[]): Set<string> {
  const made = new Map<string, string>(), found = new Set<string>();
  for (const task of tasks) for (const attempt of task.attempts) for (const o of attempt.handoff?.outputs ?? []) made.set(`${task.id} ${o.name} ${o.sha256}`, task.id);
  const tasksById = new Map(tasks.map((t) => [t.id, t]));
  for (const e of events) if (e.kind === "starting") {
    const to = e.subject.slice(0, e.subject.lastIndexOf("#"));
    for (const [name, sha256] of Object.entries((e.data.inputs ?? {}) as Record<string, string>))
      for (const need of tasksById.get(to)?.needs ?? []) if (made.has(`${need} ${name} ${sha256}`)) found.add(`${need} ${to}`);
  }
  return found;
}

const SIZE = { width: 220, column: 290, gap: 24, rows: 6 }, HEIGHT = 66, EDGE = 20, TITLE = 58;

/** Each investigation is a titled area that holds its tasks, from left to right in the order they depend on each other. */
export function researchView(c: Campaign, events: Event[], selected: string | undefined): View<string> {
  const blocks: Block<string>[] = [], wires: Wire[] = [], groups: Group<string>[] = [], delivered = deliveries(c.tasks, events);
  let y = 0;
  for (const item of c.investigations) {
    const tasks = c.tasks.filter((t) => t.investigation === item.id), links = tasks.flatMap((t) => t.needs.map((need) => ({ from: need, to: t.id })));
    const spots = layout(tasks.map((t) => ({ id: t.id, height: HEIGHT })), links.map((l) => ({ ...l, weight: 1, guess: false })), SIZE);
    const left = Math.min(...[...spots.values()].map((s) => s.x)), top = Math.min(...[...spots.values()].map((s) => s.y - HEIGHT / 2));
    const placed = tasks.map((task): Block<string> => {
      const spot = spots.get(task.id)!, status = statusOf(task, c.tasks), check = checkOf(task), tries = task.attempts.length;
      return {
        id: task.id, x: spot.x - left + EDGE, y: spot.y - HEIGHT / 2 - top + y + TITLE, width: SIZE.width, height: HEIGHT, code: false,
        label: short(task.id), detail: status.text, detailTone: status.tone, mark: task.gate ? check : task.status === "proposed" ? { text: task.model ?? "Model not chosen", tone: task.model ? "plain" : "violet" } : undefined,
        tone: task.status === "unknown" ? "unknown" : "main", selected: task.id === selected, dim: !!item.abandoned && task.id !== selected, go: task.id,
        about: { kind: `Task for ${task.agent}`, text: task.prompt, facts: [status.text, check.text, ...(tries ? [count(tries, "attempt")] : [])] },
      };
    });
    const right = Math.max(...placed.map((b) => b.x + b.width)) + EDGE, bottom = Math.max(...placed.map((b) => b.y + b.height)) + EDGE;
    groups.push({ id: item.id, label: short(item.id), detail: item.abandoned ? `Abandoned by ${item.abandoned.by}. ${item.objective}` : item.objective, x: 0, y, width: Math.max(right, 420), height: bottom - y, selected: item.id === selected, go: item.id });
    blocks.push(...placed);
    wires.push(...links.map((l): Wire => ({ ...l, kind: delivered.has(`${l.from} ${l.to}`) ? "delivered" : "needs" })));
    y = bottom + 36;
  }
  return { blocks, wires, groups, hint: `${count(c.investigations.length, "investigation")}, ${count(c.tasks.length, "task")}` };
}

/** A proposed plan in the form of a campaign, so that both are drawn the same way. Nothing in it has run. */
export function proposed(c: Campaign, plan: Plan, models: Model[] = [], usual: string | null = null): Campaign {
  const at = (item: string, task?: string) => [plan.id, item, ...(task ? [task] : [])].join("/");
  return { ...c, id: plan.id, objective: plan.objective, events: [], launches: [],
    investigations: plan.investigations.map((i) => ({ id: at(i.id), objective: i.objective, abandoned: null })),
    tasks: plan.investigations.flatMap((i) => i.tasks.map((t): Task => ({ id: at(i.id, t.id), investigation: at(i.id), status: "proposed", prompt: t.prompt, agent: "agent", model: t.model && modelName(t.model, models, usual), workspace: "", outputs: t.outputs, optional_outputs: t.optional_outputs, needs: t.depends_on.map((n) => at(i.id, n)), reserve_usd: t.reserve_usd, gate: null, retryable: false, attempts: [] }))) };
}

/** The model in the agent's words. `usual` is what the agent uses when none is chosen. */
export function modelName(chosen: string | null, models: Model[], usual: string | null): string {
  const say = (value: string) => { const m = models.find((x) => x.value === value); return m ? `${m.name}${value === usual && m.description ? `, ${m.description}` : ""}` : value; };
  return chosen ? say(chosen) : `Not chosen. ${usual ? `The agent would use: ${say(usual)}` : "The agent decides"}`;
}

/** Every file that a plan declares, with the task that writes it. */
export function filesOf(plan: Plan): [string, string][] {
  const say = (key: "outputs" | "optional_outputs") => plan.investigations.flatMap((i) => i.tasks.flatMap((t) => t[key].map((name) => `${name} from ${i.id}/${t.id}`))).join("\n") || "None";
  return [["Required", say("outputs")], ["May be missing", say("optional_outputs")]];
}

/** What a proposed task needs besides reading and writing in its own folder. Writing its outputs follows from the plan; the rest is the planning agent's word. */
export function permissionsOf(task: Plan["investigations"][number]["tasks"][number]): [string, string][] {
  const { outputs, optional_outputs, permissions: p } = task, rows: [string, string[]][] = [["Read", p?.read ?? []], ["Run exactly", p?.run ?? []], ["Contact", p?.network ?? []], ["Write", outputs], ["May be missing", optional_outputs]];
  return [...(p ? [] : [["Not stated", "The agent did not say what this task reads, runs or contacts"] as [string, string]]), ...rows.filter(([, list]) => list.length).map(([k, list]): [string, string] => [k, list.join(k === "Run exactly" ? "\n" : ", ")])];
}

/** What the agent said besides the plan, which the page draws. */
export const withoutPlan = (text: string) => text.replace(/```json\s*\{[\s\S]*?\}\s*```/g, "").trim() || "Proposed a plan.";

export type Line =
  | { seq: number; at: string; who: "person" | "agent"; text: string }
  | { seq: number; at: string; who: "tool"; text: string; status: string | null }
  | { seq: number; at: string; who: "kestrel"; text: string };

/** One attempt as a conversation. A tool call that reports several times stays one line, at the place where it began. */
export function conversation(events: Event[], attempt: string, prompt: string): Line[] {
  const lines: Line[] = [], tools = new Map<string, Line & { who: "tool" }>();
  for (const { seq, at, kind, data, subject } of events) {
    if (subject !== attempt) continue;
    const say = (text: string) => void lines.push({ seq, at, who: "kestrel", text });
    if (kind === "starting") lines.push({ seq, at, who: "person", text: data.prompt ?? prompt });
    else if (kind === "session") say(`${data.agent_name ?? "The agent"}${data.agent_version ? ` ${data.agent_version}` : ""} ${data.opened === "new" ? "started a session" : "continued its earlier session"}.`);
    else if (kind === "message") lines.push({ seq, at, who: "agent", text: data.text });
    else if (kind === "tool_call") {
      const known = tools.get(data.tool_call_id), line = { seq, at, who: "tool" as const, text: data.title ?? "Untitled action", status: data.status ?? null };
      if (known) Object.assign(known, { text: line.text, status: line.status }); else { tools.set(data.tool_call_id, line); lines.push(line); }
    }
    else if (kind === "permission_denied") say(`Kestrel denied a permission request: ${data.title ?? "untitled"}.`);
    else if (kind === "ended") say(`The attempt ended as ${data.state}.${data.reason ? ` ${data.reason}` : ""}`);
    else if (kind === "resolved") say(`${data.by} resolved the outcome as ${data.state}. ${data.reason}`);
    else if (kind === "checked") say(data.status === "complete" ? "The required checks passed." : `Required checks not passed: ${data.unsettled.join("; ")}.`);
  }
  return lines;
}

/** One event in words, for the campaign's history. */
export function sentence(e: Event): string | null {
  const name = e.subject.includes("/") ? e.subject.slice(e.subject.indexOf("/") + 1) : e.subject, d = e.data;
  switch (e.kind) {
    case "created": return d.approves ? `Campaign created from a plan that ${d.approves.by} approved` : "Campaign created";
    case "paused": return "Campaign paused";
    case "unpaused": return "Campaign continued";
    case "starting": return `${name} started`;
    case "ended": return `${name} ended as ${d.state}`;
    case "checked": return `${name}: required checks ${d.status === "complete" ? "passed" : "not passed"}`;
    case "resolved": return `${d.by} resolved ${name} as ${d.state}`;
    case "cancel_requested": return `${name} was asked to stop`;
    case "withdrawn": return `${name} was withdrawn`;
    case "abandoned": return `${d.by} abandoned ${name}. ${d.reason}`;
    case "approved": return `${d.by} approved the plan. It became ${d.created}`;
    case "rejected": return `${d.by} rejected the proposal. ${d.reason}`;
    case "reopened": return `${d.by} reopened ${name}. ${d.reason}`;
    default: return null;
  }
}
