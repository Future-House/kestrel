// Small pieces that the workspace uses in several places.
import { useEffect, useRef, useState, type ComponentProps, type ReactNode } from "react";
import { Button } from "@volery/ui/button";
import type { Tone } from "@volery/canvas/view";

export const TONE: Record<Tone, string> = { plain: "", blue: "text-signal-blue", green: "text-signal-green", red: "text-signal-red", violet: "text-signal-violet" };
const FIELD = "bg-input border-regular-contrast-border focus-visible:border-ring focus-visible:ring-ring/50 w-full rounded-md border px-2 py-1 text-sm outline-none focus-visible:ring-[3px]";

export const Input = (p: ComponentProps<"input">) => <input {...p} className={`${FIELD} ${p.className ?? ""}`} />;
export const Select = (p: ComponentProps<"select">) => <select {...p} className={`${FIELD} ${p.className ?? ""}`} />;
export const Area = (p: ComponentProps<"textarea">) => <textarea rows={3} {...p} className={`${FIELD} ${p.className ?? ""}`} />;
export const Field = ({ label, note, children }: { label: string; note?: string; children: ReactNode }) =>
  <label className="flex flex-col gap-1"><span className="text-xs font-semibold">{label}</span>{children}{note && <span className="text-muted-foreground text-xs">{note}</span>}</label>;
export const Link = (p: ComponentProps<"button">) => <button type="button" {...p} className={`text-signal-blue focus-visible:ring-ring/50 rounded-sm text-left wrap-anywhere underline-offset-2 outline-none hover:underline focus-visible:ring-[3px] ${p.className ?? ""}`} />;
export const Section = ({ title, children }: { title: string; children: ReactNode }) => <section className="flex flex-col gap-1.5"><h3 className="text-xs font-semibold">{title}</h3>{children}</section>;
export const Facts = ({ rows }: { rows: [string, ReactNode][] }) => <dl className="grid grid-cols-[7rem_1fr] gap-x-3 gap-y-1 text-sm">{rows.map(([k, v]) => <div key={k} className="contents"><dt className="text-muted-foreground">{k}</dt><dd className="min-w-0 whitespace-pre-line wrap-anywhere">{v}</dd></div>)}</dl>;
export const Problem = ({ children }: { children: ReactNode }) => <p role="alert" className="text-signal-red text-sm whitespace-pre-wrap wrap-anywhere">{children}</p>;
export const Text = ({ children }: { children: string }) => <pre className="bg-card max-h-96 overflow-auto rounded-md border p-2 font-mono text-xs whitespace-pre-wrap wrap-anywhere">{children}</pre>;
export const Time = ({ at }: { at: string }) => <time dateTime={at} title={new Date(at).toLocaleString()}>{new Date(at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })}</time>;

/** The person's name goes with each decision, so it is remembered in this browser. */
export function useName(): [string, (name: string) => void] {
  const [name, set] = useState(() => { try { return localStorage.getItem("kestrel-name") ?? ""; } catch { return ""; } });
  return [name, (value) => { set(value); try { localStorage.setItem("kestrel-name", value); } catch { /* asked again next time */ } }];
}

/** A button that does one thing, shows that it is busy, and shows why it was refused. */
export function Do({ act, children, ...rest }: Omit<ComponentProps<typeof Button>, "onClick"> & { act(): Promise<unknown> }) {
  const [busy, setBusy] = useState(false), [error, setError] = useState<string | null>(null);
  const run = async () => { setBusy(true); setError(null); try { await act(); } catch (e) { setError(e instanceof Error ? e.message : String(e)); } finally { setBusy(false); } };
  return <><Button type="button" size="sm" variant="outline" {...rest} disabled={busy || rest.disabled} onClick={() => void run()}>{children}</Button>{error && <div className="basis-full"><Problem>{error}</Problem></div>}</>;
}

export function Tabs<T extends string>({ label, all, now, go }: { label: string; all: readonly (readonly [T, string])[]; now: T; go(tab: T): void }) {
  const step = (by: number) => { const at = all.findIndex(([id]) => id === now); go(all[(at + by + all.length) % all.length]![0]); };
  return <div role="tablist" aria-label={label} className="flex gap-1" onKeyDown={(e) => {
    const by = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0;
    if (by) { e.preventDefault(); step(by); const list = e.currentTarget; requestAnimationFrame(() => list.querySelector<HTMLElement>("[aria-selected=true]")?.focus()); }
  }}>{all.map(([id, name]) => <button key={id} type="button" role="tab" aria-selected={id === now} tabIndex={id === now ? 0 : -1} onClick={() => go(id)}
    className="text-muted-foreground aria-selected:text-foreground aria-selected:border-signal-brand focus-visible:ring-ring/50 border-b-2 border-transparent px-2 py-1 text-sm outline-none focus-visible:ring-[3px] aria-selected:font-semibold">{name}</button>)}</div>;
}

export function Dialog({ title, close, children }: { title: string; close(): void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => { ref.current!.showModal(); }, []);
  return <dialog ref={ref} aria-label={title} onClose={close} className="bg-background text-foreground m-auto max-h-[90vh] w-[min(46rem,94vw)] overflow-auto rounded-xl border p-5">
    <h2 className="mb-3 text-base font-semibold">{title}</h2>{children}
  </dialog>;
}

/** Asks once for each key, and again when `key` changes. */
export function useAnswer<T>(key: string | null, ask: () => Promise<T>): { value: T | null; error: string | null } {
  const [state, set] = useState<{ key: string | null; value: T | null; error: string | null }>({ key: null, value: null, error: null });
  useEffect(() => {
    let current = true;
    if (key !== null) ask().then((value) => current && set({ key, value, error: null }), (e: unknown) => current && set({ key, value: null, error: e instanceof Error ? e.message : String(e) }));
    return () => { current = false; };
  }, [key]);
  return state.key === key ? state : { value: null, error: null };
}
