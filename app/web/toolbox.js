// Settings › Toolbox: one place for every tool, with an on/off switch and its own shortcut (app/toolbox.py).
// Each change saves at once. The server refuses keys another tool, a core Capy shortcut or the system already uses,
// and on a Mac the app then registers the new keys and names any that another app holds.
// Uses hub.js helpers (api, esc) only when called.

const TOOLBOX_CODES = {Minus:"-", Equal:"=", BracketLeft:"[", BracketRight:"]", Semicolon:";", Quote:"'", Comma:",",
  Period:".", Slash:"/", Backquote:"`", Backslash:"\\", Space:"space", Enter:"return", NumpadEnter:"return", Tab:"tab",
  ArrowLeft:"left", ArrowRight:"right", ArrowUp:"up", ArrowDown:"down", Home:"home", End:"end", PageUp:"pageup",
  PageDown:"pagedown", Backspace:"delete", Delete:"delete"};
const TOOLBOX_KEY_LABELS = {space:"Space", return:"Return", tab:"Tab", escape:"Esc", delete:"Delete", left:"←",
  right:"→", up:"↑", down:"↓", home:"Home", end:"End", pageup:"Page Up", pagedown:"Page Down"};

// The shortcut a key press records, in the server's spelling, or null for a key that can't be a shortcut.
function toolboxCombo(e, platform) {
  const code = e.code || "";
  const key = /^Key[A-Z]$/.test(code) ? code.slice(3).toLowerCase() : /^Digit\d$/.test(code) ? code.slice(5)
    : /^F\d{1,2}$/.test(code) ? code.toLowerCase() : TOOLBOX_CODES[code];
  if (!key) return null;
  const mods = platform === "mac"
    ? [e.ctrlKey && "ctrl", e.altKey && "option", e.shiftKey && "shift", e.metaKey && "cmd"]
    : [e.ctrlKey && "ctrl", e.altKey && "alt", e.shiftKey && "shift", e.metaKey && "win"];
  const held = mods.filter(Boolean);
  if (!/^f\d+$/.test(key) && !held.some(mod => mod !== "shift")) return null;
  return [...held, key].join("+");
}

function toolboxLabel(spec, platform) {
  if (!spec || spec === "off") return "Off";
  if (spec === "copilot") return "Copilot key";
  const parts = spec.split("+"), key = parts.pop();
  const name = TOOLBOX_KEY_LABELS[key] || key.toUpperCase();
  if (platform === "mac") return parts.map(m => ({ctrl:"⌃", option:"⌥", shift:"⇧", cmd:"⌘"})[m]).join("") + name;
  return [...parts.map(m => m === "win" ? "Win" : m[0].toUpperCase() + m.slice(1)), name].join("+");
}

