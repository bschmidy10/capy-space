"use strict";

// The full-screen overlay's Ask Capy page, under the composer and at its width:
//   Today          questions to ask about the window behind Capy, the next meeting, open promises and the last few
//                  moments from screen history (GET /api/today, only while Capy is unlocked)
//   Tools          up to five tools that aren't already in the sidebar, as round tiles like the menu-bar hub's
//   Recent copies  the newest clipboard items, images included; a click copies one again (like Maccy)
// Only in the full-screen overlay, and only before a conversation starts: the window and the side panel keep
// Ask Capy as it was. Uses hub.js / app.js / ui.js helpers (api, esc, icon, fmtTime, openShellDestination).

// In the order they're offered. The sidebar already has Screen history, Files, Clipboard, Snippets and Meeting
// notes, so none of those is here. Names are the ones used everywhere else.
const OVERLAY_TOOLS = [
  {id:"clicktodo", name:"Click to Do", icon:"clicktodo", summary:"Act on anything on screen: copy text, look it up or ask."},
  {id:"screenshot", name:"Screenshot", icon:"screenshot", toolbox:true, summary:"Capture an area or window, mark it up, copy its text or pin it."},
  {id:"scrollshot", name:"Scrolling screenshot", icon:"scrollshot", toolbox:true, summary:"Capture a long page while it scrolls, as one tall image."},
  {id:"captions", name:"Live Captions", icon:"captions", summary:"Caption and translate any audio that's playing."},
  {id:"dropshelf", name:"Drop shelf", icon:"dropshelf", toolbox:true, summary:"Park files while you drag them, then drag them out anywhere."},
  {id:"snap", name:"Window snapping", icon:"windows", toolbox:true, summary:"Snap windows to halves, thirds and corners."},
];
const OVERLAY_TOOL_LIMIT = 5;

