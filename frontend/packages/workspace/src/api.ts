// What the local Kestrel service answers. The campaign store behind it is the only record.

export type Status = "ready" | "blocked" | "starting" | "running" | "succeeded" | "failed" | "cancelled" | "held" | "unknown" | "abandoned" | "proposed";
export interface Output { name: string; sha256: string }
export interface Attempt {
  id: string; agent: string; state: Status; resumes: string | null; session_id: string | null;
  started_at: string; sent_at: string | null; ended_at: string | null; cancel_requested: number;
  session_tokens: number | null; cost_usd: number | null; /** The cost may count spending of the attempt that this one continues. */ cost_at_most: boolean; cost_final: number; reply_sha256: string | null;
  handoff: { outputs: Output[]; input_checksums: Record<string, string> } | null;
  checked: { status: "complete" | "incomplete"; blocks: boolean; unsettled: string[]; report_sha256: string | null } | null;
  explanation: string | null;
}
export interface Requirement { id: string; obligation: string; applies_to: string; verifier: string; level: "required" | "recommended" }
export interface Gate { blocks: boolean; project: { objective: string; protocol: { id: string; version: number; requirements: Requirement[] }; subjects: { id: string; kind: string; evidence: Record<string, string> }[] } }
export interface Task {
  id: string; investigation: string; status: Status; prompt: string; agent: string; model: string | null; workspace: string;
  outputs: string[]; /** The task succeeds without these. */ optional_outputs: string[]; needs: string[]; reserve_usd: number | null; gate: Gate | null; retryable: boolean; attempts: Attempt[];
}
/** A model as the agent itself lists it. */
export interface Model { value: string; name: string; description: string | null }
export interface ProposedTask { id: string; prompt: string; model: string | null; depends_on: string[]; outputs: string[]; optional_outputs: string[]; check: string | null; permissions: { read: string[]; run: string[]; network: string[] } | null; reserve_usd: number }
export interface Plan { id: string; objective: string; rationale: string; questions: string[]; max_usd: number; max_parallel: number; investigations: { id: string; objective: string; tasks: ProposedTask[] }[] }
/** `reply_sha256` names the answer that holds this plan, and an approval covers only that answer. */
export interface Version { attempt: string; reply_sha256: string; plan: Plan | null; problem: string | null; /** What the agent uses when a task names no model. */ model: string | null; models: Model[]; /** What each task's commands can reach, if Kestrel can limit them. */ sandboxes: Record<string, Sandbox> | null }
export interface Sandbox { hidden: string[]; read: string[]; programs: string[] }
export interface Decision { outcome: "approved" | "rejected"; at: string; by: string; reason?: string; created?: string }
export interface Investigation { id: string; objective: string; abandoned: { by: string; at: string; reason: string; reopen_when: string } | null }
export interface Event { seq: number; subject: string; kind: string; at: string; data: Record<string, any> }
export interface Launch { id: string; command: string; subject: string; exit_code: number | null; refused: boolean; output: string }
export interface Campaign {
  id: string; objective: string; paused: boolean; running: boolean; agents: string[];
  limits: { max_usd: number | null; max_attempts: number | null; attempt_seconds: number; max_parallel: number };
  charged_usd: number; attempts_without_cost: number;
  proposal: { question: string; folder: string; decision: Decision | null; versions: Version[]; /** Whether approval gives the permissions, which depends on the agent. */ grants: boolean } | null;
  tasks: Task[]; investigations: Investigation[]; launches: Launch[]; events: Event[];
}
export interface Overview {
  store: string; code: string | null; agents: { name: string; command: string[] }[];
  campaigns: { id: string; objective: string; statuses: Status[]; running: boolean; proposal: { question: string; decision: Decision | null } | null }[];
}
export interface Artifact { bytes: number; intact: boolean; text: string | null; truncated: boolean }
export interface Finding {
  requirement: Requirement; subject_id: string; status: string; detail: string; limitation: string;
  evidence: Record<string, { path?: string; state: string; sha256: string | null }>;
}

const KEY = "kestrel-token";
let token = "";

/** Takes the token out of the address bar, and keeps it so that a reopened tab still works. */
export function takeToken() {
  const given = /^#token=(.+)$/.exec(location.hash)?.[1];
  if (given) history.replaceState(null, "", "/");
  try {
    if (given) localStorage.setItem(KEY, given);
    token = given ?? localStorage.getItem(KEY) ?? "";
  } catch { token = given ?? ""; }
}

/** The service cannot be reached, so what is on screen may be out of date. */
export class Unreachable extends Error {}

async function call<T>(path: string, body?: unknown): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, { headers: { Authorization: `Bearer ${token}` }, ...(body === undefined ? {} : { method: "POST", body: JSON.stringify(body) }) });
  } catch { throw new Unreachable("The Kestrel workspace is not running. Tasks that were running continue."); }
  const answer = await response.json();
  if (!response.ok) throw new Error(answer.error);
  return answer;
}

export const api = {
  overview: () => call<Overview>("/api/overview"),
  campaign: (id: string, after: number) => call<Campaign>(`/api/campaigns/${encodeURIComponent(id)}?after=${after}`),
  artifact: (sha256: string) => call<Artifact>(`/api/artifacts/${sha256.replace("sha256:", "")}`),
  log: (attempt: string) => call<{ text: string; truncated: boolean }>(`/api/log?attempt=${encodeURIComponent(attempt)}`),
  files: (task: string) => call<Record<string, string | null>>(`/api/files?task=${encodeURIComponent(task)}`),
  code: (task: string, method: string, ...args: string[]) => call<any>("/api/code", { task, method, args }),
  act: (action: string, fields: object) => call<{ campaign?: string }>("/api/act", { action, ...fields }),
};
