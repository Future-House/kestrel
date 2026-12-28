import { createRoot } from "react-dom/client";
import "@xyflow/react/dist/base.css";
import "./style.css";
import { takeToken } from "./api.ts";
import { App } from "./app.tsx";

const dark = matchMedia("(prefers-color-scheme: dark)"), theme = () => document.documentElement.classList.toggle("dark", dark.matches);
dark.addEventListener("change", theme);
theme();
takeToken();
const root = document.getElementById("workspace")!;
root.className = "bg-background text-foreground font-sans text-sm";
createRoot(root).render(<App />);
