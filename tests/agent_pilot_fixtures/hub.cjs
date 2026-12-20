// Run the target's actual hub, HTTP request construction, stream consumers and agent
// renderer against an in-memory DOM. The only transport is a JSON-lines pipe to the worker.
"use strict";
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const readline = require("node:readline");

const lines = readline.createInterface({ input: process.stdin })[Symbol.asyncIterator]();
const send = (o) => process.stdout.write(JSON.stringify(o) + "\n");
const read = async () => JSON.parse((await lines.next()).value);
const nodes = new Map();
const now = () => performance.now();
let first, start, turn = 0, context, lastState, rendered, agentHtml, cancelUnlock = false;
const controls = ["#agno","#agyes","#agskip","#agsend","#agans"];
const useful = () => { if (first == null) first = now() - start; };
const plain = (s) => s.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim();
function element(id) {
  if (nodes.has(id)) return nodes.get(id);
  const el = {
    style: {}, dataset: {}, events: {}, value: "", focus() {}, remove() {}, closest() { return null; }, querySelector: element,
    addEventListener(k, f) { this.events[k] = f; },
    setAttribute(k, v) { this[k] = v; },
    showModal() { this.open = true; },
    close() { this.open = false; },
    appendChild(child) {
      if (cancelUnlock && child.className === "lockov")
        setImmediate(() => child.querySelector("#unlkx").events.click());
    },
    set innerHTML(v) {
      this.html = v;
      if (id === "#agsteps") {
        agentHtml = v;
        rendered = lastState;
        for (const key of controls) nodes.delete(key);
        if (lastState?.pending || (lastState && !["idle","thinking","acting","waiting"].includes(lastState.state))) useful();
      } else if (id === "#conv" || /^#m\d+$/.test(id)) {
        const m = vm.runInContext("hub.chat.at(-1)", context);
        if (m?.role === "assistant" && (m.content || m.web?.cards?.length || m.html?.includes("Sorry,") ||
            m.html?.includes('class="docs srcs"'))) useful();
      }
    },
    get innerHTML() { return this.html || ""; },
  };
  nodes.set(id, el);
  return el;
}

let rpcTail = Promise.resolve();
async function transport(url, opts = {}) {
  const request = {rpc: url, method: opts.method || "GET", body: opts.body ? JSON.parse(opts.body) : null, turn};
  // The worker's JSON-lines protocol has one untagged reply per request.
  const reply = rpcTail.then(() => { send(request); return read(); });
  rpcTail = reply.catch(() => {});
  const res = await reply;
  if (res.error) throw Error(res.error);
  const chunks = res.chunks.slice();
  return { ok: res.status >= 200 && res.status < 300, status: res.status,
    headers: {get: (name) => res.headers[name.toLowerCase()] || null},
    json: async () => {
      const value = JSON.parse(res.body);
      if (url.startsWith("/api/agent/") && res.status === 200 && value?.state) lastState = value;
      return value;
    }, text: async () => res.body,
    body: {getReader: () => ({read: async () => chunks.length ?
      {value: new TextEncoder().encode(chunks.shift()), done: false} : {done: true}})} };
}

async function main() {
  const init = await read();
  cancelUnlock = init.id === "locked_file";
  const select = (s) => {
    if (controls.includes(s) && !agentHtml?.includes('id="' + s.slice(1) + '"')) return null;
    return ["#wnBtn","#rpBtn"].includes(s) ? null : element(s);
  };
  const epoch = Date.parse("2026-11-28T18:00:00Z");
  context = vm.createContext({
    document: {querySelector: select, querySelectorAll: () => [], getElementById: (id) => element("#"+id),
      createElement: () => element("#sheet"), body: element("body"), documentElement: {dataset:{}}, addEventListener() {}},
    localStorage: {}, location: {search:""}, navigator:{platform:"Win32"}, URLSearchParams, TextDecoder,
    MutationObserver: class { observe() {} disconnect() {} },
    fetch: transport, addEventListener() {},
    setNav() {}, setTimeout: (f) => setTimeout(f, 1), clearTimeout,
    requestAnimationFrame: (paint) => setTimeout(() => paint(now()), 1), cancelAnimationFrame: clearTimeout,
    setInterval: () => 1, clearInterval() {}, // idle desktop polling never advances on the frozen clock
    Date: class extends Date { constructor(...args) { super(...(args.length ? args : [epoch])); }
      static now() { return epoch; } },
  }, {codeGeneration:{strings:false, wasm:false}});
  context.window = context;
  const run = (s) => vm.runInContext(s, context, {timeout:2000});
  const load = (name, before) => {
    let code = fs.readFileSync(path.join(process.argv[2], name), "utf8");
    if (before) {
      const stop = code.indexOf(before);
      if (stop < 0) throw Error("Missing source boundary in " + name);
      code = code.slice(0, stop);
    }
    vm.runInContext(code, context, {filename:name, timeout:2000});
  };
  load("i18n.js"); // T() for UI text
  load("app.js", "function card("); // core DOM helpers and real api(); omit timeline startup
  run("schedulePoll = () => ({stop() {}, now() {}})"); // polls never advance on the frozen clock, like setInterval
  load("ui.js", "function setNav("); // includes the real 423 / Windows Hello overlay
  run('const KIND = {text:"TXT"}');
  load("workspace-tools.js");
  load("settings.js");
  for (const name of ["markdown.js", "hub.js", "hub-voice.js", "hub-conversation.js", "hub-web.js", "hub-routing.js"]) load(name);
  load("meetings.js"); load("features.js");
  if (init.routeQuestions) {
    context.questions = init.routeQuestions;
    send({routes: run("questions.map(q => route(q, {kind: 'weather'}))")});
    return;
  }
  start = now();
  if (init.turns) {
    const turns = [];
    for (const t of init.turns) {
      first = null;
      const turnStart = now();
      context.question = t.q; context.modeForTurn = t.mode;
      await run("handle(question, modeForTurn)");
      const m = run("hub.chat.at(-1)");
      const html = run("aiBody(hub.chat.at(-1))");
      turns.push({answer:m.content || plain(m.html || ""), spoken:m.spoken || "", html,
        route:m.web?.kind || (m.via.includes("Files") ? "files" : "chat"), first_ms:first,
        end_ms:now()-start, turn_ms:now()-turnStart});
      turn++;
    }
    send({result:{turns, elapsed_ms:now()-start}});
    return;
  }
  // Render once to register the real form listener, then submit via its normal handler.
  await run("showAgent()");
  element("#agq").value = init.task;
  await element("#agform").events.submit({preventDefault() {}});
  let decided = -1;
  for (;;) {
    await new Promise((r) => setTimeout(r, 2));
    if (rendered?.state === "waiting" && decided !== rendered.steps.length) {
      const key = init.script === "stop" ? "#agno" : init.script === "skip" ? "#agskip" : "#agyes";
      if (!element(key).events.click) continue;
      decided = rendered.steps.length;
      await element(key).events.click();
    }
    if (rendered && !["idle","thinking","waiting","acting"].includes(rendered.state)) break;
  }
  send({result:{state:rendered, html:agentHtml, first_ms:first, elapsed_ms:now()-start}});
}
main().then(() => process.exit(0), (e) => { send({error:e.stack}); process.exit(1); });
