// Writes a new campaign's plan. The service validates it with the same rules as a plan file.
import { useState } from "react";
import { Button } from "@volery/ui/button";
import type { Overview } from "./api.ts";
import { Area, Dialog, Do, Field, Input, Select } from "./parts.tsx";

interface Draft { id: string; prompt: string; needs: string; outputs: string; check: string }
interface Branch { id: string; objective: string; tasks: Draft[] }
const task = (): Draft => ({ id: "", prompt: "", needs: "", outputs: "", check: "" });
const branch = (): Branch => ({ id: "", objective: "", tasks: [task()] });
const list = (text: string) => text.split(",").map((s) => s.trim()).filter(Boolean);
const swap = <T,>(all: T[], at: number, now: Partial<T>) => all.map((x, i) => (i === at ? { ...x, ...now } : x));

export function Create({ agents, act, done, close }: { agents: Overview["agents"]; act(action: string, fields: object): Promise<any>; done(campaign: string): void; close(): void }) {
  const [id, setId] = useState(""), [objective, setObjective] = useState(""), [folder, setFolder] = useState("");
  const [command, setCommand] = useState(agents[0]?.command.join(" ") ?? ""), [env, setEnv] = useState("");
  const [usd, setUsd] = useState(""), [each, setEach] = useState(""), [parallel, setParallel] = useState("2"), [branches, setBranches] = useState([branch()]);
  const set = (at: number, now: Partial<Branch>) => setBranches((all) => swap(all, at, now));
  const save = async () => {
    const answer = await act("create", { folder, plan: {
      schema_version: "kestrel.campaign/v1", id: id.trim(), objective,
      limits: { max_parallel: Number(parallel), ...(usd ? { max_usd: Number(usd) } : {}) },
      agents: { agent: { command: command.trim().split(/\s+/), env: list(env) } },
      investigations: branches.map((b) => ({ id: b.id.trim(), objective: b.objective, tasks: b.tasks.map((t) => ({
        id: t.id.trim(), prompt: t.prompt, agent: "agent", workspace: `${id.trim()}/${b.id.trim()}/${t.id.trim()}`, depends_on: list(t.needs), outputs: list(t.outputs),
        ...(t.check.trim() ? { check: t.check.trim() } : {}), ...(each ? { reserve_usd: Number(each) } : {}) })) })),
    } });
    done(answer.campaign);
  };
  return <Dialog title="New campaign" close={close}><div className="flex flex-col gap-4">
    <Field label="Research question"><Area rows={2} value={objective} onChange={(e) => setObjective(e.target.value)} /></Field>
    <div className="grid gap-3 sm:grid-cols-2">
      <Field label="Short name" note="Letters, digits, dots, dashes and underscores."><Input value={id} onChange={(e) => setId(e.target.value)} /></Field>
      <Field label="Folder" note="Full path. Each task works in its own new folder inside it."><Input value={folder} onChange={(e) => setFolder(e.target.value)} /></Field>
      <Field label="Agent command" note="A program that speaks the Agent Client Protocol. Choose its model in its own settings."><Input list="agents" value={command} onChange={(e) => setCommand(e.target.value)} /><datalist id="agents">{agents.map((a) => <option key={a.name} value={a.command.join(" ")} />)}</datalist></Field>
      <Field label="Variables to pass" note="Names only, separated by commas. Kestrel never stores values."><Input value={env} onChange={(e) => setEnv(e.target.value)} /></Field>
      <Field label="Spending limit, USD" note="Optional. It needs a reservation for each task."><Input type="number" min="0" step="0.01" value={usd} onChange={(e) => setUsd(e.target.value)} /></Field>
      <Field label="Reserve for each task, USD"><Input type="number" min="0" step="0.01" value={each} onChange={(e) => setEach(e.target.value)} /></Field>
      <Field label="Tasks at once"><Select value={parallel} onChange={(e) => setParallel(e.target.value)}>{[1, 2, 3, 4, 6, 8].map((n) => <option key={n}>{n}</option>)}</Select></Field>
    </div>
    {branches.map((b, i) => <fieldset key={i} className="flex flex-col gap-3 rounded-lg border p-3"><legend className="px-1 text-sm font-semibold">Investigation {i + 1}</legend>
      <div className="grid gap-3 sm:grid-cols-[1fr_2fr]"><Field label="Name"><Input value={b.id} onChange={(e) => set(i, { id: e.target.value })} /></Field><Field label="What does it test?"><Input value={b.objective} onChange={(e) => set(i, { objective: e.target.value })} /></Field></div>
      {b.tasks.map((t, k) => { const put = (now: Partial<Draft>) => set(i, { tasks: swap(b.tasks, k, now) }); return <div key={k} className="bg-card grid gap-3 rounded-md border p-3 sm:grid-cols-2">
        <Field label={`Task ${k + 1} name`}><Input value={t.id} onChange={(e) => put({ id: e.target.value })} /></Field>
        <Field label="Needs"><Input placeholder="Names of earlier tasks" value={t.needs} onChange={(e) => put({ needs: e.target.value })} /></Field>
        <div className="sm:col-span-2"><Field label="Instructions"><Area value={t.prompt} onChange={(e) => put({ prompt: e.target.value })} /></Field></div>
        <Field label="Files it must produce"><Input placeholder="values.csv, report.md" value={t.outputs} onChange={(e) => put({ outputs: e.target.value })} /></Field>
        <Field label="Check"><Input placeholder="Path of a kestrel.verify.json" value={t.check} onChange={(e) => put({ check: e.target.value })} /></Field>
      </div>; })}
      <div><Button type="button" size="sm" variant="outline" onClick={() => set(i, { tasks: [...b.tasks, task()] })}>Add task</Button></div>
    </fieldset>)}
    <div className="flex flex-wrap gap-2"><Button type="button" size="sm" variant="outline" onClick={() => setBranches([...branches, branch()])}>Add investigation</Button><span className="flex-1" />
      <Button type="button" size="sm" variant="ghost" onClick={close}>Cancel</Button><Do variant="brand" act={save}>Create campaign</Do></div>
    <p className="text-muted-foreground text-xs">Creating a campaign starts nothing.</p>
  </div></Dialog>;
}
