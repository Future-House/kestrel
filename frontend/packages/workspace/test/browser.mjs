// Works through a campaign in Chrome as a person would. The agents are scripted, so nothing is spent.
//   node packages/workspace/test/browser.mjs [folder for screenshots]
// KESTREL_PYTHON names the Python that has Kestrel, and KESTREL_CHROME the browser.
import assert from "node:assert/strict";
import { spawn, execFileSync } from "node:child_process";
import { existsSync } from "node:fs";
import { cp, mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createInterface } from "node:readline";

const repo = join(import.meta.dirname, "../../../.."), python = process.env.KESTREL_PYTHON ?? join(repo, ".venv/bin/python"), shots = process.argv[2];
const chrome = process.env.KESTREL_CHROME ?? ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "/usr/bin/google-chrome", "/usr/bin/chromium"].find(existsSync);
if (!chrome) throw new Error("Set KESTREL_CHROME to a Chrome or Chromium program.");
const root = await mkdtemp(join(tmpdir(), "kestrel-browser-")), store = join(root, "store"), sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const say = (text) => console.log(`${((performance.now()) / 1000).toFixed(1).padStart(5)} s  ${text}`);
if (shots) await mkdir(shots, { recursive: true });

async function until(what, check, ms = 15000) {
  const end = Date.now() + ms;
  let last;
  for (;;) {
    try { const value = await check(); if (value) return value; } catch (e) { last = e; }
    if (Date.now() > end) throw new Error(`Timed out: ${what}. ${last ?? ""}`);
    await sleep(50);
  }
}

/** Sends commands to one page through Chrome's debugging protocol. */
async function connect(url) {
  const socket = new WebSocket(url), waiting = new Map(), errors = [];
  await new Promise((resolve, reject) => { socket.onopen = resolve; socket.onerror = () => reject(new Error("no debugging connection")); });
  let next = 1;
  socket.onmessage = ({ data }) => { const m = JSON.parse(data); waiting.get(m.id)?.(m); waiting.delete(m.id); if (m.method === "Runtime.exceptionThrown") errors.push(m.params.exceptionDetails.exception?.description ?? m.params.exceptionDetails.text); };
  const send = (method, params = {}) => new Promise((resolve, reject) => { const id = next++; waiting.set(id, (m) => (m.error ? reject(new Error(m.error.message)) : resolve(m.result))); socket.send(JSON.stringify({ id, method, params })); });
  await send("Runtime.enable");
  await send("Page.enable");
  const run = async (code) => {
    const { result, exceptionDetails } = await send("Runtime.evaluate", { awaitPromise: true, returnByValue: true, userGesture: true, expression: `(async () => {
      const scope = document.querySelector("dialog[open]") ?? document, seen = (e) => { const b = e.getBoundingClientRect(); return b.width > 0 && b.height > 0; };
      const button = (name) => [...scope.querySelectorAll("button")].find((b) => seen(b) && (b.textContent.trim() === name || b.querySelector("[data-slot=graph-node-title]")?.textContent === name));
      const field = (label, at = 0) => [...scope.querySelectorAll("label")].filter((l) => l.querySelector("span")?.textContent === label)[at]?.querySelector("input, textarea, select");
      ${code} })()` });
    if (exceptionDetails) throw new Error(exceptionDetails.exception?.description);
    return result.value;
  };
  const text = () => run(`return document.body.innerText`);
  return {
    errors, run, text, send,
    /** Presses the real mouse button on what is drawn there, so a covered button fails. */
    click: (name) => until(`a button named ${name}`, async () => {
      const at = await run(`const b = button(${JSON.stringify(name)}); if (!b || b.disabled) return null; b.scrollIntoView({ block: "nearest" }); const r = b.getBoundingClientRect(), x = r.x + Math.min(r.width / 2, 60), y = r.y + r.height / 2; return b.contains(document.elementFromPoint(x, y)) ? { x, y } : null;`);
      if (!at) return false;
      for (const type of ["mousePressed", "mouseReleased"]) await send("Input.dispatchMouseEvent", { type, ...at, button: "left", clickCount: 1 });
      return true;
    }),
    async type(label, value, at = 0) {
      await until(`a field named ${label}`, () => run(`const f = field(${JSON.stringify(label)}, ${at}); f?.focus(); f?.select?.(); return !!f;`));
      await send("Input.insertText", { text: value });
    },
    async key(key) { for (const type of ["keyDown", "keyUp"]) await send("Input.dispatchKeyEvent", { type, key, code: key, windowsVirtualKeyCode: { ArrowRight: 39, Enter: 13 }[key], ...(key === "Enter" && type === "keyDown" ? { text: "\r" } : {}) }); },
    shows: (what, ms) => until(`"${what}" on the page`, async () => (await text()).includes(what), ms),
    async shot(name) { if (shots) { const { data } = await send("Page.captureScreenshot"); await writeFile(join(shots, `${name}.png`), Buffer.from(data, "base64")); } },
    close: () => socket.close(),
  };
}

