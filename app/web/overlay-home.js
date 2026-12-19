"use strict";

// The overlay's Ask Capy page: under the composer, the tools people reach for most each get a section of their own.
//   Tools      a Control Center-style grid (the menu-bar hub's tiles): Click to Do, Snippets, Screenshot, Captions…
//   Clipboard  the latest copies, text and images, like Maccy: click one to copy it again
//   Snippets   the triggers you can type anywhere, so they're easy to remember
// It shows only in the overlay and only before a conversation starts; the window keeps its quiet chips.
// Uses hub.js / app.js / ui.js helpers (api, esc, icon, openShellDestination, showClipboard, showSnippets).

const OVERLAY_TILE_NAMES = {
  clicktodo: "Click to Do", snippets: "Snippets", screenshot: "Screenshot", scrollshot: "Scrolling shot",
  captions: "Captions", meetings: "Meetings", history: "History", create: "Images", snap: "Windows",
  filefix: "File fixes", dropshelf: "Drop shelf", "keep-awake": "Keep awake",
};
const OVERLAY_TILE_ICONS = {
  clicktodo: "clicktodo", snippets: "snippets", screenshot: "screenshot", scrollshot: "scrollshot", captions: "captions",
  meetings: "meetings", history: "timeline", create: "create", snap: "windows", filefix: "filefix",
  dropshelf: "dropshelf", "keep-awake": "awake",
};
// Tools the page already shows another way (the Clipboard section, the composer) or that are rarely used.
const OVERLAY_TILE_SKIP = new Set(["clipboard", "launcher", "app-uninstaller", "window-layouts"]);
// What the grid shows before /api/toolbox answers, in the menu-bar hub's order.
const OVERLAY_DEFAULT_TOOLS = [
  {id:"snippets", name:"Text snippets", summary:"Type a short trigger like ;sig and Capy types the rest.", page:"snippets", order:30},
  {id:"screenshot", name:"Screenshot", summary:"Capture an area or window, mark it up, copy its text or pin it on top.", page:"", order:40},
  {id:"scrollshot", name:"Scrolling screenshot", summary:"Capture a long page while it scrolls, as one tall image.", page:"", order:41},
  {id:"snap", name:"Window snapping", summary:"Snap windows to halves, thirds and corners.", page:"", order:60},
  {id:"filefix", name:"Quick file fixes", summary:"Shrink, resize and convert files, and rename them in bulk.", page:"filefix", order:70},
  {id:"dropshelf", name:"Drop shelf", summary:"Shake the pointer while dragging files to park them.", page:"", order:80},
  {id:"keep-awake", name:"Keep awake", summary:"Stop your computer sleeping for a while.", page:"", order:90},
];

function overlayCoreTiles(mac) {
  const tiles = [
    {id:"captions", name:"Live Captions", summary:"Caption and translate any audio that's playing.", order:45},
    {id:"meetings", name:"Meeting notes", summary:"Take notes from a call, and read the ones you took.", page:"meetings", order:50},
    {id:"history", name:"Screen history", summary:"Scroll back through what was on your screen.", page:"timeline", order:55},
    {id:"create", name:"Image Creator", summary:"Turn a text prompt into an image.", page:"create", order:58},
  ];
  if (mac || window.capyRuntimePlatform === "windows") {
    tiles.unshift({id:"clicktodo", name:"Click to Do", summary:"Act on anything on screen: copy text, look it up or ask.", order:20});
  }
  return tiles;
}

function overlayTileList(tools, mac) {
  const rows = tools.filter(t => t.on !== false && !OVERLAY_TILE_SKIP.has(t.id) && OVERLAY_TILE_NAMES[t.id] !== undefined)
    .map(t => ({id:t.id, name:t.name, summary:t.summary, page:t.page || "", order:t.order ?? 100, label:t.label || "",
      tool:true}));
  // A tool the overlay has no name for still gets a tile, after the known ones.
  for (const t of tools) {
    if (t.on === false || OVERLAY_TILE_SKIP.has(t.id) || OVERLAY_TILE_NAMES[t.id] !== undefined) continue;
    rows.push({id:t.id, name:t.name, summary:t.summary, page:t.page || "", order:(t.order ?? 100) + 1000, label:t.label || "", tool:true});
  }
  const core = overlayCoreTiles(mac).map((t, i) => ({...t, core:true, index:i}));
  return [...core, ...rows].sort((a, b) => a.order - b.order || (a.core ? -1 : 0) - (b.core ? -1 : 0));
}

