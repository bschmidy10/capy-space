"use strict";
// Phase 4: Ask my life (one cited answer from everything), AI clipboard, Rewind time-travel, onboarding + what's new.
const TYPE_ICON = { screen: "timeline", file: "files", meeting: "meetings", clip: "clipboard" };
const TYPE_NAME = { screen: "On screen", file: "File", meeting: "Meeting", clip: "Copied" };
const when = (ts) => new Date(ts * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });

// ---------------------------------------------------------------- Ask my life
const lifeSources = new WeakMap();
async function doLifeInline(q, msg) {
  const { sources: src } = await api(`/api/life/sources?q=${encodeURIComponent(q)}`);
  lifeSources.set(msg, src);
  const list = (only) => `<div class="docs srcs">${src.map((s, i) => (only && !only.has(i + 1)) ? "" :
    `<div class="doc" role="button" tabindex="0" data-src="${i}"><div class="icon">${icon(TYPE_ICON[s.type])}</div><div class="body">` +
    `<div class="name">[${i + 1}] ${esc(s.label)}</div><div class="where">${TYPE_NAME[s.type]} · ${esc(when(s.ts))}</div>` +
    `<div class="snip">${esc(s.text.replace(/\s+/g, " ").slice(0, 220))}</div></div></div>`).join("")}</div>`;
  if (!src.length) { msg.content = msg.html = "I couldn't find anything about that in your screen history, files, meetings or clipboard."; return renderConv(); }
  const counts = Object.entries(src.reduce((a, s) => (a[s.type] = (a[s.type] || 0) + 1, a), {})).map(([t, n]) => `${n} ${TYPE_NAME[t].toLowerCase()}`).join(", ");
  msg.html = `<span class="spinner"></span>Reading ${counts}…` + list();
  renderConv();
  const r = await fetch("/api/life/answer", { method: "POST", headers: { "Content-Type": "application/json", "X-MyRecall": "1" }, body: JSON.stringify({ q }) });
  const cite = (t) => mdLite(t).replace(/\[(\d{1,2}(?:\s*,\s*\d{1,2})*)\]/g, (m, list) =>  // [3] and [5, 7]
    list.split(/\s*,\s*/).map((n) => src[+n - 1] ? `<a role="button" tabindex="0" data-src="${+n - 1}">[${n}]</a>` : `[${n}]`).join(""));
  const text = await readToolAnswer(r, text => {
    const el = document.getElementById(`m${hub.chat.indexOf(msg)}`);
    if (el) el.innerHTML = cite(text) + list() + `<div class="via">${esc(msg.via)}</div>`;
  });
  const used = new Set([...text.matchAll(/\[(\d{1,2}(?:\s*,\s*\d{1,2})*)\]/g)].flatMap((m) => m[1].split(/\s*,\s*/).map(Number)));
  msg.evidence = src.filter((_, i) => used.has(i + 1));
  msg.content = text; msg.spoken = text.replace(/\[\d+\]/g, "");
  msg.html = cite(text.trim()) + (used.size ? `<div class="muted" style="margin-top:10px;font-size:12.5px">Sources</div>` + list(used) : "");
  renderConv();
}
document.addEventListener("click", (e) => {  // open a cited source: snapshot, file, meeting or clip
  const a = e.target.closest("[data-src]"); if (!a) return;
  const m = a.closest(".msg"); const idx = m ? +m.id.slice(1) : -1;
  const s = lifeSources.get(hub.chat[idx])?.[+a.dataset.src]; if (!s) return;
  e.stopPropagation();
  openLifeSource(s);
}, true);
async function openLifeSource(s) {
  if (s.type === "screen") return openViewer(s.id, s.ts);
  if (s.type === "file" && !s.text) return api("/api/files/open", {id:s.id, page:s.page || 0});
  if (s.type === "file") {
    const revision = navRevision;
    if ((await api("/api/lock/status")).locked !== false || revision !== navRevision || $("#capySourcePassage")) return;
    const dialog = document.createElement("dialog");
    dialog.id = "capySourcePassage";
    dialog.setAttribute("aria-label", "Cited file passage");
    dialog.innerHTML = `<h2>${esc(s.label || "Cited passage")}</h2>
      <p class="muted">${s.page ? `Page ${s.page} · ` : ""}${s.ts ? `Indexed file modified ${esc(fmtFull(s.ts))}` : "Indexed passage"}</p>
      <blockquote style="white-space:pre-wrap;overflow-wrap:anywhere;max-width:65ch">${esc(s.text)}</blockquote>
      <p role="status"></p><button class="btn" data-open-passage>Open file</button> <button class="btn" data-close-passage>Close</button>`;
    dialog.querySelector("[data-close-passage]").onclick = () => dialog.close();
    dialog.querySelector("[data-open-passage]").onclick = async () => {
      try { await api("/api/files/open", {id:s.id, page:s.page || 0, ...(s.ts ? {mtime:s.ts} : {})}); }
      catch { if (dialog.isConnected) dialog.querySelector("[role=status]").textContent = "This file may have changed since the passage was indexed."; }
    };
    dialog.addEventListener("close", () => dialog.remove(), {once:true});
    document.body.append(dialog); showShellDialog(dialog);
    return;
  }
  if (s.type === "meeting") return showMeeting(s.id, s.offset ?? null);
  if (s.type === "clip") return showClipboard("", s.id);
}
document.addEventListener("keydown", e => {
  if (e.target.matches('.msg [data-src][role="button"]') && ["Enter"," "].includes(e.key)) {
    e.preventDefault(); e.target.click();
  }
});

// ---------------------------------------------------------------- AI clipboard
const CLIP_ACTS = [["summarize", "Summarize"], ["rewrite", "Rewrite"], ["fix", "Fix grammar"], ["translate", "Translate"],
  ["table", "Make a table"], ["explain", "Explain"], ["reply", "Draft reply"]];

window.hideClipboard = () => main.querySelector(".clipboard-workspace")?.dispatchEvent(new Event("clipboard-lock"));

