"use strict";
// Saved history, clipboard, meetings, voice, and help views.
const TYPE_ICON = { screen: "timeline", file: "files", meeting: "meetings", clip: "clipboard" };
const TYPE_NAME = { screen: T("On screen"), file: "File", meeting: "Meeting", clip: "Copied" };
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
  // The cited sources become source cards under the answer (sourceCards in hub-conversation.js).
  msg.evidence = src.map((s, i) => ({...s, n: i + 1})).filter(s => used.has(s.n));
  msg.content = text; msg.spoken = text.replace(/\[\d+\]/g, "");
  msg.html = cite(text.trim()) + window.capyAssist.evidence(text, src);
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
    dialog.setAttribute("aria-label", T("Cited file passage"));
    dialog.innerHTML = `<h2>${esc(s.label || T("Cited passage"))}</h2>
      <p class="muted">${s.page ? `Page ${s.page} · ` : ""}${s.ts ? `Indexed file modified ${esc(fmtFull(s.ts))}` : T("Indexed passage")}</p>
      <blockquote style="white-space:pre-wrap;overflow-wrap:anywhere;max-width:65ch">${esc(s.text)}</blockquote>
      <p role="status"></p><button class="btn" data-open-passage>${TH("Open file")}</button> <button class="btn" data-close-passage>${TH("Close")}</button>`;
    dialog.querySelector("[data-close-passage]").onclick = () => dialog.close();
    dialog.querySelector("[data-open-passage]").onclick = async () => {
      try { await api("/api/files/open", {id:s.id, page:s.page || 0, ...(s.ts ? {mtime:s.ts} : {})}); }
      catch { if (dialog.isConnected) dialog.querySelector("[role=status]").textContent = T("This file may have changed since the passage was indexed."); }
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
const CLIP_ACTS = [["summarize", "Summarize"], ["rewrite", "Rewrite"], ["fix", T("Fix grammar")], ["translate", "Translate"],
  ["table", T("Make a table")], ["explain", "Explain"], ["reply", T("Draft reply")]];

// ⌘F on a Mac, where the clipboard's other shortcuts keep Control (⌘1–5 open pages).
const macFind = e => commandOnMac && e.metaKey && !e.ctrlKey && !e.altKey && !e.shiftKey && e.key.toLowerCase() === "f";
window.hideClipboard = () => main.querySelector(".clipboard-workspace")?.dispatchEvent(new Event("clipboard-lock"));

function showClipboard(q = "", focus = null) {
  setNav("clipboard");
  const revision = navRevision, pageSize = 30;
  main.innerHTML = `<section class="clipboard-workspace" aria-labelledby="cltitle">
    <div class="cl-heading"><h1 id="cltitle">${TH("Clipboard")}</h1><details class="cl-manage"><summary>${TH("Manage")}</summary><div class="cl-menu">
      <button data-skip>${TH("Ignore next copy")}</button><button data-clear disabled>${TH("Clear unpinned…")}</button>
      <button data-clear-all disabled>${TH("Clear including pins…")}</button></div></details></div>
    <label class="cl-search">${icon("search")}<input id="clq" type="search" aria-label="${TH("Search clipboard")}"
      placeholder="${TH("Search clipboard")}" autocomplete="off" spellcheck="false"><kbd aria-hidden="true">${commandOnMac ? "⌘F" : "Ctrl F"}</kbd></label>
    <div class="cl-capture" hidden><span role="status" data-capture-message></span>
      <button type="button" class="btn sm go" data-capture-on hidden></button>
      <button type="button" class="btn sm" data-capture-settings>${TH("Clipboard settings")}</button></div>
    <div class="cl-capture cl-suggest" hidden><span role="status"></span>
      <button type="button" class="btn sm" data-suggest-yes>${TH("Make a snippet")}</button><button type="button" class="btn sm" data-suggest-no>${TH("Not now")}</button></div>
    <div class="cl-layout">
      <section class="cl-library" aria-label="${TH("Saved clips")}">
        <div class="cl-bar"><h2 data-list-title>${TH("Saved clips")}</h2><button class="btn sm" data-all hidden>${TH("All clips")}</button></div>
        <div id="clstate" role="status"></div><ul id="cllist" aria-label="${TH("Clipboard items")}"></ul>
        <div class="cl-pager" hidden><button class="btn sm" data-prev>${TH("Previous")}</button><span data-range></span><button class="btn sm" data-next>${TH("Next")}</button></div>
      </section>
      <section class="cl-preview" aria-label="${TH("Selected clip preview")}"><div class="cl-bar"><h2>${TH("Preview")}</h2><span data-kind></span></div>
        <div data-preview></div></section>
    </div>
    <div class="cl-footer"><span><kbd>↑</kbd> <kbd>↓</kbd> ${TH("Select")}</span><span><kbd>${TH("Enter")}</kbd> ${TH("Copy")}</span>
      <span><kbd>${commandOnMac ? "⌃1–9" : "Ctrl 1–9"}</kbd> ${TH("Quick copy")}</span><span role="status" data-notice></span></div>
    <dialog data-confirm aria-labelledby="clconfirm"><h2 id="clconfirm"></h2><p data-warning></p>
      <label data-typed hidden>${TH("Type DELETE to confirm")}<input autocomplete="off" spellcheck="false"></label>
      <div class="cl-buttons"><button class="btn" data-cancel autofocus>${TH("Cancel")}</button><button class="btn danger" data-erase>${TH("Clear unpinned")}</button></div></dialog>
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
    kind:r.kind, app:r.app, imageText:r.image_text || "", pinned:!!r.pinned, pin_key:r.pin_key});
  const post = (body, signal) => ({method:"POST", headers:{"Content-Type":"application/json", "X-MyRecall":"1"},
    body:JSON.stringify(body), signal});
  const path = (row, action) => `/api/clips/${row.id}/${action}`;
  const image = row => row.kind === "image";
  const label = row => ({image:"Image", files:"Files", rich:T("Formatted text"), text:T("Plain text")})[row.kind] || "Text";
  function attachmentLabel(row) {
    if (!image(row)) return row.app || label(row);
    // Saved bitmaps carry a generated size label. Other image descriptions stay in the preview.
    const size = /^Image (?:· )?([1-9]\d{0,4}) × ([1-9]\d{0,4})(?: \(from [1-9]\d{0,4} × [1-9]\d{0,4}\))?$/.exec(row.text);
    return size ? `Image · ${size[1]} × ${size[2]}` : "Image";
  }
  const pinHint = row => row.pinned && row.pin_key?.length === 1 ? (window.chrome?.webview?.platform === "macos" ? " · ⌥⇧" : " · Picker Alt+Shift+") + row.pin_key.toUpperCase() : "";
  function allowClear(allow) {
    clear.disabled = !allow;
    find("[data-clear-all]").disabled = !allow;
  }
  function setText(node, text) {
    if (node.textContent !== text) node.textContent = text;
  }
  let suggested = null;
  function renderSuggestion(offer) {
    suggested = Number.isSafeInteger(offer?.id) && typeof offer.text === "string" ? offer : null;
    find(".cl-suggest").hidden = !suggested;
    const text = suggested ? suggested.text.replace(/\s+/g, " ") : "";
    setText(find(".cl-suggest span"), suggested ? T("You’ve copied “{text}” {count} times. Keep it as a snippet?", {
      text:text.length > 60 ? text.slice(0, 60) + "…" : text, count:suggested.copies}) : "");
  }
  function renderCapture(capture) {
    const panel = find(".cl-capture"), message = find("[data-capture-message]");
    if (!capture || ["history","images","media","paused","listening"].some(k => typeof capture[k] !== "boolean")) {
      panel.hidden = true;
      setText(message, "");
      return;
    }
    let text;
    if (!capture.history) text = T("Clipboard history is off, so new copies aren’t saved.");
    else if (capture.paused) text = T("History is paused, so new copies aren’t saved.");
    else if (!capture.listening) text = T("The clipboard listener is unavailable. Restart Capy Space, then copy again.");
    else if (typeof capture.reason === "string" && capture.reason.trim()) {
      text = capture.reason.trim();
      if (/skip|privacy|sensitive/i.test(text)) text += " Try copying plain text from an allowed app.";
    } else if (capture.media) {
      text = capture.images ? T("Saving text, images, formatting, and file lists.") : T("Saving text, formatting, and file lists. Image capture is off.");
    } else {
      text = capture.images ? T("Saving text and images.") : T("Saving plain text only.");
    }
    setText(message, text);
    const on = find("[data-capture-on]");
    on.hidden = capture.history && !capture.paused;
    on.dataset.captureOn = capture.history ? "resume" : "history";
    setText(on, capture.history ? T("Resume history") : T("Turn on"));
    panel.hidden = false;
  }
  const turnOn = button => turnOnFeature({clipboard_history:true}, button, () => { if (visible()) { button.disabled = false; query.focus(); load(); } });
  find("[data-capture-on]").addEventListener("click", async event => {
    const button = event.currentTarget;
    if (button.dataset.captureOn === "history") return turnOn(button);
    button.disabled = true;
    try { await setScreenHistoryPaused(false); } catch (error) { showActionError(button, error); }
    button.disabled = false;
    if (visible()) { query.focus(); load(); }
  });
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
    renderSuggestion(null);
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
    find("[data-list-title]").textContent = T("Saved clips");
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
    if (!response.ok) throw Error(T("Clipboard request failed"));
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
      img.alt = row.text || T("Saved clipboard image");
      img.onerror = () => { if (!signal.aborted) box.textContent = T("Image preview unavailable."); };
      img.src = imageUrl;
      box.replaceChildren(img);
    } catch { if (!signal.aborted && visible()) box.textContent = T("Image preview unavailable."); }
  }
  function renderPreview() {
    const row = current();
    const kindLabel = row ? label(row) + pinHint(row) + (offPage ? " · Outside this page" : "") : "";
    if (row && shown && row.id === shown.id && row.text === shown.text && row.kind === shown.kind && row.imageText === shown.imageText && row.pinned === shown.pinned && row.pin_key === shown.pin_key) {
      if (row.ts !== shown.ts) setText(preview.querySelector(".cl-meta time"), when(row.ts));
      if (row.app !== shown.app) setText(preview.querySelector(".cl-meta strong"), row.app || T("Unknown app"));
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
    preview.innerHTML = `<div class="cl-meta"><strong>${esc(row.app || T("Unknown app"))}</strong><time>${esc(when(row.ts))}</time></div>
      ${image(row) ? '<div data-image>Loading image…</div>' : '<pre class="cliptext" tabindex="0" aria-label="Clip content"></pre>'}
      ${row.imageText ? `<details class="cl-actions"><summary>Text in image</summary><pre class="cliptext" data-ocr-preview></pre></details>` : ""}
      <div class="cl-buttons">${row.imageText ? '<button class="btn" data-ocr>Copy image text</button>' : ""}<button class="btn go" data-primary>${({text:T("Copy text"), rich:T("Copy with formatting"), files:T("Copy files"), image:T("Copy image")})[row.kind] || T("Copy clip")}</button>
        ${row.kind !== "text" ? `<button class="btn" data-plain>${({rich:T("Copy as plain text"), files:T("Copy full paths as text"), image:T("Copy description as text")})[row.kind] || T("Copy as plain text")}</button>` : ""}
        <button class="btn" data-use-capy>${TH("Use in Capy")}</button>
        ${row.kind === "text" && row.text ? `<button class="btn" data-snippet>${TH("Make a snippet")}</button>` : ""}
        <button class="btn" aria-keyshortcuts="Alt+P" title="${TH("Pin or unpin (Alt+P)")}" data-pin>${row.pinned ? "Unpin" : "Pin"}</button><button class="btn" aria-keyshortcuts="Alt+Delete" title="${TH("Delete this clip (Alt+Delete)")}" data-del>${TH("Delete")}</button></div>
      ${row.pinned ? `<details class="cl-actions cl-pin-tools"><summary>Manage pin</summary><div class="cl-pin-body">
        <div class="cl-buttons"><button class="btn sm" data-move="-1">Move up</button><button class="btn sm" data-move="1">Move down</button></div>
        <div class="cl-buttons"><label>Shortcut <select data-key><option value="">None</option></select></label>
        <button class="btn sm" data-save-key>Set shortcut</button></div>
        ${row.kind === "text" ? '<label>Pin text<textarea data-edit-pin rows="5" maxlength="20000" spellcheck="false"></textarea></label><button class="btn sm" data-save-pin>Save text</button>' : ""}
      </div></details>` : ""}
      ${row.kind === "text" && row.text ? `<details class="cl-actions cl-ai-tools"><summary>${TH("AI actions")}</summary><div class="cl-action-body">
        ${CLIP_ACTS.map(([a,l]) => `<button class="btn sm" data-act="${a}">${l}</button>`).join("")}
        <label>${TH("Translate to")} <select id="cllang">${["English","Spanish","French","German","Italian","Portuguese","Japanese","Chinese","Korean"].map(l => `<option>${l}</option>`).join("")}</select></label>
        </div></details><div class="clipout" aria-label="${TH("Action result")}"></div>` : ""}`;
    if (row.imageText) find("[data-ocr-preview]").textContent = row.imageText;
    if (row.pinned) {
      const picker = find("[data-key]");
      for (const ch of "abcdefghijklmnopqrstuvwxyz[];',./-=\\") picker.add(new Option(ch.toUpperCase(), ch));
      picker.value = row.pin_key || "";
      if (row.kind === "text") find("[data-edit-pin]").value = row.text;
    }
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
      li.draggable = row.pinned;
      li.title = row.pinned ? "Drag to reorder pinned clips" : "";
      const swatch = li.querySelector(".cl-mark");
      const hex = /^#(?:[\da-f]{3}|[\da-f]{6}|[\da-f]{8})$/i.test(row.text.trim());
      swatch.style.backgroundColor = hex ? row.text.trim() : "";
      swatch.classList.toggle("cl-swatch", hex);
      const sample = (row.imageText || row.text).replace(/\s+/g, " ").trim().slice(0, 120);
      setText(li.querySelector("strong"), sample || label(row));
      setText(li.querySelector("small"), (row.pinned ? "Pinned · " : "") + (row.app || T("Unknown app")) + " · " + when(row.ts));
      li.querySelector("[data-select]").setAttribute("aria-pressed", String(row.id === selected));
      li.querySelector("[data-copy]").setAttribute("aria-label", "Copy " + (image(row) ? "image" : sample.slice(0,45) || "clip"));
      const key = li.querySelector("kbd");
      key.hidden = i >= 9;
      if (!key.hidden) { setText(key, String(i+1)); key.title = (commandOnMac ? "⌃" : "Ctrl+") + (i+1); }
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
      renderSuggestion(data.suggest);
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
      if (!rows.length && !linked && !query.value.trim()) {
        const off = data.capture?.history === false;
        const empty = state.querySelector(".empty-state");
        if (!empty || empty.hasAttribute("data-off") !== off) state.replaceChildren(off ? emptyState({scene:"clipboard",
          title:T("Clipboard history is off"), text:T("Turn it on and Capy saves the text you copy on this device, ready to search. It skips excluded apps, private windows and recognized secrets."),
          action:T("Turn on clipboard history"), run:event => turnOn(event.currentTarget)}) : emptyState({scene:"clipboard",
          title:T("Nothing copied yet"), text:T("Copy text, links or images in any app and Capy keeps them here, ready to search."),
          action:T("Choose what Capy keeps"), run:() => find("[data-capture-settings]")?.click()}));
        state.querySelector(".empty-state")?.toggleAttribute("data-off", off);
        if (off) find(".cl-capture").hidden = true;  // the page itself says so, with the same button
      } else {
        setText(state, rows.length ? "" : linked ? T("This saved clip is no longer available.") : T("No matching clips."));
      }
      allowClear(!!rows.length || !!query.value || !!linked);
      find("[data-all]").hidden = !linked;
      setText(find("[data-list-title]"), linked ? T("Linked clip") : query.value.trim() ? T("Search results") : T("Saved clips"));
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
      state.textContent = T("Search again or choose All clips.");
      find("[data-all]").hidden = false;
      return;
    }
    state.textContent = T("Loading clips…");
    if (delay) timer = setTimeout(load, delay); else load();
  }
  async function change(row, action, body, success) {
    if (write || !visible() || locked) return;
    const request = write = new AbortController();
    try {
      const response = await _fetch(row ? path(row, action) : "/api/clips/" + action, post(body, request.signal));
      if (!visible() || request.signal.aborted) return;
      if (response.status === 409 && action === "manage-pin") {
        const conflict = await response.json();
        if (visible() && !request.signal.aborted) notice.textContent = conflict.error;
        return;
      }
      checkResponse(response);
      const result = await response.json();
      if (!visible() || request.signal.aborted) return;
      if (result.error || result.ok === false) throw Error();
      if (["pin", "delete", "clear", "manage-pin"].includes(action)) await load();
      if (visible() && !request.signal.aborted) notice.textContent = success;
    } catch { if (visible() && !request.signal.aborted) notice.textContent = T("Couldn’t complete that action. Try again."); }
    finally { if (write === request) write = null; }
  }
  function copy(row, plain = false) {
    if (!row) return;
    const format = plain ? ({files:T("Full file paths as plain text"), image:T("Image description as plain text")})[row.kind] || "Plain text" : label(row);
    change(row, "copy", {plain}, format + " from " + (row.app || "unknown app") + " copied to the clipboard.");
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
      button.className = "btn sm go"; button.textContent = T("Copy result"); out.append(button);
      button.onclick = () => {
        if (!request.signal.aborted && current()?.id === row.id) {
          return change(row, "copy-result", {text:answer.trim()}, T("Transformed text copied to the clipboard."));
        }
      };
    } catch { if (visible() && !request.signal.aborted) out.textContent = T("Couldn’t finish this action. Try again."); }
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
    if ("suggestYes" in d && suggested) return showSnippets("", {body:suggested.text.replace(/[{}]/g, "$&$&")});
    if ("suggestNo" in d && suggested) return change({id:suggested.id}, "no-snippet", {}, T("Okay. Capy won’t ask about that one again."));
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
      return change(null, "skip-next", {}, T("The next copy will be skipped."));
    }
    if ("clear" in d || "clearAll" in d) {
      const all = "clearAll" in d;
      find(".cl-manage").open = false;
      find("#clconfirm").textContent = all ? T("Delete all clips, including pins?") : T("Clear unpinned clips?");
      find("[data-warning]").textContent = all ? T("Every saved clip and pin will be permanently deleted.") :
        T("This permanently deletes all unpinned clips, including clips outside this search. Pinned clips stay in history.");
      find("[data-typed]").hidden = !all;
      find("[data-typed] input").value = "";
      find("[data-erase]").disabled = all;
      find("[data-erase]").textContent = all ? T("Delete all clips") : T("Clear unpinned");
      if (!confirm.open) showShellDialog(confirm);
      return;
    }
    if ("cancel" in d || "erase" in d) {
      const all = !find("[data-typed]").hidden;
      if ("erase" in d && all && find("[data-typed] input").value !== "DELETE") return;
      confirm.close();
      find(".cl-manage summary").focus();
      if ("erase" in d) change(null, "clear", all ? {confirm:"DELETE"} : {confirm:"DELETE", keep_pinned:true},
        all ? T("All clips cleared.") : T("Unpinned clips cleared."));
      return;
    }
    const li = button.closest("[data-clip]");
    const row = li ? rows.find(r => r.id === +li.dataset.clip) : current();
    if (!row) return;
    if ("ocr" in d) return change(row, "copy-ocr", {}, "Image text copied.");
    if ("saveKey" in d) return change(row, "manage-pin", {key:find("[data-key]").value}, "Shortcut updated.");
    if ("savePin" in d) return change(row, "manage-pin", {previous:row.text, text:find("[data-edit-pin]").value}, "Pin updated.");
    if ("move" in d) {
      const target = rows[rows.indexOf(row) + Number(d.move)];
      if (target?.pinned) return change(row, "manage-pin", {target:target.id}, "Pin moved.");
      notice.textContent = "No more pins in that direction on this page.";
      return;
    }
    if ("snippet" in d) return showSnippets("", {body:row.text.replace(/[{}]/g, "$&$&")});  // literal braces, not placeholders
    if ("useCapy" in d) return window.useInCapy({kind:"clip", id:row.id, label:attachmentLabel(row)});
    if ("select" in d) select(row);
    if ("copy" in d || "primary" in d || "plain" in d) copy(row, "plain" in d);
    if ("pin" in d) change(row, "pin", {pinned:!row.pinned}, row.pinned ? T("Clip unpinned.") : T("Clip pinned."));
    if ("del" in d) change(row, "delete", {}, T("Clip moved to Recently deleted."));
    if (CLIP_ACTS.some(([key]) => key === d.act)) runAction(row, d.act);
  });
  let draggingPin = null;
  const pinAt = e => rows.find(r => r.pinned && r.id === Number(e.target.closest("li[data-clip]")?.dataset.clip));
  list.addEventListener("dragstart", e => {
    draggingPin = pinAt(e)?.id;
    if (!draggingPin || locked) return e.preventDefault();
    e.dataTransfer.effectAllowed = "move";
    e.dataTransfer.setData("application/x-capy-pin", String(draggingPin));
  });
  list.addEventListener("dragover", e => {
    if (draggingPin && pinAt(e)) e.preventDefault();
  });
  list.addEventListener("drop", e => {
    const source = rows.find(r => r.pinned && r.id === draggingPin), target = pinAt(e);
    draggingPin = null;
    if (!source || !target || source === target) return;
    e.preventDefault();
    change(source, "manage-pin", {target:target.id}, "Pin moved.");
  });
  list.addEventListener("dragend", () => { draggingPin = null; });
  find("[data-typed] input").oninput = e => { find("[data-erase]").disabled = e.target.value !== "DELETE"; };
  confirm.addEventListener("cancel", () => { requestAnimationFrame(() => { if (visible() && !locked) find(".cl-manage summary").focus(); }); });
  query.oninput = () => { offset = 0; linked = null; clearedFilter = false; startPage(180); };
  root.addEventListener("keydown", e => {
    if (!visible() || locked || e.defaultPrevented || e.isComposing || (e.metaKey && !macFind(e)) || confirm.open || document.querySelector("dialog:modal")) return;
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
    if (e.ctrlKey && e.code === "Space" && current()) {
      e.preventDefault();
      if (preview.contains(e.target)) query.focus();
      else (find("[data-ocr]") || find("[data-primary]"))?.focus();
    } else if (macFind(e) || (e.ctrlKey && e.key.toLowerCase() === "f")) { e.preventDefault(); query.focus(); query.select(); }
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
      e.preventDefault(); if (!e.repeat) change(current(), "delete", {}, T("Clip moved to Recently deleted."));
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
const TALK_STATE = { listening: "Listening…", thinking: "Thinking…", speaking: T("Speaking (just talk to interrupt)"), off: T("Conversation ended") };
async function showTalk(alreadyStarted = false) {
  setNav("talk");
  main.innerHTML = `<div class="hub talk"><div class="orb" id="orb"><div class="orbcore" id="tcapy">${capy(92, "listening", false)}</div></div>
    <h1 id="tstate" style="font-size:22px;text-align:center;margin:6px 0 2px">${TH("Starting…")}</h1>
    <p class="muted" style="text-align:center">${TH("Say “stop” or “goodbye” to end the conversation.")}</p>
    <div id="tturns" class="tturns"></div>
    <div class="row" style="justify-content:center;margin-top:14px"><button class="btn danger" id="tend">${TH("End conversation")}</button><button class="btn" id="tback">${TH("Back to chat")}</button></div></div>`;
  const orb = $("#orb"), end = $("#tend"), back = $("#tback"), label = $("#tstate");
  let active = true;
  const stop = async leave => {
    end.disabled = back.disabled = true;
    try {
      if (active) await api("/api/convo/stop", {});
      if (!orb.isConnected) return;
      active = false;
      if (leave) return showHome();
      end.textContent = T("Start again");
      label.textContent = TALK_STATE.off;
    } catch { label.textContent = T("Couldn’t stop the conversation. Try again."); }
    finally { end.disabled = back.disabled = false; }
  };
  end.onclick = () => active ? stop(false) : showTalk();
  back.onclick = () => stop(true);
  if (!alreadyStarted) {
    end.disabled = back.disabled = true;
    try { await api("/api/convo/start", {}); }
    catch {
      active = false; end.textContent = T("Try again"); label.textContent = T("Couldn’t start the conversation.");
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
    $("#tstate").textContent = s.pending ? T("Waiting for your yes or no…") : TALK_STATE[s.state] || s.state;
    $("#tturns").innerHTML = s.turns.filter((t) => t.text).map((t) => `<div class="msg ${t.who === "you" ? "me" : "ai"}">${esc(t.text)}</div>`).join("") +
      (s.partial ? `<div class="msg me" style="opacity:.6">${esc(s.partial)}…</div>` : "");
    $("#tturns").lastElementChild?.scrollIntoView({ block: "nearest" });
    if (!s.active) { active = false; end.textContent = T("Start again"); return; }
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
  main.innerHTML = `<div class="hub"><h1 style="font-size:24px;margin:10px 0 4px">${TH("Do it for me")}</h1>
    <p class="muted">Describe a task. Capy can inspect your apps to plan the steps. Anything that
      changes something (opening, clicking, typing, renaming) waits for your <b>${TH("Approve")}</b>. It never types passwords or card numbers, never presses Esc,
      and stops after 30 steps.</p>
    <form class="ask" id="agform" style="margin-top:14px"><textarea id="agq" rows="2" placeholder="${commandOnMac ? TH("e.g. Open TextEdit and write a shopping list: eggs, milk, bread · Rename my newest screenshots by what’s in them") : TH("e.g. Open Notepad and write a shopping list: eggs, milk, bread · Rename my newest screenshots by what’s in them")}">${esc(task)}</textarea>
      <div class="askbar"><label class="muted" title="${TH("Use Inkling 2 Mini to plan each step")}"><input type="checkbox" id="agcareful"> ${TH("Use Deep Think for planning")}</label><span class="row">
      <button class="btn danger" type="button" id="agstop" hidden>${TH("Stop")}</button><button class="btn go" type="submit">${TH("Start")}</button></span></div></form>
    <section class="recipes" id="agrecipesBox" aria-labelledby="agrecipesTitle" style="margin-top:16px" hidden><h2 id="agrecipesTitle" style="font-size:16px;margin:0 0 4px">${TH("Saved recipes")}</h2>
      <p class="muted">${TH("One click repeats a task that worked. Capy still asks before each change.")}</p>
      <div id="agrecipes" class="docs"></div></section>
    <div id="agsteps" class="docs" style="margin-top:14px"></div><div id="agsaveBox"></div></div>`;
  const pane = $("#agsteps"), view = navRevision, recipeList = $("#agrecipes");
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
      ? `<div class="mrec on"><b>${esc(p.question)}</b><div class="row" style="margin-top:8px"><input id="agans" class="hkrec" style="flex:1;width:auto"><button class="btn go" id="agsend">${TH("Answer")}</button><button class="btn" id="agno">${TH("Stop")}</button></div></div>`
      : `<div class="mrec on"><div class="muted" style="font-size:12px">Step ${s.steps.length} · ${esc(p.thought || "")}</div><b style="font-size:16px">${esc(p.describe)}</b>
         <div class="row" style="margin-top:10px"><button class="btn go" id="agyes">${TH("Approve")}</button><button class="btn" id="agskip">${TH("Skip")}</button><button class="btn danger" id="agno">${TH("Stop task")}</button></div></div>`;
    const tail = live && !p ? `<div class="muted"><span class="spinner"></span>${s.state === "acting" ? T("Running the approved step…") : T("Planning the next step…")}</div>`
      : s.outcome ? `<div class="manswer" role="status">${s.outcome === "verified" ? "✓ " : ""}${esc(s.summary)}</div>`
      : !live && s.state !== "idle" ? `<div class="muted" role="status">${esc(s.steps.at(-1)?.result || s.state)}</div>` : "";
    pane.innerHTML = steps + card + tail;
    // Kept out of #agsteps, so the run's conclusion stays the last thing in the step list.
    const saveBox = $("#agsaveBox");
    if (saveBox) saveBox.innerHTML = live ? "" : (s.outcome === "verified" && s.task ? `<form class="row recipe-save" id="agsave" style="margin-top:10px">
          <label class="sr-only" for="agname">${TH("Recipe name")}</label>
          <input id="agname" class="hkrec" style="flex:1;width:auto" maxlength="80" value="${esc(s.task.slice(0, 60))}">
          <button class="btn" type="submit">${TH("Save as recipe")}</button><span class="muted" id="agsavemsg" role="status"></span></form>` : "");
    const decide = (approve, answer) => act("decide", { approve, answer, run_id: s.run_id, decision_id: p.id });
    $("#agyes")?.addEventListener("click", () => decide(true));
    $("#agskip")?.addEventListener("click", () => decide(false));
    $("#agno")?.addEventListener("click", () => act("stop", { run_id: s.run_id }));
    $("#agsave")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const msg = $("#agsavemsg"), button = e.target.querySelector("button");
      button.disabled = true;
      try {
        await api("/api/recipes/save", { run_id: s.run_id, name: $("#agname").value });
        msg.textContent = T("Saved. Find it under Saved recipes.");
        loadRecipes();
      } catch (error) { reportError(error, msg); button.disabled = false; }
    });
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
    const fresh = action === "start" || action === "recipes/run";
    if (!fresh && (!body.run_id || body.run_id !== displayedRun)) return;
    if (action === "decide" && (!body.decision_id || body.decision_id !== displayedDecision ||
        body.decision_id === sentDecision)) return;
    const version = ++revision;
    clearTimeout(timer);
    posting = action;
    if (action === "decide") sentDecision = body.decision_id;
    try {
      const s = await api(action === "recipes/run" ? "/api/recipes/run" : "/api/agent/" + action, body);
      if (fresh || s.run_id === body.run_id) present(s, version, 0);
      else await poll(version);
    } catch (error) {
      // Reconcile a lost reply or rejected decision without replaying the mutation.
      if (version !== revision || !onPage()) return;
      sentDecision = undefined;
      await poll(version);
      throw error;
    } finally { if (version === revision) posting = undefined; }
  }
  async function loadRecipes() {
    let rows;
    try { rows = (await api("/api/recipes")).recipes; } catch { return; }
    if (!onPage()) return;
    $("#agrecipesBox").hidden = !rows.length;
    recipeList.innerHTML = rows.map((r) => `<div class="doc" data-recipe="${esc(r.id)}"><div class="icon">${icon("agent")}</div><div class="body">
      <div class="name">${esc(r.name)}</div><div class="where">${esc(Tn(r.steps.length, "{count} step", "{count} steps"))}${r.runs ? " · " +
        esc(Tn(r.runs, "run {count} time", "run {count} times")) : ""}</div><div class="snip">${esc(r.task)}</div></div>
      <span class="row"><button class="btn go" type="button" data-run>${TH("Run")}</button>
      <button class="btn" type="button" data-rename>${TH("Rename")}</button>
      <button class="btn danger" type="button" data-remove aria-label="${esc(T("Delete recipe {name}", {name: r.name}))}">${TH("Delete")}</button></span></div>`).join("");
  }
  recipeList.addEventListener("click", async (e) => {
    const b = e.target.closest("button"), row = e.target.closest("[data-recipe]");
    if (!b || !row) return;
    const id = row.dataset.recipe;
    try {
      if ("run" in b.dataset) return await act("recipes/run", { id, careful: $("#agcareful").checked });
      if ("rename" in b.dataset) {
        const name = row.querySelector(".name");
        name.innerHTML = `<form class="row" data-rename-form><label class="sr-only" for="agrn">${TH("Recipe name")}</label>
          <input id="agrn" class="hkrec" style="flex:1;width:auto" maxlength="80" value="${esc(name.textContent)}">
          <button class="btn go">${TH("Save")}</button></form>`;
        const form = name.querySelector("form");
        form.addEventListener("submit", async (ev) => {
          ev.preventDefault();
          try { await api("/api/recipes/rename", { id, name: form.elements[0].value }); await loadRecipes(); }
          catch (error) { showActionError(form.querySelector("button"), error); }
        });
        form.elements[0].select();
        return;
      }
      if ("remove" in b.dataset) await api("/api/recipes/delete", { id });
      await loadRecipes();
    } catch (error) { showActionError(b, error); }
  });
  loadRecipes();
  await poll(revision);
}

// ---------------------------------------------------------------- onboarding tour + what's new
const UPDATE_KEY = "release-0.1.53";
const RECENT_UPDATES = [
  [T("One search"), [commandOnMac ? T("Press ⌘K on any page to find pages, tools, chats, files, clips, meetings and screens in one place.")
      : T("Press Ctrl+K on any page to find pages, tools, chats, files, clips, meetings and screens in one place."),
    T("It searches on this device, and its last row asks Capy the same words.")]],
  [T("Settings save themselves"), [T("Each change is saved as you make it, including shortcuts and Keep awake rules."),
    T("A change that would delete saved history asks you first.")]],
  [T("Fix text in any app"), [T("On a Mac, select text in any app and press ⌃⌥F to fix, shorten, translate or answer it. You see the new text before it replaces anything."),
    T("In the clipboard list, press ⌥F to do the same with a clip, or ⌥N to keep it as a snippet."),
    T("The clipboard tools need Clipboard history. Turn it on in Settings › Features & power.")]],
  [T("Quick Ask"), [T("One bar now finds snippets and screenshots too, next to apps, files and clips. On a Mac, press ⌃⌥A to open it."),
    T("To find files and the words in screenshots, turn on File search indexing and Screenshot search in Settings › Features & power.")]],
  [T("Screenshots and snippets"), [T("On a Mac, a screenshot's preview can ask Capy about it, add its event to your calendar or copy its table."),
    T("Saved screenshots get a name from what's in them. You can turn this off in Settings."),
    T("When you copy the same text a third time, Capy offers to keep it as a snippet.")]],
  [T("Web answers"), [T("Capy searches the web by itself for more questions, such as opening hours and prices, and checks figures against the pages it read."),
    T("This works with Capy Shield on, too. It leaves private details out of the search. Turn off the globe in Ask Capy to stop automatic searches.")]],
];
const TOUR = [
  [T("Navigate Capy Space"), T("Use the sidebar, or open Search to find a page, chat, file, clip or meeting."), null],
  [T("Ask Capy"), T("Type a question or use the microphone to dictate. Choose Add current window to review a window before including it."), () => showHome()],
  [T("Screen history"), T("Search saved snapshots or use Rewind to revisit a moment."), () => openTile("timeline")],
  [T("Meeting notes"), T("Start a recording to create a transcript, summary, and action items."), () => showMeetings()],
  ["Clipboard", T("Search or pin clips. Select a clip and press Enter to copy it."), () => showClipboard()],
  [T("Privacy controls"), T("Review device unlock, capture exclusions, and backups in Settings."), () => showPrefs()],
];
function startTour(i = 0) {
  if (document.querySelector(".tour-dialog")) return;
  const dialog = document.createElement("dialog");
  dialog.className = "report-dialog tour-dialog";
  dialog.setAttribute("aria-labelledby", "tourTitle");
  dialog.innerHTML = '<h2 id="tourTitle" tabindex="-1"></h2><p id="tourStep"></p><div class="row">' +
    '<button class="btn" type="button" id="tskip">Close</button>' +
    '<button class="btn" type="button" id="ttry">Open page</button>' +
    '<button class="btn primary" type="button" id="tnext">Next</button></div>';
  document.body.appendChild(dialog);
  const title = dialog.querySelector("#tourTitle"), description = dialog.querySelector("#tourStep");
  const next = dialog.querySelector("#tnext"), open = dialog.querySelector("#ttry");
  const display = () => {
    const [name, text, go] = TOUR[i];
    title.textContent = name;
    description.textContent = text;
    next.textContent = i === TOUR.length - 1 ? "Done" : "Next";
    open.hidden = !go;
    open.onclick = () => { dialog.close(); go?.(); };
    title.focus();
  };
  next.onclick = () => { if (++i < TOUR.length) display(); else dialog.close(); };
  dialog.querySelector("#tskip").onclick = () => dialog.close();
  dialog.addEventListener("close", () => {
    localStorage.mrOnboarded = "1";
    dialog.remove();
  }, {once:true});
  display();
  showShellDialog(dialog);
  title.focus();
}
function showWhatsNew() {
  setNav("whatsnew"); localStorage.mrSeen = UPDATE_KEY; $("#wnBtn")?.classList.remove("dot-new");
  main.innerHTML = `<div class="hub"><h1 style="font-size:24px;margin:10px 0 14px">${TH("What's new")}</h1>${RECENT_UPDATES.map(([v, items]) =>
    `<div class="pref" style="display:block;margin-bottom:10px"><b>${esc(v)}</b><ul style="margin:6px 0 0;padding-left:18px;line-height:1.7">${items.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>`).join("")}
    <button class="btn go" id="wntour">${TH("Take the tour")}</button></div>`;
  $("#wntour").addEventListener("click", () => startTour(0));
}
function showReport() {
  const page = document.body.dataset.workspace || "home";
  const dialog = document.createElement("dialog");
  dialog.className = "report-dialog";
  dialog.setAttribute("aria-labelledby", "reportTitle");
  dialog.innerHTML = '<form><h2 id="reportTitle">Report a problem</h2>' +
    '<p>Capy saves the report and recent logs on this device.</p>' +
    '<label for="rptext">What happened?</label><textarea id="rptext" class="hkrec" rows="5" maxlength="4000" required></textarea>' +
    '<p class="muted" id="rpmsg" role="status"></p><div class="row">' +
    '<button class="btn" type="button" id="rpcancel">Close</button><button class="btn primary" id="rpsave">Save report</button></div></form>';
  document.body.appendChild(dialog);
  dialog.addEventListener("close", () => dialog.remove(), {once:true});
  const input = dialog.querySelector("#rptext"), save = dialog.querySelector("#rpsave");
  const feedback = dialog.querySelector("#rpmsg"), close = dialog.querySelector("#rpcancel");
  close.onclick = () => dialog.close();
  dialog.querySelector("form").onsubmit = async event => {
    event.preventDefault();
    const text = input.value.trim();
    if (!text || save.disabled) { input.focus(); return; }
    save.disabled = true;
    try {
      const result = await api("/api/report", {text, page});
      feedback.textContent = "Saved as " + result.saved.split(/[\\/]/).pop() + ".";
      input.readOnly = true;
      close.focus();
    } catch {
      save.disabled = false;
      feedback.textContent = T("Couldn’t save the report. Try again.");
    }
  };
  showShellDialog(dialog);
  input.focus();
}
$("#rpBtn")?.addEventListener("click", showReport);
if ($("#wnBtn")) {
  $("#wnBtn").addEventListener("click", showWhatsNew);
  if (localStorage.mrSeen !== UPDATE_KEY) $("#wnBtn").classList.add("dot-new");
}
// The tour is available in Tools → Help and shortcuts.
