// Opens the extension in a real editor, on a copy of the fixture project, with a throwaway profile.
// VOLERY_IDE is the editor's program. VOLERY_PROJECT opens another project and only takes measurements.
// VOLERY_VSIX installs that package first and tests the installed copy.
import { spawn, spawnSync } from "node:child_process";
import { cp, mkdir, mkdtemp, realpath, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";

const at = (path) => join(import.meta.dirname, path);
const program = process.env.VOLERY_IDE ?? "/Applications/Antigravity IDE.app/Contents/MacOS/Electron";
const temp = await realpath(await mkdtemp(join(tmpdir(), "volery-"))), project = process.env.VOLERY_PROJECT ?? join(temp, "project");
if (!process.env.VOLERY_PROJECT) await cp(at("../../engine/test/fixture"), project, { recursive: true });
const port = await new Promise((resolve) => { const s = createServer().listen(0, "127.0.0.1", () => { const { port } = s.address(); s.close(() => resolve(port)); }); });

let development = join(import.meta.dirname, "..");
if (process.env.VOLERY_VSIX) {
  const cli = process.env.VOLERY_CLI ?? "/Applications/Antigravity IDE.app/Contents/Resources/app/bin/antigravity-ide";
  const r = spawnSync(cli, ["--user-data-dir", join(temp, "user"), "--extensions-dir", join(temp, "extensions"), "--install-extension", process.env.VOLERY_VSIX, "--force"], { encoding: "utf8" });
  if (r.status !== 0) throw new Error(r.stderr);
  development = join(temp, "empty"); // the editor runs tests only beside an extension under development
  await mkdir(development);
  await writeFile(join(development, "package.json"), JSON.stringify({ name: "empty", publisher: "volery", version: "0.0.1", engines: { vscode: "*" } }));
}

const env = { ...process.env, VOLERY_PORT: String(port) };
delete env.ELECTRON_RUN_AS_NODE; // set when this runs from an editor's own terminal
const editor = spawn(program, [project, `--remote-debugging-port=${port}`, "--user-data-dir", join(temp, "user"), "--extensions-dir", join(temp, "extensions"),
  `--extensionDevelopmentPath=${development}`, "--disable-extension", "google.google-antigravity", // no test reaches the real agent
  `--extensionTestsPath=${at("in-ide.cjs")}`,
  "--disable-backgrounding-occluded-windows", // a covered window draws no frames, and a mouse move waits for one
  "--disable-workspace-trust", "--skip-welcome", "--skip-release-notes", "--disable-updates", "--disable-telemetry"], { env, stdio: ["ignore", "pipe", "pipe"] });
let output = "";
for (const stream of [editor.stdout, editor.stderr]) stream.on("data", (d) => { output += d; });
const limit = setTimeout(() => { output += "\n[volery] Stopped after 45 seconds."; editor.kill(); }, 45_000);
const code = await new Promise((resolve) => editor.on("close", resolve));
clearTimeout(limit);
await rm(temp, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
const ours = output.split("\n").filter((l) => l.includes("[volery]")); // the editor's own log can hold sign-in tokens
console.log(ours.length ? ours.join("\n") : `The test never started. Exit code ${code}.`);
const passed = code === 0 && ours.at(-1)?.endsWith("[volery] finished"); // a launcher can exit with 0 before any test runs
process.exit(passed ? 0 : 1);