function mountOverlayDashboard(home, revision) {
  if (!home || !document.body.classList.contains("overlay")) return;
  const mac = window.chrome?.webview?.platform === "macos";
  const alive = () => home.isConnected && navRevision === revision;
  const shortcut = label => label && label !== "Off" ? label : "";
  const section = (id, title, link, linkLabel, body) => `<section class="ov-card ov-sec-${id}" aria-labelledby="ov-${id}-title">
      <div class="ov-card-head"><h2 id="ov-${id}-title">${title}</h2>
        <button type="button" class="ov-link" data-ov-link="${link}">${linkLabel}</button></div>${body}</section>`;
  const dash = document.createElement("div");
  dash.className = "ov-dash";
  dash.innerHTML = section("tools", "Tools", "customize", "Customize…",
      `<div class="ov-tiles" role="group" aria-labelledby="ov-tools-title"></div>`) +
    section("clips", "Clipboard", "clipboard", "Open Clipboard",
      `<ul class="ov-clips" aria-labelledby="ov-clips-title"><li class="ov-empty">Loading…</li></ul>`) +
    section("snips", "Snippets", "snippets", "Manage",
      `<p class="ov-hint">Type a trigger in any app and Capy types the rest.</p>
       <ul class="ov-snips" aria-labelledby="ov-snips-title"><li class="ov-empty">Loading…</li></ul>`) +
    `<p class="ov-status sr-only" role="status" aria-live="polite"></p>`;
  // After "Recent activity", which stays right under the composer where it always was.
  const anchor = home.querySelector("#homeRecent");
  if (anchor) anchor.after(dash); else home.append(dash);
  const status = dash.querySelector(".ov-status");
  const say = text => { status.textContent = ""; requestAnimationFrame(() => { status.textContent = text; }); };
  let awake = false, captionsOn = false, meetingLive = false;

  // ---- Tools
  const grid = dash.querySelector(".ov-tiles");
  function drawTiles(tools) {
    const tiles = overlayTileList(tools, mac);
    grid.innerHTML = tiles.map(t => {
      const toggle = t.id === "keep-awake" || t.id === "captions";
      const on = (t.id === "keep-awake" && awake) || (t.id === "captions" && captionsOn);
      const live = t.id === "meetings" && meetingLive;
      const keys = shortcut(t.label);
      const tip = [t.name, t.summary, keys && "Shortcut " + keys].filter(Boolean).join(". ");
      return `<button type="button" class="ov-tile${on ? " on" : ""}${live ? " live" : ""}" data-ov-tool="${esc(t.id)}"
          ${t.page ? `data-ov-page="${esc(t.page)}"` : ""} ${t.tool ? "data-ov-toolbox" : ""}
          ${toggle ? `aria-pressed="${on}"` : ""} aria-label="${esc(t.name)}" aria-description="${esc(t.summary || "")}${keys ? esc(". Shortcut " + keys) : ""}"
          title="${esc(tip)}"><span class="ov-circle">${icon(OVERLAY_TILE_ICONS[t.id] || "tools")}</span>
          <span class="ov-tile-name">${esc(OVERLAY_TILE_NAMES[t.id] || t.name)}</span></button>`;
    }).join("");
  }
  let toolRows = OVERLAY_DEFAULT_TOOLS;
  drawTiles(toolRows);
  const redraw = () => {
    const focused = document.activeElement?.closest?.("[data-ov-tool]")?.dataset.ovTool;
    drawTiles(toolRows);
    if (focused) grid.querySelector(`[data-ov-tool="${CSS.escape(focused)}"]`)?.focus({preventScroll:true});
  };
  api("/api/toolbox").then(state => {
    if (!alive() || !Array.isArray(state?.tools)) return;
    toolRows = state.tools;
    redraw();
  }).catch(() => {});
  api("/api/keepawake").then(r => { if (alive() && typeof r?.active === "boolean") { awake = r.active; redraw(); } }).catch(() => {});
  api("/api/meetings").then(list => {
    if (!alive() || !Array.isArray(list)) return;
    meetingLive = list.some(m => m.status === "recording");
    if (meetingLive) redraw();
  }).catch(() => {});

  async function openToolbox(id) {
    try {
      const r = await api(`/api/toolbox/${encodeURIComponent(id)}/open`, {action:"open"});
      if (!alive()) return;
      if (r.page) openShellDestination(r.page);
      else if (r.message) say(r.message);
    } catch { if (alive()) say("That tool couldn’t be opened. Check Settings › Toolbox."); }
  }
  grid.addEventListener("click", async e => {
    const tile = e.target.closest("[data-ov-tool]");
    if (!tile) return;
    const id = tile.dataset.ovTool, page = tile.dataset.ovPage;
    if (id === "keep-awake") {
      try {
        const r = await api("/api/keepawake/toggle", {});
        if (!alive()) return;
        awake = !!r.active;
        redraw();
        say(awake ? "Keeping your computer awake." : "Keep awake is off.");
      } catch { if (alive()) say("Keep awake couldn’t be changed."); }
      return;
    }
    if (id === "captions") {
      if (mac) {
        window.chrome.webview.postMessage("toggle-captions");
        captionsOn = !captionsOn;
        redraw();
        say(captionsOn ? "Live Captions on." : "Live Captions off.");
      } else openShellDestination("captions");
      return;
    }
    if (page) { openShellDestination(page); return; }
    // Tools that act on the screen run in the app, with the overlay out of the way.
    if (mac) { window.chrome.webview.postMessage("run-tool:" + id); return; }
    if (id === "clicktodo") { openShellDestination("clicktodo"); return; }
    if (tile.hasAttribute("data-ov-toolbox")) openToolbox(id);
  });
  // Arrow keys move between tiles, as in a grid.
  grid.addEventListener("keydown", e => {
    const keys = {ArrowLeft:-1, ArrowRight:1, ArrowUp:"up", ArrowDown:"down", Home:"home", End:"end"};
    if (!(e.key in keys) || !e.target.matches("[data-ov-tool]")) return;
    const tiles = [...grid.querySelectorAll("[data-ov-tool]")], at = tiles.indexOf(e.target);
    const columns = Math.max(1, Math.round(grid.clientWidth / e.target.offsetWidth));
    const step = keys[e.key];
    const next = step === "home" ? 0 : step === "end" ? tiles.length - 1 : step === "up" ? at - columns
      : step === "down" ? at + columns : at + step;
    if (next < 0 || next >= tiles.length) return;
    e.preventDefault();
    tiles[next].focus();
  });

  // ---- Clipboard: the newest copies, pins first, text and images alike
  const clips = dash.querySelector(".ov-clips");
  const clipLabel = row => {
    if (row.kind === "image") {
      const size = /^Image (?:· )?([1-9]\d{0,4}) × ([1-9]\d{0,4})/.exec(row.text || "");
      return size ? `Image · ${size[1]} × ${size[2]}` : "Image";
    }
    if (row.kind === "files") return (row.text || "").split("\n").map(p => p.split("/").pop()).filter(Boolean).join(", ") || "Files";
    return (row.text || "").replace(/\s+/g, " ").trim().slice(0, 140) || "Empty text";
  };
  function drawClips(rows) {
    if (!rows.length) {
      clips.innerHTML = `<li class="ov-empty">Copy something and it shows up here.</li>`;
      return;
    }
    clips.innerHTML = rows.slice(0, 6).map(r => {
      const when = typeof r.ts === "number" ? fmtTime(r.ts) : "";
      const thumb = r.kind === "image"
        ? `<img class="ov-thumb" src="/api/clips/${encodeURIComponent(r.id)}/image" alt="" loading="lazy" decoding="async">`
        : `<span class="ov-thumb ov-glyph">${icon(r.kind === "files" ? "files" : "clipboard")}</span>`;
      return `<li><button type="button" class="ov-clip" data-ov-clip="${esc(r.id)}"
          aria-label="${esc("Copy " + clipLabel(r) + (r.app ? ", from " + r.app : ""))}">${thumb}
          <span class="ov-clip-text"><span class="ov-clip-main">${esc(clipLabel(r))}</span>
          <span class="ov-clip-meta">${esc([r.pinned ? "Pinned" : "", r.app || "", when].filter(Boolean).join(" · "))}</span></span>
          <span class="ov-copy" aria-hidden="true">Copy</span></button></li>`;
    }).join("");
    for (const img of clips.querySelectorAll("img.ov-thumb")) {
      img.addEventListener("error", () => img.replaceWith(Object.assign(document.createElement("span"),
        {className:"ov-thumb ov-glyph", innerHTML:icon("create")})), {once:true});
    }
  }
  let clipRows = [];
  (async () => {
    try {
      const status = await api("/api/status").catch(() => null);
      if (!alive()) return;
      if (status?.lock?.locked) {
        clips.innerHTML = `<li class="ov-empty">Unlock Capy to see what you copied.
          <button type="button" class="ov-link" data-ov-link="clipboard">Unlock</button></li>`;
        return;
      }
      const r = await fetch("/api/clips/manager?limit=6", {cache:"no-store"});
      if (!r.ok) throw Error();
      const data = await r.json();
      if (!alive()) return;
      clipRows = Array.isArray(data.items) ? data.items : [];
      drawClips(clipRows);
    } catch { if (alive()) clips.innerHTML = `<li class="ov-empty">The clipboard couldn’t be loaded.</li>`; }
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
      button.querySelector(".ov-copy").textContent = "Copied";
      say(`${row ? clipLabel(row) : "Item"} copied. Paste it with ${mac ? "⌘V" : "Ctrl+V"}.`);
      setTimeout(() => {
        if (!button.isConnected) return;
        button.classList.remove("copied");
        button.querySelector(".ov-copy").textContent = "Copy";
      }, 1600);
    } catch { if (alive()) say("That copy couldn’t be restored."); }
  });

  // ---- Snippets
  const snips = dash.querySelector(".ov-snips");
  fetch("/api/snippets", {cache:"no-store"}).then(r => r.ok ? r.json() : Promise.reject()).then(reply => {
    if (!alive()) return;
    const list = (reply.snippets || []).filter(s => s.enabled !== false).slice(0, 5);
    if (!list.length) {
      snips.innerHTML = `<li class="ov-empty">No snippets yet. <button type="button" class="ov-link" data-ov-link="snippets">Add one</button></li>`;
      return;
    }
    snips.innerHTML = list.map(s => `<li><button type="button" class="ov-snip" data-ov-snip="${esc(s.trigger)}"
        aria-label="${esc((s.name || s.trigger) + ", trigger " + s.trigger)}"><kbd>${esc(s.trigger)}</kbd>
        <span>${esc(s.name || (s.body || "").replace(/\s+/g, " ").slice(0, 60))}</span></button></li>`).join("") +
      (reply.enabled === false ? `<li class="ov-empty">Snippets are paused.</li>` : "");
  }).catch(() => { if (alive()) snips.innerHTML = `<li class="ov-empty">Snippets couldn’t be loaded.</li>`; });
  snips.addEventListener("click", e => {
    const snip = e.target.closest("[data-ov-snip]");
    if (snip) showSnippets(snip.dataset.ovSnip);
  });

  // ---- Section links
  dash.addEventListener("click", e => {
    const link = e.target.closest("[data-ov-link]");
    if (!link) return;
    const to = link.dataset.ovLink;
    if (to === "customize") {
      openShellDestination("prefs");
      const nav = navRevision, started = performance.now();
      const pick = () => {
        if (navRevision !== nav) return;
        const button = document.querySelector('#prefSections [data-section="prefs-toolbox"]');
        if (button) { button.click(); return; }
        if (performance.now() - started < 3000) requestAnimationFrame(pick);
      };
      requestAnimationFrame(pick);
    } else openShellDestination(to);
  });
}
