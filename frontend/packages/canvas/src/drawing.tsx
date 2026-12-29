// Draws blocks, links and source on a canvas that pans and zooms. It does not know what the blocks stand for.
import { useCallback, useEffect, useMemo, useRef, useState, type MouseEvent, type ReactNode } from "react";
import { getBezierPath, Handle, MarkerType, Position, ReactFlow, ReactFlowProvider, useReactFlow, type Edge, type EdgeProps, type Node, type NodeChangeset, type NodeHandle, type NodeProps } from "@xyflow/react";
import { Button } from "@volery/ui/button";
import { CodeFold, CodeLine, CodeLineNumber, CodeLineText, CodeView as Source } from "@volery/ui/code-view";
import { GraphEdge, graphEdgeColors, GraphGroup, GraphNode, GraphNodeDescription, GraphNodeTitle, type GraphEdgeTone } from "@volery/ui/graph";
import { HoverCard, HoverCardContent, HoverCardTrigger } from "@volery/ui/hover-card";
import { CODE_TOP, LINE, moved, type Block, type Code, type Group, type Spots, type Tone, type View, type Wire } from "./view.ts";

interface Act { /** The block that took the first click of a double-click. */ first: { current: string | null }; go(p: any): void; toggle?(id: string): void; hover(block: Block<any> | null, at?: DOMRect): void; open(line: number): void; unfold(start: number): void }
type BlockNode = Node<{ block: Block<any>; act: Act }, "block">;
type CodeNode = Node<{ code: Code; open(line: number): void; unfold(start: number): void }, "code">;
type FrameNode = Node<{ label: string; group?: Group<any>; act: Act }, "frame">;

