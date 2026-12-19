"use strict";
// Capy Space app, part 1 of 3: shared helpers ($, api, card), the timeline, search, files and image inputs.
// app-images.js and app-status.js follow it in index.html.
const $ = (s) => document.querySelector(s);
const main = $("#main");
let mode = "search";
let viewerRequest = 0;
let viewing = null;

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmtTime = (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
const fmtDay = (ts) => new Date(ts * 1000).toLocaleDateString([], { weekday: "long", month: "long", day: "numeric" });
const fmtFull = (ts) => new Date(ts * 1000).toLocaleString([], { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit", second: "2-digit" });
const appName = (a) => (a || "").replace(/\.exe$/i, "");

// A refused request throws an Error whose message is readable: the server's {"error"} when it sent one, never raw
// JSON. The error also carries the HTTP status (.status) and the parsed reply (.data) for callers that need them.
function apiError(status, text) {
  let data = null;
  try { data = JSON.parse(text); } catch { /* plain text */ }
  const reply = data && typeof data === "object" ? data : null;
  const message = (typeof reply?.error === "string" && reply.error) ||
    (reply?.locked || status === 423 ? T("Capy Space is locked. Unlock it and try again.") : "") ||
    (!reply && text && text.length < 300 && !/^\s*</.test(text) ? text.trim() : "") ||
    T("Something went wrong (HTTP {status}). Try again.", {status});
  const error = new Error(message);
  error.status = status;
  error.data = reply;
  return error;
}
async function api(path, body) {
  const opt = body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json", "X-MyRecall": "1" }, body: JSON.stringify(body) };
  const r = await fetch(path, opt);
  if (!r.ok) throw apiError(r.status, await r.text().catch(() => ""));
  return r.json();
}
// Shows a failed action's message: in `target` (a status element) when given and on screen, otherwise in an alert.
function reportError(error, target = null, fallback = "") {
  const message = error?.message || fallback || T("Something went wrong. Try again.");
  if (target?.isConnected) target.textContent = message;
  else alert(message);
}
// Shows a failed action's message right after the control that started it (replacing an earlier one).
function showActionError(control, error, fallback = "") {
  if (!control?.isConnected) return;
  const next = control.nextElementSibling;
  const note = next?.classList.contains("action-error") ? next : document.createElement("span");
  note.className = "muted action-error";
  note.setAttribute("role", "alert");
  note.textContent = " " + (error?.message || fallback || T("Something went wrong. Try again."));
  if (note !== next) control.after(note);
}

// ---------------------------------------------------------------- repeating checks
// One scheduler for the page's polls. A poll runs every `ms` while Capy is on screen. While it is hidden (the overlay
// or menu-bar window is closed, or the window is minimised) nothing runs, and a poll that came due meanwhile runs as soon
// as Capy shows again. A poll never overlaps itself, a failed run is retried next time, and a task that returns false
// ends its poll. schedulePoll returns {stop(), now()}.
const capyPolls = new Set();
const capyOnScreen = () => !document.hidden && !document.body.classList.contains("overlay-hidden");
function schedulePoll(task, ms, {immediate = false} = {}) {
  const poll = {timer: 0, running: false, stopped: false, last: immediate ? 0 : Date.now()};
  const arm = () => {
    clearTimeout(poll.timer);
    poll.timer = 0;
    if (poll.stopped || poll.running || !capyOnScreen()) return;
    poll.timer = setTimeout(run, Math.max(0, ms - (Date.now() - poll.last)));
  };
  async function run() {
    poll.timer = 0;
    if (poll.stopped || poll.running || !capyOnScreen()) return;
    poll.running = true;
    poll.last = Date.now();
    let keep = true;
    try { keep = (await task()) !== false; } catch { /* try again next time */ }
    poll.running = false;
    if (!keep) handle.stop(); else arm();
  }
  poll.arm = arm;
  const handle = {
    stop() { poll.stopped = true; clearTimeout(poll.timer); poll.timer = 0; capyPolls.delete(poll); },
    now() { poll.last = 0; arm(); },
  };
  capyPolls.add(poll);
  arm();
  return handle;
}
function resumePolls() { for (const poll of capyPolls) poll.arm(); }
document.addEventListener("visibilitychange", resumePolls);
new MutationObserver(resumePolls).observe(document.body, {attributes: true, attributeFilter: ["class"]});

function snapshotImageUrl(id, capturedAt, thumbnail = false) {
  return `/img/${id}${thumbnail ? "_t" : ""}?captured_at=${encodeURIComponent(capturedAt)}`;
}

async function readToolAnswer(response, render) {
  if (!response.ok || !response.body) throw new Error(T("Answer unavailable"));
  const reader = response.body.getReader(), decoder = new TextDecoder();
  let answer = "";
  for (;;) {
    const {value, done} = await reader.read();
    if (done) break;
    answer += decoder.decode(value, {stream:true});
    render(answer);
  }
  answer += decoder.decode();
  if (!answer.trim()) throw new Error(T("Empty answer"));
  render(answer);
  return answer;
}

function card(f, extra = "") {
  return `<div role="button" tabindex="0" class="card" data-id="${f.id}" data-ts="${Number(f.ts)}">
    <img loading="lazy" src="${snapshotImageUrl(f.id, f.ts, true)}" alt="">
    <div class="meta">
      <div class="t"><span>${esc(fmtTime(f.ts))} · ${esc(appName(f.app))}</span>${extra}</div>
      <div class="title">${esc(f.title)}</div>
      ${f.snippet !== undefined ? `<div class="snip">${esc(f.snippet).replace(/\[\[/g, "<mark>").replace(/\]\]/g, "</mark>")}</div>` : ""}
    </div></div>`;
}

// ---------------------------------------------------------------- timeline
const NO_HISTORY_FILTER = Object.freeze({app:"", site:"", days:0, from:"", to:""});
let historyFilter = {...NO_HISTORY_FILTER};
const historyFiltered = (f = historyFilter) => Boolean(f.app || f.site || f.days || f.from || f.to);
// A local calendar day ("2026-12-05") as epoch seconds at its start; `end` gives the start of the next day.
const dayStart = (day, end = false) => {
  const [y, m, d] = day.split("-").map(Number);
  return new Date(y, m - 1, d + (end ? 1 : 0)).getTime() / 1000;
};
function historyFilterQuery(f = historyFilter) {
  const params = new URLSearchParams();
  if (f.app) params.set("app", f.app);
  if (f.site) params.set("site", f.site);
  if (f.from || f.to) {
    if (f.from) params.set("since", dayStart(f.from));
    if (f.to) params.set("until", dayStart(f.to, true));
  } else if (f.days) params.set("days", f.days);
  const query = params.toString();
  return query ? `&${query}` : "";
}
function historyFilterSummary(f = historyFilter) {
  const fmt = day => new Date(dayStart(day) * 1000).toLocaleDateString([], {month:"short", day:"numeric", year:"numeric"});
  const when = f.from && f.to ? (f.from === f.to ? fmt(f.from) : `${fmt(f.from)} to ${fmt(f.to)}`)
    : f.from ? `since ${fmt(f.from)}` : f.to ? `through ${fmt(f.to)}`
    : ({1:"last day", 7:"last week", 30:"last month"})[f.days] || "";
  return [f.app && appName(f.app), f.site, when].filter(Boolean).join(" · ");
}
// The app, website and date fields shared by the History page and search results.
function historyFilterFields(f = historyFilter) {
  const custom = Boolean(f.from || f.to);
  return `<label>${TH("App")} <input name="app" class="hkrec" maxlength="120" list="historyApps" placeholder="${TH("Any app")}" value="${esc(f.app)}"></label>
      <label>${TH("Website")} <input name="site" class="hkrec" maxlength="253" list="historySites" placeholder="${TH("Any website")}" value="${esc(f.site)}"
        autocapitalize="off" spellcheck="false"></label>
      <label>${TH("Period")} <select name="days" class="hkrec">${[[0,T("Any time")],[1,T("Last day")],[7,T("Last week")],[30,T("Last month")],["custom",T("Choose dates")]].map(([value,label]) =>
        `<option value="${value}" ${(custom ? value === "custom" : f.days === value) ? "selected" : ""}>${label}</option>`).join("")}</select></label>
      <span class="history-dates" ${custom ? "" : "hidden"}><label>${TH("From")} <input name="from" type="date" class="hkrec" value="${esc(f.from)}"></label>
      <label>${TH("To")} <input name="to" type="date" class="hkrec" value="${esc(f.to)}"></label></span>
      <datalist id="historyApps"></datalist><datalist id="historySites"></datalist>`;
}
function wireHistoryFilterForm(form) {
  const dates = form.querySelector(".history-dates"), period = form.elements.days;
  period.addEventListener("change", () => { dates.hidden = period.value !== "custom"; if (!dates.hidden) form.elements.from.focus(); });
  // Suggestions from what History has seen; typing any other name still works.
  for (const [list, route] of [["#historyApps", "/api/history/apps"], ["#historySites", "/api/history/sites"]]) {
    api(route).then(names => {
      const target = form.querySelector(list);
      if (target?.isConnected) target.replaceChildren(...names.map(name => new Option(appName(name), name)));
    }).catch(() => {});
  }
  return () => {
    const custom = period.value === "custom";
    let from = custom ? form.elements.from.value : "", to = custom ? form.elements.to.value : "";
    if (from && to && to < from) [from, to] = [to, from];
    return {app:form.elements.app.value.trim(), site:form.elements.site.value.trim().toLowerCase(),
      days:custom ? 0 : Number(period.value), from, to};
  };
}
window.clearCapyWorkspaceFilters = () => {
  historyFilter = {...NO_HISTORY_FILTER};
  main.querySelectorAll("details:has([data-saved-options])").forEach(panel => panel.dispatchEvent(new Event("capy-clear-filters")));
};
function mountWorkspaceFilters(details, kind, read, apply) {
  const select = details.querySelector("[data-saved-options]"), status = details.querySelector("[data-filter-status]");
  let entries = {}, revision = 0;
  const bookmarks = details.querySelector("[data-bookmarks]");
  const bookmarkQuery = details.querySelector("[data-bookmark-query]");
  const filterBookmarks = () => {
    const query = bookmarkQuery.value.trim().toLocaleLowerCase();
    for (const row of bookmarks.children) row.hidden = !row.firstElementChild.textContent.toLocaleLowerCase().includes(query);
  };
  bookmarkQuery?.addEventListener("input", filterBookmarks);
  const run = async (label, body) => {
    const version = ++revision;
    try {
      const state = await api("/api/workspaces", body);
      if (!details.isConnected || !details.open || version !== revision) return;
      entries = state[kind] || {};
      select.replaceChildren(new Option(T("Choose a saved filter"), ""), ...Object.keys(entries).sort().map(name => new Option(name, name)));
      status.textContent = label;
      if (!bookmarks) return;
      bookmarks.replaceChildren();
      for (const [name, snapshot] of Object.entries(state.bookmarks || {})) {
        const row = document.createElement("li");
        const open = document.createElement("button"), remove = document.createElement("button");
        open.className = remove.className = "btn sm"; open.type = remove.type = "button";
        open.textContent = name; remove.textContent = "Remove";
        open.onclick = () => openViewer(snapshot.id, snapshot.ts);
        remove.setAttribute("aria-label", `Remove bookmark ${name}`);
        remove.onclick = () => run(T("Bookmark removed."), {kind:"bookmarks", action:"remove", name});
        row.append(open, remove); bookmarks.append(row);
      }
      filterBookmarks();
    } catch { if (details.isConnected) status.textContent = T("Unlock Capy or try loading the saved filters again."); }
  };
  details.addEventListener("capy-clear-filters", () => {
    revision++; entries = {}; select.replaceChildren(); status.textContent = "";
    bookmarks?.replaceChildren();
    if (bookmarkQuery) bookmarkQuery.value = "";
    const historyForm = details.querySelector("#historyFilterForm");
    if (historyForm) {
      for (const name of ["app", "site", "from", "to"]) historyForm.elements[name].value = "";
      historyForm.elements.days.value = "0"; historyForm.querySelector(".history-dates").hidden = true;
    }
    details.open = false;
  });
  details.addEventListener("toggle", () => { if (details.open) run(""); });
  details.addEventListener("capy-refresh-filters", () => { if (details.open) run(""); });
  select.onchange = () => { if (Object.hasOwn(entries, select.value)) apply(entries[select.value]); };
  details.querySelector("[data-filter-save]").onclick = () => {
    const name = prompt(T("Name this filter"));
    if (name?.trim()) run(T("Filter saved."), {kind, action:"save", name, value:read()});
  };
  details.querySelector("[data-filter-remove]").onclick = () => {
    if (select.value) run(T("Saved filter removed."), {kind, action:"remove", name:select.value});
  };
}

function appendHistoryCards(list, rows) {
  let grid = list.lastElementChild;
  for (const frame of rows) {
    const day = `${fmtDay(frame.ts)} · ${new Date(frame.ts * 1000).toLocaleTimeString([], {hour:"numeric"})}`;
    if (!grid || grid.dataset.group !== day) {
      const heading = document.createElement("h2");
      heading.textContent = day;
      grid = document.createElement("div");
      grid.className = "grid";
      grid.dataset.group = day;
      list.append(heading, grid);
    }
    grid.insertAdjacentHTML("beforeend", card(frame));
    list.dataset.oldest = frame.ts;
  }
  if (rows.length === 96) list.insertAdjacentHTML("beforeend", '<button class="btn more" id="more">Load older</button>');
}

// Screen history with no snapshots: paused, it offers to resume; otherwise it offers the apps Capy never records.
function historyEmptyState() {
  if (document.getElementById("toggle")?.dataset.paused) return emptyState({scene:"timeline", title:T("Screen history is paused"),
    text:T("Capy isn’t saving snapshots right now. Resume it and your day starts showing up here."),
    action:T("Resume screen history"), run:async event => {
      event.currentTarget.disabled = true;
      try { await setScreenHistoryPaused(false); } catch {}
      timeline();
    }});
  return emptyState({scene:"timeline", title:T("No snapshots yet"),
    text:T("Capy saves one whenever your screen changes. Keep working and your day shows up here."),
    action:T("Choose apps Capy skips"), run:() => openPrefsField("prefs-privacy", "pref-exclude_processes")});
}

async function timeline(append = false, selectedId = null) {
  if (!append) {
    setNav("timeline");
    main.innerHTML = `<section class="history-page" aria-labelledby="historyTitle"><div class="history-head"><h1 id="historyTitle">${TH("Screen history")}</h1><button type="button" class="btn sm" id="historyWeek">${TH("Where my time went")}</button></div><details id="historyFilters"><summary>${TH("Filters and bookmarks")}</summary>
      <form id="historyFilterForm" class="row">${historyFilterFields()}
      <button class="btn">${TH("Apply filter")}</button>${historyFiltered() ? '<button type="button" class="btn" data-filter-clear>Clear filter</button>' : ""}</form>
      <div class="row"><select class="hkrec" data-saved-options aria-label="${TH("Saved History filters")}"></select><button class="btn" data-filter-save>${TH("Save filter")}</button><button class="btn" data-filter-remove>${TH("Remove saved filter")}</button></div>
      <label>${TH("Find a bookmark")} <input type="search" class="hkrec" maxlength="80" data-bookmark-query></label>
      <ul data-bookmarks class="chat-detail-sources" aria-label="${TH("Snapshot bookmarks")}"></ul><p role="status" data-filter-status></p></details><div class="history-list"></div>
      <section class="rewind-dock" aria-label="${TH("Rewind history")}" hidden></section></section>`;
    $("#historyWeek").onclick = () => showTimeSpent("");
    const form = $("#historyFilterForm");
    const read = wireHistoryFilterForm(form);
    const apply = filter => { historyFilter = {...NO_HISTORY_FILTER, ...filter}; timeline(); };
    form.onsubmit = event => { event.preventDefault(); apply(read()); };
    form.querySelector("[data-filter-clear]")?.addEventListener("click", () => apply(NO_HISTORY_FILTER));
    mountWorkspaceFilters($("#historyFilters"), "history", read, apply);
    if (historyFiltered()) $("#historyFilters").open = true;
  }
  const list = main.querySelector(".history-list");
  if (!list || list.dataset.loading) return;
  const more = list.querySelector("#more");
  if (more) more.disabled = true;
  list.dataset.loading = "1";
  try {
    const before = append && list.dataset.oldest;
    const filter = historyFilterQuery();
    const rows = await api(`/api/timeline?limit=96${before ? `&before=${before}` : ""}${filter}`);
    if (!list.isConnected) return;
    more?.remove();
    if (!rows.length && !append) {
      if (filter) list.innerHTML = `<div class="empty">${TH("No snapshots match this filter.")}</div>`;
      else list.replaceChildren(historyEmptyState());
      return;
    }
    appendHistoryCards(list, rows);
    if (!append && !filter) mountRewind(list.nextElementSibling, selectedId);
  } catch {
    if (!list.isConnected) return;
    if (!append) {
      list.innerHTML = '<div class="empty"><button class="btn" type="button">Open screen history</button></div>';
      list.querySelector("button").onclick = () => timeline();
    }
  } finally {
    delete list.dataset.loading;
    if (more?.isConnected) more.disabled = false;
  }
}
window.currentHistorySelection = () => rewindMoment?.id ?? null;

async function mountRewind(dock, selectedId) {
  const revision = navRevision;
  let data;
  try { data = await api("/api/rewind"); }
  catch {
    if (dock.isConnected) {
      dock.hidden = false;
      dock.innerHTML = '<button class="btn" type="button">Reload Rewind</button>';
      dock.firstElementChild.onclick = () => { dock.hidden = true; mountRewind(dock, selectedId); };
    }
    return;
  }
  const frames = data.frames;
  if (!dock.isConnected || revision !== navRevision || !frames.length) return;
  const pos = new Map(frames.map(([id], i) => [id, i]));
  const time = ts => new Date(ts * 1000);
  const firstDay = time(frames[0][1]).toDateString();
  const oneDay = firstDay === time(frames.at(-1)[1]).toDateString();
  const endLabel = ts => oneDay ? fmtTime(ts) : time(ts).toLocaleDateString([], {month:"short",day:"numeric"});
  dock.innerHTML = `<div class="rewind-head"><b>${TH("Rewind")}</b><div class="rewind-moment"></div>
    <details class="rewind-search"><summary aria-label="${TH("Search the timeline")}" title="${TH("Search the timeline")}">${icon("search")}</summary>
      <div class="rewind-options"><input id="rwq" class="hkrec" type="search" aria-label="${TH("Find a moment")}" placeholder="${TH("Find a moment…")}">
      <button type="button" class="btn" id="rwnext" disabled>${TH("Next match")}</button>
      <small class="rewind-markers"><span>${TH("Meeting")}</span><span>${TH("Clipboard")}</span><span>${TH("Search match")}</span></small></div></details></div>
    <div class="rewind-controls"><button type="button" class="rewind-preview" id="rwopen" title="${TH("Open selected snapshot")}" aria-label="${TH("Open selected snapshot")}"><img id="rwimg" alt=""></button>
    <div class="rewind-track"><div class="rewind-selection"><b id="rwwhen"></b><span id="rwapp"></span></div>
    <div class="rewind-line"><canvas aria-hidden="true"></canvas><span class="rewind-cursor" aria-hidden="true"></span>
    <input id="rwr" aria-label="${TH("Snapshot timeline")}" type="range" min="0" max="${frames.length - 1}" value="${pos.get(selectedId) ?? frames.length - 1}"></div>
    <div class="rewind-ends" aria-hidden="true"><span>${esc(endLabel(frames[0][1]))}</span><span>${esc(endLabel(frames.at(-1)[1]))}</span></div></div>
    <button class="btn rewind-play" id="rwplay" type="button" aria-label="${TH("Play history")}" title="${TH("Play history")}">${icon("play")}</button></div>`;
  dock.hidden = false;
  const get = selector => dock.querySelector(selector);
  const range = get("#rwr"), canvas = get("canvas"), play = get("#rwplay"), query = get("#rwq"), next = get("#rwnext");
  const colors = new Map();
  const runs = [];
  const days = [];
  let nextDay = 0;
  frames.forEach(([, ts, app], i) => {
    if (!colors.has(app)) {
      let hue = 0;
      for (const ch of app || "?") hue = (hue * 31 + ch.charCodeAt(0)) % 360;
      colors.set(app, `hsl(${hue} 48% 57%)`);
    }
    if (!i || frames[i-1][2] !== app) runs.push([i, colors.get(app)]);
    if (ts >= nextDay) {
      if (i) days.push(i);
      const midnight = time(ts);
      midnight.setHours(24, 0, 0, 0);
      nextDay = midnight.getTime() / 1000;
    }
  });
  function indexAt(ts) {
    let lo = 0, hi = frames.length - 1;
    while (lo < hi) {
      const mid = Math.floor((lo + hi) / 2);
      if (frames[mid][1] < ts) lo = mid + 1; else hi = mid;
    }
    return lo;
  }
  let matches = [], playing = 0, debounceId = 0, searchVersion = 0;
  function draw() {
    const width = Math.round(canvas.clientWidth * devicePixelRatio), height = Math.round(canvas.clientHeight * devicePixelRatio);
    if (!width || !height) return;
    canvas.width = width; canvas.height = height;
    const g = canvas.getContext("2d"), x = i => i / frames.length * width;
    runs.forEach(([start,color], i) => {
      g.fillStyle = color;
      g.fillRect(x(start), height*.27, Math.max(1,x(runs[i+1]?.[0] ?? frames.length)-x(start)), height*.46);
    });
    g.fillStyle = "#d7dce9";
    days.forEach(i => g.fillRect(x(i), 0, devicePixelRatio, height));
    g.fillStyle = "#f395aa";
    data.meetings.forEach(m => g.fillRect(x(indexAt(m.start)), 0, Math.max(3,x(indexAt(m.end))-x(indexAt(m.start))), height*.25));
    g.fillStyle = "#57cba7";
    data.clips.forEach(([,ts]) => g.fillRect(x(indexAt(ts)), height*.75, 2*devicePixelRatio, height*.25));
    g.fillStyle = "#f4c666";
    matches.forEach(i => g.fillRect(x(i), 0, 2*devicePixelRatio, height));
  }
  let revealTimer = 0, selectionVersion = 0;
  async function reveal(i, version) {
    if (!dock.isConnected || version !== selectionVersion) return;
    const [id] = frames[i];
    let list = dock.previousElementSibling;
    const selector = `.card[data-id="${id}"]`;
    let selected = list.querySelector(selector);
    if (!selected) {
      // Jump directly to the selected period, without walking every intervening page.
      const anchor = Math.min(i + 8, frames.length - 1);
      const before = anchor === frames.length - 1 ? "" : `&before=${frames[anchor][1] + .1}`;
      let rows;
      try { rows = await api("/api/timeline?limit=96" + before); }
      catch { return; }
      if (!dock.isConnected || version !== selectionVersion || !rows.some(f => f.id === id)) return;
      const replacement = document.createElement("div");
      replacement.className = "history-list";
      appendHistoryCards(replacement, rows);
      list.replaceWith(replacement);
      list = replacement;
      selected = list.querySelector(selector);
    }
    list.querySelector('[aria-current="true"]')?.removeAttribute("aria-current");
    selected.setAttribute("aria-current", "true");
    const rect = selected.getBoundingClientRect();
    const top = document.querySelector(".content > header").getBoundingClientRect().bottom + 8;
    const bottom = dock.getBoundingClientRect().top - 8;
    if (rect.top < top || rect.bottom > bottom) {
      window.scrollBy(0, rect.top - top - Math.max(0, (bottom - top - rect.height) / 2));
    }
  }
  function select(i, follow = true) {
    range.value = i;
    const version = ++selectionVersion;
    clearTimeout(revealTimer);
    if (follow) revealTimer = setTimeout(() => reveal(i, version), 85);
    const [id, ts, app] = frames[i];
    rewindMoment = {id, ts, host:get(".rewind-moment"), revision, stop};
    syncMoment();
    const label = fmtFull(ts);
    get("#rwwhen").textContent = label;
    get("#rwapp").textContent = appName(app);
    get("#rwimg").src = snapshotImageUrl(id, ts, true);
    range.setAttribute("aria-valuetext", [label,appName(app)].filter(Boolean).join(", "));
    dock.style.setProperty("--rewind-position", (frames.length === 1 ? .5 : i / (frames.length - 1)) * 100 + "%");
  }
  function stop() {
    clearInterval(playing); playing = 0;
    play.innerHTML = icon("play"); play.title = T("Play history"); play.setAttribute("aria-label", play.title);
  }
  play.disabled = frames.length < 2;
  play.onclick = () => {
    if (playing) return stop();
    if (+range.value === frames.length - 1) select(0);
    play.innerHTML = icon("pause"); play.title = T("Pause history"); play.setAttribute("aria-label", play.title);
    playing = setInterval(() => {
      if (!dock.isConnected) return stop();
      select(+range.value + 1);
      if (+range.value === frames.length - 1) stop();
    }, 350);
  };
  range.oninput = () => { stop(); select(+range.value); };
  get("#rwopen").onclick = () => { stop(); const [id, ts] = frames[+range.value]; openViewer(id, ts); };
  const search = get(".rewind-search");
  search.ontoggle = () => { if (search.open) query.focus(); };
  query.oninput = () => {
    clearTimeout(debounceId);
    const version = ++searchVersion, term = query.value.trim();
    matches = []; next.disabled = true; next.textContent = T("Next match"); draw();
    if (!term) return;
    debounceId = setTimeout(async () => {
      try {
        const hits = await api(`/api/search?q=${encodeURIComponent(term)}`);
        if (!dock.isConnected || version !== searchVersion) return;
        matches = hits.map(h => pos.get(h.id)).filter(i => i !== undefined).sort((a,b) => a-b);
        next.disabled = !matches.length;
        next.textContent = matches.length ? `Next match (${matches.length})` : T("No matches");
        draw();
      } catch {
        if (dock.isConnected && version === searchVersion) next.textContent = T("Search unavailable");
      }
    }, 300);
  };
  next.onclick = () => { if (matches.length) { stop(); select(matches.find(i => i > +range.value) ?? matches[0]); } };
  const resize = new ResizeObserver(draw); resize.observe(canvas);
  const removal = new MutationObserver(() => {
    if (!dock.isConnected) { clearInterval(playing); clearTimeout(debounceId); clearTimeout(revealTimer); resize.disconnect(); removal.disconnect(); }
  });
  removal.observe(main, {childList:true});
  select(+range.value, selectedId != null);
  dock.previousElementSibling.querySelector(`.card[data-id="${frames[+range.value][0]}"]`)?.setAttribute("aria-current", "true");
}

// ---------------------------------------------------------------- search / ask
async function doSearch(q) {
  main.innerHTML = `<div class="empty"><span class="spinner"></span>${TH("Searching…")}</div>`;
  const pending = main.firstElementChild;
  let rows;
  try { rows = await api(`/api/search?q=${encodeURIComponent(q)}${historyFilterQuery()}`); }
  catch { if (pending.isConnected) pending.textContent = T("Couldn’t search History. Check the filter and try again."); return; }
  if (!pending.isConnected) return;
  const summary = historyFilterSummary();
  const filters = `<details class="search-filters" ${summary ? "open" : ""}><summary>${summary ? `Filtered: ${esc(summary)}` : T("Filter by app, website or date")}</summary>
    <form class="row" data-search-filter>${historyFilterFields()}<button class="btn">${TH("Apply")}</button>${summary ? '<button type="button" class="btn" data-filter-clear>Clear</button>' : ""}</form></details>`;
  const badge = (m) => `<span class="badge ${m}">${m === "both" ? "keyword + meaning" : m}</span>`;
  const within = summary ? " with this filter" : "";
  main.innerHTML = filters + (rows.length
    ? `<h2>${rows.length} results for “${esc(q)}”${within}</h2><div class="grid">${rows.map((f) => card(f, badge(f.match))).join("")}</div>`
    : `<div class="empty">Nothing found for “${esc(q)}”${within}.</div>`);
  const form = main.querySelector("[data-search-filter]"), read = wireHistoryFilterForm(form);
  form.onsubmit = event => { event.preventDefault(); historyFilter = read(); doSearch(q); };
  form.querySelector("[data-filter-clear]")?.addEventListener("click", () => { historyFilter = {...NO_HISTORY_FILTER}; doSearch(q); });
}

async function doAsk(q) {
  main.innerHTML = `<div class="answer"><span class="spinner"></span>${TH("Searching saved history…")}</div>`;
  const pending = main.firstElementChild;
  try {
    const r = await api("/api/ask", { q });
    if (!pending.isConnected) return;
    const text = esc(r.answer).replace(/\[#(\d+)\]/g, (m, id) => `<a data-id="${id}">[#${id}]</a>`);
    const foot = r.seconds ? `<div class="foot">${TH("Answered from saved history")}</div>` : "";
    main.innerHTML = `<div class="answer">${text}${foot}</div>` +
      (r.sources?.length ? `<h2>${TH("Snapshots used")}</h2><div class="grid">${r.sources.map((f) => card(f, `<span class="badge">#${f.id}</span>`)).join("")}</div>` : "");
  } catch (e) {
    if (pending.isConnected) pending.textContent = T("Couldn’t answer the History question. Try again.");
  }
}

// ---------------------------------------------------------------- files
const KIND = { pdf: "PDF", word: "DOC", slides: "PPT", sheet: "XLS", text: "TXT", image: "IMG", other: "FILE" };
const fmtSize = (b) => b > 1e6 ? `${(b / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(b / 1e3))} KB`;
const fmtDate = (ts) => new Date(ts * 1000).toLocaleDateString([], { year: "numeric", month: "short", day: "numeric" });

async function doFiles(q) {
  main.innerHTML = `<div class="empty"><span class="spinner"></span>${TH("Searching your files…")}</div>`;
  const [r, st] = await Promise.all([api(`/api/files?q=${encodeURIComponent(q)}`), api("/api/files/status")]);
  const badge = (m) => `<span class="badge ${m === "both" ? "both" : m === "meaning" || m === "looks like" ? "meaning" : ""}">${m === "both" ? "keyword + meaning" : esc(m)}</span>`;
  let html = "";
  if (r.files.length) {
    html += `<h2>Documents & files · ${r.files.length}</h2><div class="docs">` + r.files.map((f) => `
      <div class="doc" data-file="${f.id}">
        <div class="icon ${f.kind}">${KIND[f.kind] || "FILE"}</div>
        <div class="body">
          <div class="name" data-open="${f.id}">${esc(f.name)}</div>
          <div class="where">${esc(f.folder)} · ${fmtSize(f.size)} · ${fmtDate(f.mtime)} · ${badge(f.match)}</div>
          ${f.snippet ? `<div class="snip">${esc(f.snippet).replace(/\[\[/g, "<mark>").replace(/\]\]/g, "</mark>")}</div>` : ""}
        </div>
        <div class="acts"><button class="btn" data-open="${f.id}">${TH("Open")}</button><button class="btn" data-reveal="${f.id}">${TH("Show in folder")}</button></div>
      </div>`).join("") + `</div>`;
  }
  if (r.images.length) {
    html += `<h2>Images · ${r.images.length}</h2><div class="grid">` + r.images.map((f) => `
      <div class="card" data-open="${f.id}">
        <img loading="lazy" src="/api/files/thumb/${f.id}" alt="">
        <div class="meta"><div class="t"><span>${fmtDate(f.mtime)}</span>${badge(f.match)}</div>
        <div class="title">${esc(f.name)}</div>
        <div class="t"><span></span><span><button class="btn" data-editfile="${f.id}" data-name="${esc(f.name)}" style="padding:3px 9px;font-size:12px">${TH("Edit")}</button>
        <button class="btn" data-upscale="${f.id}" style="padding:3px 9px;font-size:12px">${TH("Upscale")}</button></span></div></div></div>`).join("") + `</div>`;
  }
  const idx = st.state === "indexing" ? ` · indexing ${st.done}/${st.total} (${esc(st.current)})` : st.total ? ` · ${st.total} files indexed` : "";
  main.innerHTML = (html || `<div class="empty">No files match “${esc(q)}”.</div>`) +
    `<div class="empty" style="padding:16px 0">Searching ${esc((st.roots || []).join(", "))}${idx}</div>`;
}

// ---------------------------------------------------------------- image inputs

function wireImagePicker(drop, input, select) {
  drop.setAttribute("role", "button");
  drop.tabIndex = 0;
  drop.onclick = e => { if (e.target !== input) input.click(); };
  drop.onkeydown = e => {
    if (e.target === drop && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); input.click(); }
  };
  input.onchange = () => {
    const file = input.files[0];
    input.value = "";
    if (file) select(file, file.name);
  };
  drop.ondragover = e => { e.preventDefault(); drop.classList.add("over"); };
  drop.ondragleave = () => drop.classList.remove("over");
  drop.ondrop = e => {
    e.preventDefault(); drop.classList.remove("over");
    const file = e.dataTransfer.files[0];
    if (file) select(file, file.name);
  };
}

// Compatibility with indexed-image links and older tool launchers.
function showUpscale() {
  const options = $("#edupoptions");
  if (!options) return showEditor(true);
  setNav("edit");
  options.open = true;
  $("#edscale").focus();
}

function upscaleIndexed(id) {
  if (!/^\d+$/.test(id)) return showUpscale();
  return editFromUrl(`/api/files/raw/${id}`, null, true);
}
