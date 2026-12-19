"use strict";

// The full-screen overlay's Ask Capy page, under the composer and at its width:
//   Tools          up to five tools that aren't already in the sidebar, as round tiles like the menu-bar hub's
//   Recent copies  the newest clipboard items, images included; a click copies one again (like Maccy)
// Only in the full-screen overlay, and only before a conversation starts: the window and the side panel keep
// Ask Capy as it was. Uses hub.js / app.js / ui.js helpers (api, esc, icon, fmtTime, openShellDestination).

// In the order they're offered. The sidebar already has Screen history, Files, Clipboard, Snippets, Meeting notes,
// Quick file fixes and Keep awake, so none of those is here. Names are the ones used everywhere else.
const OVERLAY_TOOLS = [
  {id:"clicktodo", name:"Click to Do", icon:"clicktodo", summary:"Act on anything on screen: copy text, look it up or ask."},
  {id:"screenshot", name:"Screenshot", icon:"screenshot", toolbox:true, summary:"Capture an area or window, mark it up, copy its text or pin it."},
  {id:"scrollshot", name:"Scrolling screenshot", icon:"scrollshot", toolbox:true, summary:"Capture a long page while it scrolls, as one tall image."},
  {id:"captions", name:"Live Captions", icon:"captions", summary:"Caption and translate any audio that's playing."},
  {id:"create", name:"Image Creator", icon:"create", page:"create", summary:"Turn a text prompt into an image."},
  {id:"dropshelf", name:"Drop shelf", icon:"dropshelf", toolbox:true, summary:"Park files while you drag them, then drag them out anywhere."},
  {id:"snap", name:"Window snapping", icon:"windows", toolbox:true, summary:"Snap windows to halves, thirds and corners."},
];
const OVERLAY_TOOL_LIMIT = 5;

function mountOverlayDashboard(home, revision) {
  if (!home || !document.body.classList.contains("overlay")) return;
  const mac = window.chrome?.webview?.platform === "macos";
  const alive = () => home.isConnected && navRevision === revision;
  const dash = document.createElement("div");
  dash.className = "ov-dash";
  dash.innerHTML = `<section class="ov-row" aria-labelledby="ov-tools-title">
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
  const status = dash.querySelector(".ov-status");
  const say = text => { status.textContent = ""; requestAnimationFrame(() => { status.textContent = text; }); };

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
    if (e.data?.type === "tool-states" && typeof e.data.captions === "boolean" && e.data.captions !== captionsOn) {
      captionsOn = e.data.captions;
      drawTiles();
    }
  };
  if (mac) {
    bridge.addEventListener("message", onHost);
    bridge.postMessage("tool-states");
  }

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
  (async () => {
    try {
      const state = await api("/api/status").catch(() => null);
      if (!alive()) return;
      if (state?.lock?.locked) {
        clips.innerHTML = `<li class="ov-empty">Unlock Capy to see what you copied.</li>`;
        return;
      }
      const r = await fetch("/api/clips/manager?limit=4", {cache:"no-store"});
      if (!r.ok) throw Error();
      const data = await r.json();
      if (!alive()) return;
      clipRows = Array.isArray(data.items) ? data.items : [];
      drawClips();
    } catch { if (alive()) clips.innerHTML = `<li class="ov-empty">Recent copies couldn’t be loaded.</li>`; }
  })();
  clips.addEventListener("click", async e => {
    const button = e.target.closest("[data-ov-clip]");
    if (!button) return;
    const row = clipRows.find(r => String(r.id) === button.dataset.ovClip);
    try {
      const r = await fetch(`/api/clips/${encodeURIComponent(button.dataset.ovClip)}/copy`, {method:"POST",
        headers:{"Content-Type":"application/json", "X-MyRecall":"1"}, body:JSON.stringify({plain:false})});
      const result = await r.json().catch(() => ({}));
      if (!r.ok || result.error || result.ok === false) throw Error();
      if (!alive()) return;
      button.classList.add("copied");
      setTimeout(() => button.classList.remove("copied"), 1400);
      say(`${row ? clipLabel(row) : "Item"} copied. Paste it with ${mac ? "⌘V" : "Ctrl+V"}.`);
    } catch { if (alive()) say("That copy couldn’t be restored."); }
  });

  dash.addEventListener("click", e => {
    const link = e.target.closest("[data-ov-link]");
    if (link) openShellDestination(link.dataset.ovLink);
  });
}
