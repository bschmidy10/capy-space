"use strict";
// App uninstaller (macOS): drop or choose an app, review the files it left behind, and move what's checked to the
// Trash. Undo puts everything back. The server rescans the app before removing anything (app/appcleaner.py).

const acBytes = (n) => n >= 1e9 ? `${(n / 1e9).toFixed(1)} GB` : n >= 1e6 ? `${(n / 1e6).toFixed(1)} MB` : n >= 1e3 ? `${Math.round(n / 1e3)} KB` : `${n} bytes`;
const acIcon = (path) => `<img class="ac-icon" alt="" width="32" height="32" loading="lazy" src="/api/appcleaner/icon?path=${encodeURIComponent(path)}">`;
// The page's CSP allows no inline handlers: hide an icon that fails to load once it's in the page.
const acIconFallback = (root) => root.querySelectorAll("img.ac-icon").forEach(img =>
  img.addEventListener("error", () => { img.style.visibility = "hidden"; }, {once: true}));
const acHome = (p) => p.replace(/^\/Users\/[^/]+/, "~");

async function showAppCleaner(notice = "") {
  setNav("appcleaner");
  const navigation = navRevision;
  main.innerHTML = `<section class="hub capytools" id="app-cleaner" aria-labelledby="acTitle">
    <style>
      #app-cleaner {max-width:58rem}
      #app-cleaner .ac-drop {border:2px dashed var(--line);border-radius:12px;padding:22px;text-align:center;margin:12px 0}
      #app-cleaner .ac-drop.over {border-color:var(--accent);background:var(--panel)}
      #app-cleaner .ac-list {list-style:none;padding:0;margin:8px 0;display:grid;grid-template-columns:repeat(auto-fill,minmax(15rem,1fr));gap:6px}
      #app-cleaner .ac-list button {display:flex;align-items:center;gap:10px;width:100%;text-align:start;padding:8px 10px;border:1px solid var(--line);border-radius:10px;background:none;color:inherit;cursor:pointer}
      #app-cleaner .ac-list button:hover,#app-cleaner .ac-list button:focus-visible {border-color:var(--accent)}
      #app-cleaner .ac-list small,#app-cleaner .ac-items small {display:block;color:var(--muted)}
      #app-cleaner .ac-icon {flex:none;border-radius:7px}
      #app-cleaner .ac-items {list-style:none;padding:0;margin:8px 0}
      #app-cleaner .ac-items li {display:flex;gap:10px;align-items:flex-start;padding:8px 0;border-top:1px solid var(--line)}
      #app-cleaner .ac-items label {flex:1;min-width:0;cursor:pointer}
      #app-cleaner .ac-items code {word-break:break-all;font-size:.85em}
      #app-cleaner .ac-size {font-variant-numeric:tabular-nums;white-space:nowrap}
      #app-cleaner .ac-head {display:flex;align-items:center;gap:12px}
      #app-cleaner .ac-head img {width:48px;height:48px}
      #app-cleaner .ac-warn {border-inline-start:3px solid var(--warn);padding-inline-start:8px}
    </style>
    <h1 id="acTitle" tabindex="-1">Uninstall apps</h1>
    <div data-body><span class="spinner"></span></div></section>`;
  const root = main.firstElementChild, body = root.querySelector("[data-body]");
  const live = () => navigation === navRevision && root.isConnected;
  let data;
  try { data = await api("/api/appcleaner/apps"); } catch {
    body.innerHTML = `<p role="status">The app list couldn’t be loaded.</p><button type="button" class="btn">Try again</button>`;
    body.querySelector("button").onclick = () => showAppCleaner();
    return;
  }
  if (!live()) return;
  if (!data.supported) { body.innerHTML = `<p>${esc(data.error)}</p>`; return; }
  const apps = data.apps;
  const undo = data.last ? `<div class="pref ac-undo"><span>${esc(`${data.last.app}: ${data.last.count} item${data.last.count === 1 ? "" : "s"} in the Trash.`)}</span>
      <button type="button" class="btn" data-undo>Undo</button></div>` : "";
  body.innerHTML = `${undo}
    <div class="ac-drop" data-drop><p style="margin:0 0 10px"><b>Drop an app here</b> to see everything it installed on this Mac.</p>
      <button type="button" class="btn primary" data-pick>Choose an app…</button></div>
    <label class="tools-search">${icon("search")}<input type="search" data-search aria-label="Search installed apps" placeholder="Search ${apps.length} installed apps" autocomplete="off"></label>
    <p class="muted" role="status" data-msg>${esc(notice)}</p>
    <ul class="ac-list" data-list></ul>`;
  const list = body.querySelector("[data-list]"), msg = body.querySelector("[data-msg]");
  const draw = (q) => {
    const words = q.toLowerCase().split(/\s+/).filter(Boolean);
    const shown = apps.filter(a => words.every(w => (a.name + " " + a.id).toLowerCase().includes(w)));
    list.innerHTML = shown.map(a => `<li><button type="button" data-path="${esc(a.path)}">${acIcon(a.path)}
      <span><b>${esc(a.name)}</b><small>${esc(a.version ? "Version " + a.version : a.id)}</small></span></button></li>`).join("");
    if (words.length || !notice) msg.textContent = words.length ? `${shown.length} matching app${shown.length === 1 ? "" : "s"}` : "";
    acIconFallback(list);
  };
  draw("");
  body.querySelector("[data-search]").addEventListener("input", e => draw(e.target.value));
  list.addEventListener("click", e => { const b = e.target.closest("[data-path]"); if (b) reviewApp(b.dataset.path); });
  body.querySelector("[data-pick]").addEventListener("click", async e => {
    e.target.disabled = true;
    try { const r = await api("/api/appcleaner/pick", {}); if (r.path && live()) return reviewApp(r.path); }
    catch (err) { msg.textContent = toolboxError(err); }
    finally { e.target.disabled = false; }
  });
  body.querySelector("[data-undo]")?.addEventListener("click", async e => {
    e.target.disabled = true;
    try {
      const r = await api("/api/appcleaner/undo", {});
      const back = r.put_back.length ? ` Use Put Back in the Trash for ${r.put_back.length} more.` : "";
      if (live()) showAppCleaner(`Put back ${r.restored} item${r.restored === 1 ? "" : "s"} from ${r.app}.${back}`);
    } catch (err) { msg.textContent = toolboxError(err); e.target.disabled = false; }
  });
  // Dropping a Finder app: WebKit hides the file's path, so match its name against the installed apps.
  const drop = body.querySelector("[data-drop]");
  root.addEventListener("dragover", e => { e.preventDefault(); drop.classList.add("over"); });
  root.addEventListener("dragleave", e => { if (!root.contains(e.relatedTarget)) drop.classList.remove("over"); });
  root.addEventListener("drop", e => {
    e.preventDefault();
    drop.classList.remove("over");
    const uri = (e.dataTransfer.getData("text/uri-list") || "").split(/\r?\n/).find(l => l.startsWith("file://"));
    if (uri) return reviewApp(decodeURIComponent(new URL(uri).pathname).replace(/\/$/, ""));
    const name = e.dataTransfer.files[0]?.name || "";
    const app = apps.find(a => a.path.split("/").pop() === name);
    if (app) return reviewApp(app.path);
    msg.textContent = name ? `${name} isn’t in Applications. Use Choose an app… to pick it.` : "Drop an app from Finder.";
  });
}