async function renderToolbox(host, revision) {
  let state;
  try { state = await api("/api/toolbox"); }
  catch {
    if (revision !== navRevision) return;
    host.innerHTML = `<p role="status">The Toolbox couldn’t be loaded.</p><button type="button" class="btn" id="toolboxRetry">Try again</button>`;
    host.querySelector("#toolboxRetry").onclick = () => renderToolbox(host, revision);
    return;
  }
  if (revision !== navRevision) return;
  const platform = state.platform;
  const nativeMac = window.chrome?.webview?.platform === "macos";
  let failed = new Set(state.failed || []);
  let busy = false;

  const problem = (id, spec) => {
    const clash = (state.clashes || []).find(c => c.id === id);
    if (clash) return `${clash.label} is also used by ${clash.with}.`;
    if (spec && spec !== "off" && failed.has(spec)) return `Another app already uses ${toolboxLabel(spec, platform)}.`;
    return "";
  };
  const recorder = (id, spec, name, fallback) => `<span class="shortcut-field">
      <input class="hkrec shortcut-recorder" readonly data-toolbox-key="${esc(id)}" value="${esc(toolboxLabel(spec, platform))}"
        aria-label="${esc(name)} shortcut" aria-describedby="toolboxHelp">
      <button type="button" class="btn sm" data-toolbox-reset="${esc(id)}" ${spec === fallback ? "hidden" : ""}
        aria-label="Restore the default ${esc(name)} shortcut">Default</button></span>`;
  const row = tool => {
    const note = problem(tool.id, tool.hotkey);
    const extras = tool.shortcuts.length ? `<details class="pref-sub toolbox-more"><summary>${tool.shortcuts.length === 1 ? "1 more shortcut" : `${tool.shortcuts.length} more shortcuts`}</summary>
      <div class="prefs">${tool.shortcuts.map(s => {
        const sid = `${tool.id}.${s.id}`, warn = problem(sid, s.hotkey);
        return `<div class="pref"><b>${esc(s.title)}</b>${recorder(sid, s.hotkey, `${tool.name}: ${s.title}`, s.default)}
          ${warn ? `<p class="pref-warning toolbox-note">${esc(warn)}</p>` : ""}</div>`;
      }).join("")}</div></details>` : "";
    return `<div class="toolbox-tool" data-tool="${esc(tool.id)}">
      <div class="pref toolbox-row">
        <label class="toolbox-switch"><input type="checkbox" role="switch" data-toolbox-on="${esc(tool.id)}" ${tool.on ? "checked" : ""}
          aria-describedby="toolbox-sum-${esc(tool.id)}"><span class="pref-copy"><b>${esc(tool.name)}</b>
          <span class="muted" id="toolbox-sum-${esc(tool.id)}">${esc(tool.summary || "")}</span></span></label>
        ${tool.on ? recorder(tool.id, tool.hotkey, tool.name, tool.default) : `<span class="muted toolbox-off">Off</span>`}
        ${note ? `<p class="pref-warning toolbox-note" role="status">${esc(note)}</p>` : ""}
      </div>${tool.on ? extras : ""}</div>`;
  };
  const coreRows = () => (state.core || []).filter(c => c.hotkey && c.hotkey !== "off")
    .map(c => `<li><span>${esc(c.name)}</span><kbd>${esc(c.label)}</kbd></li>`).join("");
  // Move your setup: export to one file, import on another Mac or PC (app/toolboxsetup.py). `pending` holds a
  // chosen file and its preview until Import or Cancel.
  let pending = null;
  const other = platform === "mac" ? "PC" : "Mac";
  const count = (n, one, many) => `${n} ${n === 1 ? one : many}`;
  const previewRows = p => {
    const keys = p.shortcuts.changed.filter(c => c.keys).length, switches = p.shortcuts.changed.filter(c => "on" in c).length;
    const snip = p.snippets.added + p.snippets.replaced, lay = p.layouts.added + p.layouts.replaced;
    const shortcutText = keys || switches
      ? [keys && count(keys, "shortcut", "shortcuts"), switches && count(switches, "tool switched", "tools switched")].filter(Boolean).join(", ")
        + (p.cross ? (platform === "win" ? " (⌥ becomes Alt, ⌘ becomes Win)" : " (Alt becomes ⌥, Win becomes ⌘)") : "")
      : "Already match";
    const snipText = snip ? [p.snippets.added && `${p.snippets.added} new`, p.snippets.replaced && `${p.snippets.replaced} replace yours`].filter(Boolean).join(", ")
      : "Already match";
    const layText = lay ? `${count(lay, "layout", "layouts")}, ${count(p.layouts.windows, "window", "windows")}` : "None to bring over";
    const skipped = p.shortcuts.skipped.map(s => `<li>${esc(s.name)}${s.label ? ` (${esc(s.label)})` : ""}: ${esc(s.reason)}</li>`).join("");
    const missing = p.layouts.apps_missing.length
      ? `<p class="muted">Left out of layouts: ${esc(p.layouts.apps_missing.join(", "))}, which Capy can’t match on this computer.</p>` : "";
    const box = (part, title, text, any) => `<label class="toolbox-switch toolbox-part"><input type="checkbox" data-import-part="${part}" ${any ? "checked" : "disabled"}>
      <span class="pref-copy"><b>${title}</b><span class="muted">${esc(text)}</span></span></label>`;
    return `<div class="toolbox-import" role="group" aria-labelledby="toolboxImportTitle">
      <p id="toolboxImportTitle"><b>${p.cross ? `From your ${p.from === "mac" ? "Mac" : "PC"}` : "From this kind of computer"}</b></p>
      ${box("shortcuts", "Shortcuts", shortcutText, keys || switches)}
      ${skipped ? `<details class="pref-sub"><summary>${count(p.shortcuts.skipped.length, "shortcut stays as it is", "shortcuts stay as they are")}</summary><ul>${skipped}</ul></details>` : ""}
      ${box("snippets", "Snippets", snipText, snip)}
      ${box("layouts", "Window layouts", layText, lay)}${missing}
      ${p.cross && lay ? `<p class="muted">Layouts from another computer don’t restore on their own. Pick one in the saved list; windows go to your main display.</p>` : ""}
      <div class="toolbox-import-actions"><button type="button" class="btn sm go" id="toolboxImportGo">Import</button>
        <button type="button" class="btn sm" id="toolboxImportCancel">Cancel</button></div></div>`;
  };
  const moveSection = () => `<details class="pref-sub toolbox-move" ${pending ? "open" : ""}><summary>Move your setup to another Mac or PC</summary>
      <p class="muted">Export your shortcuts, snippets and window layouts to one file, then import it in Capy on your ${other}.
        Shortcuts are matched to the other keyboard, and nothing is replaced until you choose Import.</p>
      <div class="toolbox-import-actions"><a class="btn sm" href="/api/toolbox/export" download id="toolboxExport">Export setup</a>
        <button type="button" class="btn sm" id="toolboxImportPick">Import setup…</button>
        <input type="file" id="toolboxImportFile" accept=".json,application/json" hidden></div>
      ${pending ? previewRows(pending.preview) : ""}</details>`;
  const importPost = async body => {
    const r = await fetch("/api/toolbox/import", {method: "POST", headers: {"Content-Type": "application/json", "X-MyRecall": "1"},
                                                  body: JSON.stringify(body)});
    let data = null;
    try { data = await r.json(); } catch { data = null; }
    if (!data) throw new Error("Couldn’t read that setup. Try again.");
    return data;
  };
  const chooseFile = async file => {
    const status = host.querySelector("#toolboxStatus");
    if (!file) return;
    if (file.size > 30 * 1024 * 1024) { status.textContent = "That file is too big to be a Toolbox setup."; return; }
    let setup;
    try { setup = JSON.parse(await file.text()); }
    catch { status.textContent = "That file isn’t a Capy Toolbox setup. Export one from Settings › Toolbox."; return; }
    status.textContent = "Reading the setup…";
    let result;
    try { result = await importPost({setup}); }
    catch (e) { result = {error: e.message}; }
    if (revision !== navRevision) return;
    if (result.error) { pending = null; draw(result.error); return; }
    pending = {setup, preview: result.preview};
    draw("");
    host.querySelector("#toolboxImportGo")?.focus();
  };
  const runImport = async () => {
    if (busy || !pending) return;
    const parts = [...host.querySelectorAll("[data-import-part]:checked")].map(x => x.dataset.importPart);
    if (!parts.length) { host.querySelector("#toolboxStatus").textContent = "Choose something to import."; return; }
    busy = true;
    const mine = ++saves;
    host.querySelector("#toolboxStatus").textContent = "Importing…";
    let result;
    try { result = await importPost({setup: pending.setup, apply: true, parts}); }
    catch (e) { result = {error: e.message}; }
    if (revision !== navRevision) return;
    busy = false;
    if (result.error) { draw(result.error); return; }
    pending = null;
    state = result.toolbox;
    failed = new Set(state.failed || []);
    if (parts.includes("shortcuts")) await applied();
    if (revision !== navRevision || mine !== saves) return;
    draw(result.import.message);
  };

  const draw = message => {
    const focused = document.activeElement?.dataset?.toolboxKey || document.activeElement?.dataset?.toolboxOn;
    host.innerHTML = `<p class="muted" id="toolboxHelp">Each tool stays out of the way until you press its shortcut.
        Turn tools on or off, or click a shortcut and press new keys. Delete removes a shortcut.</p>
      <div class="prefs toolbox-list">${state.tools.map(row).join("")}</div>
      <details class="pref-sub"><summary>Capy’s own shortcuts</summary><ul class="toolbox-core">${coreRows()}</ul>
        <p class="muted">Change these under Appearance &amp; shortcuts.</p></details>
      ${moveSection()}
      <p class="muted toolbox-status" id="toolboxStatus" role="status">${esc(message || "")}</p>`;
    if (focused) host.querySelector(`[data-toolbox-key="${CSS.escape(focused)}"], [data-toolbox-on="${CSS.escape(focused)}"]`)?.focus();
    wire();
  };
  const applied = () => new Promise(resolve => {
    const bridge = window.chrome?.webview;
    if (!nativeMac || !bridge?.addEventListener) return resolve(null);
    const done = value => { clearTimeout(timer); bridge.removeEventListener("message", listen); resolve(value); };
    const listen = e => { if (e.data?.type === "shortcuts-applied") done(Array.isArray(e.data.failed) ? e.data.failed : []); };
    const timer = setTimeout(() => done(null), 4000);
    bridge.addEventListener("message", listen);
    bridge.postMessage("reload-shortcuts");
  });
  let saves = 0;  // a slow reply from an earlier save must not redraw over a newer one
  const save = async (change, what) => {
    if (busy) return;
    busy = true;
    const mine = ++saves;
    host.querySelector("#toolboxStatus").textContent = "Saving…";
    let result;
    try { result = await api("/api/toolbox", {tools: change}); }
    catch { result = {error: "Couldn’t save. Try again."}; }
    if (revision !== navRevision) return;
    busy = false;
    if (result.error) { if (result.tools) state = result; draw(result.error); return; }
    state = result;
    failed = new Set(state.failed || []);
    const taken = await applied();
    if (revision !== navRevision || mine !== saves) return;
    if (taken) {  // the Mac app names shortcuts another app holds as "toolbox.<tool>[.<shortcut>]"
      const ids = new Set(taken.filter(k => k.startsWith("toolbox.")).map(k => k.slice(8)));
      if (taken.includes("mac_clipboard_hotkey")) ids.add("clipboard");
      for (const tool of state.tools) {
        if (ids.has(tool.id)) failed.add(tool.hotkey);
        for (const s of tool.shortcuts) if (ids.has(`${tool.id}.${s.id}`)) failed.add(s.hotkey);
      }
    }
    draw(what);
  };
  const keyChange = (id, spec) => {
    const [tool, sid] = id.split(".");
    return {[tool]: sid ? {shortcuts: {[sid]: spec}} : {hotkey: spec}};
  };
  const nameOf = id => {
    const [tool, sid] = id.split("."), t = state.tools.find(x => x.id === tool);
    return sid ? `${t.name}: ${t.shortcuts.find(s => s.id === sid)?.title}` : t.name;
  };
  function wire() {
    const file = host.querySelector("#toolboxImportFile");
    host.querySelector("#toolboxImportPick").addEventListener("click", () => { file.value = ""; file.click(); });
    file.addEventListener("change", () => chooseFile(file.files[0]));
    host.querySelector("#toolboxImportGo")?.addEventListener("click", runImport);
    host.querySelector("#toolboxImportCancel")?.addEventListener("click", () => {
      pending = null;
      draw("Nothing was imported.");
      host.querySelector("#toolboxImportPick")?.focus();
    });
    for (const input of host.querySelectorAll("[data-toolbox-on]")) {
      input.addEventListener("change", () => {
        const tool = state.tools.find(t => t.id === input.dataset.toolboxOn);
        save({[tool.id]: {on: input.checked}}, `${tool.name} is ${input.checked ? "on" : "off"}.`);
      });
    }
    for (const input of host.querySelectorAll("[data-toolbox-key]")) {
      const id = input.dataset.toolboxKey;
      input.addEventListener("keydown", e => {
        if (e.key === "Tab" || ["Control", "Alt", "Shift", "Meta"].includes(e.key)) return;
        e.preventDefault();
        if (e.key === "Escape") { input.blur(); return; }
        const status = host.querySelector("#toolboxStatus");
        if (["Delete", "Backspace"].includes(e.key) && !e.ctrlKey && !e.altKey && !e.metaKey) {
          save(keyChange(id, "off"), `${nameOf(id)} has no shortcut now.`);
          return;
        }
        const combo = toolboxCombo(e, platform);
        if (!combo) {
          status.textContent = platform === "mac" ? "Use ⌘, ⌃ or ⌥ with a letter, number, F-key or arrow."
            : "Use Ctrl, Alt or Win with a letter, number, F-key or arrow.";
          return;
        }
        input.value = toolboxLabel(combo, platform);
        save(keyChange(id, combo), `${nameOf(id)}: ${toolboxLabel(combo, platform)}.`);
      });
    }
    for (const reset of host.querySelectorAll("[data-toolbox-reset]")) {
      reset.addEventListener("click", () => {
        const id = reset.dataset.toolboxReset, [tool, sid] = id.split(".");
        const t = state.tools.find(x => x.id === tool);
        const spec = sid ? t.shortcuts.find(s => s.id === sid).default : t.default;
        save(keyChange(id, spec), `${nameOf(id)} is back to ${toolboxLabel(spec, platform)}.`);
      });
    }
  }
  draw("");
}