function mountOverlayDashboard(home, revision, signal) {
  if (!home || !document.body.classList.contains("overlay")) return;
  const mac = window.chrome?.webview?.platform === "macos";
  const alive = () => home.isConnected && navRevision === revision && !signal.aborted;
  const dateLabel = () => new Date().toLocaleDateString([], {weekday:"long", month:"long", day:"numeric"});
  const dash = document.createElement("div");
  dash.className = "ov-dash";
  dash.innerHTML = `<section class="ov-row ov-today" aria-labelledby="ov-today-title">
      <div class="ov-row-head"><h2 id="ov-today-title">${TH("Today")}</h2>
        <span class="ov-today-date">${esc(dateLabel())}</span></div>
      <div class="ov-ask" role="group" aria-label="${TH("Suggested questions")}"></div>
      <div class="ov-today-grid"><p class="ov-empty">${TH("Loading your day…")}</p></div></section>
    <section class="ov-row" aria-labelledby="ov-tools-title">
      <div class="ov-row-head"><h2 id="ov-tools-title">Tools</h2>
        <button type="button" class="ov-link" data-ov-link="tools">All tools</button></div>
      <div class="ov-tiles" role="group" aria-labelledby="ov-tools-title"></div></section>
    <section class="ov-row" aria-labelledby="ov-clips-title">
      <div class="ov-row-head"><h2 id="ov-clips-title">Recent copies</h2>
        <button type="button" class="ov-link" data-ov-link="clipboard">Open Clipboard</button></div>
      <ul class="ov-clips" aria-labelledby="ov-clips-title"><li class="ov-empty">Loading…</li></ul></section>
    <p class="ov-status sr-only" role="status" aria-live="polite"></p>`;
  const anchor = home.querySelector("#homeRecent");
  if (anchor) anchor.after(dash); else home.append(dash);
  window.capyLayout?.decorate(dash, signal);
  const status = dash.querySelector(".ov-status");
  // A retained overlay can outlive its unlock grant. Only the latest visible, unlocked
  // dashboard may publish previews, including late JSON, copy responses and announcements.
  let access = null, version = 0;
  const current = request => alive() && request === version && access === true && capyOnScreen();
  const say = text => {
    const request = version;
    status.textContent = "";
    requestAnimationFrame(() => { if (alive() && request === version) status.textContent = text; });
  };

  // ---- Today
  const today = dash.querySelector(".ov-today"), asks = today.querySelector(".ov-ask"), day = today.querySelector(".ov-today-grid");
  let windowShown = null, todayData = null;
  function drawAsks() {
    const list = hub.temporary ? [] : overlaySuggestions(windowShown, todayData);
    asks.hidden = !list.length;
    asks.innerHTML = list.map(q => `<button type="button" class="ov-chip" data-ov-ask="${esc(q.text)}"${q.window ? " data-ov-window" : ""}>
      ${icon(q.window ? "screen" : q.icon || "spark")}<span>${esc(q.text)}</span></button>`).join("");
  }
  const onWindow = event => {
    if (!alive()) { window.removeEventListener("capy-window-suggestion", onWindow); return; }
    windowShown = event.detail;
    drawAsks();
  };
  window.addEventListener("capy-window-suggestion", onWindow, {signal});
  drawAsks();
  asks.addEventListener("click", event => {
    const button = event.target.closest("[data-ov-ask]");
    const q = $("#hubq");
    if (!button || !q) return;
    if (q.value.trim()) { say(T("Send or clear your draft before asking a suggested question.")); q.focus(); return; }
    hub.draft = q.value = button.dataset.ovAsk;
    q.form.requestSubmit();
  });
  const until = start => {
    const minutes = Math.round((start * 1000 - Date.now()) / 60000);
    if (minutes <= 0) return T("Now");
    if (minutes < 60) return Tn(minutes, "In {count} minute", "In {count} minutes");
    return T("At {time}", {time: fmtTime(start)});
  };
  const ago = ts => {
    const minutes = Math.round((Date.now() - ts * 1000) / 60000);
    if (minutes < 1) return T("Just now");
    if (minutes < 60) return Tn(minutes, "{count} min ago", "{count} min ago");
    return fmtTime(ts);
  };
  function drawToday() {
    const d = todayData;
    if (d?.locked) {
      day.innerHTML = `<p class="ov-empty">${TH("Unlock Capy to see your meetings, promises and recent moments.")}
        <button type="button" class="ov-link" data-ov-unlock>${TH("Unlock")}</button></p>`;
      return;
    }
    if (!d) { day.innerHTML = `<p class="ov-empty">${TH("Your day couldn’t be loaded.")}</p>`; return; }
    const block = (title, link, body) => `<div class="ov-today-col"><h3>${title}</h3>${body}${link}</div>`;
    const parts = [];
    if (d.meeting) {
      const m = d.meeting;
      const end = m.now ? T("Until {time}", {time: fmtTime(m.end)}) : until(m.start);
      const who = m.people ? Tn(m.people, "{count} other person", "{count} other people") : "";
      parts.push(block(TH("Next meeting"), `<button type="button" class="ov-link" data-ov-prep>${TH("Prepare for meeting")}</button>`, `<button type="button" class="ov-today-item" data-ov-meeting>
        ${icon("meetings")}<span class="ov-today-text"><span class="ov-today-main">${esc(m.title)}</span>
        <span class="ov-today-meta">${esc([end, who].filter(Boolean).join(" · "))}</span></span></button>`));
    }
    if (d.promises?.length) {
      parts.push(block(TH("Open promises"), `<button type="button" class="ov-link" data-ov-promises>${TH("See all")}</button>`,
        `<ul>${d.promises.map(p => `<li><button type="button" class="ov-today-item" data-ov-promises>
          <span class="ov-today-dot${p.overdue ? " overdue" : ""}" aria-hidden="true"></span>
          <span class="ov-today-text"><span class="ov-today-main">${esc(p.task)}</span>
          ${p.due_label ? `<span class="ov-today-meta">${esc(p.due_label)}</span>` : ""}</span></button></li>`).join("")}</ul>`));
    }
    if (d.moments?.length) {
      parts.push(block(TH("Recent moments"), `<button type="button" class="ov-link" data-ov-link="timeline">${TH("Screen history")}</button>`,
        `<ul>${d.moments.map(m => `<li><button type="button" class="ov-today-item" data-ov-moment="${esc(m.id)}">
          ${icon("timeline")}<span class="ov-today-text"><span class="ov-today-main">${esc(m.title || m.app)}</span>
          <span class="ov-today-meta">${esc([m.title ? m.app : "", ago(m.ts)].filter(Boolean).join(" · "))}</span></span></button></li>`).join("")}</ul>`));
    }
    day.innerHTML = parts.length ? parts.join("") :
      `<p class="ov-empty">${TH("Nothing coming up. Meetings, promises and what you worked on show up here.")}</p>`;
  }
  async function loadToday(request) {
    let data = null;
    try {
      const r = await _fetch("/api/today", {cache:"no-store", headers:{"X-MyRecall":"1"}});  // locked: no unlock sheet
      if (!current(request)) return;
      if (r.status === 423) return window.syncCapyChatAccess(false);
      if (r.ok) data = await r.json();
    } catch { /* show the unavailable state */ }
    if (!current(request)) return;
    todayData = data;
    drawToday();
    drawAsks();
  }
  day.addEventListener("click", async event => {
    if (event.target.closest("[data-ov-unlock]")) {
      try { await requireUnlock(); } catch { return; }
      // requireUnlock refreshes status, which reloads both sections on success.
      return;
    }
    if (event.target.closest("[data-ov-prep]") && todayData?.meeting) {
      window.capyAssist.open("prep", todayData.meeting.title);
      return;
    }
    if (event.target.closest("[data-ov-meeting]")) { openShellDestination("meetings"); return; }
    const moment = event.target.closest("[data-ov-moment]");
    if (moment) { openShellDestination("timeline", {selected:Number(moment.dataset.ovMoment)}); return; }
    if (event.target.closest("[data-ov-promises]")) {
      const q = $("#hubq");
      if (!q || q.value.trim()) { say(T("Send or clear your draft first.")); q?.focus(); return; }
      hub.draft = q.value = T("What did I promise?");
      q.form.requestSubmit();
    }
  });

  // ---- Tools
  const grid = dash.querySelector(".ov-tiles");
  let toolbox = null, captionsOn = false;
  const available = t => {
    if (t.id === "clicktodo") return mac || window.capyRuntimePlatform === "windows";
    if (!t.toolbox) return true;
    if (!toolbox) return t.id !== "dropshelf" && t.id !== "snap";  // until /api/toolbox answers: the usual five
    const row = toolbox.find(r => r.id === t.id);
    return !!row && row.on !== false;
  };
  function drawTiles() {
    const focused = document.activeElement?.closest?.("[data-ov-tool]")?.dataset.ovTool;
    const tiles = OVERLAY_TOOLS.filter(available).slice(0, OVERLAY_TOOL_LIMIT);
    grid.innerHTML = tiles.map(t => {
      const keys = toolbox?.find(r => r.id === t.id)?.label;
      const shortcut = keys && keys !== "Off" ? keys : "";
      const toggle = t.id === "captions" && mac;
      const on = toggle && captionsOn;
      return `<button type="button" class="ov-tile${on ? " on" : ""}" data-ov-tool="${esc(t.id)}"
          ${toggle ? `aria-pressed="${on}"` : ""} title="${esc([t.summary, shortcut && "Shortcut " + shortcut].filter(Boolean).join(". "))}">
          <span class="ov-circle" aria-hidden="true">${icon(t.icon)}</span><span class="ov-tile-name">${esc(t.name)}</span></button>`;
    }).join("");
    if (focused) grid.querySelector(`[data-ov-tool="${CSS.escape(focused)}"]`)?.focus({preventScroll:true});
  }
  drawTiles();
  api("/api/toolbox").then(state => {
    if (!alive() || !Array.isArray(state?.tools)) return;
    toolbox = state.tools;
    drawTiles();
  }).catch(() => {});
  // Live Captions' real state comes from the app, which answers "tool-states" with a message.
  const bridge = window.chrome?.webview;
  const onHost = e => {
    if (!alive()) { bridge.removeEventListener("message", onHost); return; }
    // The shell checks access on every show, even when it keeps the same composer.
    if (e.data?.type === "hide" || e.data?.type === "show") dash.syncAccess(null);
    if (e.data?.type === "tool-states" && typeof e.data.captions === "boolean" && e.data.captions !== captionsOn) {
      captionsOn = e.data.captions;
      drawTiles();
    }
  };
  bridge?.addEventListener("message", onHost);
  signal.addEventListener("abort", () => bridge?.removeEventListener("message", onHost), {once:true});
  if (mac) bridge.postMessage("tool-states");

  async function openToolbox(id) {
    try {
      const r = await api(`/api/toolbox/${encodeURIComponent(id)}/open`, {action:"open"});
      if (!alive()) return;
      if (r.page) openShellDestination(r.page);
      else if (r.message) say(r.message);
    } catch { if (alive()) say("That tool couldn’t be opened. Check Settings › Toolbox."); }
  }
  grid.addEventListener("click", e => {
    const tile = e.target.closest("[data-ov-tool]");
    if (!tile) return;
    const tool = OVERLAY_TOOLS.find(t => t.id === tile.dataset.ovTool);
    if (!tool) return;
    if (tool.page) { openShellDestination(tool.page); return; }
    if (tool.id === "captions") {
      if (mac) bridge.postMessage("toggle-captions"); else openShellDestination("captions");
      return;
    }
    // Tools that act on the screen run in the app, with the overlay out of the way.
    if (mac) { bridge.postMessage("run-tool:" + tool.id); return; }
    if (tool.id === "clicktodo") openShellDestination("clicktodo"); else openToolbox(tool.id);
  });
  grid.addEventListener("keydown", e => {
    const step = {ArrowLeft:-1, ArrowRight:1}[e.key];
    if (!step || !e.target.matches("[data-ov-tool]")) return;
    const tiles = [...grid.querySelectorAll("[data-ov-tool]")];
    const next = tiles[tiles.indexOf(e.target) + step];
    if (next) { e.preventDefault(); next.focus(); }
  });

  // ---- Recent copies: the newest items, pins first, text and images alike
  const clips = dash.querySelector(".ov-clips");
  const clipLabel = row => {
    if (row.kind === "image") {
      const size = /^Image (?:· )?([1-9]\d{0,4}) × ([1-9]\d{0,4})/.exec(row.text || "");
      return size ? `Image · ${size[1]} × ${size[2]}` : "Image";
    }
    if (row.kind === "files") return (row.text || "").split("\n").map(p => p.split("/").pop()).filter(Boolean).join(", ") || "Files";
    return (row.text || "").replace(/\s+/g, " ").trim().slice(0, 140) || "Empty text";
  };
  let clipRows = [];
  function drawClips() {
    if (!clipRows.length) {
      clips.innerHTML = `<li class="ov-empty">Copy something and it shows up here.</li>`;
      return;
    }
    clips.innerHTML = clipRows.slice(0, 4).map(r => {
      const thumb = r.kind === "image"
        ? `<img class="ov-thumb" src="/api/clips/${encodeURIComponent(r.id)}/image" alt="" loading="lazy" decoding="async">`
        : `<span class="ov-thumb ov-glyph">${icon(r.kind === "files" ? "files" : "clipboard")}</span>`;
      const meta = [r.pinned ? "Pinned" : "", r.app || "", typeof r.ts === "number" ? fmtTime(r.ts) : ""].filter(Boolean).join(" · ");
      return `<li><button type="button" class="ov-clip" data-ov-clip="${esc(r.id)}"
          aria-label="${esc("Copy " + clipLabel(r) + (r.app ? ", from " + r.app : ""))}" title="${esc(clipLabel(r))}">${thumb}
          <span class="ov-clip-text"><span class="ov-clip-main">${esc(clipLabel(r))}</span>
          <span class="ov-clip-meta">${esc(meta)}</span></span></button></li>`;
    }).join("");
    for (const img of clips.querySelectorAll("img.ov-thumb")) {
      img.addEventListener("error", () => img.replaceWith(Object.assign(document.createElement("span"),
        {className:"ov-thumb ov-glyph", innerHTML:icon("create")})), {once:true});
    }
  }
  async function loadClips(request) {
    try {
      const r = await _fetch("/api/clips/manager?limit=4", {cache:"no-store", headers:{"X-MyRecall":"1"}});
      if (!current(request)) return;
      if (r.status === 423) return window.syncCapyChatAccess(false);
      if (!r.ok) throw Error();
      const data = await r.json();
      if (!current(request)) return;
      clipRows = Array.isArray(data.items) ? data.items : [];
      drawClips();
    } catch { if (current(request)) clips.innerHTML = `<li class="ov-empty">Recent copies couldn’t be loaded.</li>`; }
  }
  dash.syncAccess = unlocked => {
    if (!alive()) return;
    if (!capyOnScreen()) unlocked = null;
    if (unlocked === access) return;
    access = unlocked;
    dash.loadFavorites?.(access === true);
    const request = ++version;
    status.textContent = "";
    todayData = access === false ? {locked:true} : null;
    clipRows = [];
    if (access === false) {
      drawToday();
      clips.innerHTML = `<li class="ov-empty">${TH("Unlock Capy to see what you copied.")}</li>`;
    } else {
      day.innerHTML = `<p class="ov-empty">${TH("Loading your day…")}</p>`;
      clips.innerHTML = `<li class="ov-empty">${TH("Loading…")}</li>`;
    }
    drawAsks();
    if (access !== true) return;
    dash.querySelector(".ov-today-date").textContent = dateLabel();
    loadToday(request);
    loadClips(request);
  };
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) dash.syncAccess(null);
    else if (capyOnScreen()) refreshStatus();
  }, {signal});
  if (capyOnScreen()) refreshStatus();
  clips.addEventListener("click", async e => {
    const button = e.target.closest("[data-ov-clip]");
    if (!button) return;
    const request = version;
    const row = clipRows.find(r => String(r.id) === button.dataset.ovClip);
    try {
      const r = await fetch(`/api/clips/${encodeURIComponent(button.dataset.ovClip)}/copy`, {method:"POST",
        headers:{"Content-Type":"application/json", "X-MyRecall":"1"}, body:JSON.stringify({plain:false})});
      const result = await r.json().catch(() => ({}));
      if (!r.ok || result.error || result.ok === false) throw Error();
      if (!current(request)) return;
      button.classList.add("copied");
      setTimeout(() => button.classList.remove("copied"), 1400);
      say(`${row ? clipLabel(row) : "Item"} copied. Paste it with ${mac ? "⌘V" : "Ctrl+V"}.`);
    } catch { if (current(request)) say("That copy couldn’t be restored."); }
  });

  dash.addEventListener("click", e => {
    const link = e.target.closest("[data-ov-link]");
    if (link) openShellDestination(link.dataset.ovLink);
  });
}