async function reviewApp(path) {
  const root = main.querySelector("#app-cleaner"); if (!root) return;
  const navigation = navRevision;
  const body = root.querySelector("[data-body]");
  body.innerHTML = `<p role="status"><span class="spinner"></span>Looking for files this app left on your Mac…</p>`;
  let r;
  try { r = await api("/api/appcleaner/scan", {path}); } catch (e) {
    if (navigation !== navRevision) return;
    body.innerHTML = `<p role="status" class="ac-warn">${esc(toolboxError(e))}</p><button type="button" class="btn" data-back>‹ All apps</button>`;
    body.querySelector("[data-back]").onclick = () => showAppCleaner();
    return;
  }
  if (navigation !== navRevision) return;
  const a = r.app;
  body.innerHTML = `<button type="button" class="btn" data-back>‹ All apps</button>
    <div class="ac-head" style="margin:12px 0">${acIcon(a.path)}<div><h2 style="margin:0">${esc(a.name)}</h2>
      <span class="muted">${esc([a.version && "Version " + a.version, a.id].filter(Boolean).join(" · "))}</span></div></div>
    ${a.running ? `<div class="pref ac-warn" data-running><span>${esc(a.name)} is open. Quit it before removing it.</span><button type="button" class="btn" data-quit>Quit ${esc(a.name)}</button></div>` : ""}
    <div class="row" style="justify-content:space-between;flex-wrap:wrap;gap:8px"><span role="status" data-total></span>
      <span><button type="button" class="btn" data-all>Check all</button> <button type="button" class="btn" data-none>Uncheck all</button></span></div>
    <ul class="ac-items">${r.items.map((it, i) => `<li><input type="checkbox" id="ac-${i}" data-i="${i}" ${it.checked ? "checked" : ""}>
      <label for="ac-${i}"><b>${esc(it.kind)}</b>${it.admin ? ` <span class="muted">(asks for an administrator password)</span>` : ""}
        <small><code>${esc(acHome(it.path))}</code></small><small>${esc(it.reason)}</small></label>
      <span class="ac-size">${acBytes(it.bytes)}</span></li>`).join("")}</ul>
    <p class="muted">Everything goes to the Trash, so you can undo this until you empty it.</p>
    <div class="row" style="gap:8px"><button type="button" class="btn primary" data-remove>Move to Trash</button><span role="status" data-msg></span></div>`;
  acIconFallback(body);
  const boxes = [...body.querySelectorAll("[data-i]")], total = body.querySelector("[data-total]"), msg = body.querySelector("[data-msg]");
  const remove = body.querySelector("[data-remove]");
  const sum = () => {
    const on = boxes.filter(b => b.checked).map(b => r.items[+b.dataset.i]);
    total.textContent = `${on.length} of ${r.items.length} items checked · ${acBytes(on.reduce((s, it) => s + it.bytes, 0))}`;
    remove.disabled = !on.length;
  };
  sum();
  boxes.forEach(b => b.addEventListener("change", sum));
  body.querySelector("[data-all]").onclick = () => { boxes.forEach(b => b.checked = true); sum(); };
  body.querySelector("[data-none]").onclick = () => { boxes.forEach(b => b.checked = false); sum(); };
  body.querySelector("[data-back]").onclick = () => showAppCleaner();
  body.querySelector("[data-quit]")?.addEventListener("click", async e => {
    e.target.disabled = true;
    try {
      const q = await api("/api/appcleaner/quit", {path: a.path});
      if (q.running) { msg.textContent = `${a.name} is still open. Quit it, then scan again.`; e.target.disabled = false; }
      else reviewApp(a.path);
    } catch (err) { msg.textContent = toolboxError(err); e.target.disabled = false; }
  });
  remove.addEventListener("click", async () => {
    const items = boxes.filter(b => b.checked).map(b => r.items[+b.dataset.i].path);
    const controls = [...body.querySelectorAll("button, input")];
    controls.forEach(c => c.disabled = true);
    msg.innerHTML = `<span class="spinner"></span>Moving to the Trash…`;
    try {
      const res = await api("/api/appcleaner/remove", {path: a.path, items});
      if (navigation !== navRevision) return;
      const failed = res.failed.length ? ` ${res.failed.length} couldn’t be moved.` : "";
      await showAppCleaner(`Moved ${res.moved} item${res.moved === 1 ? "" : "s"} from ${res.app} to the Trash.${failed}`);
    } catch (e) {
      msg.textContent = toolboxError(e);
      controls.forEach(c => c.disabled = false);
      sum();
    }
  });
}
