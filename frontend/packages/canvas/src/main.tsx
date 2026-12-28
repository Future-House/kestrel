import { createRoot } from "react-dom/client";
import "@xyflow/react/dist/base.css";
import "./style.css";
import { App, type Host } from "./app.tsx";

export type { Host } from "./app.tsx";

export function mount(element: HTMLElement, host: Host): void {
  element.className = "bg-background text-foreground flex flex-col font-sans text-sm";
  createRoot(element).render(<App host={host} />);
}
export type { Spots } from "./view.ts";