function BlockView({ data: { block: b, act } }: NodeProps<BlockNode>) {
  const body = <><GraphNodeTitle className={b.code ? "font-mono text-xs" : undefined}>{b.label}</GraphNodeTitle>{b.detail && <GraphNodeDescription className={b.detailTone && TEXT[b.detailTone]}>{b.detail}</GraphNodeDescription>}{b.mark && <GraphNodeDescription className={TEXT[b.mark.tone]}>{b.mark.text}</GraphNodeDescription>}</>;
  const look = { variant: b.tone === "unknown" ? "unknown" : b.tone === "outside" ? "muted" : "default", selected: b.selected, dimmed: b.dim, dashed: b.guess, className: "size-full" } as const;
  const click = (e: MouseEvent) => {
    if (e.detail > 1) { // the first click may not be drawn yet, or may have opened a level with another block under the mouse
      if (act.first.current === b.id && b.open) act.go(b.open);
      act.first.current = null;
      return;
    }
    act.first.current = b.selected ? null : b.id;
    if (b.tone === "main" && (e.shiftKey || e.metaKey || e.ctrlKey)) act.toggle?.(b.id); else if (b.go) act.go(b.go);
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

const FrameView = ({ data: { label, group, act } }: NodeProps<FrameNode>) => <GraphGroup className={`size-full ${group?.selected ? "border-signal-brand" : ""}`}>
  {group ? <button type="button" data-slot="graph-group-title" aria-pressed={group.selected} className="focus-visible:ring-ring/50 hover:text-signal-blue max-w-full truncate rounded-sm text-left outline-none focus-visible:ring-[3px]" onClick={() => act.go(group.go)}>{label}</button> : label}
  {group?.detail && <div className="text-muted-foreground truncate text-xs font-normal">{group.detail}</div>}
</GraphGroup>;

function WireView({ sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, markerEnd, data }: EdgeProps<Edge<{ kind: Wire["kind"] }>>) {
  const [path] = getBezierPath({ sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition });
  return <GraphEdge d={path} tone={TONES[data!.kind]} dotted={data!.kind === "unknown" || data!.kind === "needs"} markerEnd={markerEnd} />;
}

const nodeTypes = { block: BlockView, code: CodeView, frame: FrameView }, edgeTypes = { wire: WireView };
const TONES: Record<Wire["kind"], GraphEdgeTone> = { uses: "blue", usedBy: "neutral", unknown: "violet", flow: "green", needs: "neutral", delivered: "green" };
const TEXT: Record<Tone, string> = { plain: "", blue: "text-signal-blue", green: "text-signal-green", red: "text-signal-red", violet: "text-signal-violet" };

/** Where links attach. Saying so spares React Flow from measuring each block on the page, which made links late, or missing in a covered window. */
const joint = (id: string, type: "source" | "target", position: Position, x: number, y: number): NodeHandle => ({ id, type, position, x, y, width: 1, height: 1 });

function toFlow(view: View<any>, act: Act): { nodes: Node[]; edges: Edge[] } {
  const x = new Map(view.blocks.map((b) => [b.id, [b.x, b.x + b.width]])), c = view.code, f = view.frame;
  if (c) x.set(c.id, [c.x, c.x + c.width]);
  const nodes: Node[] = view.blocks.map((block) => ({ id: block.id, type: "block", position: { x: block.x, y: block.y }, width: block.width, height: block.height, measured: { width: block.width, height: block.height }, data: { block, act },
    handles: ([["left", "target"], ["left-out", "source"]] as const).map(([id, type]) => joint(id, type, Position.Left, 0, block.height / 2))
      .concat(([["right", "source"], ["right-in", "target"]] as const).map(([id, type]) => joint(id, type, Position.Right, block.width - 1, block.height / 2))) }));
  if (c) nodes.push({ id: c.id, type: "code", draggable: false, position: { x: c.x, y: c.y }, width: c.width, height: c.lines.length * LINE + CODE_TOP * 2, measured: { width: c.width, height: c.lines.length * LINE + CODE_TOP * 2 },
    handles: [joint("left", "target", Position.Left, 0, CODE_TOP + LINE / 2), ...c.lines.map((l, i) => joint(`line-${l.number}`, "source", Position.Right, c.width - 1, CODE_TOP + i * LINE + LINE / 2))], data: { code: c, open: act.open, unfold: act.unfold } });
  if (f) nodes.unshift({ id: "frame", type: "frame", draggable: false, position: { x: f.x, y: f.y }, width: f.width, height: f.height, zIndex: -1, data: { label: f.label, act } });
  for (const g of view.groups ?? []) nodes.unshift({ id: `group ${g.id}`, type: "frame", draggable: false, position: { x: g.x, y: g.y }, width: g.width, height: g.height, zIndex: -1, data: { label: g.label, group: g, act } });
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

/** Describes the block under the mouse. The trigger is an unseen copy of the block's place, so one card serves the whole map. */
function Card({ block, at, within, hint }: { block: Block<any>; at: DOMRect; within: DOMRect; hint?: string }) {
  const { label, about } = block;
  return <HoverCard open>
    <HoverCardTrigger asChild><span className="pointer-events-none absolute" style={{ left: at.left - within.left, top: at.top - within.top, width: at.width, height: at.height }} /></HoverCardTrigger>
    <HoverCardContent role="tooltip" align="start" sideOffset={8} collisionPadding={8} className="w-[340px] px-3 py-2 text-xs">
      <div className="text-muted-foreground">{about.kind}</div><div className="text-sm font-semibold wrap-anywhere">{label}</div>
      <p className={`my-1 line-clamp-6 ${about.text ? "" : "text-muted-foreground"}`}>{about.text || "No description in the code."}</p>
      {about.facts.map((fact) => <div key={fact} className="text-muted-foreground">{fact}</div>)}
      {hint && <div className="text-muted-foreground mt-1">{hint}</div>}
    </HoverCardContent>
  </HoverCard>;
}

export interface DrawingProps<P> {
  view: View<P> | null;
  /** Names what is drawn. The picture is fitted again only when this changes, so selecting never shifts it. */
  at: string;
  go(place: P): void;
  toggle?(id: string): void;
  openLine?(line: number): void;
  unfold?(start: number): void;
  onBackground?(): void;
  /** What a click on a block does, for the card that describes it. */
  hint?(block: Block<P>): string | undefined;
  spots?: Spots;
  /** Takes the places of dragged blocks, or undefined to forget them. Without it, blocks cannot be dragged. */
  onSpots?(spots: Spots | undefined): void;
  children?: ReactNode;
}

function Canvas<P>({ view, at, go, toggle, openLine, unfold, onBackground, hint, spots, onSpots, children }: DrawingProps<P>) {
  const flow = useReactFlow(), frame = useRef<HTMLDivElement>(null), first = useRef<string | null>(null);
  const [card, setCard] = useState<{ block: Block<P>; at: DOMRect } | null>(null), resting = useRef<ReturnType<typeof setTimeout>>(undefined);
  const hover = useCallback((block: Block<P> | null, at?: DOMRect) => { clearTimeout(resting.current); if (block) resting.current = setTimeout(() => setCard({ block, at: at! }), 250); else setCard(null); }, []);
  const act = useRef({ go, toggle, openLine, unfold });
  act.current = { go, toggle, openLine, unfold };
  const drawn = useMemo(() => view && moved(view, spots), [view, spots]);
  const { nodes, edges } = useMemo(() => drawn ? toFlow(drawn, { first, hover,
    go: (p) => { hover(null); act.current.go(p); }, toggle: (id) => act.current.toggle?.(id), open: (line) => act.current.openLine?.(line), unfold: (start) => act.current.unfold?.(start) }) : { nodes: [], edges: [] }, [drawn]);
  const drag = (changes: NodeChangeset) => {
    const now = changes.getByType("position").flatMap((c) => (c.position && c.dragging ? [[c.id, { x: c.position.x, y: c.position.y }] as const] : []));
    if (now.length) onSpots?.({ ...spots, ...Object.fromEntries(now) });
  };
  useEffect(() => {
    if (!view || !drawn) return;
    const { blocks, code, frame: f } = drawn, box = frame.current!.getBoundingClientRect();
    if (code) {
      const all = box.width / (code.width + 2 * 360 + 40), zoom = Math.min(1, Math.max(0.85, all)); // in a narrow tab, readable code comes before the blocks beside it
      void flow.setViewport({ x: all < zoom ? 16 : box.width / 2 - (code.width / 2) * zoom, y: 20, zoom });
      return;
    }
    const main = blocks.filter((b) => b.tone === "main");
    if (!main.length && !view.groups?.length) return;
    const groups = view.groups ?? [], left = Math.min(...main.map((b) => b.x), ...groups.map((g) => g.x)), top = f?.y ?? Math.min(...main.map((b) => b.y), ...groups.map((g) => g.y)), side = f ? 370 : 0; // room for blocks outside the frame
    const inner = Math.max(...main.map((b) => b.x + b.width), ...groups.map((g) => g.x + g.width)) - left, both = (box.width - 48) / (inner + 2 * side) >= 0.75; // keep text readable before showing both sides
    const width = inner + (both ? 2 : 1) * side, start = left - side, height = Math.max(...main.map((b) => b.y + b.height), ...groups.map((g) => g.y + g.height)) - top;
    const zoom = Math.min(1.1, Math.max(0.35, Math.min((box.width - 48) / width, (box.height - 48) / height)));
    void flow.setViewport({ x: (box.width - width * zoom) / 2 - start * zoom, y: (f ? 24 : Math.max(24, (box.height - height * zoom) / 2)) - top * zoom, zoom });
  }, [at]);

  return <div className="canvas relative min-h-0 flex-1" ref={frame}>
    <ReactFlow nodes={nodes} edges={edges} nodeTypes={nodeTypes} edgeTypes={edgeTypes} minZoom={0.1} maxZoom={2} nodeDragThreshold={4} nodesDraggable={!!onSpots} onNodesChange={drag} onNodeDragStart={() => hover(null)} nodesConnectable={false} nodesFocusable={false} elementsSelectable={false} panOnScroll proOptions={{ hideAttribution: true }} zoomOnDoubleClick={false} onMoveStart={() => hover(null)} onPaneClick={onBackground} />
    {card && <Card key={card.block.id} {...card} hint={hint?.(card.block)} within={frame.current!.getBoundingClientRect()} />}
    {children}
    {spots && onSpots && <Button type="button" variant="outline" size="sm" className="bg-card absolute top-3 right-3 z-5 h-7 text-xs" onClick={() => onSpots(undefined)}>Reset layout</Button>}
  </div>;
}

export const Drawing = <P,>(props: DrawingProps<P>) => <ReactFlowProvider><Canvas {...props} /></ReactFlowProvider>;
