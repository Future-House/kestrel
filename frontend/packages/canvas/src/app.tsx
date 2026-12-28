import { Fragment, useCallback, useEffect, useMemo, useRef, useState, type MouseEvent } from "react";
import { getBezierPath, Handle, MarkerType, Position, ReactFlow, ReactFlowProvider, useReactFlow, type Edge, type EdgeProps, type Node, type NodeChangeset, type NodeHandle, type NodeProps } from "@xyflow/react";
import { Alert, AlertTitle } from "@volery/ui/alert";
import { Breadcrumb, BreadcrumbItem, BreadcrumbLink, BreadcrumbList, BreadcrumbSeparator } from "@volery/ui/breadcrumb";
import { Button } from "@volery/ui/button";
import { CircularProgress } from "@volery/ui/circular-progress";
import { CodeFold, CodeLine, CodeLineNumber, CodeLineText, CodeView as Source } from "@volery/ui/code-view";
import { GraphEdge, graphEdgeColors, GraphGroup, GraphNode, GraphNodeDescription, GraphNodeTitle, type GraphEdgeTone } from "@volery/ui/graph";
import { HoverCard, HoverCardContent, HoverCardTrigger } from "@volery/ui/hover-card";
import type { Api, FileDetail, Project, SymbolDetail, Workspace } from "@volery/engine/graph";
import { describe } from "./selection.ts";
import { CODE_TOP, fileView, LINE, moved, packageView, picked, projectView, reposView, symbolView, together, toggle, type Block, type Code, type Place, type Spots, type View, type Wire } from "./view.ts";

/** What the canvas needs from the program that shows it. */
export interface Host {
  api: Api;
  /** Opens a line in the editor. Paths start at the opened folder. */
  open(file: string, line: number): void;
  /** Calls back when files in the project change. */
  onChange(listener: () => void): void;
  /** Calls back when the user asks to see a file on the map. */
  onShow(listener: (file: string) => void): void;
  /** Attaches a file to the agent chat without sending anything. Rejects if the chat did not take it. */
  addToChat(name: string, text: string): Promise<void>;
  /** Where the user dragged blocks, for each level. Kept with the map's tab and never in the project. */
  spots: { read(): Record<string, Spots>; write(all: Record<string, Spots>): void };
}

interface Act { /** The block that took the first click of a double-click. */ first: { current: string | null }; go(p: Place): void; toggle(id: string): void; hover(block: Block | null, at?: DOMRect): void; open(line: number): void; unfold(start: number): void }
type BlockNode = Node<{ block: Block; act: Act }, "block">;
type CodeNode = Node<{ code: Code; open(line: number): void; unfold(start: number): void }, "code">;
type FrameNode = Node<{ label: string }, "frame">;

function BlockView({ data: { block: b, act } }: NodeProps<BlockNode>) {
  const body = <><GraphNodeTitle className={b.code ? "font-mono text-xs" : undefined}>{b.label}</GraphNodeTitle>{b.detail && <GraphNodeDescription>{b.detail}</GraphNodeDescription>}</>;
  const look = { variant: b.tone === "unknown" ? "unknown" : b.tone === "outside" ? "muted" : "default", selected: b.selected, dimmed: b.dim, dashed: b.guess, className: "size-full" } as const;
  const click = (e: MouseEvent) => {
    if (e.detail > 1) { // the first click may not be drawn yet, or may have opened a level with another block under the mouse
      if (act.first.current === b.id && b.open) act.go(b.open);
      act.first.current = null;
      return;
    }
    act.first.current = b.selected ? null : b.id;
    if (b.tone === "main" && (e.shiftKey || e.metaKey || e.ctrlKey)) act.toggle(b.id); else if (b.go) act.go(b.go);
  };
  const show = (e: { currentTarget: Element }) => act.hover(b, e.currentTarget.getBoundingClientRect()), hide = () => act.hover(null);
  const rest = { onMouseEnter: show, onMouseLeave: hide, onFocus: show, onBlur: hide };
  return <>
    <Handle type="target" position={Position.Left} id="left" /><Handle type="source" position={Position.Right} id="right" />
    <Handle type="source" position={Position.Left} id="left-out" /><Handle type="target" position={Position.Right} id="right-in" />
    {b.go || b.tone === "main" ? <GraphNode asChild {...look}><button type="button" aria-pressed={b.selected} onClick={click} {...rest}>{body}</button></GraphNode> : <GraphNode {...look} {...rest}>{body}</GraphNode>}
  </>;
}

