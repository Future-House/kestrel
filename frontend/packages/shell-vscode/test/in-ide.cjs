// Runs inside the editor. Clicks the map as a person would, through the editor's debugging port.
const assert = require("node:assert/strict"), fs = require("node:fs/promises"), path = require("node:path"), vscode = require("vscode");

const port = process.env.VOLERY_PORT, say = (text) => console.log(text.replace(/^/gm, "[volery] "));
const SHIFT = 8; // the debugging protocol's number for the key
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function until(what, check, ms = 8000) {
  const end = Date.now() + ms;
  let last;
  for (;;) {
    const value = await check().catch((e) => { last = e; return null; });
    if (value) return value;
    if (Date.now() > end) throw new Error(`Timed out: ${what}. ${last ?? ""}`);
    await sleep(50);
  }
}

/** Connects to the map's page. The editor lists two pages for one map, and only the outer one holds the frame. */
async function connect() {
  const attach = async (target) => {
    const socket = new WebSocket(target.webSocketDebuggerUrl);
    await new Promise((resolve, reject) => { socket.onopen = resolve; socket.onerror = () => reject(new Error("no debugging connection")); });
    let next = 1;
    const waiting = new Map();
    socket.onmessage = ({ data }) => { const m = JSON.parse(data); waiting.get(m.id)?.(m); waiting.delete(m.id); };
    const send = (method, params) => new Promise((resolve) => { const id = next++; waiting.set(id, resolve); socket.send(JSON.stringify({ id, method, params })); });
    const { result } = await send("Runtime.evaluate", { expression: `!!document.getElementById("active-frame")?.contentDocument?.getElementById("volery")`, returnByValue: true });
    if (result?.result.value) return send;
    socket.close();
  };
  const send = await until("the map's page", async () => {
    const targets = (await (await fetch(`http://127.0.0.1:${port}/json`)).json()).filter((t) => t.url.startsWith("vscode-webview://") && t.url.includes("extensionId=volery.volery"));
    for (const target of targets) { const found = await attach(target); if (found) return found; }
  });
  const evaluate = async (code) => {
    const { result, error } = await send("Runtime.evaluate", { awaitPromise: true, returnByValue: true, expression: `(async () => { const page = document.getElementById("active-frame").contentDocument, view = page.defaultView; ${code} })()` });
    if (error || result.exceptionDetails) throw new Error(error?.message ?? result.exceptionDetails.exception?.description);
    return result.result.value;
  };
  /** Presses the real mouse button in the middle of the element that the code returns. */
  const press = async (code, modifiers = 0, clicks = 1) => {
    const at = await evaluate(`const e = await (async () => { ${code} })(); if (!e) return null; const b = e.getBoundingClientRect(); return { x: b.x + b.width / 2, y: b.y + b.height / 2 };`);
    if (!at) return false;
    for (let n = 1; n <= clicks; n++) for (const type of ["mousePressed", "mouseReleased"]) await send("Input.dispatchMouseEvent", { type, ...at, modifiers, button: "left", clickCount: n });
    return true;
  };
  /** Drags an element by the mouse, in steps, as a hand would. */
  const drag = async (code, dx, dy) => {
    const at = await evaluate(`const b = (() => { ${code} })().getBoundingClientRect(); return { x: b.x + b.width / 2, y: b.y + b.height / 2 };`);
    const mouse = (type, k, buttons) => send("Input.dispatchMouseEvent", { type, x: at.x + dx * k, y: at.y + dy * k, button: "left", buttons, clickCount: 1 });
    await mouse("mousePressed", 0, 1);
    for (let k = 1; k <= 50; k++) await mouse("mouseMoved", k / 50, 1);
    await mouse("mouseReleased", 1, 0);
  };
  return { page: evaluate, press, drag };
}

exports.run = () => check().then(() => say("finished")).catch((error) => { say(error.stack); throw error; });