// Questions for the Today strip. With a window behind Capy they're about it, worded so Capy reads the window for them
// (each names "this page", "this message"... as app/screenctx.py's SCREEN_RE expects). Then one about your day.
function overlaySuggestions(win, today) {
  const out = [];
  if (win) {
    const name = `${win.app} ${win.title}`.toLowerCase();
    const pick =
      /safari|chrome|firefox|arc|edge|brave|opera|vivaldi/.test(name) ? [T("Summarize this page"), T("What are the key points on this page?")] :
      /mail|outlook|gmail|messages|slack|teams|discord|whatsapp|telegram|signal/.test(name) ? [T("Draft a reply to this message"), T("Summarize this thread")] :
      /\.pdf\b|preview|acrobat|pdf/.test(name) ? [T("Summarize this document"), T("List the key dates in this document")] :
      /xcode|visual studio|code|cursor|terminal|iterm|warp|pycharm|intellij|android studio/.test(name) ? [T("Explain this error"), T("What does this code do?")] :
      /pages|word|notes|docs|notion|obsidian|bear|textedit/.test(name) ? [T("Summarize this document"), T("Proofread this text")] :
      [T("Summarize this window"), T("What should I know about this window?")];
    out.push(...pick.map(text => ({text, window:true})));
  }
  if (today?.promises?.length) out.push({text:T("What did I promise?"), icon:"chat"});
  else if (today?.moments?.length) out.push({text:T("What did I work on today?"), icon:"timeline"});  // not on an empty history
  return out;
}
