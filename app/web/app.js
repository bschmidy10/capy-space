"use strict";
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

async function api(path, body) {
  const opt = body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json", "X-MyRecall": "1" }, body: JSON.stringify(body) };
  const r = await fetch(path, opt);
  if (!r.ok) throw new Error((await r.text()) || r.status);
  return r.json();
}

function snapshotImageUrl(id, capturedAt, thumbnail = false) {
  return `/img/${id}${thumbnail ? "_t" : ""}?captured_at=${encodeURIComponent(capturedAt)}`;
}

async function readToolAnswer(response, render) {
  if (!response.ok || !response.body) throw new Error("Answer unavailable");
  const reader = response.body.getReader(), decoder = new TextDecoder();
  let answer = "";
  for (;;) {
    const {value, done} = await reader.read();
    if (done) break;
    answer += decoder.decode(value, {stream:true});
    render(answer);
  }
  answer += decoder.decode();
  if (!answer.trim()) throw new Error("Empty answer");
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
  return `<label>App <input name="app" class="hkrec" maxlength="120" list="historyApps" placeholder="Any app" value="${esc(f.app)}"></label>
      <label>Website <input name="site" class="hkrec" maxlength="253" list="historySites" placeholder="Any website" value="${esc(f.site)}"
        autocapitalize="off" spellcheck="false"></label>
      <label>Period <select name="days" class="hkrec">${[[0,"Any time"],[1,"Last day"],[7,"Last week"],[30,"Last month"],["custom","Choose dates"]].map(([value,label]) =>
        `<option value="${value}" ${(custom ? value === "custom" : f.days === value) ? "selected" : ""}>${label}</option>`).join("")}</select></label>
      <span class="history-dates" ${custom ? "" : "hidden"}><label>From <input name="from" type="date" class="hkrec" value="${esc(f.from)}"></label>
      <label>To <input name="to" type="date" class="hkrec" value="${esc(f.to)}"></label></span>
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
      select.replaceChildren(new Option("Choose a saved filter", ""), ...Object.keys(entries).sort().map(name => new Option(name, name)));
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
        remove.onclick = () => run("Bookmark removed.", {kind:"bookmarks", action:"remove", name});
        row.append(open, remove); bookmarks.append(row);
      }
      filterBookmarks();
    } catch { if (details.isConnected) status.textContent = "Unlock Capy or try loading the saved filters again."; }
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
    const name = prompt("Name this filter");
    if (name?.trim()) run("Filter saved.", {kind, action:"save", name, value:read()});
  };
  details.querySelector("[data-filter-remove]").onclick = () => {
    if (select.value) run("Saved filter removed.", {kind, action:"remove", name:select.value});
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

async function timeline(append = false, selectedId = null) {
  if (!append) {
    setNav("timeline");
    main.innerHTML = `<section class="history-page" aria-labelledby="historyTitle"><h1 id="historyTitle">Screen history</h1><details id="historyFilters"><summary>Filters and bookmarks</summary>
      <form id="historyFilterForm" class="row">${historyFilterFields()}
      <button class="btn">Apply filter</button>${historyFiltered() ? '<button type="button" class="btn" data-filter-clear>Clear filter</button>' : ""}</form>
      <div class="row"><select class="hkrec" data-saved-options aria-label="Saved History filters"></select><button class="btn" data-filter-save>Save filter</button><button class="btn" data-filter-remove>Remove saved filter</button></div>
      <label>Find a bookmark <input type="search" class="hkrec" maxlength="80" data-bookmark-query></label>
      <ul data-bookmarks class="chat-detail-sources" aria-label="Snapshot bookmarks"></ul><p role="status" data-filter-status></p></details><div class="history-list"></div>
      <section class="rewind-dock" aria-label="Rewind history" hidden></section></section>`;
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
      list.innerHTML = `<div class="empty">${filter ? "No snapshots match this filter." : "No snapshots yet. Capy Space saves one whenever your screen changes."}</div>`;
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
  dock.innerHTML = `<div class="rewind-head"><b>Rewind</b><div class="rewind-moment"></div>
    <details class="rewind-search"><summary aria-label="Search the timeline" title="Search the timeline">${icon("search")}</summary>
      <div class="rewind-options"><input id="rwq" class="hkrec" type="search" aria-label="Find a moment" placeholder="Find a moment…">
      <button type="button" class="btn" id="rwnext" disabled>Next match</button>
      <small class="rewind-markers"><span>Meeting</span><span>Clipboard</span><span>Search match</span></small></div></details></div>
    <div class="rewind-controls"><button type="button" class="rewind-preview" id="rwopen" title="Open selected snapshot" aria-label="Open selected snapshot"><img id="rwimg" alt=""></button>
    <div class="rewind-track"><div class="rewind-selection"><b id="rwwhen"></b><span id="rwapp"></span></div>
    <div class="rewind-line"><canvas aria-hidden="true"></canvas><span class="rewind-cursor" aria-hidden="true"></span>
    <input id="rwr" aria-label="Snapshot timeline" type="range" min="0" max="${frames.length - 1}" value="${pos.get(selectedId) ?? frames.length - 1}"></div>
    <div class="rewind-ends" aria-hidden="true"><span>${esc(endLabel(frames[0][1]))}</span><span>${esc(endLabel(frames.at(-1)[1]))}</span></div></div>
    <button class="btn rewind-play" id="rwplay" type="button" aria-label="Play history" title="Play history">${icon("play")}</button></div>`;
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
    play.innerHTML = icon("play"); play.title = "Play history"; play.setAttribute("aria-label", play.title);
  }
  play.disabled = frames.length < 2;
  play.onclick = () => {
    if (playing) return stop();
    if (+range.value === frames.length - 1) select(0);
    play.innerHTML = icon("pause"); play.title = "Pause history"; play.setAttribute("aria-label", play.title);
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
    matches = []; next.disabled = true; next.textContent = "Next match"; draw();
    if (!term) return;
    debounceId = setTimeout(async () => {
      try {
        const hits = await api(`/api/search?q=${encodeURIComponent(term)}`);
        if (!dock.isConnected || version !== searchVersion) return;
        matches = hits.map(h => pos.get(h.id)).filter(i => i !== undefined).sort((a,b) => a-b);
        next.disabled = !matches.length;
        next.textContent = matches.length ? `Next match (${matches.length})` : "No matches";
        draw();
      } catch {
        if (dock.isConnected && version === searchVersion) next.textContent = "Search unavailable";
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
  main.innerHTML = `<div class="empty"><span class="spinner"></span>Searching…</div>`;
  const pending = main.firstElementChild;
  let rows;
  try { rows = await api(`/api/search?q=${encodeURIComponent(q)}${historyFilterQuery()}`); }
  catch { if (pending.isConnected) pending.textContent = "Couldn’t search History. Check the filter and try again."; return; }
  if (!pending.isConnected) return;
  const summary = historyFilterSummary();
  const filters = `<details class="search-filters" ${summary ? "open" : ""}><summary>${summary ? `Filtered: ${esc(summary)}` : "Filter by app, website or date"}</summary>
    <form class="row" data-search-filter>${historyFilterFields()}<button class="btn">Apply</button>${summary ? '<button type="button" class="btn" data-filter-clear>Clear</button>' : ""}</form></details>`;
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
  main.innerHTML = `<div class="answer"><span class="spinner"></span>Searching saved history…</div>`;
  const pending = main.firstElementChild;
  try {
    const r = await api("/api/ask", { q });
    if (!pending.isConnected) return;
    const text = esc(r.answer).replace(/\[#(\d+)\]/g, (m, id) => `<a data-id="${id}">[#${id}]</a>`);
    const foot = r.seconds ? `<div class="foot">Answered from saved history</div>` : "";
    main.innerHTML = `<div class="answer">${text}${foot}</div>` +
      (r.sources?.length ? `<h2>Snapshots used</h2><div class="grid">${r.sources.map((f) => card(f, `<span class="badge">#${f.id}</span>`)).join("")}</div>` : "");
  } catch (e) {
    if (pending.isConnected) pending.textContent = "Couldn’t answer the History question. Try again.";
  }
}

// ---------------------------------------------------------------- files
const KIND = { pdf: "PDF", word: "DOC", slides: "PPT", sheet: "XLS", text: "TXT", image: "IMG", other: "FILE" };
const fmtSize = (b) => b > 1e6 ? `${(b / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(b / 1e3))} KB`;
const fmtDate = (ts) => new Date(ts * 1000).toLocaleDateString([], { year: "numeric", month: "short", day: "numeric" });

async function doFiles(q) {
  main.innerHTML = `<div class="empty"><span class="spinner"></span>Searching your files…</div>`;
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
        <div class="acts"><button class="btn" data-open="${f.id}">Open</button><button class="btn" data-reveal="${f.id}">Show in folder</button></div>
      </div>`).join("") + `</div>`;
  }
  if (r.images.length) {
    html += `<h2>Images · ${r.images.length}</h2><div class="grid">` + r.images.map((f) => `
      <div class="card" data-open="${f.id}">
        <img loading="lazy" src="/api/files/thumb/${f.id}" alt="">
        <div class="meta"><div class="t"><span>${fmtDate(f.mtime)}</span>${badge(f.match)}</div>
        <div class="title">${esc(f.name)}</div>
        <div class="t"><span></span><span><button class="btn" data-editfile="${f.id}" data-name="${esc(f.name)}" style="padding:3px 9px;font-size:12px">Edit</button>
        <button class="btn" data-upscale="${f.id}" style="padding:3px 9px;font-size:12px">Upscale</button></span></div></div></div>`).join("") + `</div>`;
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

// ---------------------------------------------------------------- create (text-to-image)
const cr = { engine: "fast", style: "none", count: 1, size: 768, prompt: "", seed: -1, poll: null,
  starting:false, job:null };
const STYLE_LABELS = { none: "No style", photo: "Photo", cinematic: "Cinematic", oil: "Oil painting", watercolor: "Watercolor",
  anime: "Anime", "3d": "3D render", pixel: "Pixel art", sketch: "Sketch" };

function genCard(im) {
  return `<div class="card" data-gen="${esc(im.name)}"><img loading="lazy" src="/api/create/img/${encodeURIComponent(im.name)}" alt="">
    <div class="meta"><div class="t"><span>${esc(im.model || "")}${im.seconds ? ` · ${im.seconds}s` : ""}</span><span>seed ${esc(im.seed ?? "")}</span></div>
    <div class="title" title="${esc(im.prompt || "")}">${esc(im.prompt || "")}</div>
    <div class="acts"><button class="btn" data-genedit="${esc(im.name)}">Edit</button><button class="btn" data-genup="${esc(im.name)}">Upscale</button><button class="btn" data-genreveal="${esc(im.name)}">Show in folder</button>
    <button class="btn" data-genseed="${esc(im.seed ?? -1)}">Reuse seed</button>
    <a class="btn" href="/api/create/img/${encodeURIComponent(im.name)}?clean=1" download="capy-image.png">Download without metadata</a></div></div></div>`;
}

async function showCreate(openJob = null) {
  setNav("create");
  main.innerHTML = '<div class="empty" role="status">Opening Image Creator…</div>';
  const loading = main.firstElementChild;
  let info;
  try { info = await api("/api/create/info"); }
  catch {
    if (loading.isConnected) {
      loading.innerHTML = 'Couldn’t load Image Creator. <button class="btn">Try again</button>';
      loading.querySelector("button").onclick = () => showCreate(openJob);
    }
    return;
  }
  if (!loading.isConnected) return;
  const eng = info.engines;
  const engines = [["fast", "Fast (512 × 512)"], ["best", "Standard"], ["light", "Lower memory"]]
    .filter(([engine]) => eng[engine]);
  if (!eng[cr.engine]) {
    cr.engine = engines[0]?.[0] || "best";
    cr.count = 1;
  }
  const ready = !!eng[cr.engine];
  const seg = (key, opts) => `<span class="seg">${opts.map(([v, l]) =>
    `<button data-c${key}="${v}" class="${String(cr[key]) === String(v) ? "on" : ""}">${l}</button>`).join("")}</span>`;
  main.innerHTML = `<div class="create"><h1>Image Creator</h1>
    <label for="cprompt" class="sr-only">Image description</label><textarea id="cprompt" placeholder="Describe the image you want to create">${esc(cr.prompt)}</textarea>
    <div class="row"><label for="cstyle">Style</label><select id="cstyle" class="btn">
      ${Object.entries(STYLE_LABELS).map(([value,label]) =>
        `<option value="${value}" ${cr.style === value ? "selected" : ""}>${label}</option>`).join("")}</select></div>
    <div class="row">
      <button class="btn go" id="cgo" ${ready ? "" : "disabled"}>Create</button>
      ${isNativeMacApp() ? '<button class="btn" id="csetup">Media setup</button>' : ""}
    </div>
    <details class="create-options" ${ready ? "" : "hidden"}><summary>Image options</summary>
    <div class="row"><button class="btn" id="cenh">Suggest prompt details</button><span id="cenhst" role="status"></span></div>
    ${engines.length > 1 ? `<div class="eng" aria-label="Rendering mode">${engines.map(([engine, label]) =>
      `<button type="button" data-ceng="${engine}" class="${cr.engine === engine ? "on" : ""}" aria-pressed="${cr.engine === engine}">${label}</button>`).join("")}</div>` : ""}
    <div class="row">Images ${seg("count", cr.engine === "fast" ? [[1, "1"], [2, "2"], [4, "4"]] : [[1, "1"], [2, "2"]])}
      ${cr.engine !== "fast" ? `Size ${seg("size", [[512, "512"], [768, "768"], [1024, "1024"]])}` : ""}
      <label for="cseed">Seed</label> <input type="number" id="cseed" value="${cr.seed}" style="width:120px" title="-1 = random">
      <button class="btn" id="cpreview" ${ready ? "" : "disabled"}>Quick preview</button>
      <label><input type="checkbox" id="conac" ${cr.onAC ? "checked" : ""}> Wait until plugged in</label></div>
    ${cr.engine === "fast" ? `<div class="row">Avoid <input type="text" id="cneg" placeholder="(optional) things to leave out, e.g. text, watermark" style="flex:1"></div>` : ""}
    </details>
    <div id="cstatus" role="status" tabindex="-1">${ready ? "" : esc(info.setup || "No image engine is available.")}</div><div class="grid gen" id="cres"></div>
    <h2>Recent creations</h2><div class="grid gen" id="crecent"></div></div>`;
  const prompt = $("#cprompt");
  $("#cprompt").addEventListener("input", (e) => (cr.prompt = e.target.value));
  $("#cprompt").addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) $("#cgo").click(); });
  $("#cstyle").onchange = e => { cr.style = e.target.value; };
  main.querySelectorAll("[data-ceng],[data-ccount],[data-csize]").forEach((b) => b.addEventListener("click", () => {
    const d = b.dataset;
    if (d.ceng) {
      cr.engine = d.ceng;
      cr.count = 1;
      return showCreate().then(() => {
        const choice = main.querySelector(`[data-ceng="${d.ceng}"]`);
        if (choice) { choice.closest("details").open = true; choice.focus(); }
      });
    }
    if (d.ccount) cr.count = +d.ccount; if (d.csize) cr.size = +d.csize;
    b.parentElement.querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b));
  }));
  $("#cenh").addEventListener("click", async () => {
    const p = prompt.value.trim(), feedback = $("#cenhst");
    if (!p) return;
    feedback.innerHTML = `<span class="spinner"></span>Suggesting prompt details…`;
    try {
      const r = await api("/api/create/enhance", {prompt:p});
      if (!prompt.isConnected || prompt.value.trim() !== p) { feedback.textContent = ""; return; }
      prompt.value = cr.prompt = r.prompt; feedback.textContent = "Done - edit it if you like.";
    } catch { feedback.textContent = "Couldn’t enhance the prompt. Try again."; }
  });
  $("#cgo").onclick = () => startCreate(false);
  $("#cpreview").onclick = () => startCreate(true);
  $("#conac").onchange = e => { cr.onAC = e.target.checked; };
  $("#csetup")?.addEventListener("click", () => window.chrome?.webview?.postMessage("media-setup"));
  if (typeof openJob === "string" && /^[0-9a-f]{12}$/.test(openJob)) {
    cr.job = openJob;
    $("#cstatus").focus();
  }
  if (cr.starting || cr.job) $("#cgo").disabled = $("#cpreview").disabled = true;
  if (cr.job) pollCreate(cr.job, $("#cstatus"));
  loadRecentCreations($("#crecent"));
}

async function loadRecentCreations(gallery) {
  try {
    const recent = await api("/api/create/recent");
    if (gallery.isConnected) gallery.innerHTML = recent.length ? recent.map(genCard).join("") : '<div class="empty">No recent creations.</div>';
  } catch { if (gallery.isConnected) gallery.textContent = "Recent creations are unavailable."; }
}

async function startCreate(preview = false) {
  if (cr.starting || cr.job) return;
  cr.prompt = $("#cprompt").value.trim(); cr.seed = +($("#cseed").value || -1);
  if (!cr.prompt) return $("#cprompt").focus();
  cr.starting = true;
  $("#cgo").disabled = $("#cpreview").disabled = true;
  try {
    const job = await api("/api/create", { prompt: cr.prompt, engine: cr.engine, style: cr.style, count: cr.count,
      size: cr.size, seed: cr.seed, negative: $("#cneg") ? $("#cneg").value : "", preview, on_ac:!!cr.onAC });
    cr.job = job.id;
    if ($("#cstatus")) pollCreate(job.id, $("#cstatus"));
  } catch {
    const status = $("#cstatus");
    if (status) { status.textContent = "Couldn’t start creation. Try again."; $("#cgo").disabled = $("#cpreview").disabled = false; }
  } finally { cr.starting = false; }
}

function bindImageCancel(button, jobId) {
  button.textContent = "Cancel";
  button.hidden = false;
  button.disabled = false;
  button.onclick = async () => {
    button.disabled = true;
    button.textContent = "Cancelling…";
    try { await api("/api/create/cancel", {id:jobId}); }
    catch {
      button.textContent = "Retry cancellation";
      button.disabled = false;
    }
  };
}

async function pollCreate(id, status) {
  if (!status.isConnected || cr.job !== id) return;
  clearTimeout(cr.poll);
  let j;
  try { j = await api(`/api/create/job/${id}`); } catch {
    if (status.isConnected && cr.job === id) {
      status.innerHTML = 'Couldn’t check this job. <button class="btn">Check again</button>';
      status.querySelector("button").onclick = e => { e.currentTarget.disabled = true; pollCreate(id, status); };
    }
    return;
  }
  if (!status.isConnected || cr.job !== id) return;
  const pct = Math.round((j.progress || 0) * 100), secs = Math.round(Date.now() / 1000 - j.started);
  if (j.status === "running" || j.status === "queued") {
    if (!status.querySelector("#ccancel")) {
      status.innerHTML = '<div class="row"><span class="spinner"></span><span data-progress></span><button class="btn" id="ccancel">Cancel</button></div><div class="prog"><div></div></div>';
      bindImageCancel(status.querySelector("#ccancel"), id);
    }
    status.querySelector("[data-progress]").textContent = j.status === "queued" ? (j.phase === "waiting for power" ? "Waiting for power" : "Queued") :
      `Generating · ${j.phase || ""} · ${pct}% · ${secs}s`;
    status.querySelector(".prog div").style.setProperty("--progress", String(Math.min(100, Math.max(0, pct)) / 100));
    $("#cres").innerHTML = (j.images || []).map((im) => genCard({ ...im, prompt: j.prompt })).join("");
    cr.poll = setTimeout(() => pollCreate(id, status), j.engine === "fast" ? 400 : 1500);
    return;
  }
  cr.job = null;
  $("#cgo").disabled = $("#cpreview").disabled = false;
  $("#cstatus").innerHTML = j.status === "done"
    ? `<div class="row">Saved to MyRecall Creations in ${j.seconds}s.</div>`
    : j.status === "cancelled" ? "Creation cancelled. Choose Create to try again."
    : `<div class="answer">Generation failed: ${esc(j.error || "unknown error")}</div>${j.prompt ? '<button type="button" class="btn" id="cretryDraft">Load prompt for retry</button>' : ""}`;
  if ($("#cretryDraft")) $("#cretryDraft").onclick = () => {
    $("#cprompt").value = cr.prompt = j.prompt;
    $("#cprompt").focus();
  };
  $("#cres").innerHTML = (j.images || []).map((im) => genCard({ ...im, prompt: j.prompt })).join("");
  loadRecentCreations($("#crecent"));
}

// ---------------------------------------------------------------- photo editor (NPU: LaMa, SAM2, U2Net, Depth)
const ed = { id: null, w: 0, h: 0, name: "image", tool: "click", size: 40, v: 0, amount: 0.6, busy: false };

function showEditor(upscale = false, replace = false) {
  setNav("edit");
  if (!replace && $("#edwork")?.hasChildNodes()) return;
  ed.id = null; ed.busy = false;
  main.innerHTML = `<h2>Edit photo</h2>
    <div class="drop" id="eddrop"><b>Drop a photo here, or click to choose one</b>
      Edit a photo or increase its resolution.
      <input type="file" id="edfile" accept="image/*" hidden></div><div id="edwork" style="overflow-wrap:anywhere"></div>`;
  wireImagePicker($("#eddrop"), $("#edfile"), (file, name) => loadEditor(file, name, upscale === true));
}

async function loadEditor(blob, name, upscale = false) {
  const work = $("#edwork");
  work.innerHTML = `<div class="upinfo" role="status"><span class="spinner"></span><span>Loading ${esc(name)}…</span></div>`;
  const loading = work.firstElementChild;
  let j;
  try {
    const r = await fetch(`/api/edit/load?name=${encodeURIComponent(name)}`, {method:"POST",
      headers:{"Content-Type":"application/octet-stream", "X-MyRecall":"1"}, body:blob});
    j = await r.json();
    if (!r.ok || !j.id) throw new Error();
  } catch {
    if (loading.isConnected) work.innerHTML = '<div class="answer" role="status">Couldn’t open this image. Choose an image to try again.</div>';
    return;
  }
  if (!loading.isConnected) return;
  const upscaleModes = j.upscale_modes ?? ["quality", "fast"];
  const actions = new Set(j.actions ?? ["erase", "select", "removebg", "blur", "restyle"]);
  const canErase = actions.has("erase"), canSelect = canErase && actions.has("select");
  const initialTool = canSelect ? ed.tool || "click" : canErase ? "brush" : null;
  const upscaleOptions = [["quality", "Best quality"], ["fast", "Fast"]]
    .filter(([value]) => upscaleModes.includes(value))
    .map(([value, label]) => `<option value="${value}">${label}</option>`).join("");
  Object.assign(ed, { id: j.id, w: j.w, h: j.h, name, v: j.version ?? 1, tool: initialTool, canUndo: false, busy: false, history:j.history || ["Original"] });
  $("#eddrop").style.display = "none";
  $("#edwork").innerHTML = `
    <div class="edbar">
      <button class="btn ${ed.tool === "click" ? "on" : ""}" data-tool="click" ${canSelect ? "" : "hidden"} title="Click an object to select it">Click to select</button>
      <button class="btn ${ed.tool === "brush" ? "on" : ""}" data-tool="brush" ${canErase ? "" : "hidden"} title="Paint over what you want to change">Brush</button>
      <input type="range" id="edsize" min="5" max="150" value="${ed.size}" ${canErase ? "" : "hidden"} aria-label="Brush size">
      <button class="btn" id="edclear" ${canErase ? "" : "hidden"}>Clear selection</button>
      <button class="btn primary" id="ederase" ${canErase ? "" : "hidden"}>Erase selection</button>
      <button class="btn" id="edrmbg" ${actions.has("removebg") ? "" : "hidden"}>Remove background</button>
      <button class="btn" id="edblur" ${actions.has("blur") ? "" : "hidden"}>Blur background</button>
      <input type="range" id="edamt" min="0" max="100" value="${ed.amount * 100}" ${actions.has("blur") ? "" : "hidden"} aria-label="Blur strength">
    </div>
    <details ${actions.has("restyle") ? "" : "hidden"}><summary>Restyle photo</summary>
      <div class="edbar"><select id="edstyle" class="btn" aria-label="Photo style">
        ${["watercolor", "oil", "anime", "sketch", "comic", "cyberpunk", "clay", "pixel"].map((s) => `<option value="${s}">${{ oil: "Oil painting", sketch: "Pencil sketch", clay: "3D clay", pixel: "Pixel art" }[s] || s[0].toUpperCase() + s.slice(1)}</option>`).join("")}
      </select>
      <input type="range" id="edstr" min="30" max="90" value="60" title="How much to change: left keeps more of the photo">
      <label class="muted" title="512px instead of 768px: about twice as fast"><input type="checkbox" id="edquick"> quick</label>
      <button class="btn" id="edrestyle">Restyle</button><button class="btn" id="edcancel" hidden>Cancel</button>
      </div>
    </details>
    <div class="edbar">
      <button class="btn" id="edundo" disabled>Undo</button><button class="btn" id="edreset">Reset</button>
      <button class="btn" id="edcmp" title="Hold to see the original">Hold to compare</button>
      <button class="btn" id="edpair" aria-pressed="false">Side-by-side</button>
      <label>Edit history <select class="btn" id="edhistory"></select></label><button class="btn" id="edrestore">Restore edit</button>
      <a class="btn" id="eddl" style="text-decoration:none">Download PNG</a>
      <button class="btn" id="ednew">Open another</button>
    </div>
    <details id="edupoptions"${upscale ? " open" : ""} ${upscaleOptions || isNativeMacApp() ? "" : "hidden"}>
      <summary>Upscale</summary>
      <div class="edbar">
        <label>Size <select class="btn" id="edscale"><option value="2">2×</option><option value="4" selected>4×</option></select></label>
        <label>Model <select class="btn" id="edmodel"${upscaleOptions ? "" : " disabled"}>${upscaleOptions || '<option>Setup required</option>'}</select></label>
        <button class="btn" id="edupscale"${upscaleOptions ? "" : " disabled"}>Upscale photo</button>
        ${upscaleOptions ? "" : '<button type="button" id="edsetup" class="btn">Media setup</button>'}
      </div>
    </details>
    ${isNativeMacApp() && !canErase && !actions.has("removebg") ? '<button type="button" class="btn" id="edMediaSetup">Media setup</button>' : ""}
    <div class="upinfo" id="edinfo" role="status">${canErase ? (canSelect ? "Click or brush over an object, then choose Erase selection." : "Brush over the area to remove, then choose Erase selection.") : ""}</div>
    <div class="stage" id="edstage"><img id="edimg" alt="Current photo"><canvas id="edmask" width="${ed.w}" height="${ed.h}" ${canErase ? "" : "hidden"}></canvas></div>
    <div id="edcomparison" hidden style="display:none;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px">
      <figure style="margin:0"><img alt="Original" style="width:100%"><figcaption>Original</figcaption></figure>
      <figure style="margin:0"><img alt="Current edit" style="width:100%"><figcaption>Current edit</figcaption></figure></div>`;
  refreshEditImage();
  wireEditor();
  $("#edMediaSetup")?.addEventListener("click", () => window.chrome.webview.postMessage("media-setup"));
  return true;
}

function refreshEditImage() {
  $("#edimg").src = `/api/edit/${ed.id}/image.png?version=${ed.v}`;
  if (!$("#edcomparison").hidden) $("#edcomparison figure:last-child img").src = $("#edimg").src;
  $("#edhistory").replaceChildren(...ed.history.map((label, index) => new Option(`${index + 1}. ${label}`, index)));
  $("#edhistory").selectedIndex = ed.history.length - 1;
  const base = ed.name.replace(/\.[^.]+$/, "");
  $("#eddl").href = $("#edimg").src; $("#eddl").download = `${base}_edited.png`;
}

function wireEditor() {
  const cv = $("#edmask"), ctx = cv.getContext("2d");
  // Keep the selection at its initial resolution across upscale and undo. The
  // displayed canvas tracks the image, and the erase operation scales the mask.
  const toMask = (e) => { const r = cv.getBoundingClientRect(); return [(e.clientX - r.left) * cv.width / r.width, (e.clientY - r.top) * cv.height / r.height, cv.width / r.width]; };
  let painting = false, last = null;
  const dab = (x, y, k) => {
    ctx.fillStyle = "#ff3030"; ctx.strokeStyle = "#ff3030"; ctx.lineCap = "round"; ctx.lineWidth = ed.size * k;
    if (last) { ctx.beginPath(); ctx.moveTo(last[0], last[1]); ctx.lineTo(x, y); ctx.stroke(); }
    ctx.beginPath(); ctx.arc(x, y, ed.size * k / 2, 0, Math.PI * 2); ctx.fill(); last = [x, y];
  };
  cv.addEventListener("pointerdown", async (e) => {
    if (ed.busy || !ed.tool) return;
    const [x, y, k] = toMask(e);
    if (ed.tool === "brush") { painting = true; last = null; cv.setPointerCapture(e.pointerId); dab(x, y, k); return; }
    setBusy(true, "Finding the object…");
    try {
      const r = await api(`/api/edit/${ed.id}/select?version=${ed.v}`, { x: Math.min(ed.w - 1, Math.round(x * ed.w / cv.width)), y: Math.min(ed.h - 1, Math.round(y * ed.h / cv.height)) });
      if (!cv.isConnected) return;
      await addMask(r.mask, cv);
      if (!cv.isConnected) return;
      setBusy(false, `Selected (confidence ${Math.round(r.score * 100)}%, ${r.seconds}s). Click more spots to add to it, or press Erase selection.`);
    } catch (err) { if (cv.isConnected) setBusy(false, "Selection failed: " + err.message); }
  });
  cv.addEventListener("pointermove", (e) => { if (painting && !ed.busy) { const [x, y, k] = toMask(e); dab(x, y, k); } });
  cv.addEventListener("pointerup", () => { painting = false; last = null; });
  document.querySelectorAll("[data-tool]").forEach((b) => b.addEventListener("click", () => {
    ed.tool = b.dataset.tool; document.querySelectorAll("[data-tool]").forEach((x) => x.classList.toggle("on", x === b));
  }));
  $("#edsize").addEventListener("input", (e) => (ed.size = +e.target.value));
  $("#edamt").addEventListener("input", (e) => (ed.amount = e.target.value / 100));
  $("#edclear").addEventListener("click", () => ctx.clearRect(0, 0, cv.width, cv.height));
  $("#ederase").addEventListener("click", async () => {
    if (ed.busy) return;
    const version = ed.v;
    const blob = await maskBlob(cv);
    if (!cv.isConnected || ed.busy || ed.v !== version) return;
    if (!blob) return setBusy(false, "Select something first: click an object or paint over it.");
    if (await editOp("erase", blob, "Removing the selection…", "Erased")) ctx.clearRect(0, 0, cv.width, cv.height);
  });
  $("#edrmbg").addEventListener("click", () => editOp("removebg", null, "Finding the subject…", "Background removed (transparent PNG)"));
  $("#edblur").addEventListener("click", () => editOp(`blur?amount=${ed.amount}`, null, "Estimating depth and blurring…", "Background blurred"));
  $("#edupscale").addEventListener("click", upscaleEditor);
  $("#edsetup")?.addEventListener("click", () => window.chrome?.webview?.postMessage("media-setup"));
  $("#edrestyle").addEventListener("click", restyle);
  $("#edundo").addEventListener("click", () => editOp("undo", null, "Undoing…", "Undone"));
  $("#edreset").addEventListener("click", async () => {
    if (await editOp("reset", null, "Resetting…", "Back to the original")) ctx.clearRect(0, 0, cv.width, cv.height);
  });
  $("#ednew").addEventListener("click", () => showEditor(false, true));
  $("#edpair").onclick = event => {
    const pair = $("#edcomparison"), show = pair.hidden;
    pair.hidden = !show; pair.style.display = show ? "grid" : "none";
    event.currentTarget.setAttribute("aria-pressed", String(show));
    if (show) {
      pair.querySelector("img").src = `/api/edit/${ed.id}/original.png`;
      pair.querySelector("figure:last-child img").src = `/api/edit/${ed.id}/image.png?version=${ed.v}`;
    }
  };
  $("#edrestore").onclick = () => editOp("restore", JSON.stringify({index:Number($("#edhistory").value)}), "Restoring edit…", "Edit restored");
  const cmp = $("#edcmp");
  const show = (orig) => ($("#edimg").src = orig ? `/api/edit/${ed.id}/original.png` : `/api/edit/${ed.id}/image.png?version=${ed.v}`);
  cmp.addEventListener("pointerdown", () => show(true));
  cmp.onkeydown = e => { if (["Enter"," "].includes(e.key)) { e.preventDefault(); show(true); } };
  cmp.onkeyup = e => { if (["Enter"," "].includes(e.key)) show(false); };
  cmp.onblur = () => { if (cmp.isConnected) show(false); };
  ["pointerup", "pointerleave"].forEach((ev) => cmp.addEventListener(ev, () => show(false)));
}

function setBusy(b, msg) {
  ed.busy = b;
  const stage = $("#edstage");
  stage.classList.toggle("busy", b);
  stage.setAttribute("aria-busy", String(b));
  const upscaleUnavailable = Boolean($("#edsetup"));
  for (const el of $("#edwork").querySelectorAll(".edbar button, .edbar input, .edbar select")) {
    if (el.id !== "edcancel" && el.id !== "ednew") {
      el.disabled = b || (el.id === "edundo" && !ed.canUndo) ||
        (upscaleUnavailable && ["edmodel", "edupscale"].includes(el.id));
    }
  }
  const download = $("#eddl");
  if (b) download.removeAttribute("href");
  else download.href = `/api/edit/${ed.id}/image.png?version=${ed.v}`;
  if (msg) $("#edinfo").innerHTML = (b ? `<span class="spinner"></span>` : "") + esc(msg);
}

async function addMask(dataUrl, canvas) {
  const img = new Image(); img.src = dataUrl; await img.decode();
  if (!canvas.isConnected) return;
  const tmp = document.createElement("canvas"); tmp.width = canvas.width; tmp.height = canvas.height;
  const t = tmp.getContext("2d"); t.drawImage(img, 0, 0, canvas.width, canvas.height);
  const d = t.getImageData(0, 0, canvas.width, canvas.height);
  for (let i = 0; i < d.data.length; i += 4) {  // white -> red, black -> transparent
    const on = d.data[i] > 127; d.data[i] = 255; d.data[i + 1] = 48; d.data[i + 2] = 48; d.data[i + 3] = on ? 255 : 0;
  }
  t.putImageData(d, 0, 0);
  canvas.getContext("2d").drawImage(tmp, 0, 0);
}

async function maskBlob(canvas) {
  const {width, height} = canvas;
  const src = canvas.getContext("2d").getImageData(0, 0, width, height);
  const out = document.createElement("canvas"); out.width = width; out.height = height;
  const o = out.getContext("2d"), d = o.createImageData(width, height);
  let any = false;
  for (let i = 0; i < d.data.length; i += 4) {
    const on = src.data[i + 3] > 0; any = any || on;
    d.data[i] = d.data[i + 1] = d.data[i + 2] = on ? 255 : 0; d.data[i + 3] = 255;
  }
  if (!any) return null;
  o.putImageData(d, 0, 0);
  return new Promise((res) => out.toBlob(res, "image/png"));
}

async function upscaleEditor() {
  if (ed.busy || !$("#edupscale") || $("#edupscale").disabled) return;
  const stage = $("#edstage"), id = ed.id, version = ed.v;
  const scale = Number($("#edscale").value), mode = $("#edmodel").value;
  const target = `${ed.w * scale} × ${ed.h * scale}`;
  let active = true, timer;
  async function poll() {
    if (!active || !stage.isConnected) return;
    try {
      const status = await api(`/api/edit/${id}/upscale-progress`);
      if (!active || !stage.isConnected) return;
      if (status.version === version && Number.isFinite(status.fraction)) {
        const msg = status.fraction === 0 ? "Preparing the local model. First use can take a minute."
          : `Upscaling to ${target} pixels · ${Math.round(status.fraction * 100)}% of tiles processed.`;
        const info = $("#edinfo");
        if (info.lastChild.textContent !== msg) info.lastChild.textContent = msg;
      }
    } catch { /* The edit response still reports the final result. */ }
    if (active && stage.isConnected) timer = setTimeout(poll, 1000);
  }
  timer = setTimeout(poll, 750);
  try {
    await editOp(`upscale?scale=${scale}&mode=${mode}`, null,
      `Starting ${scale}× upscale to ${target} pixels…`, `Upscaled to ${target} pixels`);
  } finally {
    active = false; clearTimeout(timer);
  }
}

function applyEditState(state) {
  Object.assign(ed, {v:state.version, canUndo:state.can_undo, w:state.w ?? ed.w, h:state.h ?? ed.h, history:state.history || ed.history});
  refreshEditImage();
}

async function recoverEdit(stage, message) {
  if (!stage.isConnected) return;
  // A lost POST reply can still have committed. Read the session without replaying the operation.
  try {
    const state = await api(`/api/edit/${ed.id}/state`);
    if (!stage.isConnected) return;
    if (state.version > ed.v) {
      applyEditState(state);
      message = `Recovered the latest edit · ${ed.w} × ${ed.h} pixels. Review the photo before continuing.`;
    }
  } catch { /* Keep the original failure if the session is also unreachable. */ }
  if (stage.isConnected) setBusy(false, message);
}

async function editOp(action, body, busyMsg, doneMsg) {
  if (ed.busy) return;
  const stage = $("#edstage"), trigger = document.activeElement;
  setBusy(true, busyMsg);
  try {
    const query = action.includes("?") ? "&" : "?";
    const r = await fetch(`/api/edit/${ed.id}/${action}${query}version=${ed.v}`, { method: "POST",
      headers: { "Content-Type": "application/octet-stream", "X-MyRecall": "1" }, body: body || "" });
    const j = await r.json();
    if (!stage.isConnected) return;
    if (!r.ok || j.error) throw new Error(j.error || r.status);
    applyEditState(j);
    setBusy(false, `${doneMsg} · ${j.seconds}s${j.device ? " on " + j.device : ""}.`);
    return true;
  } catch (e) { await recoverEdit(stage, "Failed: " + e.message); }
  finally {
    if (stage.isConnected && trigger?.isConnected && document.activeElement === document.body) trigger.focus();
  }
}

async function restyle() {
  if (ed.busy) return;
  const id = ed.id, version = ed.v, stage = $("#edstage"), cancel = $("#edcancel");
  const style = $("#edstyle").value, strength = $("#edstr").value / 100, quick = $("#edquick").checked;
  let adopting = false;
  setBusy(true, "Describing the photo so the new style keeps the same scene…");
  try {
    const r = await api(`/api/edit/${id}/restyle?version=${version}`, { style, strength, quick });
    if (!stage.isConnected) return;
    bindImageCancel(cancel, r.job);
    const t0 = Date.now();
    for (;;) {
      await new Promise((res) => setTimeout(res, 2000));
      if (!stage.isConnected) return;
      const j = await api(`/api/create/job/${r.job}`);
      if (!stage.isConnected) return;
      const secs = Math.round((Date.now() - t0) / 1000);
      if (j.status === "queued") { setBusy(true, "Restyle queued…"); continue; }
      if (j.status === "running") { setBusy(true, `Restyling as ${style} on the GPU · ${j.phase} · ${Math.round(j.progress * 100)}% · ${secs}s (you can keep using your PC)`); continue; }
      cancel.hidden = true;
      if (j.status === "cancelled") return setBusy(false, "Restyle cancelled. Choose Restyle to try again.");
      if (j.status !== "done") throw new Error(j.error || "failed");
      adopting = true;
      const a = await api(`/api/edit/${id}/adopt?version=${version}`, {name:j.images[0].name});
      if (!stage.isConnected) return;
      applyEditState({...a, can_undo:true});
      return setBusy(false, `Restyled as ${style} in ${j.seconds}s. Undo to go back; a copy is in Pictures › MyRecall Creations.`);
    }
  } catch (e) {
    const message = "Restyle failed: " + e.message;
    if (adopting) await recoverEdit(stage, message);
    else if (stage.isConnected) setBusy(false, message);
  } finally { cancel.hidden = true; }
}

async function editFromUrl(url, name, upscale = false) {
  showEditor(upscale, true);
  const work = $("#edwork");
  const pending = document.createElement("p");
  pending.setAttribute("role", "status");
  pending.textContent = "Opening the photo…";
  work.replaceChildren(pending);
  try {
    const r = await fetch(url);
    if (!r.ok) throw new Error();
    const fileName = name || decodeURIComponent(r.headers.get("X-File-Name") || "image");
    const blob = await r.blob();
    if (!pending.isConnected) return;
    if (await loadEditor(blob, fileName, upscale) && work.isConnected && upscale) await upscaleEditor();
  } catch {
    if (pending.isConnected) pending.textContent = "Couldn’t open this image. Choose another photo.";
  }
}

// A single disclosure follows the selected snapshot between the scrubber and viewer.
const momentPanel = $("#momentAsk"), momentInput = $("#momentQuestion"), momentForm = $("#momentForm");
const momentAnswer = $("#momentAnswer"), momentBasis = $("#momentBasis");
const momentEvidence = $("#momentEvidence"), momentSource = $("#momentSource");
const useViewerMoment = document.createElement("button");
useViewerMoment.type = "button";
useViewerMoment.className = "btn";
useViewerMoment.textContent = "Use in Capy";
useViewerMoment.hidden = true;
$("#vcopy").before(useViewerMoment);
useViewerMoment.onclick = () => {
  const frame = selectedMoment();
  if (!frame || frame.host !== $("#viewerMoment") || frame.id !== viewing?.id || frame.ts !== viewing.ts) return;
  const item = {kind:"moment", id:frame.id, captured_at:frame.ts, label:fmtFull(frame.ts)};
  closeViewer();
  window.useInCapy(item);
};
let rewindMoment = null, momentBinding = null, momentRequest = null;
let momentUnlocked = false, momentStatusVersion = 0, deletingFrames = 0;
let viewerPending = false, viewerRevision = 0;

function clearMomentResult() {
  momentRequest?.abort();
  momentRequest = null;
  momentAnswer.textContent = "";
  momentBasis.textContent = "";
  momentEvidence.querySelector("blockquote").textContent = "";
  momentBasis.hidden = momentEvidence.hidden = momentSource.hidden = true;
  momentSource.textContent = "";
  momentForm.querySelector("button").disabled = false;
}

function selectedMoment() {
  if (!momentUnlocked || deletingFrames || viewerPending || document.querySelector(".lockov")) return null;
  if (viewing && $("#viewer").classList.contains("open")) {
    return viewerRevision === navRevision
      ? {id:viewing.id, ts:viewing.ts, host:$("#viewerMoment"), revision:viewerRevision} : null;
  }
  return rewindMoment?.host.isConnected && rewindMoment.revision === navRevision ? rewindMoment : null;
}

function syncMoment() {
  if (rewindMoment && (!rewindMoment.host.isConnected || rewindMoment.revision !== navRevision)) rewindMoment = null;
  const next = selectedMoment();
  const valid = next && Number.isSafeInteger(next.id) && next.id > 0 && Number.isFinite(next.ts);
  useViewerMoment.hidden = !(valid && viewing && next.host === $("#viewerMoment"));
  if (valid && momentBinding?.host === next.host && momentBinding.id === next.id &&
      momentBinding.ts === next.ts && momentBinding.revision === next.revision) return;
  if (momentBinding || valid) {
    clearMomentResult();
    momentInput.value = "";
    momentPanel.open = false;
  }
  momentBinding = valid ? next : null;
  momentPanel.hidden = !valid;
  const host = valid ? next.host : $("#viewerMoment");
  if (momentPanel.parentElement !== host) host.append(momentPanel);
}

function setMomentAccess(unlocked) {
  if (!unlocked) window.clearCapyAttachment?.();
  momentUnlocked = unlocked;
  syncMoment();
}

momentPanel.ontoggle = () => {
  if (momentPanel.open && momentBinding) {
    momentBinding.stop?.();
    momentInput.focus();
  } else {
    clearMomentResult();
    momentInput.value = "";
  }
};
momentInput.oninput = clearMomentResult;

const momentFetch = {credentials:"same-origin", mode:"same-origin", redirect:"error", cache:"no-store"};
class SnapshotUnavailable extends Error {}
async function readMoment(openSource) {
  syncMoment();
  const frame = momentBinding, question = momentInput.value.trim();
  if (!frame || !momentPanel.open || momentRequest || (!openSource && !question)) return;
  if (!openSource) clearMomentResult();
  const request = new AbortController();
  momentRequest = request;
  const current = () => {
    syncMoment();
    return momentBinding === frame && momentPanel.open && momentRequest === request;
  };
  const options = {...momentFetch, signal:request.signal};
  momentForm.querySelector("button").disabled = true;
  if (!openSource) momentAnswer.textContent = "Reading this snapshot…";
  try {
    const path = `/api/frame/${frame.id}`;
    // The global fetch wrapper replays requests after Hello. Private questions are single attempts.
    const response = openSource ? await _fetch(path, options) : await _fetch(path + "/question", {
      ...options, method:"POST", headers:{"Content-Type":"application/json", "X-MyRecall":"1"},
      body:JSON.stringify({question, captured_at:frame.ts})
    });
    if (!current()) return;
    if (response.status === 423) {
      ++momentStatusVersion;
      setMomentAccess(false);
      return;
    }
    if (response.status === 404 || response.status === 409) throw new SnapshotUnavailable();
    if (!response.ok) throw new Error();
    const result = await response.json();
    if (!current()) return;
    if ((openSource ? result.id : result.frame_id) !== frame.id ||
        (openSource ? result.ts : result.captured_at) !== frame.ts) throw new SnapshotUnavailable();
    // A long local inference can finish after the user locks Capy.
    const status = await _fetch("/api/lock/status", options);
    const unlocked = status.ok && (await status.json()).locked === false;
    if (!current()) return;
    if (!unlocked) { ++momentStatusVersion; setMomentAccess(false); return; }
    if (openSource) {
      ++viewerRequest;
      showViewerFrame(result);
      momentPanel.open = false;
      $("#vclose").focus();
      return;
    }
    if (!["text","visual","none"].includes(result.source) || typeof result.answer !== "string" ||
        typeof result.quote !== "string") throw new Error();
    momentAnswer.textContent = result.answer;
    momentBasis.textContent = {text:"Snapshot text", visual:"Visual observation", none:"Insufficient evidence"}[result.source];
    momentBasis.hidden = result.source === "text" && Boolean(result.quote);
    momentEvidence.querySelector("blockquote").textContent = result.quote;
    momentEvidence.hidden = !result.quote;
    momentSource.textContent = "Open snapshot · " + fmtFull(frame.ts);
    momentSource.hidden = false;
  } catch (error) {
    if (!current()) return;
    clearMomentResult();
    momentAnswer.textContent = error instanceof SnapshotUnavailable ? "This snapshot is no longer available."
      : openSource ? "Couldn’t open the snapshot." : "Couldn’t answer this question. Try again.";
  } finally {
    if (momentRequest === request) {
      momentRequest = null;
      momentForm.querySelector("button").disabled = false;
    }
  }
}
momentForm.onsubmit = event => { event.preventDefault(); readMoment(false); };
momentSource.onclick = () => readMoment(true);

const momentLifecycle = new MutationObserver(() => {
  if (document.querySelector(".lockov") && momentUnlocked) {
    ++momentStatusVersion;
    setMomentAccess(false);
  }
  if (viewing && viewerRevision !== navRevision) closeViewer();
  syncMoment();
});
momentLifecycle.observe(main, {childList:true});
momentLifecycle.observe($("#appNav"), {attributes:true, subtree:true, attributeFilter:["aria-current"]});
momentLifecycle.observe(document.body, {childList:true});

// ---------------------------------------------------------------- viewer
let viewerOpener = null;
function showViewerFrame(f) {
  const opening = !$("#viewer").classList.contains("open");
  if (opening) viewerOpener = document.activeElement;
  viewerRevision = navRevision;
  viewing = f;
  const bookmarkStatus = $("#vbookmarkStatus");
  if (bookmarkStatus) bookmarkStatus.textContent = "";
  const image = document.createElement("img");
  image.id = "vimg";
  image.alt = "Screen snapshot";
  image.src = snapshotImageUrl(f.id, f.ts);
  $("#viewerStage").replaceChildren(image);
  $("#vwhen").textContent = fmtFull(f.ts);
  $("#vapp").textContent = `${appName(f.app)} — ${f.title}`;
  $("#vtext").textContent = f.text || "(no text recognised)";
  $("#vprev").disabled = !f.prev;
  $("#vnext").disabled = !f.next;
  $("#viewer").classList.add("open");
  syncMoment();
  if (opening) $("#vclose").focus();
}
async function openViewer(id, expectedTs) {
  const request = ++viewerRequest, revision = navRevision;
  viewerPending = true;
  syncMoment();
  try {
    const f = await api(`/api/frame/${id}`);
    if (request !== viewerRequest || revision !== navRevision) return;
    if (f.id !== Number(id) || !Number.isFinite(f.ts) || (expectedTs !== undefined && f.ts !== expectedTs)) {
      closeViewer();
      return;
    }
    showViewerFrame(f);
  } catch {
    if (request === viewerRequest) closeViewer();
  } finally {
    if (request === viewerRequest) { viewerPending = false; syncMoment(); }
  }
}
function closeViewer() {
  const restore = $("#viewer").contains(document.activeElement) && viewerRevision === navRevision;
  viewerRequest++;
  viewerPending = false;
  $("#viewer").classList.remove("open");
  $("#viewerStage").replaceChildren();
  for (const id of ["#vtext", "#vwhen", "#vapp"]) $(id).textContent = "";
  viewing = null;
  syncMoment();
  if (restore) {
    const opener = viewerOpener?.isConnected && viewerOpener.checkVisibility() ? viewerOpener : $("#rwopen");
    opener?.focus({preventScroll:true});
  }
  viewerOpener = null;
}

// ---------------------------------------------------------------- status
let shieldCheckVersion = 0;
let confirmedShield = null;
let applyingShield = false;
let editingShield = false;
const shieldIndicator = $("#shieldIndicator");

function updatePrefsShield() {
  const card = $("#prefShield");
  if (!card) return;
  const state = shieldIndicator.dataset.state || "unknown";
  if (card.dataset.state === state) return;
  card.dataset.state = state;
  $("#prefShieldState").textContent = {on:"Protection on", off:"Protection off", unknown:"Protection unverified"}[state];
}

function displayShield(policy) {
  const previous = confirmedShield;
  confirmedShield = policy?.healthy === true && typeof policy.enabled === "boolean" ? policy.enabled : null;
  const state = confirmedShield === true ? "on" : confirmedShield === false ? "off" : "unknown";
  const label = confirmedShield === null ? "Shield unverified" : "Shield " + state;
  if (shieldIndicator.dataset.state !== state) {
    shieldIndicator.dataset.state = state;
    shieldIndicator.querySelector("[data-shield-icon]").innerHTML = icon(state === "on" ? "lock" : state === "off" ? "shieldoff" : "capyshield");
    shieldIndicator.querySelector("[data-shield-label]").textContent = label;
    shieldIndicator.setAttribute("aria-label", label + ". Open Capy Shield settings");
    shieldIndicator.title = label;
  }
  if (previous !== confirmedShield) window.dispatchEvent(new CustomEvent("capy-shield-protection", {
    detail: {enabled: confirmedShield !== false, healthy: confirmedShield !== null}
  }));
  updatePrefsShield();
  const shieldSwitch = $("#shieldSwitch");
  if (!shieldSwitch) return;
  if (!editingShield) shieldSwitch.checked = confirmedShield !== false;
  shieldSwitch.disabled = applyingShield || (confirmedShield === null && policy?.healthy !== false);
  $("#applyShield").disabled = applyingShield || shieldSwitch.disabled || (!editingShield && confirmedShield !== null) ||
    (confirmedShield === null ? !shieldSwitch.checked : shieldSwitch.checked === confirmedShield);
  $("#shieldPolicyHelp").textContent = confirmedShield === null
    ? "Protection could not be verified. Check that Capy is running."
    : confirmedShield
      ? "Cloud plugins send only the prompts you review and approve. Sports Scores can refresh leagues you enable in Plugins. General web lookups, nearby transfers, live translation and meeting transcription are paused."
      : "Web lookups and nearby transfers are available. To send a custom question or image to a cloud model, review the exact request and approve it.";
}

function showShieldSettings() {
  setNav("capyshield");
  editingShield = false;
  main.innerHTML = `<section class="shield-settings" id="shieldSettings" aria-labelledby="appShieldTitle">
    <button type="button" class="btn" id="shieldPrefsBack">‹ Settings</button>
    <h1 id="appShieldTitle">Capy Shield</h1>
    <div class="policy-card"><div class="policy-title"><label><input type="checkbox" role="switch" id="shieldSwitch" disabled> Protect outgoing data</label>
      <button type="button" class="btn go" id="applyShield" disabled>Apply</button></div>
      <p id="shieldPolicyHelp">Checking protection on this device…</p><span id="shieldFeedback" role="status"></span></div>
    <details class="policy-card"><summary>Advanced request review</summary>
      <p>Inspect a locally redacted copy of your question or image and the exact request a provider would receive.</p>
      <button type="button" class="btn" id="openShieldReview">Open request inspector</button></details></section>`;
  const panel = $("#shieldSettings"), toggle = $("#shieldSwitch"), apply = $("#applyShield"), feedback = $("#shieldFeedback");
  $("#shieldPrefsBack").onclick = showPrefs;
  $("#openShieldReview").onclick = () => openCapyUtility("capyshield");
  toggle.onchange = () => {
    editingShield = true;
    apply.disabled = applyingShield || toggle.checked === confirmedShield || (confirmedShield === null && !toggle.checked);
  };
  apply.onclick = async () => {
    if (applyingShield || apply.disabled || !panel.isConnected) return;
    const enabled = toggle.checked;
    ++shieldCheckVersion;
    applyingShield = toggle.disabled = apply.disabled = true;
    try {
      const p = await api("/api/utilities/shield/set-protection", {enabled});
      applyingShield = editingShield = false;
      ++shieldCheckVersion;
      displayShield(p);
      if (panel.isConnected) feedback.textContent = p.healthy ? "Setting saved." : "Protection requires attention.";
    } catch {
      applyingShield = editingShield = false;
      displayShield(null);
      if (panel.isConnected) feedback.textContent = "Could not verify the change. Check Capy’s connection and try again.";
    }
  };
  const check = ++shieldCheckVersion;
  api("/api/shield/status").then(p => { if (check === shieldCheckVersion) displayShield(p); })
    .catch(() => { if (check === shieldCheckVersion) displayShield(null); });
}
shieldIndicator.onclick = showShieldSettings;

const capturePresentation = {
  permission: ["Access needed", "Screen Recording access needed. If Capy Space is already enabled, remove and re-add it from Applications, then reopen it."],
  viewer: ["History viewer", "Screen recording is unavailable on this platform."],
  unavailable: ["History unavailable", "Screen recording is unavailable on this device."],
  settings: ["History unavailable", "Restore your Capy Space settings before resuming recording."],
  paused: ["Paused", "", "dot paused"],
  low_power: ["Paused for energy saver", "Recording will resume when energy saver ends."],
  idle: ["History idle", "Recording will resume when you use your computer."],
  unchanged: ["History on", "No screen changes to save."],
  waiting: ["History on", "Waiting for a capturable window."],
  retrying: ["History waiting", "A capture failed. Capy Space will retry."],
  skipped: ["History on", "Current window skipped by your privacy settings."],
  on: ["History on", "", "dot rec"],
};
const captureDateFormat = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

function displayHistoryStatus(status) {
  let label = "Offline", detail = "", dotClass = "dot", explanation = "";
  const mode = status?.capture_state;
  if (Object.hasOwn(capturePresentation, mode)) {
    [label, explanation, dotClass = "dot"] = capturePresentation[mode];
  } else if (status?.capture_available === false) {
    label = "History viewer";
  } else if (status?.paused) {
    label = "Paused";
    dotClass = "dot paused";
  } else if (status) {
    const reason = status.skip_reason;
    if (reason === "energy saver") label = "Paused for energy saver";
    else if (/Capy (?:Space|Here)/i.test(reason || "")) {
      label = "History on";
      detail = " (not this window)";
    } else if (reason && reason !== "no visual change" && reason !== "no text change") {
      label = "Skipping: " + reason;
    } else {
      label = "History on";
      dotClass = "dot rec";
    }
  }
  const button = $("#status"), dot = button.firstElementChild, caption = button.lastElementChild;
  const name = label + detail + ". Open screen history controls";
  // Keep the focused button and its children stable across identical polling results.
  if (dot.className !== dotClass) dot.className = dotClass;
  if (caption.textContent !== label) caption.textContent = label;
  if (button.title !== name) button.title = name;
  if (button.getAttribute("aria-label") !== name) button.setAttribute("aria-label", name);

  const timestamp = status?.last_saved ?? status?.newest;
  const lastSaved = Number.isFinite(timestamp) && timestamp > 0 ? new Date(timestamp * 1000) : null;
  const summary = $("#captureDetail");
  const saved = $("#lastSavedCapture");
  if (summary.textContent !== explanation) summary.textContent = explanation;
  summary.hidden = !explanation;
  if (status) {
    const message = lastSaved && !Number.isNaN(lastSaved.getTime())
      ? `Last saved ${captureDateFormat.format(lastSaved)}` : "No captures saved yet";
    if (saved.textContent !== message) saved.textContent = message;
  }
  saved.hidden = !status;
  $("#historyPrivacySettings").hidden = mode !== "permission" || window.chrome?.webview?.platform !== "macos";
  $("#toggle").hidden = mode === "permission" && status.paused;
  $("#toggle").disabled = !status || ((status.capture_available === false || mode === "settings")
    && (mode !== "permission" || status.paused));
}

let lastStatusResponse = 0;
async function refreshStatus() {
  const momentCheck = ++momentStatusVersion;
  try {
    const check = shieldCheckVersion;
    const s = await api("/api/status");
    if (momentCheck < lastStatusResponse) return;
    lastStatusResponse = momentCheck;
    if (s.platform) window.capyRuntimePlatform = s.platform;
    if (typeof s.review_model_available === "boolean") {
      window.capyReviewModelAvailable = s.review_model_available;
      const deep = $("#hubdeep");
      if (deep) {
        deep.hidden = !s.review_model_available;
        if (deep.hidden && typeof hub !== "undefined" && hub.deep) {
          hub.deep = false;
          deep.setAttribute("aria-pressed", "false");
        }
      }
    }
    if (momentCheck === momentStatusVersion) {
      setMomentAccess(s.lock?.locked === false);
      if (s.lock?.locked != null) window.syncCapyChatAccess?.(s.lock.locked === false);
    }
    window.applyWindowsTransparency?.(s.transparency_reduced === true);
    const mode = $("#pref-hub_style");
    if (mode && s.hub_style && mode.value === mode.dataset.applied) {
      mode.value = mode.dataset.applied = s.hub_style;
    }
    if (check === shieldCheckVersion) displayShield(s.shield);
    // Capy Space was updated while this window stayed open: reload it, unless a conversation is in progress
    window._uiv = window._uiv || s.ui_version;
    if (s.ui_version !== window._uiv && !(typeof hub !== "undefined" && hub.chat.length) && !document.querySelector("#localItemChip, #edstage, #cstatus .spinner, #shield-custom, #capy-plugins, #shieldSettings") && !$("#hubq")?.value) location.reload();
    displayHistoryStatus(s);
    $("#toggleLbl").textContent = s.paused ? "Resume history" : "Pause history";
    if ($("#toggle").dataset.paused !== (s.paused ? "1" : "") || !$("#toggle .tgl").innerHTML) $("#toggle .tgl").innerHTML = icon(s.paused ? "play" : "pause");
    $("#toggle").dataset.paused = s.paused ? "1" : "";
    const since = s.oldest ? `since ${new Date(s.oldest * 1000).toLocaleDateString()}` : "";
    if (s.theme && s.theme !== document.documentElement.dataset.theme) applyTheme(s.theme);
    const lk = s.lock || {};
    if (lk.locked) clearWorkspaceState();
    if (lk.locked && window.chrome?.webview?.platform === "macos") window.chrome.webview.postMessage("quick-look-close");
    if (lk.method) capyUnlockMethod = lk.method;
    if (lk.locked !== false) window.hideClipboard?.();
    if (lk.locked && (viewing || viewerPending)) closeViewer();
    if (lk.locked && main.querySelector(".history-list .card, .rewind-dock:not([hidden])")) {
      main.innerHTML = '<div class="empty"><button class="btn" id="historyUnlock">Unlock screen history</button></div>';
      $("#historyUnlock").onclick = () => timeline();
    }
    const recent = $("#recentbox");
    if (recent && lk.locked !== false) {
      recent.dataset.locked = "1";
      recent.querySelectorAll("[data-meet], [data-clipgo]").forEach(card => card.remove());
    } else if (recent?.dataset.locked && typeof renderRecent === "function") {
      delete recent.dataset.locked;
      renderRecent();
    }
    const activeTool = document.querySelector(".nav [data-nav].on")?.dataset.nav;
    if (lk.locked && !$("#shieldSettings") && ["capysend", "files", "capyshield", "capyplugins"].includes(activeTool) && typeof utilityLockScreen === "function")
      utilityLockScreen(activeTool);
    $("#lockBtn").hidden = !(lk.required && !lk.locked);
    if (lk.required && !lk.locked) {
      const duration = lk.duration === "macos_session" ? "until Capy quits or you sign out"
        : lk.duration === "windows_session" ? "until Windows locks or restarts" : `for ${lk.minutes_left} more min`;
      $("#lockBtn").title = `Unlocked ${duration}. Click to lock Capy now.`;
    }
    if (s.capture_available === false) {
      $("#stats").textContent = Number.isSafeInteger(s.frames)
        ? `${s.frames.toLocaleString()} saved snapshots · Screen capture is off in this host`
        : "Screen capture is off in this host";
      return;
    }
    const pw = s.power || {};
    $("#stats").innerHTML = (pw.mode && pw.mode !== "full" ? `<span class="pwr" title="${esc(pw.what)}. Change this in Preferences &amp; privacy.">` +
        `<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><rect x="2.5" y="7" width="17" height="10" rx="2.2"/><path d="M22 10.5v3"/><path d="M6 10v4" /></svg>` +
        `${pw.percent ?? ""}% · ${pw.mode === "saver" ? "saving energy" : "saving battery"}</span>` : "") +
      `<span>${s.frames.toLocaleString()} snapshots ${since}</span><span>${s.disk_mb} MB encrypted</span>` +
      `<span>${s.pending_embeddings ? `${s.pending_embeddings} waiting for meaning index` : "meaning index up to date"}</span>` +
      `<span>keeps ${s.retention_days} days</span><span>Local model ${s.llm_running ? "running" : "stopped"}</span>` +
      `<span style="margin-left:auto">Local server · 127.0.0.1</span>`;
  } catch {
    if (momentCheck < lastStatusResponse) return;
    lastStatusResponse = momentCheck;
    if (momentCheck === momentStatusVersion) {
      setMomentAccess(false);
      window.syncCapyChatAccess?.(false);
    }
    window.hideClipboard?.();
    displayShield(null);
    displayHistoryStatus(null);
  }
}

// ---------------------------------------------------------------- events
document.querySelectorAll(".modes button").forEach((b) => b.addEventListener("click", () => {
  mode = b.dataset.mode;
  document.querySelectorAll(".modes button").forEach((x) => x.classList.toggle("on", x === b));
  $("#q").placeholder = mode === "ask" ? "Ask about anything you've seen… e.g. what was the price on that page yesterday?"
    : mode === "files" ? "Describe the file or picture you want… e.g. old photo of a building, tax PDF from last year"
    : "Search your screen history… (Ctrl+K)";
  $("#q").focus();
}));
$("#form").addEventListener("submit", (e) => {
  e.preventDefault();
  const q = $("#q").value.trim();
  if (!q) return mode === "files" ? (main.innerHTML = `<div class="empty">Type what you're looking for.</div>`) : timeline();
  (mode === "ask" ? doAsk : mode === "files" ? doFiles : doSearch)(q);
});
$("#q").addEventListener("input", (e) => { if (!e.target.value.trim()) timeline(); });
main.addEventListener("click", (e) => {
  if (e.target.id === "more") return timeline(true);
  const ups = e.target.closest("[data-upscale]");
  if (ups) return upscaleIndexed(ups.dataset.upscale);
  const ef = e.target.closest("[data-editfile]"), ge = e.target.closest("[data-genedit]");
  if (ef) return editFromUrl(`/api/files/raw/${ef.dataset.editfile}`, ef.dataset.name || "image");
  if (ge) return editFromUrl(`/api/create/img/${encodeURIComponent(ge.dataset.genedit)}`, ge.dataset.genedit);
  const gu = e.target.closest("[data-genup]"), gr = e.target.closest("[data-genreveal]"), gs = e.target.closest("[data-genseed]");
  if (gu) return editFromUrl(`/api/create/img/${encodeURIComponent(gu.dataset.genup)}`, gu.dataset.genup, true);
  if (gr) return api("/api/create/reveal", { name: gr.dataset.genreveal });
  if (gs) {
    cr.seed = +gs.dataset.genseed;
    const seed = $("#cseed");
    if (seed) {
      seed.value = cr.seed;
      seed.closest("details").open = true;
      seed.focus();
    }
    return;
  }
  const gc = e.target.closest("[data-gen]");
  if (gc) return window.open(`/api/create/img/${encodeURIComponent(gc.dataset.gen)}`, "_blank");
  if (e.target.closest(".create")) return;
  if (e.target.closest(".drop, .opts, #upout")) return;
  const op = e.target.closest("[data-open]"), rv = e.target.closest("[data-reveal]");
  if (op || rv) return api("/api/files/open", { id: +(op || rv).dataset[op ? "open" : "reveal"], reveal: !!rv, page: +(op?.dataset.page || 0) }).catch((err) => alert(err.message));
  const a = e.target.closest("[data-id]");
  if (a) openViewer(a.dataset.id, a.hasAttribute("data-ts") ? Number(a.dataset.ts) : undefined);
});
main.addEventListener("keydown", event => {
  if (event.target.matches('.card[role="button"][data-id]') && ["Enter"," "].includes(event.key)) {
    event.preventDefault();
    event.target.click();
  }
});
$("#createBtn").addEventListener("click", showCreate);
$("#editBtn").addEventListener("click", () => showEditor());
async function setScreenHistoryPaused(paused) {
  await api(paused ? "/api/pause" : "/api/resume", {});
  await refreshStatus();
}
$("#historyPrivacySettings").addEventListener("click", () => {
  window.chrome?.webview?.postMessage("open-privacy");
});
$("#toggle").addEventListener("click", async () => {
  const feedback = $("#historyControlFeedback");
  feedback.textContent = "";
  try {
    await setScreenHistoryPaused(!$("#toggle").dataset.paused);
  } catch (error) {
    try { feedback.textContent = JSON.parse(error.message).error || "Couldn’t change screen history."; }
    catch { feedback.textContent = "Couldn’t change screen history."; }
  }
});
$("#menuBtn").addEventListener("click", () => $("#menu").classList.toggle("open"));
$("#lockBtn").addEventListener("click", async () => {
  clearWorkspaceState();
  ++momentStatusVersion;
  window.hideClipboard?.();
  window.syncCapyChatAccess?.(false, true);
  setMomentAccess(false);
  closeViewer();
  await api("/api/lock", {}); refreshStatus(); if (window.showHome) showHome();
});
document.querySelectorAll("#menu .items button").forEach((b) => b.addEventListener("click", async () => {
  $("#menu").classList.remove("open");
  const m = +b.dataset.min;
  if (!confirm(`Permanently delete every snapshot from the last ${m >= 60 ? m / 60 + " hour(s)" : m + " minutes"}? This cannot be undone.`)) return;
  ++deletingFrames; syncMoment();
  try {
    const r = await api("/api/delete", { minutes: m });
    closeViewer();
    alert(`Deleted ${r.deleted} snapshots.`);
    timeline(); refreshStatus();
  } finally { --deletingFrames; syncMoment(); }
}));
$("#vclose").addEventListener("click", closeViewer);
$("#vprev").addEventListener("click", () => viewing?.prev && openViewer(viewing.prev));
$("#vnext").addEventListener("click", () => viewing?.next && openViewer(viewing.next));
$("#vbookmark")?.addEventListener("click", async () => {
  const snapshot = viewing;
  const status = $("#vbookmarkStatus");
  if (!snapshot || !status) return;
  const name = prompt("Bookmark label", snapshot.title?.slice(0, 80) || "Snapshot");
  if (!name?.trim() || snapshot !== viewing) return;
  try { await api("/api/workspaces", {kind:"bookmarks", action:"save", name, id:snapshot.id, ts:snapshot.ts}); }
  catch { if (snapshot === viewing) status.textContent = "Couldn’t save the bookmark."; return; }
  if (snapshot === viewing) status.textContent = "Bookmark saved.";
  $("#historyFilters")?.dispatchEvent(new Event("capy-refresh-filters"));
});
$("#vcopy").addEventListener("click", () => navigator.clipboard.writeText($("#vtext").textContent));
$("#vdel").addEventListener("click", async () => {
  if (!viewing || !confirm("Permanently delete this snapshot?")) return;
  const frame = viewing, request = viewerRequest, revision = navRevision;
  const next = frame.prev || frame.next;
  ++deletingFrames; syncMoment();
  try {
    await api("/api/delete", { id:frame.id });
    document.querySelector(`.card[data-id="${frame.id}"][data-ts="${frame.ts}"]`)?.remove();
    if (request === viewerRequest && revision === navRevision) {
      closeViewer();
      if (main.querySelector(".history-page")) timeline(false, next);
      if (next) openViewer(next);
    }
    refreshStatus();
  } finally { --deletingFrames; syncMoment(); }
});
$("#viewer").addEventListener("click", (e) => { if (e.target.classList.contains("stage")) closeViewer(); });
document.addEventListener("keydown", (e) => {
  if (viewing && !document.querySelector("dialog[open]")) {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); return; }
    if (e.key === "Tab") {
      const stops = [...$("#viewer").querySelectorAll("button:enabled, input:enabled, summary")].filter(el => el.checkVisibility());
      const destination = e.shiftKey ? stops.at(-1) : stops[0];
      if (document.activeElement === (e.shiftKey ? stops[0] : stops.at(-1))) {
        e.preventDefault(); destination?.focus();
      }
    }
  }
  if (!e.defaultPrevented && !e.isComposing && !e.shiftKey && !e.altKey &&
      (e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault();
    if (document.querySelector("dialog[open]")) return;
    const workspaceSearch = document.querySelector(".clipboard-workspace #clq, #capyFindView #findQuery, .tools-workspace #toolsSearch, #preferences #prefSearch");
    if (workspaceSearch) {
      if (!workspaceSearch.disabled) { workspaceSearch.focus(); workspaceSearch.select(); }
      return;
    }
    if (document.querySelector(".home-hub")) { setNav("timeline"); main.innerHTML = '<p class="empty">Search your history or files.</p>'; }
    $("#q").focus(); $("#q").select(); }
  if (!viewing || document.querySelector("dialog[open]")) return;
  if (e.key === "Escape") closeViewer();
  if (e.target.closest("input, textarea, [contenteditable=true]")) return;
  if (e.key === "ArrowLeft" && viewing.prev) openViewer(viewing.prev);
  if (e.key === "ArrowRight" && viewing.next) openViewer(viewing.next);
});

const params = new URLSearchParams(location.search);
const startQ = params.get("q");
if (params.get("mode") === "files") document.querySelector('.modes button[data-mode="files"]').click();
if (params.has("upscale")) { window.addEventListener("DOMContentLoaded", () => upscaleIndexed(params.get("upscale")), {once:true}); } else
if (params.get("view") === "upscale") { showUpscale(); } else
if (startQ && !["files","find","capyfind","askfiles"].includes(params.get("view"))) { $("#q").value = startQ; (mode === "files" ? doFiles : doSearch)(startQ); }
else if (mode === "files") main.innerHTML = `<div class="empty">Describe the file or picture you want, then press Enter.</div>`;
else if (!params.get("view")) window.addEventListener("DOMContentLoaded", () => showHome(), {once:true});  // open on Ask Capy
refreshStatus();
setInterval(() => {
  if (!document.hidden && !document.body.classList.contains("overlay-hidden")) refreshStatus();
}, 5000);
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && !document.body.classList.contains("overlay-hidden")) refreshStatus();
});