function showClipboard(q = "", focus = null) {
  setNav("clipboard");
  const revision = navRevision, pageSize = 30;
  main.innerHTML = `<section class="clipboard-workspace" aria-labelledby="cltitle">
    <div class="cl-heading"><h1 id="cltitle">Clipboard</h1><details class="cl-manage"><summary>Manage</summary><div class="cl-menu">
      <button data-skip>Ignore next copy</button><button data-clear disabled>Clear unpinned…</button>
      <button data-clear-all disabled>Clear including pins…</button></div></details></div>
    <label class="cl-search">${icon("search")}<input id="clq" type="search" aria-label="Search clipboard"
      placeholder="Search clipboard" autocomplete="off" spellcheck="false"><kbd aria-hidden="true">Ctrl F</kbd></label>
    <div class="cl-capture" hidden><span role="status" data-capture-message></span>
      <button type="button" class="btn sm" data-capture-settings>Clipboard settings</button></div>
    <div class="cl-layout">
      <section class="cl-library" aria-label="Saved clips">
        <div class="cl-bar"><h2 data-list-title>Saved clips</h2><button class="btn sm" data-all hidden>All clips</button></div>
        <div id="clstate" role="status"></div><ul id="cllist" aria-label="Clipboard items"></ul>
        <div class="cl-pager" hidden><button class="btn sm" data-prev>Previous</button><span data-range></span><button class="btn sm" data-next>Next</button></div>
      </section>
      <section class="cl-preview" aria-label="Selected clip preview"><div class="cl-bar"><h2>Preview</h2><span data-kind></span></div>
        <div data-preview></div></section>
    </div>
    <div class="cl-footer"><span><kbd>↑</kbd> <kbd>↓</kbd> Select</span><span><kbd>Enter</kbd> Copy</span>
      <span><kbd>Ctrl 1–9</kbd> Quick copy</span><span role="status" data-notice></span></div>
    <dialog data-confirm aria-labelledby="clconfirm"><h2 id="clconfirm"></h2><p data-warning></p>
      <label data-typed hidden>Type DELETE to confirm<input autocomplete="off" spellcheck="false"></label>
      <div class="cl-buttons"><button class="btn" data-cancel autofocus>Cancel</button><button class="btn danger" data-erase>Clear unpinned</button></div></dialog>
  </section>`;
  const root = main.firstElementChild, find = selector => root.querySelector(selector);
  const query = find("#clq"), list = find("#cllist"), preview = find("[data-preview]"), state = find("#clstate");
  const notice = find("[data-notice]"), confirm = find("[data-confirm]"), clear = find("[data-clear]");
  const events = new AbortController(), opts = {signal: events.signal};
  const mounted = () => root.isConnected && navRevision === revision && !events.signal.aborted;
  let offset = 0, linked = Number.isSafeInteger(focus) && focus > 0 ? focus : null;
  let clearedFilter = false;
  let rows = [], selected = null, offPage = null, shown = null, more = false, locked = false, covered = false;
  let read, detail, write, transform, imageUrl, timer, epoch = 0;
  const visible = () => mounted() && !document.hidden && !covered;
  const current = () => rows.find(r => r.id === selected) || offPage;
  const asRow = r => ({id:r.id, ts:r.ts, text:typeof r.text === "string" ? r.text : "",
    kind:r.kind, app:r.app, pinned:!!r.pinned, pin_key:r.pin_key});
  const post = (body, signal) => ({method:"POST", headers:{"Content-Type":"application/json", "X-MyRecall":"1"},
    body:JSON.stringify(body), signal});
  const path = (row, action) => `/api/clips/${row.id}/${action}`;
  const image = row => row.kind === "image";
  const label = row => ({image:"Image", files:"Files", rich:"Formatted text", text:"Plain text"})[row.kind] || "Text";
  function attachmentLabel(row) {
    if (!image(row)) return row.app || label(row);
    // Saved bitmaps carry a generated size label. Other image descriptions stay in the preview.
    const size = /^Image (?:· )?([1-9]\d{0,4}) × ([1-9]\d{0,4})(?: \(from [1-9]\d{0,4} × [1-9]\d{0,4}\))?$/.exec(row.text);
    return size ? `Image · ${size[1]} × ${size[2]}` : "Image";
  }
  const pinHint = row => row.pinned && /^[a-z]$/i.test(row.pin_key || "") ? " · Picker Alt+Shift+" + row.pin_key.toUpperCase() : "";
  function allowClear(allow) {
    clear.disabled = !allow;
    find("[data-clear-all]").disabled = !allow;
  }
  function setText(node, text) {
    if (node.textContent !== text) node.textContent = text;
  }
  function renderCapture(capture) {
    const panel = find(".cl-capture"), message = find("[data-capture-message]");
    if (!capture || ["history","images","media","paused","listening"].some(k => typeof capture[k] !== "boolean")) {
      panel.hidden = true;
      setText(message, "");
      return;
    }
    let text;
    if (!capture.history) text = "Clipboard history is off. Turn it on in Clipboard settings and apply the change.";
    else if (capture.paused) text = "Capture is paused. Choose Resume history in the navigation menu to save new copies.";
    else if (!capture.listening) text = "The clipboard listener is unavailable. Restart Capy Space, then copy again.";
    else if (typeof capture.reason === "string" && capture.reason.trim()) {
      text = capture.reason.trim();
      if (/skip|privacy|sensitive/i.test(text)) text += " Try copying plain text from an allowed app.";
    } else if (capture.media) {
      text = capture.images ? "Saving text, images, formatting, and file lists." : "Saving text, formatting, and file lists. Image capture is off.";
    } else {
      text = capture.images ? "Saving text and images." : "Saving plain text only.";
    }
    setText(message, text);
    panel.hidden = false;
  }
  query.value = String(q || "");

  function discardPreview() {
    detail?.abort();
    transform?.abort();
    if (imageUrl) URL.revokeObjectURL(imageUrl);
    imageUrl = null;
    shown = null;
    preview.replaceChildren();
    find("[data-kind]").textContent = "";
  }
  function reset() {
    ++epoch;
    clearTimeout(timer);
    read?.abort();
    write?.abort();
    write = null;
    discardPreview();
    rows = []; selected = null; offPage = null; more = false;
    list.replaceChildren(); state.replaceChildren();
    renderCapture(null);
    find(".cl-pager").hidden = true;
    allowClear(false);
    notice.textContent = "";
    if (confirm.open) confirm.close();
    find("[data-typed] input").value = "";
    find(".cl-manage").open = false;
  }
  function conceal() {
    reset();
    if (query.value.trim()) clearedFilter = true;
    query.value = "";
    offset = 0;
    find("[data-all]").hidden = true;
    find("[data-list-title]").textContent = "Saved clips";
    if (locked) {
      state.innerHTML = '<p>Clipboard history is locked. Unlock Capy Space to view your saved clips.</p><button class="btn" data-unlock>Unlock clipboard</button>';
      query.disabled = true;
    }
  }
  function lock() {
    if (locked) return;
    const hadFocus = root.contains(document.activeElement);
    locked = true;
    conceal();
    if (hadFocus && visible()) find("[data-unlock]").focus();
  }
  function checkResponse(response) {
    if (response.status === 423) lock();
    if (!response.ok) throw Error("Clipboard request failed");
  }
  async function loadImage(row, signal) {
    const box = find("[data-image]");
    try {
      const response = await _fetch(path(row, "image"), {signal, cache:"no-store"});
      if (!visible() || signal.aborted) return;
      checkResponse(response);
      if (response.headers.get("Content-Type")?.split(";")[0] !== "image/png") throw Error();
      const blob = await response.blob();
      if (!visible() || signal.aborted) return;
      imageUrl = URL.createObjectURL(blob);
      const img = document.createElement("img");
      img.alt = row.text || "Saved clipboard image";
      img.onerror = () => { if (!signal.aborted) box.textContent = "Image preview unavailable."; };
      img.src = imageUrl;
      box.replaceChildren(img);
    } catch { if (!signal.aborted && visible()) box.textContent = "Image preview unavailable."; }
  }
  function renderPreview() {
    const row = current();
    const kindLabel = row ? label(row) + pinHint(row) + (offPage ? " · Outside this page" : "") : "";
    if (row && shown && row.id === shown.id && row.text === shown.text && row.kind === shown.kind) {
      if (row.ts !== shown.ts) setText(preview.querySelector(".cl-meta time"), when(row.ts));
      if (row.app !== shown.app) setText(preview.querySelector(".cl-meta strong"), row.app || "Unknown app");
      shown = row;
      setText(find("[data-kind]"), kindLabel);
      const pin = find("[data-pin]");
      setText(pin, row.pinned ? "Unpin" : "Pin");
      return;
    }
    discardPreview();
    if (!row) return;
    detail = new AbortController(); shown = row;
    find("[data-kind]").textContent = kindLabel;
    preview.innerHTML = `<div class="cl-meta"><strong>${esc(row.app || "Unknown app")}</strong><time>${esc(when(row.ts))}</time></div>
      ${image(row) ? '<div data-image>Loading image…</div>' : '<pre class="cliptext" tabindex="0" aria-label="Clip content"></pre>'}
      <div class="cl-buttons"><button class="btn go" data-primary>${({text:"Copy text", rich:"Copy with formatting", files:"Copy files", image:"Copy image"})[row.kind] || "Copy clip"}</button>
        ${row.kind !== "text" ? `<button class="btn" data-plain>${({rich:"Copy as plain text", files:"Copy full paths as text", image:"Copy description as text"})[row.kind] || "Copy as plain text"}</button>` : ""}
        <button class="btn" data-use-capy>Use in Capy</button>
        <button class="btn" aria-keyshortcuts="Alt+P" title="Pin or unpin (Alt+P)" data-pin>${row.pinned ? "Unpin" : "Pin"}</button><button class="btn" aria-keyshortcuts="Alt+Delete" title="Delete this clip (Alt+Delete)" data-del>Delete</button></div>
      ${row.kind === "text" && row.text ? `<details class="cl-actions"><summary>AI actions</summary><div class="cl-action-body">
        ${CLIP_ACTS.map(([a,l]) => `<button class="btn sm" data-act="${a}">${l}</button>`).join("")}
        <label>Translate to <select id="cllang">${["English","Spanish","French","German","Italian","Portuguese","Japanese","Chinese","Korean"].map(l => `<option>${l}</option>`).join("")}</select></label>
        </div></details><div class="clipout" aria-label="Action result"></div>` : ""}`;
    if (image(row)) loadImage(row, detail.signal);
    else find(".cliptext").textContent = row.text;
  }
  function markSelection() {
    for (const button of list.querySelectorAll("[data-select]")) {
      button.setAttribute("aria-pressed", String(+button.closest("li").dataset.clip === selected));
    }
    renderPreview();
  }
  function renderList() {
    const focused = list.contains(document.activeElement) ? document.activeElement : null;
    const existing = new Map([...list.children].map(node => [node.dataset.clip || node.dataset.group, node]));
    let cursor = list.firstElementChild, group;
    function place(key, create) {
      const node = existing.get(key) || create();
      existing.delete(key);
      if (node !== cursor) {
        if (node.parentNode === list && list.moveBefore) list.moveBefore(node, cursor);
        else list.insertBefore(node, cursor);
      }
      cursor = node.nextElementSibling;
      return node;
    }
    for (const [i, row] of rows.entries()) {
      const section = row.pinned ? "Pinned" : "History";
      if (group !== section) {
        group = section;
        const key = "heading-" + row.id;
        const heading = place(key, () => {
          const node = document.createElement("li");
          node.className = "cl-group"; node.dataset.group = key;
          return node;
        });
        setText(heading, section);
      }
      const li = place(String(row.id), () => {
        const node = document.createElement("li");
        node.className = "cl-row"; node.dataset.clip = row.id;
        node.innerHTML = '<button data-select><span class="cl-mark"></span><span class="cl-summary"><strong></strong><small></small></span>' +
          '<kbd aria-hidden="true"></kbd></button><button class="cl-copy" data-copy>Copy</button>';
        return node;
      });
      if (li.dataset.clipKind !== row.kind) {
        li.querySelector(".cl-mark").innerHTML = icon(image(row) ? "create" : "clipboard");
        li.dataset.clipKind = row.kind;
      }
      const sample = row.text.replace(/\s+/g, " ").trim().slice(0, 120);
      setText(li.querySelector("strong"), sample || label(row));
      setText(li.querySelector("small"), (row.pinned ? "Pinned · " : "") + (row.app || "Unknown app") + " · " + when(row.ts));
      li.querySelector("[data-select]").setAttribute("aria-pressed", String(row.id === selected));
      li.querySelector("[data-copy]").setAttribute("aria-label", "Copy " + (image(row) ? "image" : sample.slice(0,45) || "clip"));
      const key = li.querySelector("kbd");
      key.hidden = i >= 9;
      if (!key.hidden) { setText(key, String(i+1)); key.title = "Ctrl+" + (i+1); }
    }
    for (const node of existing.values()) node.remove();
    if (focused && !root.contains(document.activeElement)) {
      (focused.isConnected ? focused : query).focus({preventScroll:true});
    }
  }
  function select(row) {
    if (!row || selected === row.id) return;
    selected = row.id; offPage = null;
    notice.textContent = "";
    markSelection();
  }
  async function load() {
    clearTimeout(timer);
    if (!visible() || locked) return;
    read?.abort();
    const request = read = new AbortController();
    const params = new URLSearchParams({q:query.value.trim(), limit:pageSize, offset});
    if (linked) params.set("id", linked);
    let nextPoll = 3500;
    try {
      const response = await _fetch("/api/clips/manager?" + params, {signal:request.signal, cache:"no-store"});
      if (!visible() || request.signal.aborted) return;
      checkResponse(response);
      const data = await response.json();
      if (!visible() || request.signal.aborted) return;
      // A legacy citation can resolve to one canonical ID after deduplication.
      if (!Array.isArray(data.items) || typeof data.more !== "boolean" ||
          (linked && (data.items.length > 1 || data.more)) ||
          data.items.some(r => !Number.isSafeInteger(r?.id) || r.id <= 0)) throw Error();
      if (!data.items.length && offset) { offset = Math.max(0, offset - pageSize); return load(); }
      renderCapture(data.capture);
      const next = data.items.map(asRow), previousId = selected;
      let retained = null;
      // A new arrival can push the selected clip past the page boundary. Verify it still exists
      // before keeping its preview. Removing the clip or losing the grant also removes its preview.
      if (previousId && !linked && (data.more || offset) && !next.some(row => row.id === previousId)) {
        const response = await _fetch("/api/clips/manager?id=" + previousId, {signal:request.signal, cache:"no-store"});
        if (!visible() || request.signal.aborted) return;
        checkResponse(response);
        const item = (await response.json()).items?.[0];
        if (!visible() || request.signal.aborted) return;
        if (selected === previousId && item?.id === previousId) retained = asRow(item);
      }
      const changed = JSON.stringify(rows) !== JSON.stringify(next);
      const previewChanged = JSON.stringify(offPage) !== JSON.stringify(retained);
      rows = next; more = data.more; offPage = retained;
      if (!current()) selected = rows[0]?.id ?? null;
      if (changed || previewChanged) {
        const previewHadFocus = preview.contains(document.activeElement);
        if (changed || selected !== previousId) renderList();
        renderPreview();
        if (previewHadFocus && document.activeElement === document.body) {
          (list.querySelector('[aria-pressed="true"]') || query).focus({preventScroll:true});
        }
      }
      setText(state, rows.length ? "" : linked ? "This saved clip is no longer available." :
        query.value.trim() ? "No matching clips." : "Your clipboard history is empty.");
      allowClear(!!rows.length || !!query.value || !!linked);
      find("[data-all]").hidden = !linked;
      setText(find("[data-list-title]"), linked ? "Linked clip" : query.value.trim() ? "Search results" : "Saved clips");
      find(".cl-pager").hidden = !offset && !more;
      find("[data-prev]").disabled = !offset;
      find("[data-next]").disabled = !more;
      setText(find("[data-range]"), rows.length ? `${offset+1}–${offset+rows.length}` : "");
    } catch {
      if (!visible() || request.signal.aborted || locked) return;
      if (!find("[data-retry]")) {
        reset();
        state.innerHTML = '<p>Couldn’t load the clipboard.</p><button class="btn" data-retry>Try again</button>';
      }
      nextPoll = 7000;
    }
    if (visible() && !locked) timer = setTimeout(load, nextPoll);
  }
  function startPage(delay = 0) {
    reset();
    if (clearedFilter) {
      state.textContent = "Search again or choose All clips.";
      find("[data-all]").hidden = false;
      return;
    }
    state.textContent = "Loading clips…";
    if (delay) timer = setTimeout(load, delay); else load();
  }
  async function change(row, action, body, success) {
    if (write || !visible() || locked) return;
    const request = write = new AbortController();
    try {
      const response = await _fetch(row ? path(row, action) : "/api/clips/" + action, post(body, request.signal));
      if (!visible() || request.signal.aborted) return;
      checkResponse(response);
      const result = await response.json();
      if (!visible() || request.signal.aborted) return;
      if (result.error || result.ok === false) throw Error();
      if (["pin", "delete", "clear"].includes(action)) await load();
      if (visible() && !request.signal.aborted) notice.textContent = success;
    } catch { if (visible() && !request.signal.aborted) notice.textContent = "Couldn’t complete that action. Try again."; }
    finally { if (write === request) write = null; }
  }
  function copy(row, plain = false) {
    if (!row) return;
    const format = plain ? ({files:"Full file paths as plain text", image:"Image description as plain text"})[row.kind] || "Plain text" : label(row);
    change(row, "copy", {plain}, format + " from " + (row.app || "unknown app") + " copied to the Windows clipboard.");
  }
  async function runAction(row, action) {
    transform?.abort();
    const request = transform = new AbortController(), out = find(".clipout");
    const result = document.createElement("pre");
    result.textContent = "Working…"; out.replaceChildren(result);
    try {
      const response = await _fetch(path(row, "action"), post({action, lang:find("#cllang").value}, request.signal));
      if (!visible() || request.signal.aborted) return;
      checkResponse(response);
      const answer = await readToolAnswer(response, text => { if (visible() && !request.signal.aborted) result.textContent = text; });
      if (!visible() || request.signal.aborted) return;
      const button = document.createElement("button");
      button.className = "btn sm go"; button.textContent = "Copy result"; out.append(button);
      button.onclick = () => {
        if (!request.signal.aborted && current()?.id === row.id) {
          return change(row, "copy-result", {text:answer.trim()}, "Transformed text copied to the Windows clipboard.");
        }
      };
    } catch { if (visible() && !request.signal.aborted) out.textContent = "Couldn’t finish this action. Try again."; }
  }

  root.addEventListener("click", async event => {
    const button = event.target.closest("button");
    if (!button || !visible()) return;
    const d = button.dataset;
    if ("unlock" in d) {
      const at = epoch;
      try { await requireUnlock(); } catch { return; }
      if (visible() && at === epoch) { locked = false; query.disabled = false; query.focus(); startPage(); }
      return;
    }
    if (locked) return;
    if ("captureSettings" in d) {
      const ready = showPrefs(), prefs = main.querySelector("#preferences");
      await ready;
      if (prefs?.isConnected) {
        prefs.querySelector('[data-section="prefs-features"]')?.click();
        prefs.querySelector("#pref-clipboard_history")?.focus();
      }
      return;
    }
    if ("retry" in d) return startPage();
    if ("all" in d || "next" in d || "prev" in d) {
      offset = "all" in d ? 0 : Math.max(0, offset + ("next" in d ? pageSize : -pageSize));
      linked = null; clearedFilter = false; query.focus(); return startPage();
    }
    if ("skip" in d) {
      find(".cl-manage").open = false;
      find(".cl-manage summary").focus();
      return change(null, "skip-next", {}, "The next copy will be skipped.");
    }
    if ("clear" in d || "clearAll" in d) {
      const all = "clearAll" in d;
      find(".cl-manage").open = false;
      find("#clconfirm").textContent = all ? "Delete all clips, including pins?" : "Clear unpinned clips?";
      find("[data-warning]").textContent = all ? "Every saved clip and pin will be permanently deleted." :
        "This permanently deletes all unpinned clips, including clips outside this search. Pinned clips stay in history.";
      find("[data-typed]").hidden = !all;
      find("[data-typed] input").value = "";
      find("[data-erase]").disabled = all;
      find("[data-erase]").textContent = all ? "Delete all clips" : "Clear unpinned";
      if (!confirm.open) showShellDialog(confirm);
      return;
    }
    if ("cancel" in d || "erase" in d) {
      const all = !find("[data-typed]").hidden;
      if ("erase" in d && all && find("[data-typed] input").value !== "DELETE") return;
      confirm.close();
      find(".cl-manage summary").focus();
      if ("erase" in d) change(null, "clear", all ? {confirm:"DELETE"} : {confirm:"DELETE", keep_pinned:true},
        all ? "All clips cleared." : "Unpinned clips cleared.");
      return;
    }
    const li = button.closest("[data-clip]");
    const row = li ? rows.find(r => r.id === +li.dataset.clip) : current();
    if (!row) return;
    if ("useCapy" in d) return window.useInCapy({kind:"clip", id:row.id, label:attachmentLabel(row)});
    if ("select" in d) select(row);
    if ("copy" in d || "primary" in d || "plain" in d) copy(row, "plain" in d);
    if ("pin" in d) change(row, "pin", {pinned:!row.pinned}, row.pinned ? "Clip unpinned." : "Clip pinned.");
    if ("del" in d) change(row, "delete", {}, "Clip deleted.");
    if (CLIP_ACTS.some(([key]) => key === d.act)) runAction(row, d.act);
  });
  find("[data-typed] input").oninput = e => { find("[data-erase]").disabled = e.target.value !== "DELETE"; };
  confirm.addEventListener("cancel", () => { requestAnimationFrame(() => { if (visible() && !locked) find(".cl-manage summary").focus(); }); });
  query.oninput = () => { offset = 0; linked = null; clearedFilter = false; startPage(180); };
  root.addEventListener("keydown", e => {
    if (!visible() || locked || e.defaultPrevented || e.isComposing || e.metaKey || confirm.open || document.querySelector("dialog:modal")) return;
    const menu = e.target.closest("details");
    if (menu && e.key === "Escape" && menu.open) { e.preventDefault(); e.stopPropagation(); menu.open = false; menu.querySelector("summary").focus(); return; }
    if (menu || e.target.closest("select")) return;
    if (e.altKey) {
      if (!e.ctrlKey && !e.shiftKey && current() && ["p","delete"].includes(e.key.toLowerCase())) {
        e.preventDefault();
        if (!e.repeat) find(e.key.toLowerCase() === "p" ? "[data-pin]" : "[data-del]").click();
      }
      return;
    }
    const index = rows.findIndex(r => r.id === selected);
    const onRow = e.target.matches("[data-select]");
    const atList = e.target === query || onRow;
    if (e.ctrlKey && e.key.toLowerCase() === "f") { e.preventDefault(); query.focus(); query.select(); }
    else if (e.ctrlKey && !e.shiftKey && /^[1-9]$/.test(e.key)) {
      e.preventDefault(); if (!e.repeat) copy(rows[+e.key-1]);
    } else if (atList && !e.ctrlKey && ["ArrowDown","ArrowUp"].includes(e.key) && rows.length) {
      e.preventDefault();
      const row = rows[Math.min(rows.length-1, Math.max(0,index+(e.key === "ArrowDown" ? 1 : -1)))];
      select(row);
      const target = list.querySelector(`[data-clip="${row.id}"] [data-select]`);
      target.focus({preventScroll:true}); target.scrollIntoView({block:"nearest"});
    } else if (atList && !e.ctrlKey && e.key === "Enter") {
      e.preventDefault(); if (!e.repeat) copy(onRow ? rows.find(r => r.id === +e.target.closest("li").dataset.clip) : current(), e.shiftKey);
    } else if (onRow && !e.ctrlKey && e.key === "Delete") {
      e.preventDefault(); if (!e.repeat) change(current(), "delete", {}, "Clip deleted.");
    }
  });
  list.onfocusin = e => { if (e.target.matches("[data-select]")) select(rows.find(r => r.id === +e.target.closest("li").dataset.clip)); };
  root.addEventListener("clipboard-lock", lock);
  function visibility() {
    if (!mounted()) return;
    if (!visible()) conceal(); else if (!locked) startPage();
  }
  document.addEventListener("visibilitychange", visibility, opts);
  document.addEventListener("pointerdown", e => {
    const menu = find(".cl-manage");
    if (menu.open && !menu.contains(e.target)) menu.open = false;
  }, opts);
  function handoff(event) {
    if (!["hide","show"].includes(event.data?.type)) return;
    covered = event.data.type === "hide"; visibility();
  }
  const bridge = window.chrome?.webview;
  bridge?.addEventListener("message", handoff);
  const lifecycle = new MutationObserver(() => { if (!mounted()) dispose(); });
  function dispose() {
    reset(); events.abort(); lifecycle.disconnect();
    bridge?.removeEventListener?.("message", handoff);
  }
  lifecycle.observe(main, {childList:true});
  window.addEventListener("pagehide", () => conceal(), opts);
  window.addEventListener("pageshow", event => { if (event.persisted) visibility(); }, opts);
  query.focus({preventScroll:true});
  startPage();
}

