import { Fragment, useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { Alert, AlertTitle } from "@volery/ui/alert";
import { Breadcrumb, BreadcrumbItem, BreadcrumbLink, BreadcrumbList, BreadcrumbSeparator } from "@volery/ui/breadcrumb";
import { Button } from "@volery/ui/button";
import { CircularProgress } from "@volery/ui/circular-progress";
import type { Api, FileDetail, Project, SymbolDetail, Workspace } from "@volery/engine/graph";
import { Drawing } from "./drawing.tsx";
import { describe } from "./selection.ts";
import { fileView, packageView, picked, projectView, reposView, symbolView, together, toggle, type Place, type Spots, type View } from "./view.ts";

/** What the canvas needs from the program that shows it. */
export interface Host {
  api: Api;
  /** Opens a line in the editor. Paths start at the opened folder. Left out where there is no editor. */
  open?(file: string, line: number): void;
  /** Calls back when files in the project change. */
  onChange(listener: () => void): void;
  /** Calls back when the user asks to see a file on the map. */
  onShow(listener: (file: string) => void): void;
  /** What the button that calls `addToChat` says. */
  chatLabel?: string;
  /** Attaches a file to the agent chat without sending anything. Rejects if the chat did not take it. */
  addToChat(name: string, text: string): Promise<void>;
  /** Where the user dragged blocks, for each level. Kept with the map's tab and never in the project. */
  spots: { read(): Record<string, Spots>; write(all: Record<string, Spots>): void };
}

/** What the map was opened from. It comes first in the path, and `title` then names the folder that is mapped. */
export interface Above { kind: string; name: string; title: string; leave(): void }

function useAnswer<T>(ask: (() => Promise<T>) | null, key: string): { value: T | null; error: string | null; ready: boolean } {
  const [state, set] = useState<{ key: string; value: T | null; error: string | null }>({ key: "", value: null, error: null });
  useEffect(() => {
    let current = true;
    ask?.().then((value) => current && set({ key, value, error: null }), (e: unknown) => current && set({ key, value: null, error: e instanceof Error ? e.message : String(e) }));
    return () => { current = false; };
  }, [key, !ask]); // `key` names the question, including the project's version
  const ready = !!ask && state.key === key;
  return ready ? { ...state, ready: !state.error } : { value: null, error: null, ready };
}

/** An error over the map. */
const Problem = ({ children }: { children: string }) => <Alert variant="destructive" className="late text-signal-red absolute top-3 left-3 z-5 w-auto px-3 py-2"><AlertTitle className="line-clamp-none">{children}</AlertTitle></Alert>;

const fileOf = (symbol: string) => symbol.slice(0, symbol.indexOf("::"));

const ownBar = (path: ReactNode) => <header className="bg-secondary flex items-center gap-2 border-b px-3 py-1.5">{path}</header>;

/** `bar` places the path and its button, for a page that has a bar of its own. */
function Map_({ host, above, bar = ownBar }: { host: Host; above?: Above; bar?(path: ReactNode): ReactNode }) {
  const [shows, setShows] = useState<{ repo: string; place: Place }>({ repo: "", place: { level: "repos" } }), [version, setVersion] = useState(0);
  const [unfolded, setUnfolded] = useState<ReadonlySet<number>>(new Set());
  const [chat, setChat] = useState<{ key: string; error?: string } | null>(null); // the last selection given to the chat
  const { repo, place } = shows;
  const inFolder = (path: string) => (repo ? `${repo}/${path}` : path);
  useEffect(() => host.onChange(() => setVersion((v) => v + 1)), [host]);
  const select = useCallback((change: (p: Place) => Place) => setShows((now) => ({ ...now, place: change(now.place) })), []);
  const go = useCallback((p: Place) => { setShows((now) => ({ repo: (p.level === "project" ? p.repo : undefined) ?? now.repo, place: p })); if (p.level === "symbol") setUnfolded(new Set()); }, []);
  useEffect(() => host.onShow((path) => void host.api.workspace().then((w) => { // the longest match wins, in case one repo's name starts another's
    const inside = w?.repos.map((r) => r.id).filter((r) => path.startsWith(`${r}/`)).sort((a, b) => b.length - a.length)[0] ?? "";
    setShows({ repo: inside, place: { level: "file", id: inside ? path.slice(inside.length + 1) : path } });
  })), [host]);

  const file = place.level === "file" ? place.id : null, symbol = place.level === "symbol" ? place.id : place.level === "file" ? place.selected ?? null : null;
  const folder = useAnswer<Workspace | null>(place.level === "repos" ? () => host.api.workspace() : null, `${version} ${place.level === "repos"}`);
  const [workspace, setWorkspace] = useState<Workspace | null>(null);
  useEffect(() => {
    if (folder.value) setWorkspace(folder.value);
    else if (folder.ready) setShows((now) => (now.place.level === "repos" ? { repo: "", place: { level: "project" } } : now)); // a single project has no level above it. A file asked for meanwhile stays.
  }, [folder.ready, folder.value]);
  useEffect(() => { if (repo && !workspace) void host.api.workspace().then(setWorkspace); }, [repo, workspace, host]);
  const project = useAnswer<Project>(place.level === "repos" ? null : () => host.api.project(repo), `${version} ${repo}`);
  const files = useAnswer<FileDetail>(file ? () => host.api.file(repo, file) : null, `${version} ${repo} ${file}`);
  const detail = useAnswer<SymbolDetail>(symbol ? () => host.api.symbol(repo, symbol) : null, `${version} ${repo} ${symbol}`);
  const [lastProject, setLastProject] = useState<{ repo: string; value: Project } | null>(null);
  useEffect(() => { if (project.value) setLastProject({ repo, value: project.value }); }, [project.value]);
  const p = place.level === "repos" ? null : project.value ?? (lastProject?.repo === repo ? lastProject.value : null); // keep the map on screen while it is read again

  const view = useMemo((): View | null => {
    const ids = picked(place), each = (draw: (id: string | undefined) => View) => together((ids.length ? ids : [undefined]).map(draw));
    if (place.level === "repos") return workspace && each((id) => reposView(workspace, id));
    if (!p) return null;
    if (place.level === "project") return each((id) => projectView(p, id));
    if (place.level === "package") return p.packages.some((g) => g.id === place.id) ? each((id) => packageView(p, place.id, id)) : null;
    if (place.level === "file") return files.value && p.files.some((f) => f.id === place.id) ? each((id) => fileView(p, place.id, files.value!, id, ids.length > 1 ? null : detail.value)) : null;
    return detail.value && symbolView(p, detail.value, unfolded);
  }, [p, workspace, place, files.value, detail.value, unfolded]);
  const [shown, setShown] = useState<{ view: View; at: string } | null>(null), at = `${repo} ${place.level} ${"id" in place ? place.id : ""}`;
  useEffect(() => { if (view) setShown({ view, at }); }, [view]);

  const [spots, setSpots] = useState(() => host.spots.read());
  useEffect(() => { const timer = setTimeout(() => host.spots.write(spots), 200); return () => clearTimeout(timer); }, [spots, host]);
  const gone = p && place.level === "package" && !p.packages.some((g) => g.id === place.id) ? "This package is no longer in the project." : null;
  const chosen = view ? describe({ place, workspace, project: p, file: files.value, detail: detail.value, path: inFolder }) : null, key = `${repo} ${JSON.stringify(place)}`, added = chat?.key === key ? chat : null;
  const reading = !!symbol && picked(place).length < 2 && !detail.ready && !detail.error; // its links are not known yet
  const add = () => {
    setChat({ key });
    host.addToChat(chosen!.name, chosen!.text).catch((e: unknown) => setChat({ key, error: e instanceof Error ? e.message : String(e) }));
  };
  const error = gone ?? folder.error ?? project.error ?? files.error ?? detail.error;
  const group = place.level === "package" ? place.id : p?.files.find((f) => f.id === (file ?? (symbol && fileOf(symbol))))?.package;
  const crumbs: { kind: string; name: string; place: Place | null }[] = [];
  if (workspace) crumbs.push({ kind: "Folder", name: workspace.name, place: { level: "repos", selected: repo || undefined } });
  if (p) crumbs.push({ kind: workspace ? "Repo" : "Project", name: p.name, place: { level: "project", selected: group } });
  if (p && group) crumbs.push({ kind: "Package", name: p.packages.find((g) => g.id === group)?.label ?? group, place: { level: "package", id: group, selected: file ?? (symbol ? fileOf(symbol) : undefined) } });
  const inFile = file ?? (symbol && fileOf(symbol));
  if (p && inFile) crumbs.push({ kind: "File", name: p.files.find((f) => f.id === inFile)?.label ?? inFile, place: { level: "file", id: inFile, selected: symbol ?? undefined } });
  if (above) {
    if (crumbs[0]) crumbs[0].name = above.title;
    crumbs.unshift({ kind: above.kind, name: above.name, place: null });
  }
  if (place.level === "symbol") crumbs.push({ kind: detail.value?.symbol.kind === "class" ? "Class" : "Function", name: place.id.split("::")[1]!, place });

  return <>
    {bar(<>
      <Breadcrumb aria-label="Path" className="min-w-0 flex-1"><BreadcrumbList className="flex-nowrap gap-0.5 sm:gap-0.5">{crumbs.map((c, i) => <Fragment key={c.kind}>
        {i > 0 && <BreadcrumbSeparator />}
        <BreadcrumbItem className="min-w-0"><BreadcrumbLink asChild className="focus-visible:ring-ring/50 aria-[current]:text-foreground truncate rounded-md px-1.5 py-1 outline-none focus-visible:ring-[3px] aria-[current]:font-semibold"><button type="button" title={c.kind} aria-current={i === crumbs.length - 1 ? "page" : undefined} onClick={() => (c.place ? go(c.place) : above!.leave())}>{c.name}</button></BreadcrumbLink></BreadcrumbItem>
      </Fragment>)}</BreadcrumbList></Breadcrumb>
      {chosen && <Button type="button" variant="brand" size="sm" className="h-7 text-xs" disabled={reading || (!!added && !added.error)} onClick={add}>{added && !added.error ? "Added" : host.chatLabel ?? "Add to chat"}</Button>}
    </>)}
    <Drawing view={shown?.view ?? null} at={shown?.at ?? ""} go={go} toggle={(id) => select((p) => toggle(p, id))} openLine={host.open && symbol ? (line) => host.open!(inFolder(fileOf(symbol)), line) : undefined} unfold={(start) => setUnfolded((u) => new Set([...u, start]))}
      spots={shown ? spots[shown.at] : undefined} onSpots={(now) => shown && setSpots(({ [shown.at]: _, ...rest }) => (now ? { ...rest, [shown.at]: now } : rest))}
      onBackground={() => select((p) => (p.level === "symbol" ? p : { ...p, selected: undefined, also: undefined }))}
      hint={({ tone, selected, go }) => tone !== "main" ? undefined : !selected ? "Click for links. Double-click to open. Shift-click for several." : go ? `Click again to ${go.level === "symbol" ? "read the code" : "open"}.` : undefined}>
      <p role="status" className="sr-only">{error ? "" : view ? view.hint : "Reading the code…"}</p>
      {!error && !view && <CircularProgress aria-label="Reading the code" size="sm" className="late pointer-events-none absolute inset-0 z-5 m-auto" />}
      {(error ?? added?.error) && <Problem>{(error ?? added?.error)!}</Problem>}
    </Drawing>
  </>;
}

export const App = Map_;
