import { createHash, randomBytes } from "node:crypto";
import { mkdirSync, writeFileSync } from "node:fs";
import { dirname, join, relative, sep } from "node:path";
import { Worker } from "node:worker_threads";
import * as vscode from "vscode";
import type { ToCanvas, ToExtension } from "./messages.ts";

interface Map_ { panel: vscode.WebviewPanel; show(file: string): void }
const maps = new Map<string, Map_>(), TITLE = "Map: ";

export function activate(context: vscode.ExtensionContext) {
  const start = vscode.window.createTreeView("volery.start", { treeDataProvider: { getChildren: () => [], getTreeItem: (item: vscode.TreeItem) => item } });
  start.onDidChangeVisibility((e) => { if (e.visible) void openMap(context); }); // the side bar icon opens the map
  context.subscriptions.push(start,
    vscode.commands.registerCommand("volery.openMap", () => openMap(context)),
    vscode.commands.registerCommand("volery.showFile", (uri?: vscode.Uri) => showFile(context, uri ?? vscode.window.activeTextEditor?.document.uri)),
    vscode.window.registerWebviewPanelSerializer("volery.map", { // brings the tab back after a restart
      async deserializeWebviewPanel(panel) {
        const folder = vscode.workspace.workspaceFolders?.find((f) => panel.title === TITLE + f.name);
        if (folder) attach(context, folder, panel); else panel.dispose();
      },
    }));
}

function showFile(context: vscode.ExtensionContext, uri: vscode.Uri | undefined) {
  const folder = uri && vscode.workspace.getWorkspaceFolder(uri);
  if (!folder) return void vscode.window.showInformationMessage("Volery maps files inside the open folder.");
  const open = maps.get(folder.uri.fsPath), map = open ?? attach(context, folder, create(folder));
  if (open) open.panel.reveal();
  map.show(relative(folder.uri.fsPath, uri.fsPath).split(sep).join("/"));
}

async function openMap(context: vscode.ExtensionContext): Promise<void> {
  const folders = vscode.workspace.workspaceFolders ?? [];
  const folder = folders.length > 1 ? await vscode.window.showWorkspaceFolderPick({ placeHolder: "Which project should Volery map?" }) : folders[0];
  if (!folder) { if (!folders.length) void vscode.window.showInformationMessage("Open a folder first, then open its map."); return; }
  const open = maps.get(folder.uri.fsPath);
  if (open) open.panel.reveal(); else attach(context, folder, create(folder));
}

const create = (folder: vscode.WorkspaceFolder) =>
  vscode.window.createWebviewPanel("volery.map", TITLE + folder.name, vscode.ViewColumn.Active, { retainContextWhenHidden: true });

/** Starts the engine for a folder and shows its map in a tab. */
function attach(context: vscode.ExtensionContext, folder: vscode.WorkspaceFolder, panel: vscode.WebviewPanel): Map_ {
  const root = folder.uri.fsPath, dist = vscode.Uri.joinPath(context.extensionUri, "dist"), media = vscode.Uri.joinPath(context.extensionUri, "media");
  panel.webview.options = { enableScripts: true, localResourceRoots: [dist] };
  panel.iconPath = { light: vscode.Uri.joinPath(media, "tab-light.svg"), dark: vscode.Uri.joinPath(media, "tab-dark.svg") };
  const server = join(context.extensionPath, "ty", "bin", process.platform === "win32" ? "ty.exe" : "ty");
  const worker = new Worker(join(dist.fsPath, "worker.js"), { workerData: { root, dist: dist.fsPath, server } });
  const send = (m: ToCanvas) => void panel.webview.postMessage(m);
  worker.on("message", send);
  worker.on("error", (e) => void vscode.window.showErrorMessage(`Volery's engine stopped: ${String(e)}`));

  // Saved changes only. The map shows what is on disk.
  const watcher = vscode.workspace.createFileSystemWatcher(new vscode.RelativePattern(folder, "**/*.py"));
  let changed = new Set<string>(), timer: NodeJS.Timeout | undefined;
  const note = (uri: vscode.Uri) => {
    changed.add(uri.fsPath);
    clearTimeout(timer);
    timer = setTimeout(() => { worker.postMessage({ changed: [...changed] }); changed = new Set(); send({ changed: true }); }, 150);
  };
  watcher.onDidChange(note); watcher.onDidCreate(note); watcher.onDidDelete(note);

  const addToChat = async ({ name, text }: { name: string; text: string }) => {
    const whole = `${text}\n\nPaths start at ${root}.\n`, id = createHash("sha256").update(whole).digest("hex").slice(0, 8);
    const file = vscode.Uri.joinPath(context.storageUri!, id, name); // in the editor's storage, not in the project. The id keeps an earlier attachment as it was.
    mkdirSync(dirname(file.fsPath), { recursive: true });
    writeFileSync(file.fsPath, whole);
    await attachToChat(file);
  };

  let ready = false, waiting: string | undefined; // a file to show once the canvas listens
  panel.webview.onDidReceiveMessage((m: ToExtension) => {
    ready = true;
    if (waiting) { send({ show: waiting }); waiting = undefined; }
    if ("chat" in m) return void addToChat(m.chat).then(() => send({ id: m.id, result: null }), (e: unknown) => send({ id: m.id, error: e instanceof Error ? e.message : String(e) }));
    if (!("open" in m)) return worker.postMessage(m);
    const at = new vscode.Position(m.line - 1, 0);
    void vscode.window.showTextDocument(vscode.Uri.joinPath(folder.uri, m.open), { selection: new vscode.Range(at, at), viewColumn: vscode.ViewColumn.Beside });
  });
  panel.onDidDispose(() => { clearTimeout(timer); watcher.dispose(); worker.postMessage({ close: true }); maps.delete(root); });
  const map = { panel, show: (file: string) => { if (ready) send({ show: file }); else waiting = file; } };
  maps.set(root, map);
  panel.webview.html = page(panel.webview, dist);
  return map;
}

/** Attaches a file in the prompt box of Antigravity's agent chat. The command is not documented, so an update can remove it. */
async function attachToChat(file: vscode.Uri) {
  // The editor has a command of the same name that does nothing useful, so the agent's own must be running first.
  const agent = vscode.extensions.getExtension("google.google-antigravity");
  if (!agent) throw new Error("Volery found no agent chat in this editor.");
  let late: NodeJS.Timeout | undefined;
  const limit = new Promise((_, reject) => { late = setTimeout(() => reject(new Error("The agent chat did not answer.")), 6000); });
  const add = async () => { await agent.activate(); await vscode.commands.executeCommand("antigravity.addContext", [{ type: "file", uri: file.toString() }]); };
  try { await Promise.race([add(), limit]); } finally { clearTimeout(late); }
}

function page(webview: vscode.Webview, dist: vscode.Uri): string {
  const nonce = randomBytes(16).toString("hex"), url = (name: string) => webview.asWebviewUri(vscode.Uri.joinPath(dist, name)).toString();
  return `<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Volery</title>
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-${nonce}'; style-src ${webview.cspSource}">
<link rel="stylesheet" href="${url("webview.css")}"></head><body><div id="volery"></div><script nonce="${nonce}" src="${url("webview.js")}"></script></body></html>`;
}