// ---------------------------------------------------------------- live voice conversation
const TALK_STATE = { listening: "Listening…", thinking: "Thinking…", speaking: "Speaking (just talk to interrupt)", off: "Conversation ended" };
async function showTalk(alreadyStarted = false) {
  setNav("talk");
  main.innerHTML = `<div class="hub talk"><div class="orb" id="orb"><div class="orbcore" id="tcapy">${capy(92, "listening", false)}</div></div>
    <h1 id="tstate" style="font-size:22px;text-align:center;margin:6px 0 2px">Starting…</h1>
    <p class="muted" style="text-align:center">Talk naturally. Say “stop” or “goodbye” to end · ask about your files, history or meetings · “think hard” uses deep think · settings change only after you say yes</p>
    <div id="tturns" class="tturns"></div>
    <div class="row" style="justify-content:center;margin-top:14px"><button class="btn danger" id="tend">End conversation</button><button class="btn" id="tback">Back to chat</button></div></div>`;
  const orb = $("#orb"), end = $("#tend"), back = $("#tback"), label = $("#tstate");
  let active = true;
  const stop = async leave => {
    end.disabled = back.disabled = true;
    try {
      if (active) await api("/api/convo/stop", {});
      if (!orb.isConnected) return;
      active = false;
      if (leave) return showHome();
      end.textContent = "Start again";
      label.textContent = TALK_STATE.off;
    } catch { label.textContent = "Couldn’t stop the conversation. Try again."; }
    finally { end.disabled = back.disabled = false; }
  };
  end.onclick = () => active ? stop(false) : showTalk();
  back.onclick = () => stop(true);
  if (!alreadyStarted) {
    end.disabled = back.disabled = true;
    try { await api("/api/convo/start", {}); }
    catch {
      active = false; end.textContent = "Try again"; label.textContent = "Couldn’t start the conversation.";
      return;
    } finally { end.disabled = back.disabled = false; }
  }
  const tick = async () => {
    if (!orb.isConnected || !active) return;
    let s; try { s = await api("/api/convo/status"); } catch {
      if (orb.isConnected && active) setTimeout(tick, 1000);
      return;
    }
    if (!orb.isConnected || !active) return;
    orb.className = "orb " + s.state; orb.style.setProperty("--lv", s.level);
    const cp = $("#tcapy .capy"); if (cp) cp.className = "capy " + ({ listening: "listening", thinking: "thinking", speaking: "speaking" }[s.state] || "still");
    $("#tstate").textContent = s.pending ? "Waiting for your yes or no…" : TALK_STATE[s.state] || s.state;
    $("#tturns").innerHTML = s.turns.filter((t) => t.text).map((t) => `<div class="msg ${t.who === "you" ? "me" : "ai"}">${esc(t.text)}</div>`).join("") +
      (s.partial ? `<div class="msg me" style="opacity:.6">${esc(s.partial)}…</div>` : "");
    $("#tturns").lastElementChild?.scrollIntoView({ block: "nearest" });
    if (!s.active) { active = false; end.textContent = "Start again"; return; }
    setTimeout(tick, 300);
  };
  tick();
}