async function check() {
  const started = Date.now(), root = vscode.workspace.workspaceFolders[0].uri.fsPath;
  say(`testing ${vscode.extensions.getExtension("volery.volery").extensionPath.includes("extensions") ? "the installed package" : "the source folder"}`);
  await vscode.commands.executeCommand("volery.openMap");
  const { page, press, drag } = await connect();
  const names = () => page(`return [...page.querySelectorAll("[data-slot=graph-node] [data-slot=graph-node-title]")].map((n) => n.textContent)`);
  const status = () => page(`return page.querySelector("[role=status]").textContent`);
  const click = (name) => until(`a block named ${name}`, () => press(`return [...page.querySelectorAll("button[data-slot=graph-node]")].find((b) => b.querySelector("[data-slot=graph-node-title]").textContent === ${JSON.stringify(name)})`));
  const selected = (name) => until(`${name} selected`, () => page(`return page.querySelector("[data-slot=graph-node][data-selected] [data-slot=graph-node-title]")?.textContent === ${JSON.stringify(name)}`));

  await until("the first map", async () => (await names()).length);
  say(`first map after ${Date.now() - started} ms, from the command to drawn blocks`);
  if (process.env.VOLERY_PROJECT) return measure(page);

  assert.deepEqual((await names()).sort(), ["scripts", "shop", "stock"]);
  for (const name of ["shop", "flow.py"]) { await click(name); await selected(name); await click(name); }
  await click("run");
  await until("the calls of run", async () => (await names()).includes("load"));
  assert.deepEqual(await page(`return [...page.querySelectorAll("[data-slot=graph-node][data-variant=unknown] [data-slot=graph-node-title]")].map((n) => n.textContent).sort()`), ['REGISTRY["save"]()', "sink()"]);
  const drawn = (kind) => page(`return [...page.querySelectorAll("[data-slot=graph-edge][data-tone=${kind}]")].filter((w) => w.getBoundingClientRect().width > 0 && view.getComputedStyle(w).stroke !== "none").length`);
  await until("two links to unknown targets", async () => (await drawn("violet")) === 2);
  await until("links to known targets", async () => (await drawn("blue")) > 0);
  await click("run"); // a second click opens it
  await until("the source of run", () => page(`return page.querySelector("[data-slot=code-view]")?.textContent.includes("rows = clean(read_in(path))")`));
  assert.equal(await page(`return view.getComputedStyle([...page.querySelectorAll("[data-slot=code-line-text]")][1]).whiteSpace`), "pre", "the source keeps its indentation");
  say("project, package, file and function all opened");

  // An edit on disk reaches the open map, and links survive the line shift.
  const file = path.join(root, "src/shop/flow.py"), before = await fs.readFile(file, "utf8");
  await fs.writeFile(file, `# one more line\n${before.replace("    sink(rows)\n", "")}`);
  await until("the edit on the map", async () => { const n = await names(); return !n.includes("sink()") && n.includes("load"); });
  assert.match(await status(), /^run, lines 11 to 15/);
  say("an edit reached the open map");

  await press(`const line = [...page.querySelectorAll("[data-slot=code-line]")].find((l) => l.textContent.startsWith("11")); return line`, 0, 2);
  await until("the file in the editor", async () => vscode.window.activeTextEditor?.document.uri.fsPath === file && vscode.window.activeTextEditor.selection.active.line === 10);
  say("a double-click on a line opened it in the editor");
  // The button on a Python file leads back to the map, at that file.
  await vscode.commands.executeCommand("volery.showFile", vscode.Uri.file(path.join(root, "src/shop/shapes.py")));
  await until("shapes.py on the map", async () => (await names()).includes("Square.side"));
  say("Show This File on the Map works");

  // The button gives the agent chat a file about the selection. The real agent is off, and a stand-in records what it would get.
  const said = () => page(`return page.querySelector("[role=alert]")?.textContent ?? ""`), named = (name) => `return [...page.querySelectorAll("button[data-slot=graph-node]")].find((b) => b.querySelector("[data-slot=graph-node-title]").textContent === ${JSON.stringify(name)})`;
  const volery = vscode.extensions.getExtension("volery.volery");
  const api = require("node:module").createRequire(path.join(volery.extensionPath, "dist/extension.js"))("vscode"); // the editor gives each extension its own copy
  assert.equal(api.extensions.getExtension("google.google-antigravity"), undefined, "the real agent is off");
  const add = async () => { await until("the button", () => page(`const b = page.querySelector("header > button"); return b?.textContent === "Add to chat" && !b.disabled`)); await press(`return page.querySelector("header > button")`); };
  assert.equal(await page(`return !!page.querySelector("header > button")`), false, "nothing to add yet");
  await click("Square.side");
  await add();
  await until("a missing agent on the map", async () => /found no agent chat/.test(await said()));
  const chat = { got: [], error: null }, { getExtension } = api.extensions, { executeCommand } = api.commands;
  api.extensions.getExtension = (id) => (id === "google.google-antigravity" ? { activate: async () => {} } : getExtension(id));
  api.commands.executeCommand = async (name, ...given) => {
    if (name !== "antigravity.addContext") return executeCommand(name, ...given);
    if (chat.error) throw new Error(chat.error);
    chat.got.push(...given[0]);
  };
  chat.error = "The chat is closed";
  await click("Base");
  await selected("Base");
  await add();
  await until("the failure on the map", async () => /The chat is closed/.test(await said()));
  chat.error = null;
  say("a failure shows on the map");

  await click("Square.area");
  await press(named("Square.side"), SHIFT);
  await until("two selected", () => page(`return page.querySelectorAll("[data-slot=graph-node][data-selected]").length === 2`));
  await click("Base");
  await selected("Base");
  await click("Square.area");
  await selected("Square.area");
  await press(named("Square.side"), SHIFT);
  await until("two selected again", () => page(`return page.querySelectorAll("[data-slot=graph-node][data-selected]").length === 2`));
  await sleep(500);
  assert.deepEqual(chat.got, [], "clicks attach nothing");
  await add();
  await until("the attachment", async () => chat.got.length === 1);
  await until("the button to say so", () => page(`return page.querySelector("header > button").textContent === "Added" && page.querySelector("header > button").disabled`));
  assert.deepEqual(Object.keys(chat.got[0]), ["type", "uri"]);
  const read = (k) => fs.readFile(vscode.Uri.parse(chat.got[k].uri).fsPath, "utf8"), first = await read(0);
  assert.ok(!vscode.Uri.parse(chat.got[0].uri).fsPath.startsWith(root), "the file is not in the project");
  assert.match(chat.got[0].uri, /\/Square\.area(\+|%2B)Square\.side\.md$/);
  assert.match(first, /- Square\.area: \w+, src\/shop\/shapes\.py, lines 10 to 11/);
  assert.match(first, /Square\.area \(src\/shop\/shapes\.py\) reads Square\.side/);
  await click("Base");
  await selected("Base");
  await add();
  await until("a second attachment", async () => chat.got.length === 2);
  assert.match(await read(1), /\n- Base: /);
  assert.equal(await read(0), first, "the first attachment stays as it was");
  assert.equal(await said(), "");
  say("the button attached each selection once");

  // A double-click opens a block.
  await press(`return [...page.querySelectorAll("nav button")][0]`);
  await until("the packages again", async () => (await names()).sort().join() === "scripts,shop,stock");
  await press(named("scripts"), 0, 2);
  await until("the package opened", async () => (await names()).includes("go.py"));
  await press(`return [...page.querySelectorAll("nav button")][0]`); // leaves the package selected
  await until("scripts selected", () => page(`return page.querySelector("[data-slot=graph-node][data-selected] [data-slot=graph-node-title]")?.textContent === "scripts"`));
  await press(named("scripts"), 0, 2);
  await until("the package opened again", async () => (await names()).includes("go.py"));
  await sleep(700);
  assert.equal(await page(`return page.querySelectorAll("[data-slot=graph-node][data-selected]").length`), 0, "the second click does nothing in the level that the first one opened");
  say("a double-click opens a block once");

  // Dragging moves a block and its links, and is not a click.
  await press(`return [...page.querySelectorAll("nav button")][0]`);
  await until("the packages once more", async () => (await names()).includes("stock"));
  await press(named("shop"));
  await selected("shop");
  const place = () => page(`const b = (() => { ${named("shop")} })().getBoundingClientRect(); return [b.x, b.y]`), links = () => page(`return [...page.querySelectorAll("[data-slot=graph-edge]")].map((w) => w.getAttribute("d")).join()`);
  const from = await place(), linked = await links();
  assert.ok(linked);
  await drag(named("shop"), 60, 90);
  await sleep(700);
  const to = await place(), spot = () => page(`return (() => { ${named("shop")} })().closest(".react-flow__node").style.transform`), put = await spot();
  assert.ok(Math.abs(to[0] - from[0] - 60) < 6 && Math.abs(to[1] - from[1] - 90) < 6, `moved from ${from} to ${to}`);
  assert.notEqual(await links(), linked);
  assert.equal(chat.got.length, 2, "nothing attached without the button");
  assert.equal(await page(`return page.querySelectorAll("[data-slot=graph-node][data-selected]").length`), 1, "a drag opens and deselects nothing");
  await press(named("stock"), 0, 2);
  await until("stock opened", async () => (await names()).includes("steps.py"));
  await press(`return [...page.querySelectorAll("nav button")][0]`);
  await until("shop where it was put", async () => (await names()).includes("stock") && (await spot()) === put);
  await press(`return page.querySelector(".canvas > button")`);
  await until("no moved blocks", async () => (await page(`return !page.querySelector(".canvas > button")`)) && (await spot()) !== put);
  say("a block can be dragged with its links, and put back");

  // The button on a Python file also works while no map is open.
  await vscode.window.tabGroups.close(vscode.window.tabGroups.all.flatMap((g) => g.tabs));
  await vscode.commands.executeCommand("volery.showFile", vscode.Uri.file(path.join(root, "src/shop/shapes.py")));
  const fresh = await connect();
  await until("shapes.py in a new map", () => fresh.page(`return [...page.querySelectorAll("button[data-slot=graph-node] [data-slot=graph-node-title]")].some((n) => n.textContent === "Square.side")`));
  say("Show This File on the Map opens a new map at the file");
  Object.assign(api.extensions, { getExtension });
  Object.assign(api.commands, { executeCommand });
  assert.deepEqual((await fs.readdir(root)).sort(), ["scripts", "src", "tests"], "Volery adds no files to the project");
}

