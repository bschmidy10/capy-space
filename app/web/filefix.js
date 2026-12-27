"use strict";
// Quick file fixes: shrink, resize and convert pictures, videos and PDFs, and batch-rename files (with AI names).
// Files arrive from Choose files, pasted paths, Finder's Quick Actions, Explorer's right-click menu and the drop shelf.

async function fileFixRequest(action, body = {}) {
  const response = await _fetch("/api/filefix/" + encodeURIComponent(action), {
    method: "POST", headers: {"X-MyRecall": "1", "Content-Type": "application/json"}, body: JSON.stringify(body)
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(result.error || T("Request failed."));
  return result;
}

function fileFixSize(n) {
  n = Number(n) || 0;
  if (n < 1024) return n + " B";
  const units = ["KB", "MB", "GB"];
  let i = -1;
  do { n /= 1024; i++; } while (n >= 1024 && i < units.length - 1);
  return (n >= 100 ? Math.round(n) : n.toFixed(1)) + " " + units[i];
}

function fileFixKind(path, caps) {
  const ext = (path.match(/\.[^.\\/]+$/) || [""])[0].toLowerCase();
  if (caps?.image_ext?.includes(ext)) return "image";
  if (caps?.video_ext?.includes(ext)) return "video";
  if (ext === ".pdf") return "pdf";
  return "other";
}

async function showFileFix() {
  setNav("filefix");
  main.innerHTML = `<section class="hub capytools" id="file-fix">
    <style>
      #file-fix .fix-files {display:grid;gap:4px;margin:8px 0;max-height:240px;overflow:auto}
      #file-fix .fix-file {display:flex;align-items:center;gap:8px;padding:6px 10px;border-radius:8px}
      #file-fix .fix-file .name {flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
      #file-fix .fix-file .meta {opacity:.7;font-size:.9em;white-space:nowrap}
      #file-fix .fix-ops {display:flex;flex-wrap:wrap;gap:6px;margin:10px 0}
      #file-fix .fix-ops button[aria-pressed=true] {outline:2px solid var(--accent)}
      #file-fix .fix-opts {display:flex;flex-wrap:wrap;align-items:end;gap:10px;margin:8px 0}
      #file-fix .fix-opts label {display:grid;gap:4px}
      #file-fix .fix-opts input[type=number] {width:7em}
      #file-fix .fix-rename table {width:100%;border-collapse:collapse}
      #file-fix .fix-rename td {padding:3px 6px;vertical-align:middle}
      #file-fix .fix-rename td input {width:100%;min-width:0}
      #file-fix .fix-rename .warn {color:var(--danger, #c0392b);font-size:.9em}
      #file-fix .fix-results li {margin:4px 0}
      #file-fix textarea {width:100%;min-height:3.2em;resize:vertical}
      #file-fix :is([tabindex],select,button):focus-visible {outline:2px solid var(--accent);outline-offset:2px}
    </style>
    <h1 tabindex="-1">${TH("Quick file fixes")}</h1>
    <p class="muted">${TH("Shrink, resize, convert or rename files. Your originals stay as they are, and everything happens on this computer.")}</p>
    <section class="mrec glass-surface" aria-labelledby="fix-files-title">
      <h2 id="fix-files-title">${TH("Files")}</h2>
      <div class="fix-opts">
        <button class="btn" data-action="pick">${TH("Choose files…")}</button>
        <button class="btn" data-action="clear" hidden>${TH("Clear")}</button>
      </div>
      <details><summary>${TH("Paste file paths")}</summary>
        <textarea class="glass-inset" data-paste spellcheck="false" aria-label="${TH("File paths, one per line")}" placeholder="${TH("One full path per line")}"></textarea>
        <button class="btn" data-action="add">${TH("Add")}</button>
      </details>
      <div class="fix-files" data-files role="list"></div>
      <p class="muted" data-empty>${/Mac/.test(navigator.platform) ? TH("Tip: right-click files in Finder, or shake while dragging to park them on the drop shelf.") : TH("Tip: right-click files in File Explorer, or shake while dragging to park them on the drop shelf.")}</p>
    </section>
    <section class="mrec glass-surface" aria-labelledby="fix-what-title">
      <h2 id="fix-what-title">${TH("What to do")}</h2>
      <div class="fix-ops" role="toolbar" aria-label="${TH("File fix")}">
        <button class="btn" data-op="shrink">${TH("Shrink")}</button>
        <button class="btn" data-op="resize">${TH("Resize")}</button>
        <button class="btn" data-op="convert">${TH("Convert")}</button>
        <button class="btn" data-op="rename">${TH("Rename")}</button>
        <button class="btn" data-op="pdf">${TH("Make a PDF")}</button>
        <button class="btn" data-op="combine">${TH("Combine PDFs")}</button>
      </div>
      <div data-options></div>
      <p role="status" aria-live="polite" data-message></p>
      <div data-output></div>
    </section>
  </section>`;
  const root = main.querySelector("#file-fix");
  const el = key => root.querySelector("[" + key + "]");
  const message = text => { el("data-message").textContent = text; };
  let caps = null, files = [], op = "shrink", job = null, timer = null, renameRows = null;
  try { caps = await fileFixRequest("capabilities"); } catch (e) { message(e.message); }

  function kinds() { return new Set(files.map(f => fileFixKind(f, caps))); }
  function renderFiles() {
    const list = el("data-files");
    list.innerHTML = files.map((f, i) => {
      const name = f.split(/[\\/]/).pop();
      return `<div class="fix-file glass-raised" role="listitem"><span class="name" title="${esc(f)}">${esc(name)}</span>` +
        `<span class="meta">${esc({image: T("picture"), video: T("video"), pdf: T("PDF")}[fileFixKind(f, caps)] || T("file"))}</span>` +
        `<button class="btn" data-remove="${i}" aria-label="${esc(T("Remove {name}", {name}))}">✕</button></div>`;
    }).join("");
    el("data-empty").hidden = files.length > 0;
    root.querySelector('[data-action="clear"]').hidden = !files.length;
    renameRows = null;
    renderOptions();
  }
  function addPaths(paths) {
    const seen = new Set(files);
    for (const p of paths) {
      const clean = String(p).trim().replace(/^"(.*)"$/, "$1");
      if (clean && !seen.has(clean)) { files.push(clean); seen.add(clean); }
    }
    renderFiles();
  }

  function renderOptions() {
    root.querySelectorAll("[data-op]").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.op === op)));
    const box = el("data-options");
    const k = kinds();
    const run = `<button class="btn go" data-action="run" ${files.length ? "" : "disabled"}>${TH("Fix {n} files", {n: files.length})}</button>`;
    if (op === "shrink") {
      box.innerHTML = `<div class="fix-opts" role="radiogroup" aria-label="${TH("How small")}">` +
        [["light", TH("Light (best quality)")], ["balanced", TH("Balanced")], ["small", TH("Smallest")]].map(([l, label]) =>
          `<label><span><input type="radio" name="fix-level" value="${l}" ${l === "balanced" ? "checked" : ""}> ${label}</span></label>`).join("") +
        run + `</div>` +
        (k.has("video") && !caps?.video ? `<p class="muted">${esc(caps?.video_hint || "")}</p>` : "");
    } else if (op === "resize") {
      box.innerHTML = `<div class="fix-opts"><label>${TH("Longest side (pixels)")}<input class="glass-inset" type="number" data-edge min="16" max="20000" value="1920"></label>` +
        `<label>${TH("or percent")}<input class="glass-inset" type="number" data-percent min="1" max="100" placeholder="50"></label>${run}</div>` +
        `<p class="muted">${TH("Pictures only. Use Shrink for videos and PDFs.")}</p>`;
    } else if (op === "convert") {
      const targets = k.has("video") && !k.has("image") ? caps?.targets?.video || [] : caps?.targets?.image || [];
      box.innerHTML = `<div class="fix-opts"><label>${TH("Convert to")}<select class="glass-inset" data-to>` +
        targets.map(t => `<option value="${t}">${t.toUpperCase()}</option>`).join("") + `</select></label>${run}</div>` +
        (k.has("video") && k.has("image") ? `<p class="muted">${TH("Choose pictures or videos, not both, to convert together.")}</p>` : "") +
        (k.has("video") && !caps?.video ? `<p class="muted">${esc(caps?.video_hint || "")}</p>` : "");
    } else if (op === "rename") {
      box.innerHTML = `<div class="fix-rename"><div class="fix-opts">
          <label>${TH("Name pattern")}<input class="glass-inset" data-pattern value="{name}" spellcheck="false" size="22"></label>
          <label>${TH("Find")}<input class="glass-inset" data-find spellcheck="false" size="10"></label>
          <label>${TH("Replace with")}<input class="glass-inset" data-replace spellcheck="false" size="10"></label>
          <label>${TH("Style")}<select class="glass-inset" data-case><option value="">${TH("As written")}</option>
            <option value="title">${TH("Title Case")}</option><option value="lower">${TH("lowercase")}</option>
            <option value="kebab">${TH("words-with-hyphens")}</option><option value="snake">${TH("words_with_underscores")}</option></select></label>
          <button class="btn" data-action="preview" ${files.length ? "" : "disabled"}>${TH("Preview")}</button>
          <button class="btn go" data-action="ai" ${files.length ? "" : "disabled"}>${TH("Suggest names with AI")}</button>
        </div>
        <p class="muted">${TH("Pattern words: {name} the current name, {n} a number, {n:02} a two-digit number, {date} the date changed, {parent} the folder.")}</p>
        <div data-rename-table></div>
        <div class="fix-opts"><button class="btn go" data-action="apply" hidden>${TH("Rename files")}</button>
        <button class="btn" data-action="undo">${TH("Undo last rename")}</button></div></div>`;
    } else if (op === "pdf") {
      box.innerHTML = `<div class="fix-opts">${run}</div><p class="muted">${TH("Puts the pictures into one PDF, one page each, in the order shown.")}</p>`;
    } else {
      box.innerHTML = `<div class="fix-opts">${run}</div><p class="muted">${TH("Joins the PDFs into one, in the order shown.")}</p>`;
    }
  }

  function renderRename() {
    const table = el("data-rename-table");
    if (!table) return;
    if (!renameRows) { table.innerHTML = ""; root.querySelector('[data-action="apply"]').hidden = true; return; }
    const problems = {exists: T("A file with this name is already there."), duplicate: T("Two files would get this name."),
      empty: T("Write a name.")};
    table.innerHTML = `<table><tbody>` + renameRows.map((r, i) => `<tr><td>${esc(r.src.split(/[\\/]/).pop())}</td><td aria-hidden="true">→</td>` +
      `<td><input class="glass-inset" data-new="${i}" value="${esc(r.name)}" aria-label="${esc(T("New name"))}" spellcheck="false">` +
      (problems[r.status] ? `<div class="warn">${esc(problems[r.status])}</div>` : "") + `</td></tr>`).join("") + `</tbody></table>`;
    root.querySelector('[data-action="apply"]').hidden = !renameRows.some(r => r.status === "ok");
  }

  async function preview(ai) {
    message(ai ? T("Asking the local model for names…") : "");
    const body = ai ? {paths: files, ai: true, case: el("data-case").value}
      : {paths: files, pattern: el("data-pattern").value, find: el("data-find").value, replace: el("data-replace").value,
         case: el("data-case").value};
    renameRows = (await fileFixRequest("rename-preview", body)).rows;
    renderRename();
    message(ai ? T("Here are the suggestions. Edit any name, then press Rename files.") : "");
  }

  async function edited() {
    const names = renameRows.map((r, i) => root.querySelector(`[data-new="${i}"]`)?.value ?? r.name)
      .map((n, i) => n.replace(new RegExp(esc(renameRows[i].name.match(/\.[^.]+$/)?.[0] || "").replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "$", "i"), ""));
    renameRows = (await fileFixRequest("rename-preview", {paths: files, names})).rows;
    renderRename();
  }

  function renderJob(view) {
    const out = el("data-output");
    const items = view.results.map(r => {
      const name = esc(r.src.split(/[\\/]/).pop());
      if (r.error) return `<li>❗ ${esc(r.error)}</li>`;
      if (r.note) return `<li>${name}: ${TH("Already as small as Capy can make it.")}</li>`;
      const saved = r.before ? Math.round(100 - 100 * r.after / r.before) : 0;
      const delta = view.op === "shrink" || saved > 0 ? ` · ${esc(T("{p}% smaller", {p: saved}))}` : "";
      return `<li>✓ ${esc(r.out.split(/[\\/]/).pop())} <span class="muted">${fileFixSize(r.after)}${delta}</span> ` +
        `<button class="btn" data-reveal="${esc(r.out)}">${TH("Show in folder")}</button></li>`;
    }).join("");
    out.innerHTML = `<ul class="fix-results">${items}</ul>` +
      (view.state === "running" || view.state === "queued" ? `<p class="muted">${TH("Working on {name}… ({done} of {total})",
        {name: view.current || "…", done: view.done, total: view.total})} <button class="btn" data-action="cancel">${TH("Stop")}</button></p>` : "");
    if (view.state === "done" && view.before > view.after && view.op === "shrink")
      message(T("Saved {size} in total.", {size: fileFixSize(view.before - view.after)}));
    else if (view.state === "done") message(T("Done."));
    else if (view.state === "cancelled") message(T("Stopped."));
  }

  async function poll() {
    if (!job || !root.isConnected) return;
    try {
      const view = await fileFixRequest("job", {id: job});
      renderJob(view);
      if (view.state === "queued" || view.state === "running") timer = setTimeout(poll, 400);
      else job = null;
    } catch (e) { message(e.message); job = null; }
  }

  async function run() {
    const opts = {};
    if (op === "shrink") opts.level = root.querySelector('input[name="fix-level"]:checked')?.value || "balanced";
    if (op === "resize") {
      const pct = Number(el("data-percent").value);
      if (pct) opts.percent = pct; else opts.edge = Number(el("data-edge").value);
    }
    if (op === "convert") opts.to = el("data-to").value;
    message(T("Working…"));
    el("data-output").innerHTML = "";
    const view = await fileFixRequest("start", {op, paths: files, opts});
    job = view.id;
    clearTimeout(timer);
    poll();
  }

  root.addEventListener("click", async event => {
    const button = event.target.closest("button");
    if (!button || button.disabled) return;
    try {
      if (button.dataset.op) { op = button.dataset.op; renderOptions(); renderRename(); return; }
      if (button.dataset.remove !== undefined) { files.splice(Number(button.dataset.remove), 1); renderFiles(); return; }
      if (button.dataset.reveal) { await fileFixRequest("reveal", {path: button.dataset.reveal}); return; }
      const action = button.dataset.action;
      if (action === "pick") {
        button.disabled = true;
        try { addPaths((await fileFixRequest("pick")).paths || []); } finally { button.disabled = false; }
      } else if (action === "add") { addPaths(el("data-paste").value.split(/\r?\n/)); el("data-paste").value = ""; }
      else if (action === "clear") { files = []; renderFiles(); el("data-output").innerHTML = ""; message(""); }
      else if (action === "run") { button.disabled = true; await run(); }
      else if (action === "cancel") { await fileFixRequest("cancel", {id: job}); }
      else if (action === "preview") await preview(false);
      else if (action === "ai") { button.disabled = true; try { await preview(true); } finally { button.disabled = false; } }
      else if (action === "apply") {
        await edited();
        if (!renameRows.some(r => r.status === "ok")) return message(T("Fix the names marked above first."));
        const result = await fileFixRequest("rename-apply", {rows: renameRows});
        const kept = renameRows.length - result.renamed;
        const renamed = new Map(renameRows.filter(r => r.status === "ok").map(r => [r.src, r.new]));
        files = files.map(f => renamed.get(f) || f);
        renderFiles();
        message(T("Renamed {n} files. Undo last rename puts the old names back.", {n: result.renamed}) +
          (kept ? " " + T("{n} kept their names: fix the names marked in the preview and try again.", {n: kept}) : ""));
      } else if (action === "undo") {
        const result = await fileFixRequest("rename-undo");
        files = [];
        renderFiles();
        message(T("Put back {n} names.", {n: result.restored}));
      }
    } catch (e) {
      message(e.message);
      if (button.dataset.action === "run") button.disabled = false;
    }
  });
  root.addEventListener("keydown", event => {
    if (event.key === "Enter" && event.target.matches("[data-pattern],[data-find],[data-replace]")) {
      event.preventDefault();
      preview(false).catch(e => message(e.message));
    }
  });
  root.querySelectorAll("[data-op]").forEach(b => b.setAttribute("aria-pressed", "false"));
  try {
    const staged = await fileFixRequest("staged");
    if (staged.op) op = staged.op;
    addPaths(staged.paths || []);
  } catch (e) { message(e.message); renderFiles(); }
  root.querySelector("h1").focus();
}