const children = [];
try {
  // The plan: two tasks that can only finish together, one that needs both, and a rival explanation.
  for (const name of ["measure", "source", "compare", "scan", "long"]) await mkdir(join(root, "work", name), { recursive: true });
  await cp(join(repo, "frontend/packages/engine/test/fixture/src"), join(root, "work/measure/src"), { recursive: true });
  await mkdir(join(root, "checks"));
  await writeFile(join(root, "checks/source.txt"), "The study kept 32 records.");
  await writeFile(join(root, "checks/check.json"), JSON.stringify({ schema_version: "kestrel.verification_project/v1", objective: "The quoted sample size matches the source.", protocol: { id: "quote", version: 1, requirements: [{ id: "verbatim", obligation: "The quote is verbatim.", applies_to: "citation", verifier: "exact_quote/v1" }] }, subjects: [{ id: "sample-size", kind: "citation", evidence: { citation: "quote.json", source: "source.txt" } }] }));
  const agent = [python, join(repo, "tests/fixtures/acp_agent.py"), join(root, "agent.log"), "resume"], meet = `meet ${join(root, "ready")} 2`;
  const task = (id, prompt, more = {}) => ({ id, agent: "scripted", workspace: `work/${id}`, prompt, reserve_usd: 1, ...more });
  await writeFile(join(root, "plan.yaml"), JSON.stringify({
    schema_version: "kestrel.campaign/v1", id: "binding", objective: "Decide whether the reported affinity holds.", limits: { max_usd: 8, max_parallel: 2 }, agents: { scripted: { command: agent } },
    investigations: [
      { id: "direct", objective: "The ligand binds the active site.", tasks: [
        task("measure", `say Fitting the curve.\ntool python fit.py\n${meet}\npause 1.5\nwrite fit.py def fit(rows): return sum(rows)\ncost 0.12`, { outputs: ["fit.py"] }),
        task("source", `say Reading the paper.\n${meet}\npause 1.5\nwrite quote.json {"quote": "kept 33 records"}\ncost 0.08`, { outputs: ["quote.json"], check: "checks/check.json" }),
        task("compare", "write report.md The fit used 32 records.", { depends_on: ["measure", "source"], outputs: ["report.md"] })] },
      { id: "aggregates", objective: "The signal comes from aggregates.", tasks: [task("scan", "crash")] },
      { id: "later", objective: "The signal survives a longer run.", tasks: [task("long", "pause 3\nwrite long.txt x", { outputs: ["long.txt"], depends_on: [] })] }],
  }));
  execFileSync(python, ["-m", "kestrel", "campaign", "create", join(root, "plan.yaml"), "--store", store]);
  execFileSync(python, ["-m", "kestrel", "campaign", "cancel", "binding/later/long", "--store", store]); // kept back for the last part
  // The page offers the first agent it finds, so the test supplies one instead of depending on what this computer has.
  await mkdir(join(root, "bin"));
  await writeFile(join(root, "bin/claude-agent-acp"), "#!/bin/sh\nexit 1\n", { mode: 0o755 });
  const server = spawn(python, ["-m", "kestrel", "workspace", "--store", store, "--no-open"], { env: { ...process.env, PATH: `${join(root, "bin")}:${process.env.PATH}`, PYTHONUNBUFFERED: "1" }, stdio: ["ignore", "pipe", "inherit"] });
  children.push(server);
  const link = await new Promise((resolve, reject) => { server.on("exit", () => reject(new Error("the workspace did not start"))); createInterface({ input: server.stdout }).on("line", (l) => { const m = /http:\S+/.exec(l); if (m) resolve(m[0]); }); });
  const home = new URL("/", link).href;
  children.push(spawn(chrome, ["--headless=new", "--remote-debugging-port=0", `--user-data-dir=${join(root, "chrome")}`, "--window-size=1440,900", "--no-first-run", "--no-sandbox", "about:blank"], { stdio: "ignore" }));
  const port = await until("the browser", async () => (await readFile(join(root, "chrome/DevToolsActivePort"), "utf8")).split("\n")[0]);
  const open = async (url) => { const page = await (await fetch(`http://127.0.0.1:${port}/json/new?${encodeURIComponent(url)}`, { method: "PUT" })).json(); return { ...(await connect(page.webSocketDebuggerUrl)), id: page.id }; };
  let page = await open(link);

  await page.shows("The ligand binds the active site.");
  assert.ok(!(await page.run("return location.href")).includes("token"), "the token leaves the address bar");
  assert.equal(await page.run(`return document.querySelector("h1").textContent + document.querySelector("h1 img").alt`), "/KestrelFutureHouse");
  assert.ok(await page.run(`const i = document.querySelector("h1 img"); await i.decode(); return i.naturalWidth > 0`), "the wordmark loads");
  assert.ok(await page.run(`return document.querySelector("header").getBoundingClientRect().height <= 48 && !document.querySelector("a[href*=reactflow]")`), "one short bar, and no link to the drawing library");
  await page.shot("1-ready");
  await page.click("Run");
  await page.shows("This starts 3 ready tasks, up to 2 at once");
  await page.click("Start agents");
  const drawn = (name) => page.run(`return button(${JSON.stringify(name)})?.innerText ?? ""`);
  await until("two tasks running at once", async () => (await drawn("measure")).includes("Running") && (await drawn("source")).includes("Running"));
  await page.shot("2-running");
  say("two agents ran at once, and the page followed them");

  await until("the failed check", async () => (await drawn("source")).includes("Finished, held by a check"));
  assert.match(await drawn("compare"), /Waiting for source$/);
  await until("the crash", async () => (await drawn("scan")).includes("Outcome unknown"));
  await page.click("source");
  await page.click("Checks");
  await page.shows("Exact quotation does not occur in the supplied source.");
  await until("the evidence link", () => page.run(`const b = [...document.querySelectorAll("aside button")].find((b) => b.textContent.startsWith("quote.json, version")); b?.click(); return !!b;`));
  await page.shows("kept 33 records");
  await page.shot("3-held");
  say("a failed check held the dependent task, and led to the evidence it read");

  await page.type("What should the agent correct?", 'write quote.json {"quote": "kept 32 records"}');
  await page.click("Continue session");
  await until("a passed check", async () => (await drawn("source")).includes("Required checks passed"));
  assert.match(await drawn("compare"), /Ready to start/);
  await page.click("Run");
  await page.click("Start agents");
  await until("the dependent task", async () => (await drawn("compare")).includes("Finished"));
  assert.equal(await page.run(`return document.querySelectorAll("[data-slot=graph-edge][data-tone=green]").length`), 2, "both handoffs are drawn as delivered");
  await page.click("compare");
  await page.click("Files");
  await page.shows("From source");
  say("a corrected retry passed, and its exact files reached the next task");

  await page.click("measure");
  await until("the file on the code map", () => page.click("Show on code map"));
  await until("the function in fit.py", async () => (await drawn("fit")).includes("fit"));
  await page.shows("were not observed while it ran");
  await page.shot("4-code");
  await page.run("history.back()");
  await page.shows("Files were handed over");
  say("an output led to its code, and Back returned to the research");

  await page.click("scan");
  await page.type("Your name", "Reviewer");
  await page.type("What did you find?", "The agent stopped before it wrote anything.");
  await page.click("It failed");
  await until("the resolution", async () => (await drawn("scan")).includes("Failed"));
  await page.click("aggregates");
  await page.click("Abandon");
  await page.type("Why stop?", "The scan cannot separate aggregates.");
  await page.type("What would justify reopening it?", "A light scattering run is available.");
  await page.click("Abandon investigation");
  await page.shows("Stopping work is not evidence against the hypothesis.");
  await page.shows("Abandoned by Reviewer");
  await page.shot("5-abandoned");
  await page.click("Reopen");
  await page.type("What changed?", "The run is booked.");
  await page.click("Reopen investigation");
  await until("the reopened investigation", async () => !(await page.text()).includes("Abandoned by Reviewer"));
  await page.shows("Reviewer reopened aggregates. The run is booked.");
  say("an unknown outcome was resolved, and an investigation was abandoned and reopened");

  await page.click("measure");
  await until("the task to be selected", async () => (await page.run(`return document.querySelector("aside h2").textContent`)) === "measure");
  await page.click("measure");
  await until("the task's code after a second click", async () => (await page.run(`return document.querySelector("[aria-label=Path]")?.innerText ?? ""`)).split(/\n+/).join(" ") === "binding measure");
  assert.equal(await page.run(`return document.querySelectorAll("header").length`), 1, "the path shares the bar with the title");
  await page.click("binding");
  await page.shows("Files were handed over");
  await page.click("Open code");
  await page.shows("were not observed while it ran");
  await page.click("Back to tasks");
  await page.shows("Files were handed over");
  say("a task opened into its code and back, by clicks and by links");

  await page.click("long");
  await page.click("Start over");
  await until("the long task", async () => (await drawn("long")).includes("Running"));
  assert.deepEqual(page.errors, []);
  page.close();
  await fetch(`http://127.0.0.1:${port}/json/close/${page.id}`);
  await sleep(500);
  page = await open(home); // without the token, as a bookmark would be
  await until("the running task in a new tab", async () => (await drawn("long")).includes("Running"));
  await until("the end of the long task", async () => (await drawn("long")).includes("Finished"));
  say("a task kept running while the browser was closed, and a new tab found it");

  // A restarted workspace has a new token. Pasting its link into an open tab changes only the part after "#".
  await page.run(`location.hash = "#token=old"`);
  await page.shows("Open the link that kestrel workspace printed.");
  await page.run(`location.hash = ${JSON.stringify(new URL(link).hash)}`);
  await page.shows("Decide whether the reported affinity holds.");
  say("a new link worked in a tab that was already open");

  await mkdir(join(root, "mine"));
  await page.click("New campaign");
  await page.type("What do you want to find out?", "propose first");
  await page.type("Folder", join(root, "mine"));
  await page.click("Change");
  await page.type("Agent command", agent.join(" "));
  await page.click("Propose a plan");
  await page.shows("Ready for your review");
  await page.shows("Proposed by an agent. Nothing here has run.");
  await until("the proposed tasks", async () => (await drawn("report")).includes("Proposed"));
  await page.shows("Kestrel cannot set permissions for this agent");
  await page.shows("acp_agent.py");
  await page.shows("python analysis.py");
  await page.shows("The agent did not say what this task reads, runs or contacts");
  assert.match(await page.text(), /May be missing\s+figure\.png from direct\/report/, "the plan says which files may be missing");
  await page.shows("A file that you asked for but do not see here is not part of the plan.");
  await page.shot("6-proposal");
  await page.click("report");
  await page.shows("write report.txt x");
  await page.type("Or ask for changes", 'propose second {"max_usd": 0.1}');
  await page.click("Revise");
  await page.shows("reserves more than the campaign's limit");
  assert.ok(!(await page.run(`return !!button("Approve plan")`)), "a plan that cannot be created cannot be approved");
  await page.type("Or ask for changes", "propose third");
  await page.click("Revise");
  await until("the third plan", async () => (await page.run(`return document.querySelector("aside h2").textContent`)) === "third");
  await page.shot("7-revised");
  await page.click("Approve plan"); // the name is remembered from the earlier decisions
  await page.click("Open third");
  await page.shows("See how it was planned");
  assert.match(await drawn("report"), /Waiting for fit$/);
  await page.click("Run");
  await page.click("Start agents");
  await until("the approved campaign", async () => (await drawn("report")).includes("Finished, 1 file missing"));
  await page.click("report");
  await page.shows("Missing: figure.png.");
  await page.click("Files");
  await page.shows("Missing. The plan allowed for this.");
  await page.shot("10-missing");
  await page.click("fit");
  await page.shows("Kestrel denied 1 permission request: Read /data/rows.csv.");
  await page.click("New campaign");
  await page.type("What do you want to find out?", "say Which assay do you mean?");
  await page.click("Propose a plan");
  await page.shows("The agent needs an answer");
  await page.click("Reject");
  await page.type("Why reject it?", "Asked the wrong thing.");
  await page.click("Reject proposal");
  await page.shows("Rejected by Reviewer");
  await page.click("New campaign");
  await page.type("What do you want to find out?", "propose allowed");
  await page.click("Change");
  await page.type("Agent command", [...agent, "claude", "models"].join(" "));
  await page.click("Propose a plan");
  await page.shows("Approving gives each task these permissions in Claude Code");
  assert.match(await drawn("fit"), /Small 1$/);
  await page.shows("Not chosen. The agent would use: Default, Large 2");
  await page.shows("Claude Code runs these commands in its sandbox, or not at all");
  await page.shows("Treat a listed command as if it can do anything that your account can");
  await page.shot("9-allows");
  await page.click("Approve plan");
  await page.click("Open allowed");
  await page.shows("See how it was planned");
  assert.ok(!existsSync(join(root, "mine/allowed/direct/fit/.claude")));
  await page.click("Run");
  await page.shows("direct/fit with agent, model small");
  await page.click("Start agents");
  await until("the task on the chosen model", async () => (await drawn("fit")).includes("Finished"));
  await page.click("fit");
  await page.click("Details");
  await page.shows("Small 1");
  assert.match(await page.text(), /Permission mode\s+default/);
  say("an approved plan ran on its model, in the mode that asks");
  say("an agent's plan was revised twice, approved and run, and another was rejected");

  await page.click("New campaign");
  await page.click("Write the plan yourself");
  await page.type("Research question", "Does the form work?");
  await page.type("Short name", "mine");
  await page.type("Folder", join(root, "nowhere"));
  await page.type("Agent command", agent.join(" "));
  await page.type("Name", "only");
  await page.type("What does it test?", "The form.");
  await page.type("Task 1 name", "hello");
  await page.type("Instructions", "say Hello");
  await page.click("Create campaign");
  await page.shows("is not the full path of an existing folder");
  await page.type("Folder", join(root, "mine"));
  await page.shot("8-by-hand");
  await page.click("Create campaign");
  await page.shows("Does the form work?");
  await page.click("Run");
  await page.click("Start agents");
  await until("the new campaign's task", async () => (await drawn("hello")).includes("Finished"));
  say("a campaign was created and run from the form");

  server.kill("SIGINT");
  await page.shows("The Kestrel workspace is not running.");
  await page.shows("This page shows the last state it read.");
  assert.deepEqual(page.errors, []);
  page.close();
  say("the page said so when the workspace stopped");
} finally {
  for (const child of children) if (child.exitCode === null) { const gone = new Promise((r) => child.on("exit", r)); child.kill(); await gone; }
  await rm(root, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
}