/** Frame times while the map pans, with the page's own blocks and with copies up to 300. */
async function measure(page) {
  for (const target of [0, 300]) {
    const r = await page(`
      const pane = page.querySelector(".react-flow__viewport"), nodes = [...page.querySelectorAll(".react-flow__node")];
      for (let i = nodes.length; i < ${target}; i++) { const c = nodes[i % nodes.length].cloneNode(true); c.style.transform += " translate(" + (i % 17) * 9 + "px," + (i % 23) * 11 + "px)"; nodes[0].parentNode.append(c); }
      const surface = page.querySelector(".react-flow__pane"), times = [], places = new Set(); let last = 0;
      await new Promise((done) => { const tick = (t) => {
        if (last) times.push(t - last);
        last = t; places.add(pane.style.transform);
        surface.dispatchEvent(new view.WheelEvent("wheel", { deltaX: times.length % 60 < 30 ? 6 : -6, deltaY: 2, bubbles: true, cancelable: true }));
        times.length < 240 ? view.requestAnimationFrame(tick) : done();
      }; view.requestAnimationFrame(tick); });
      times.sort((a, b) => a - b);
      return { blocks: page.querySelectorAll(".react-flow__node").length, places: places.size, median: times[120], p95: times[228], worst: times[239] };`);
    say(`${r.blocks} blocks while panning: median ${r.median.toFixed(1)} ms, 95th percentile ${r.p95.toFixed(1)} ms, worst ${r.worst.toFixed(1)} ms, over ${r.places} positions`);
  }
}