// ---------------------------------------------------------------- "Do it for me" agent
const STEP_ICON = { list_windows: "screen", read_window: "screen", focus_window: "screen", open_app: "home", click: "clicktodo",
  type_text: "edit", press_keys: "settings", open_url: "home", search_files: "files", list_folder: "files", read_file: "files",
  rename_file: "files", move_file: "files", search_history: "timeline", ask_user: "chat", done: "whatsnew" };
async function showAgent(task = "") {
  setNav("agent");
  main.innerHTML = `<div class="hub"><h1 style="font-size:24px;margin:10px 0 4px">Do it for me</h1>
    <p class="muted">Describe a task. Capy Space works your apps through Windows UI Automation. Looking around happens on its own; anything that
      changes something (opening, clicking, typing, renaming) waits for your <b>Approve</b>. It never types passwords or card numbers, never presses Esc,
      and stops after 30 steps.</p>
    <form class="ask" id="agform" style="margin-top:14px"><textarea id="agq" rows="2" placeholder="e.g. Open Notepad and write a shopping list: eggs, milk, bread · Rename my newest screenshots by what's in them">${esc(task)}</textarea>
      <div class="askbar"><label class="muted" title="Inkling 2 Mini plans each step: smarter, but about a minute per step"><input type="checkbox" id="agcareful"> Careful mode (deep think, slower)</label><span class="row">
      <button class="btn danger" type="button" id="agstop" hidden>Stop</button><button class="btn go" type="submit">Start</button></span></div></form>
    <div id="agsteps" class="docs" style="margin-top:14px"></div></div>`;
  const pane = $("#agsteps"), view = navRevision;
  const onPage = () => navRevision === view && $("#agsteps") === pane;
  const fastDelays = [0, 40, 120];
  let revision = 0, timer, posting, signature, displayedRun, displayedDecision, sentDecision;
  $("#agform").addEventListener("submit", (e) => {
    e.preventDefault();
    const t = $("#agq").value.trim();
    if (t) return act("start", { task: t, careful: $("#agcareful").checked });
  });
  $("#agq").addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); $("#agform").requestSubmit(); } });
  $("#agstop").addEventListener("click", () => act("stop", { run_id: displayedRun }));
  const render = (s) => {
    const live = ["thinking", "waiting", "acting"].includes(s.state);
    displayedRun = s.run_id;
    displayedDecision = s.pending?.id;
    $("#agstop").hidden = !live;
    const steps = (s.steps || []).map((st) => `<div class="doc"><div class="icon">${icon(STEP_ICON[st.tool] || "settings")}</div><div class="body">
      <div class="name">${esc(st.thought || st.tool)}</div><div class="where">${esc(st.tool)} ${esc(JSON.stringify(Object.fromEntries(Object.entries(st.args || {}).filter(([k]) => !k.startsWith("_")))).slice(0, 140))}</div>
      ${st.result ? `<div class="snip" style="white-space:pre-wrap;max-height:90px;overflow:auto">${esc(st.result.slice(0, 500))}</div>` : ""}</div>
      <span class="chip ${st.status === "failed" || st.status === "blocked" ? "err" : st.status === "skipped" ? "busy" : ""}">${esc(st.status || "…")}</span></div>`).join("");
    const p = s.pending;
    const card = !p ? "" : p.kind === "question"
      ? `<div class="mrec on"><b>${esc(p.question)}</b><div class="row" style="margin-top:8px"><input id="agans" class="hkrec" style="flex:1;width:auto"><button class="btn go" id="agsend">Answer</button><button class="btn" id="agno">Stop</button></div></div>`
      : `<div class="mrec on"><div class="muted" style="font-size:12px">Step ${s.steps.length} · ${esc(p.thought || "")}</div><b style="font-size:16px">${esc(p.describe)}</b>
         <div class="row" style="margin-top:10px"><button class="btn go" id="agyes">Approve</button><button class="btn" id="agskip">Skip</button><button class="btn danger" id="agno">Stop task</button></div></div>`;
    const tail = live && !p ? `<div class="muted"><span class="spinner"></span>${s.state === "acting" ? "Doing it…" : "Thinking about the next step…"}</div>`
      : s.outcome ? `<div class="manswer" role="status">${s.outcome === "verified" ? "✓ " : ""}${esc(s.summary)}</div>`
      : !live && s.state !== "idle" ? `<div class="muted" role="status">${esc(s.steps.at(-1)?.result || s.state)}</div>` : "";
    pane.innerHTML = steps + card + tail;
    const decide = (approve, answer) => act("decide", { approve, answer, run_id: s.run_id, decision_id: p.id });
    $("#agyes")?.addEventListener("click", () => decide(true));
    $("#agskip")?.addEventListener("click", () => decide(false));
    $("#agno")?.addEventListener("click", () => act("stop", { run_id: s.run_id }));
    const answer = $("#agans");
    $("#agsend")?.addEventListener("click", () => decide(true, answer.value));
    $("#agans")?.focus();
  };

  function present(s, version, attempt) {
    if (!onPage() || version !== revision) return;
    const sig = JSON.stringify([s.run_id, s.state, s.outcome, s.summary, s.steps.at(-1), s.pending]);
    if (sig !== signature) { signature = sig; render(s); }
    if (!["thinking", "waiting", "acting"].includes(s.state)) return;
    // A decision may still be pending in the snapshot returned by its own POST.
    const settling = s.state !== "waiting" || (sentDecision && s.pending?.id === sentDecision);
    const quick = settling && attempt < fastDelays.length;
    timer = setTimeout(() => poll(version, quick ? attempt + 1 : undefined), quick ? fastDelays[attempt] : 700);
  }

  async function poll(version, attempt = fastDelays.length) {
    if (version === revision && onPage()) present(await api("/api/agent/status"), version, attempt);
  }

  async function act(action, body) {
    if (!onPage() || (posting && !(posting === "decide" && action === "stop"))) return;
    if (action !== "start" && (!body.run_id || body.run_id !== displayedRun)) return;
    if (action === "decide" && (!body.decision_id || body.decision_id !== displayedDecision ||
        body.decision_id === sentDecision)) return;
    const version = ++revision;
    clearTimeout(timer);
    posting = action;
    if (action === "decide") sentDecision = body.decision_id;
    try {
      const s = await api("/api/agent/" + action, body);
      if (action === "start" || s.run_id === body.run_id) present(s, version, 0);
      else await poll(version);
    } catch (error) {
      // Reconcile a lost reply or rejected decision without replaying the mutation.
      if (version !== revision || !onPage()) return;
      sentDecision = undefined;
      await poll(version);
      throw error;
    } finally { if (version === revision) posting = undefined; }
  }
  await poll(revision);
}