function CodeView({ data: { code, open, unfold } }: NodeProps<CodeNode>) {
  const linked = code.lines.filter((l) => l.mark === "uses" || l.mark === "unknown");
  return <Source className="nopan size-full cursor-text border-signal-brand" style={{ paddingTop: CODE_TOP, paddingBottom: CODE_TOP }}>
    <Handle type="target" position={Position.Left} id="left" style={{ top: CODE_TOP + LINE / 2 }} />
    {linked.map((l) => <Handle key={l.number} type="source" position={Position.Right} id={`line-${l.number}`} style={{ top: CODE_TOP + code.lines.indexOf(l) * LINE + LINE / 2 }} />)}
    {code.lines.map((l) => <CodeLine key={l.number} tone={l.mark === "uses" ? "blue" : l.mark === "unknown" ? "violet" : "default"} title={l.note} style={{ height: LINE }} onDoubleClick={() => open(l.number)}>
      <CodeLineNumber className={l.mark === "unclear" ? "text-signal-violet" : undefined}>{l.mark === "unclear" ? "? " : ""}{l.number}</CodeLineNumber>
      {l.fold
        ? <CodeLineText>{l.text}<CodeFold onClick={() => unfold(l.fold!.start)}>{l.fold.count} lines folded: {l.fold.label}</CodeFold></CodeLineText>
        : <CodeLineText comment={/^\s*#/.test(l.text)}>{l.text || " "}</CodeLineText>}
    </CodeLine>)}
  </Source>;
}

const FrameView = ({ data }: NodeProps<FrameNode>) => <GraphGroup className="size-full">{data.label}</GraphGroup>;

function WireView({ sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, markerEnd, data }: EdgeProps<Edge<{ kind: Wire["kind"] }>>) {
  const [path] = getBezierPath({ sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition });
  return <GraphEdge d={path} tone={TONES[data!.kind]} dotted={data!.kind === "unknown"} markerEnd={markerEnd} />;
}

const nodeTypes = { block: BlockView, code: CodeView, frame: FrameView }, edgeTypes = { wire: WireView };
const TONES: Record<Wire["kind"], GraphEdgeTone> = { uses: "blue", usedBy: "neutral", unknown: "violet", flow: "green" };

/** Where links attach. Saying so spares React Flow from measuring each block on the page, which made links late, or missing in a covered window. */
const joint = (id: string, type: "source" | "target", position: Position, x: number, y: number): NodeHandle => ({ id, type, position, x, y, width: 1, height: 1 });

function toFlow(view: View, act: Act): { nodes: Node[]; edges: Edge[] } {
  const x = new Map(view.blocks.map((b) => [b.id, [b.x, b.x + b.width]])), c = view.code, f = view.frame;
  if (c) x.set(c.id, [c.x, c.x + c.width]);
  const nodes: Node[] = view.blocks.map((block) => ({ id: block.id, type: "block", position: { x: block.x, y: block.y }, width: block.width, height: block.height, measured: { width: block.width, height: block.height }, data: { block, act },
    handles: ([["left", "target"], ["left-out", "source"]] as const).map(([id, type]) => joint(id, type, Position.Left, 0, block.height / 2))
      .concat(([["right", "source"], ["right-in", "target"]] as const).map(([id, type]) => joint(id, type, Position.Right, block.width - 1, block.height / 2))) }));
  if (c) nodes.push({ id: c.id, type: "code", draggable: false, position: { x: c.x, y: c.y }, width: c.width, height: c.lines.length * LINE + CODE_TOP * 2, measured: { width: c.width, height: c.lines.length * LINE + CODE_TOP * 2 },
    handles: [joint("left", "target", Position.Left, 0, CODE_TOP + LINE / 2), ...c.lines.map((l, i) => joint(`line-${l.number}`, "source", Position.Right, c.width - 1, CODE_TOP + i * LINE + LINE / 2))], data: { code: c, open: act.open, unfold: act.unfold } });
  if (f) nodes.unshift({ id: "frame", type: "frame", draggable: false, position: { x: f.x, y: f.y }, width: f.width, height: f.height, zIndex: -1, data: { label: f.label } });
  const edges = view.wires.map((w): Edge => {
    const [fromLeft, fromRight] = x.get(w.from)!, [toLeft, toRight] = x.get(w.to)!;
    const back = toRight! <= fromLeft! + 4, level = !back && toLeft! < fromRight! - 24; // `level` blocks share a column
    return {
      id: `${w.from} ${w.to}`, source: w.from, target: w.to, type: "wire", data: { kind: w.kind }, focusable: false,
      sourceHandle: w.line !== undefined ? `line-${w.line}` : back ? "left-out" : "right", targetHandle: back || level ? "right-in" : "left",
      markerEnd: { type: MarkerType.ArrowClosed, color: graphEdgeColors[TONES[w.kind]], width: 14, height: 14 },
    };
  });
  return { nodes, edges };
}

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

/** Describes the block under the mouse. The trigger is an unseen copy of the block's place, so one card serves the whole map. */
function Card({ block: { label, about, tone, selected, go }, at, within }: { block: Block; at: DOMRect; within: DOMRect }) {
  return <HoverCard open>
    <HoverCardTrigger asChild><span className="pointer-events-none absolute" style={{ left: at.left - within.left, top: at.top - within.top, width: at.width, height: at.height }} /></HoverCardTrigger>
    <HoverCardContent role="tooltip" align="start" sideOffset={8} collisionPadding={8} className="w-[340px] px-3 py-2 text-xs">
      <div className="text-muted-foreground">{about.kind}</div><div className="text-sm font-semibold wrap-anywhere">{label}</div>
      <p className={`my-1 line-clamp-6 ${about.text ? "" : "text-muted-foreground"}`}>{about.text || "No description in the code."}</p>
      {about.facts.length > 0 && <div className="text-muted-foreground">{about.facts.join(" · ")}</div>}
      {tone === "main" && <div className="text-muted-foreground mt-1">{selected ? (go ? `Click again to ${go.level === "symbol" ? "read the code" : "open"}` : "") : "Click for links · Double-click to open · Shift-click for several"}</div>}
    </HoverCardContent>
  </HoverCard>;
}

/** An error over the map. */
const Problem = ({ children }: { children: string }) => <Alert variant="destructive" className="late text-signal-red absolute top-3 left-3 z-5 w-auto px-3 py-2"><AlertTitle className="line-clamp-none">{children}</AlertTitle></Alert>;

const fileOf = (symbol: string) => symbol.slice(0, symbol.indexOf("::"));

function Map_({ host }: { host: Host }) {
  const [shows, setShows] = useState<{ repo: string; place: Place }>({ repo: "", place: { level: "repos" } }), [version, setVersion] = useState(0);
  const [unfolded, setUnfolded] = useState<ReadonlySet<number>>(new Set());
  const [chat, setChat] = useState<{ key: string; error?: string } | null>(null); // the last selection given to the chat
  const { repo, place } = shows, flow = useReactFlow(), frame = useRef<HTMLDivElement>(null);
  const inFolder = (path: string) => (repo ? `${repo}/${path}` : path);
  useEffect(() => host.onChange(() => setVersion((v) => v + 1)), [host]);
  const first = useRef<string | null>(null);
  const [card, setCard] = useState<{ block: Block; at: DOMRect } | null>(null), resting = useRef<ReturnType<typeof setTimeout>>(undefined);
  const hover = useCallback((block: Block | null, at?: DOMRect) => { clearTimeout(resting.current); if (block) resting.current = setTimeout(() => setCard({ block, at: at! }), 250); else setCard(null); }, []);
  const select = useCallback((change: (p: Place) => Place) => setShows((now) => ({ ...now, place: change(now.place) })), []);
  const go = useCallback((p: Place) => { hover(null); setShows((now) => ({ repo: (p.level === "project" ? p.repo : undefined) ?? now.repo, place: p })); if (p.level === "symbol") setUnfolded(new Set()); }, []);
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
  const drag = (changes: NodeChangeset) => {
    const now = changes.getByType("position").flatMap((c) => (c.position && c.dragging ? [[c.id, { x: c.position.x, y: c.position.y }] as const] : []));
    if (now.length && shown) setSpots((all) => ({ ...all, [shown.at]: { ...all[shown.at], ...Object.fromEntries(now) } }));
  };
  const { nodes, edges } = useMemo(() => shown ? toFlow(moved(shown.view, spots[shown.at]), { first, go, hover, toggle: (id) => select((p) => toggle(p, id)), open: (line) => symbol && host.open(inFolder(fileOf(symbol)), line), unfold: (start) => setUnfolded((u) => new Set([...u, start])) }) : { nodes: [], edges: [] }, [shown, spots, go, symbol, repo]);
  useEffect(() => { // move only when the level changes, so selecting never shifts the map
    if (!shown) return;
    const { blocks, code, frame: f } = moved(shown.view, spots[shown.at]), box = frame.current!.getBoundingClientRect();
    if (code) {
      const all = box.width / (code.width + 2 * 360 + 40), zoom = Math.min(1, Math.max(0.85, all)); // in a narrow tab, readable code comes before the blocks beside it
      void flow.setViewport({ x: all < zoom ? 16 : box.width / 2 - (code.width / 2) * zoom, y: 20, zoom });
      return;
    }
    const main = blocks.filter((b) => b.tone === "main");
    if (!main.length) return;
    const left = Math.min(...main.map((b) => b.x)), top = f?.y ?? Math.min(...main.map((b) => b.y)), side = f ? 370 : 0; // room for blocks outside the frame
    const inner = Math.max(...main.map((b) => b.x + b.width)) - left, both = (box.width - 48) / (inner + 2 * side) >= 0.75; // keep text readable before showing both sides
    const width = inner + (both ? 2 : 1) * side, start = left - side, height = Math.max(...main.map((b) => b.y + b.height)) - top;
    const zoom = Math.min(1.1, Math.max(0.35, Math.min((box.width - 48) / width, (box.height - 48) / height)));
    void flow.setViewport({ x: (box.width - width * zoom) / 2 - start * zoom, y: (f ? 24 : Math.max(24, (box.height - height * zoom) / 2)) - top * zoom, zoom });
  }, [shown?.at]);

  const gone = p && place.level === "package" && !p.packages.some((g) => g.id === place.id) ? "This package is no longer in the project." : null;
  const chosen = view ? describe({ place, workspace, project: p, file: files.value, detail: detail.value, path: inFolder }) : null, key = `${repo} ${JSON.stringify(place)}`, added = chat?.key === key ? chat : null;
  const reading = !!symbol && picked(place).length < 2 && !detail.ready && !detail.error; // its links are not known yet
  const add = () => {
    setChat({ key });
    host.addToChat(chosen!.name, chosen!.text).catch((e: unknown) => setChat({ key, error: e instanceof Error ? e.message : String(e) }));
  };
  const error = gone ?? folder.error ?? project.error ?? files.error ?? detail.error;
  const group = place.level === "package" ? place.id : p?.files.find((f) => f.id === (file ?? (symbol && fileOf(symbol))))?.package;
  const crumbs: { kind: string; name: string; place: Place }[] = [];
  if (workspace) crumbs.push({ kind: "Folder", name: workspace.name, place: { level: "repos", selected: repo || undefined } });
  if (p) crumbs.push({ kind: workspace ? "Repo" : "Project", name: p.name, place: { level: "project", selected: group } });
  if (p && group) crumbs.push({ kind: "Package", name: p.packages.find((g) => g.id === group)?.label ?? group, place: { level: "package", id: group, selected: file ?? (symbol ? fileOf(symbol) : undefined) } });
  const inFile = file ?? (symbol && fileOf(symbol));
  if (p && inFile) crumbs.push({ kind: "File", name: p.files.find((f) => f.id === inFile)?.label ?? inFile, place: { level: "file", id: inFile, selected: symbol ?? undefined } });
  if (place.level === "symbol") crumbs.push({ kind: detail.value?.symbol.kind === "class" ? "Class" : "Function", name: place.id.split("::")[1]!, place });

  return <>
    <header className="bg-secondary flex items-center gap-2 border-b px-3 py-1.5">
      <Breadcrumb aria-label="Path" className="min-w-0 flex-1"><BreadcrumbList className="flex-nowrap gap-0.5 sm:gap-0.5">{crumbs.map((c, i) => <Fragment key={c.kind}>
        {i > 0 && <BreadcrumbSeparator />}
        <BreadcrumbItem className="min-w-0"><BreadcrumbLink asChild className="focus-visible:ring-ring/50 aria-[current]:text-foreground truncate rounded-md px-1.5 py-1 outline-none focus-visible:ring-[3px] aria-[current]:font-semibold"><button type="button" title={c.kind} aria-current={i === crumbs.length - 1 ? "page" : undefined} onClick={() => go(c.place)}>{c.name}</button></BreadcrumbLink></BreadcrumbItem>
      </Fragment>)}</BreadcrumbList></Breadcrumb>
      {chosen && <Button type="button" variant="brand" size="sm" className="h-7 text-xs" disabled={reading || (!!added && !added.error)} onClick={add}>{added && !added.error ? "Added" : "Add to chat"}</Button>}
    </header>
    <div className="canvas relative min-h-0 flex-1" ref={frame}>
      <ReactFlow nodes={nodes} edges={edges} nodeTypes={nodeTypes} edgeTypes={edgeTypes} minZoom={0.1} maxZoom={2} nodeDragThreshold={4} onNodesChange={drag} onNodeDragStart={() => hover(null)} nodesConnectable={false} nodesFocusable={false} elementsSelectable={false} panOnScroll zoomOnDoubleClick={false} onMoveStart={() => hover(null)}
        onPaneClick={() => select((p) => (p.level === "symbol" ? p : { ...p, selected: undefined, also: undefined }))} />
      <p role="status" className="sr-only">{error ? "" : view ? view.hint : "Reading the code…"}</p>
      {card && <Card key={card.block.id} {...card} within={frame.current!.getBoundingClientRect()} />}
      {!error && !view && <CircularProgress aria-label="Reading the code" size="sm" className="late pointer-events-none absolute inset-0 z-5 m-auto" />}
      {(error ?? added?.error) && <Problem>{(error ?? added?.error)!}</Problem>}
      {shown && spots[shown.at] && <Button type="button" variant="outline" size="sm" className="bg-card absolute top-3 right-3 z-5 h-7 text-xs" onClick={() => setSpots(({ [shown.at]: _, ...rest }) => rest)}>Reset layout</Button>}
    </div>
  </>;
}

export const App = ({ host }: { host: Host }) => <ReactFlowProvider><Map_ host={host} /></ReactFlowProvider>;