// ---------------------------------------------------------------- onboarding tour + what's new
const CHANGELOG = [
  ["Phase 6", ["“Do it for me” agent: works your apps step by step, every change approved by you", "Use it by voice: “do it for me…”"]],
  ["Phase 5", ["Natural on-device voice (Kokoro) for spoken answers", "Live two-way voice conversation you can interrupt, with agent mode", "“Hey Capy” wake word", "Deep think with Inkling 2 Mini for hard questions"]],
  ["Phase 4", ["Ask my life: one answer from screen history, files, meetings and clipboard", "Search saved clipboard items, pin favorites, and copy them again", "Rewind: scrub through your day like a video", "This tour and What's new"]],
  ["Phase 3", ["Mini ask bar over any app (Ctrl+Alt+A)", "Right-click any file: Summarize / Ask / Find similar", "myrecall: links for Win+R and Command Palette"]],
  ["Phase 2", ["Encrypted backup & restore", "Weekly self-check and newer-model check"]],
  ["Phase 1", ["Windows Hello lock", "Skips private browsing and chosen websites", "Blanks out passwords and card numbers", "One Files page", "Do not disturb", "Light theme"]],
];
const TOUR = [
  ["home", "Welcome to Capy Space", "Hi, I'm Capy - your calm, private helper, running on this PC's NPU. Your history, files and meetings never leave your device. Press the Copilot key or say “Hey Capy” anytime.", null],
  ["chat", "Ask anything", "Type a question or use the microphone to dictate. Capy Space picks the right tool: chat, your files, your screen history, settings or images.", () => showHome()],
  ["recall", "Ask my life", "“When did we discuss the budget?” One answer from everything you've seen, saved, copied or discussed, with sources.", () => openTile("recall")],
  ["rewind", "Rewind", "Use the scrubber at the bottom of History to revisit a snapshot.", () => openTile("timeline")],
  ["meetings", "Meeting notes", "When a call starts, Capy Space offers to take notes, then writes the summary and action items itself.", () => showMeetings()],
  ["clipboard", "Clipboard", "Search your saved clips. Use the arrow keys to select one, then press Enter to copy it again.", () => showClipboard()],
  ["prefs", "Your privacy", "Windows Hello lock, skipped private windows, blanked-out secrets, encrypted backups. All in Preferences & privacy.", () => showPrefs()],
];
function startTour(i = 0) {
  document.querySelector(".tour")?.remove();
  if (i >= TOUR.length) { localStorage.mrOnboarded = "1"; return; }
  const [ic, title, text, go] = TOUR[i];
  const el = document.createElement("div"); el.className = "tour";
  el.innerHTML = `<div class="tourcard"><div class="lockic">${icon(ICON_PATHS[ic] ? ic : "home")}</div><div class="muted" style="font-size:12px">${i + 1} of ${TOUR.length}</div>
    <h2>${esc(title)}</h2><p>${esc(text)}</p><div class="row" style="justify-content:center">
    ${go ? `<button class="btn" id="ttry">Show me</button>` : ""}<button class="btn go" id="tnext">${i === TOUR.length - 1 ? "Done" : "Next"}</button>
    <button class="btn" id="tskip">Skip tour</button></div></div>`;
  document.body.appendChild(el);
  el.querySelector("#tnext").addEventListener("click", () => startTour(i + 1));
  el.querySelector("#tskip").addEventListener("click", () => { el.remove(); localStorage.mrOnboarded = "1"; });
  el.querySelector("#ttry")?.addEventListener("click", () => { el.remove(); localStorage.mrOnboarded = "1"; go(); });
}
function showWhatsNew() {
  setNav("whatsnew"); localStorage.mrSeen = CHANGELOG[0][0]; $("#wnBtn")?.classList.remove("dot-new");
  main.innerHTML = `<div class="hub"><h1 style="font-size:24px;margin:10px 0 14px">What's new</h1>${CHANGELOG.map(([v, items]) =>
    `<div class="pref" style="display:block;margin-bottom:10px"><b>${esc(v)}</b><ul style="margin:6px 0 0;padding-left:18px;line-height:1.7">${items.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>`).join("")}
    <button class="btn go" id="wntour">Take the tour again</button></div>`;
  $("#wntour").addEventListener("click", () => startTour(0));
}
function showReport() {
  const page = document.querySelector(".nav [data-nav].on")?.dataset.nav || "home";
  const el = document.createElement("div"); el.className = "tour";
  el.innerHTML = `<div class="tourcard" style="text-align:left"><h2>Report a problem</h2>
    <p>What happened, and what did you expect? It's saved on this PC with Capy Space's recent logs (no screenshots, nothing is sent).
      Then ask Claude to “check my Capy Space reports”.</p>
    <textarea id="rptext" class="hkrec" rows="5" style="width:100%" placeholder="e.g. Hey Capy didn't react the second time · the agent clicked the wrong button in Outlook"></textarea>
    <div class="row" style="justify-content:flex-end;margin-top:12px"><button class="btn" id="rpcancel">Cancel</button><button class="btn go" id="rpsave">Save report</button></div>
    <div class="muted" id="rpmsg" role="status" style="margin-top:8px"></div></div>`;
  document.body.appendChild(el);
  el.querySelector("#rptext").focus();
  el.querySelector("#rpcancel").addEventListener("click", () => el.remove());
  el.querySelector("#rpsave").addEventListener("click", async () => {
    const input = el.querySelector("#rptext"), save = el.querySelector("#rpsave"), feedback = el.querySelector("#rpmsg");
    const t = input.value.trim(); if (!t) { input.focus(); return; }
    save.disabled = true;
    try {
      const r = await api("/api/report", {text:t, page});
      feedback.textContent = "Saved: " + r.saved.split("\\").pop();
      setTimeout(() => el.remove(), 1500);
    } catch { save.disabled = false; feedback.textContent = "Couldn’t save this report. Try again."; }
  });
}
$("#rpBtn")?.addEventListener("click", showReport);
if ($("#wnBtn")) {
  $("#wnBtn").addEventListener("click", showWhatsNew);
  if (localStorage.mrSeen !== CHANGELOG[0][0]) $("#wnBtn").classList.add("dot-new");
}
// The tour is available in Tools → Help and shortcuts.
