"use strict";
// Projects and Day in review (app/projects.py, app/recap.py; routes in organizeroutes.py).
// Projects group saved chats, files, screenshots, clips and meetings, and answer questions from only what's in them.
// Day in review recaps one day;
// its Week view is in timespent.js.

const ORG = {projectRequest: 0};
const PROJECT_KINDS = {
  chat: {icon: "chat", one: T("Saved chat"), many: n => Tn(n, "{count} chat", "{count} chats")},
  file: {icon: "files", one: T("File"), many: n => Tn(n, "{count} file", "{count} files")},
  moment: {icon: "timeline", one: T("Screenshot"), many: n => Tn(n, "{count} screenshot", "{count} screenshots")},
  clip: {icon: "clipboard", one: T("Clip"), many: n => Tn(n, "{count} clip", "{count} clips")},
  meeting: {icon: "meetings", one: T("Meeting notes"), many: n => Tn(n, "{count} meeting", "{count} meetings")},
};
const orgWhen = ts => ts ? new Date(ts * 1000).toLocaleDateString([], {month: "short", day: "numeric", year:
  new Date(ts * 1000).getFullYear() === new Date().getFullYear() ? undefined : "numeric"}) : "";
const orgMinutes = minutes => {
  const h = Math.floor(minutes / 60), m = minutes % 60;
  return h ? (m ? `${h}h ${m}m` : `${h}h`) : `${m}m`;
};

// A page section that failed to load: the server's message and a way to try again.
function orgFailed(box, error, retry) {
  if (!box?.isConnected) return;
  const locked = error?.status === 423;
  box.innerHTML = `<div class="empty" role="alert"><p>${esc(locked ? T("Capy Space is locked. Unlock it to see this page.")
    : error?.message || T("Something went wrong. Try again."))}</p>
    <button type="button" class="btn">${locked ? TH("Unlock") : TH("Try again")}</button></div>`;
  box.querySelector("button").onclick = async () => {
    if (locked && typeof requireUnlock === "function") { try { await requireUnlock(); } catch { return; } }
    retry();
  };
}

// ---------------------------------------------------------------- Projects

function showProjects() {
  setNav("projects");
  main.innerHTML = `<section class="hub organize projects" aria-labelledby="projectsTitle">
    <div class="org-head"><h1 id="projectsTitle" tabindex="-1">${TH("Projects")}</h1></div>
    <p class="muted org-lede">${TH("Group saved chats, files, screenshots, clips and meeting notes for one piece of work, then ask questions that Capy answers from only that project.")}</p>
    <form class="org-new" id="newProject"><label class="sr-only" for="newProjectName">${TH("Project name")}</label>
      <input id="newProjectName" class="hkrec" maxlength="80" placeholder="${TH("New project name, e.g. Q1 launch")}" autocomplete="off" required>
      <button class="btn primary" type="submit">${TH("Create project")}</button><span class="muted" role="status"></span></form>
    <div id="projectList"><div class="empty"><span class="spinner"></span></div></div></section>`;
  const form = $("#newProject");
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const button = form.querySelector("button"), status = form.querySelector("[role=status]");
    button.disabled = true;
    try {
      const p = await api("/api/projects/create", {name: form.elements[0].value});
      showProject(p.id);
    } catch (error) { reportError(error, status); }
    finally { button.disabled = false; }
  });
  return renderProjectList();
}

async function renderProjectList() {
  const box = $("#projectList"); if (!box) return;
  let r;
  try { r = await api("/api/projects"); } catch (error) { return orgFailed(box, error, renderProjectList); }
  if (!box.isConnected) return;
  if (!r.projects.length) {
    box.innerHTML = `<div class="empty org-empty"><p><b>${TH("No projects yet")}</b></p>
      <p class="muted">${TH("Name your first project above. You can add things to it from here, or with Add to project when you look at a screenshot in Screen history.")}</p></div>`;
    return;
  }
  box.innerHTML = `<ul class="org-cards" aria-label="${TH("Your projects")}">${r.projects.map(p => {
    const parts = Object.entries(p.counts).filter(([, n]) => n).map(([k, n]) => PROJECT_KINDS[k].many(n));
    return `<li><button type="button" class="org-card" data-project="${esc(p.id)}">
      <span class="org-card-icon" aria-hidden="true">${icon("files")}</span>
      <span class="org-card-text"><b>${esc(p.name)}</b>
        <span class="muted">${esc(parts.length ? parts.join(" · ") : T("Empty"))}</span></span>
      <span class="muted org-card-when">${esc(T("Updated {date}", {date: orgWhen(p.updated)}))}</span></button></li>`;
  }).join("")}</ul>`;
  box.querySelectorAll("[data-project]").forEach(b => b.onclick = () => showProject(b.dataset.project));
}

function showProject(pid) {
  setNav("projects");
  ORG.project = pid;
  main.innerHTML = `<section class="hub organize project" aria-labelledby="projectTitle">
    <button type="button" class="btn sm org-back" data-back>‹ ${TH("All projects")}</button>
    <div class="org-head"><h1 id="projectTitle" tabindex="-1"><span class="spinner"></span></h1>
      <div class="org-actions" hidden><button type="button" class="btn" data-suggest>${TH("Suggest related items")}</button><button type="button" class="btn primary" data-add>${icon("attach")}${TH("Add to project")}</button>
        <details class="org-more"><summary class="btn" aria-label="${TH("More project actions")}">…</summary><div class="org-menu">
          <button type="button" data-rename>${TH("Rename…")}</button><button type="button" class="danger" data-delete>${TH("Delete project…")}</button></div></details></div></div>
    <p class="muted" id="projectMeta"></p>
    <form class="org-ask" id="projectAsk" hidden><label class="sr-only" for="projectQuestion">${TH("Ask about this project")}</label>
      <span class="org-ask-icon" aria-hidden="true">${icon("chat")}</span>
      <input id="projectQuestion" maxlength="1800" autocomplete="off" placeholder="${TH("Ask about this project…")}" required>
      <button class="btn primary" type="submit">${TH("Ask")}</button></form>
    <div id="projectAnswer" class="org-answer" aria-live="polite" hidden></div>
    <div id="projectItems"><div class="empty"><span class="spinner"></span></div></div></section>`;
  const section = main.querySelector(".project");
  section.querySelector("[data-back]").onclick = () => showProjects();
  section.querySelector("[data-suggest]").onclick = () => {
    const added = new Set((ORG.projectItems || []).map(i=>i.kind+":"+i.ref.id));
    window.capyAssist.open("project", ORG.projectName || "", {
      has:(kind,id)=>added.has(kind+":"+id),
      async add(kind,row) {
        await quietApi('/api/projects/'+pid+'/add', {kind,ref:row.ref,label:row.label,meta:row.meta});
        added.add(kind+":"+row.ref.id);
        if (ORG.project===pid && window.capyUnlocked && capyOnScreen()) renderProject(pid);
      }
    });
  };
  section.querySelector("[data-add]").onclick = () => openProjectPicker(pid);
  section.querySelector("[data-rename]").onclick = async () => {
    section.querySelector(".org-more").open = false;
    const name = prompt(T("Rename project"), ORG.projectName || "");
    if (!name) return;
    try { await api(`/api/projects/${pid}/rename`, {name}); renderProject(pid); }
    catch (error) { reportError(error); }
  };
  section.querySelector("[data-delete]").onclick = async () => {
    section.querySelector(".org-more").open = false;
    if (!confirm(T("Delete “{name}”? The chats, files and other things in it stay where they are.", {name: ORG.projectName || ""}))) return;
    try { await api(`/api/projects/${pid}/delete`, {}); showProjects(); }
    catch (error) { reportError(error); }
  };
  $("#projectAsk").addEventListener("submit", event => { event.preventDefault(); askProject(pid); });
  return renderProject(pid);
}

async function renderProject(pid) {
  const box = $("#projectItems"); if (!box) return;
  const request = ++ORG.projectRequest;
  let p;
  try { p = await api(`/api/projects/${pid}`); }
  catch (error) {
    if (request !== ORG.projectRequest) return;
    $("#projectTitle").textContent = T("Project");
    return orgFailed(box, error, () => renderProject(pid));
  }
  if (!box.isConnected || request !== ORG.projectRequest) return;
  ORG.projectName = p.name;
  ORG.projectItems = p.items;
  $("#projectTitle").textContent = p.name;
  document.getElementById("workspaceTitle").textContent = p.name;
  main.querySelector(".org-actions").hidden = false;
  window.capyLayout?.pinProject(main.querySelector(".org-actions"),pid);
  $("#projectAsk").hidden = !p.items.length;
  $("#projectMeta").textContent = p.items.length
    ? Tn(p.items.length, "{count} item", "{count} items") + " · " + T("Updated {date}", {date: orgWhen(p.updated)}) : "";
  if (!p.items.length) {
    box.innerHTML = `<div class="empty org-empty"><p><b>${TH("This project is empty")}</b></p>
      <p class="muted">${TH("Add saved chats, files, screenshots, clips or meeting notes. Capy keeps a link to each one, not a copy.")}</p>
      <button type="button" class="btn primary">${TH("Add to project")}</button></div>`;
    box.querySelector("button").onclick = () => openProjectPicker(pid);
    return;
  }
  const groups = Object.keys(PROJECT_KINDS).map(kind => [kind, p.items.filter(i => i.kind === kind)]).filter(([, items]) => items.length);
  box.innerHTML = groups.map(([kind, items]) => `<section class="org-group" aria-labelledby="pg-${kind}">
    <h2 id="pg-${kind}">${icon(PROJECT_KINDS[kind].icon)}${esc(PROJECT_KINDS[kind].many(items.length))}</h2>
    <ul class="org-rows">${items.map(item => `<li class="org-row${item.available ? "" : " gone"}">
      <button type="button" class="org-row-main" data-open="${esc(item.id)}" ${item.available ? "" : "disabled"}>
        <span class="org-row-title">${esc(item.label)}</span>
        <span class="muted">${esc([item.app ? appName(item.app) : "", item.ts ? orgWhen(item.ts) : "",
          item.available ? "" : T("No longer available")].filter(Boolean).join(" · ") || T("Added {date}", {date: orgWhen(item.added)}))}</span></button>
      <button type="button" class="btn sm" data-remove="${esc(item.id)}" aria-label="${esc(T("Remove {name} from this project", {name: item.label}))}">${TH("Remove")}</button></li>`).join("")}</ul></section>`).join("");
  box.querySelectorAll("[data-open]").forEach(b => b.onclick = () => openProjectItem(p.items.find(i => i.id === b.dataset.open), b));
  box.querySelectorAll("[data-remove]").forEach(b => b.onclick = async () => {
    b.disabled = true;
    try { await api(`/api/projects/${pid}/remove`, {item: b.dataset.remove}); renderProject(pid); }
    catch (error) { b.disabled = false; showActionError(b, error); }
  });
}

async function openProjectItem(item, control) {
  if (!item) return;
  try {
    if (item.kind === "moment") return openViewer(item.ref.id, item.ref.ts);
    if (item.kind === "meeting") return showMeeting(item.ref.id);
    if (item.kind === "clip") return showClipboard("", item.ref.id);
    if (item.kind === "file") return await api("/api/files/open", {id: item.ref.id});
    const chat = await api("/api/chat-archive?id=" + encodeURIComponent(item.ref.id));
    if (hub.chat.length || hub.temporary) {
      showActionError(control, new Error(T("Start a new chat in Ask Capy, then open this saved chat.")));
      return;
    }
    goHome();
    hub.chat.push(...chat.messages.map(message => ({...message, privateContext: true})));
    renderConv();
  } catch (error) { showActionError(control, error); }
}

async function askProject(pid) {
  const form = $("#projectAsk"), box = $("#projectAnswer"), input = $("#projectQuestion");
  const question = input.value.trim();
  if (!question) return;
  const button = form.querySelector("button");
  button.disabled = true;
  box.hidden = false;
  box.innerHTML = `<p class="org-q">${esc(question)}</p><p role="status"><span class="spinner"></span>${TH("Reading this project…")}</p>`;
  try {
    const r = await api(`/api/projects/${pid}/ask`, {question});
    if (!box.isConnected || ORG.project !== pid) return;
    const chips = r.sources.map(s => `<button type="button" class="org-chip" data-item="${esc(s.item)}">
      <b>${s.n}</b>${icon(PROJECT_KINDS[s.kind].icon)}<span>${esc(s.label)}</span></button>`).join("");
    box.innerHTML = `<p class="org-q">${esc(question)}</p><div class="org-a">${CapyMarkdown.render(r.answer)}</div>
      ${chips ? `<div class="org-chips" aria-label="${TH("Sources")}">${chips}</div>` : ""}
      <p class="muted org-basis">${esc(T("Answered from {count} items in this project, on this computer.", {count: r.used || 0}))}
        ${r.unavailable ? esc(" " + Tn(r.unavailable, "{count} item is no longer available.", "{count} items are no longer available.")) : ""}</p>`;
    box.querySelectorAll("[data-item]").forEach(b => b.onclick = () =>
      openProjectItem((ORG.projectItems || []).find(i => i.id === b.dataset.item), b));
    input.value = "";
  } catch (error) {
    if (box.isConnected) box.innerHTML = `<p class="org-q">${esc(question)}</p><p role="alert">${esc(error.message)}</p>`;
  } finally { button.disabled = false; }
}

// The Add to project picker: search one kind of thing and add results with one click.
const PICKER_TABS = [
  ["chat", T("Saved chats"), T("Search saved chats")],
  ["file", T("Files"), T("Search your files")],
  ["moment", T("Screenshots"), T("Search screen history")],
  ["clip", T("Clips"), T("Search the clipboard")],
  ["meeting", T("Meetings"), T("Search meeting notes")],
];
async function projectPickerResults(kind, q, request = api) {
  const enc = encodeURIComponent(q);
  if (kind === "chat") return (await request("/api/chat-archive" + (q ? "?q=" + enc : ""))).map(c =>
    ({ref: {id: c.id}, label: c.title, sub: orgWhen(c.saved_at), meta: {ts: c.saved_at}}));
  if (kind === "file") {
    if (!q) return null;
    const r = await request("/api/files?q=" + enc);
    return [...(r.files || []), ...(r.images || [])].slice(0, 40).map(f =>
      ({ref: {id: f.id, path: f.path}, label: f.name, sub: f.path, meta: {ts: f.mtime}}));
  }
  if (kind === "moment") return (await request(q ? "/api/search?q=" + enc : "/api/timeline?limit=30")).slice(0, 40).map(f =>
    ({ref: {id: f.id, ts: f.ts}, label: f.title || appName(f.app), sub: `${appName(f.app)} · ${fmtFull(f.ts)}`,
      meta: {ts: f.ts, app: f.app || ""}, thumb: snapshotImageUrl(f.id, f.ts, true)}));
  if (kind === "clip") return (await request("/api/clips" + (q ? "?q=" + enc : ""))).slice(0, 40).map(c =>
    ({ref: {id: c.id}, label: String(c.text || c.title || T("Clip")).replace(/\s+/g, " ").slice(0, 140),
      sub: [appName(c.app), orgWhen(c.ts)].filter(Boolean).join(" · "), meta: {ts: c.ts, app: c.app || ""}}));
  return (await request("/api/meetings" + (q ? "?q=" + enc : ""))).filter(m => m.status === "done").slice(0, 40).map(m =>
    ({ref: {id: m.id}, label: m.title, sub: fmtMeet(m.started), meta: {ts: m.started}}));
}

function openProjectPicker(pid) {
  const dialog = document.createElement("dialog");
  dialog.className = "org-picker";
  dialog.setAttribute("aria-labelledby", "pickerTitle");
  dialog.innerHTML = `<div class="chat-details-heading"><h2 id="pickerTitle">${esc(T("Add to {name}", {name: ORG.projectName || T("project")}))}</h2>
      <button class="btn sm" type="button" data-close>${TH("Done")}</button></div>
    <div class="seg org-tabs" role="tablist" aria-label="${TH("What to add")}">${PICKER_TABS.map(([k, label], i) =>
      `<button type="button" role="tab" data-kind="${k}" aria-selected="${i === 0}" class="${i === 0 ? "on" : ""}">${icon(PROJECT_KINDS[k].icon)}${esc(label)}</button>`).join("")}</div>
    <label class="org-search"><span class="sr-only" id="pickerSearchLabel"></span>
      <input type="search" class="hkrec" maxlength="200" aria-labelledby="pickerSearchLabel" autocomplete="off"></label>
    <p class="muted" role="status"></p><ul class="org-results" role="list"></ul>`;
  const input = dialog.querySelector("input"), list = dialog.querySelector("ul"), status = dialog.querySelector("[role=status]");
  let kind = "chat", version = 0;
  const added = new Set((ORG.projectItems || []).map(i => i.kind + ":" + i.ref.id));
  let changed = false;
  async function load() {
    const mine = ++version, q = input.value.trim();
    const tab = PICKER_TABS.find(t => t[0] === kind);
    input.placeholder = tab[2] + "…";
    dialog.querySelector("#pickerSearchLabel").textContent = tab[2];
    status.innerHTML = '<span class="spinner"></span>';
    let rows;
    try { rows = await projectPickerResults(kind, q); }
    catch (error) { if (mine === version) { status.textContent = error.message; list.replaceChildren(); } return; }
    if (mine !== version || !dialog.open) return;
    status.textContent = rows === null ? T("Type to search your files.") : rows.length ? "" : T("Nothing found.");
    list.innerHTML = (rows || []).map((r, n) => {
      const have = added.has(kind + ":" + r.ref.id);
      return `<li>${r.thumb ? `<img src="${esc(r.thumb)}" alt="" loading="lazy">` : `<span class="org-result-icon" aria-hidden="true">${icon(PROJECT_KINDS[kind].icon)}</span>`}
        <span class="org-result-text"><b>${esc(r.label)}</b><span class="muted">${esc(r.sub || "")}</span></span>
        <button type="button" class="btn sm" data-n="${n}" ${have ? "disabled" : ""}>${have ? TH("Added") : TH("Add")}</button></li>`;
    }).join("");
    list.querySelectorAll("[data-n]").forEach(b => b.onclick = async () => {
      const r = rows[Number(b.dataset.n)];
      b.disabled = true;
      try {
        await api(`/api/projects/${pid}/add`, {kind, ref: r.ref, label: r.label, meta: r.meta});
        added.add(kind + ":" + r.ref.id);
        changed = true;
        b.textContent = T("Added");
      } catch (error) { b.disabled = false; status.textContent = error.message; }
    });
  }
  dialog.querySelectorAll("[data-kind]").forEach(b => b.onclick = () => {
    kind = b.dataset.kind;
    dialog.querySelectorAll("[data-kind]").forEach(x => { x.classList.toggle("on", x === b); x.setAttribute("aria-selected", String(x === b)); });
    load();
    input.focus();
  });
  input.addEventListener("input", debounce(load, 250));
  dialog.querySelector("[data-close]").onclick = () => dialog.close();
  dialog.addEventListener("close", () => { dialog.remove(); if (changed && ORG.project === pid) renderProject(pid); }, {once: true});
  document.body.append(dialog);
  showShellDialog(dialog);
  input.focus();
  load();
}

// "Add to project" for one thing shown elsewhere (a screenshot in the viewer): choose a project or make one.
async function addToProject(kind, ref, label, meta = {}) {
  const dialog = document.createElement("dialog");
  dialog.className = "org-picker org-choose";
  dialog.setAttribute("aria-labelledby", "chooseTitle");
  dialog.innerHTML = `<div class="chat-details-heading"><h2 id="chooseTitle">${TH("Add to project")}</h2>
      <button class="btn sm" type="button" data-close>${TH("Done")}</button></div>
    <p class="muted org-choose-what">${esc(label)}</p>
    <ul class="org-results" role="list"><li><span class="spinner"></span></li></ul>
    <form class="org-new"><label class="sr-only" for="chooseNew">${TH("New project name")}</label>
      <input id="chooseNew" class="hkrec" maxlength="80" placeholder="${TH("New project name")}" required>
      <button class="btn" type="submit">${TH("Create and add")}</button></form>
    <p class="muted" role="status"></p>`;
  const list = dialog.querySelector("ul"), status = dialog.querySelector("[role=status]");
  const add = async (pid, button) => {
    if (button) button.disabled = true;
    try {
      await api(`/api/projects/${pid}/add`, {kind, ref, label, meta});
      if (button) button.textContent = T("Added");
      status.textContent = T("Added.");
    } catch (error) { if (button) button.disabled = false; status.textContent = error.message; }
  };
  dialog.querySelector("[data-close]").onclick = () => dialog.close();
  dialog.querySelector("form").addEventListener("submit", async event => {
    event.preventDefault();
    try {
      const p = await api("/api/projects/create", {name: dialog.querySelector("#chooseNew").value});
      await add(p.id);
      dialog.close();
    } catch (error) { status.textContent = error.message; }
  });
  dialog.addEventListener("close", () => dialog.remove(), {once: true});
  document.body.append(dialog);
  showShellDialog(dialog);
  try {
    const r = await api("/api/projects");
    list.innerHTML = r.projects.length ? r.projects.map(p => `<li><span class="org-result-icon" aria-hidden="true">${icon("files")}</span>
      <span class="org-result-text"><b>${esc(p.name)}</b><span class="muted">${esc(Tn(p.items, "{count} item", "{count} items"))}</span></span>
      <button type="button" class="btn sm" data-pid="${esc(p.id)}">${TH("Add")}</button></li>`).join("")
      : `<li class="muted">${TH("No projects yet. Name one below.")}</li>`;
    list.querySelectorAll("[data-pid]").forEach(b => b.onclick = () => add(b.dataset.pid, b));
    (list.querySelector("button") || dialog.querySelector("#chooseNew")).focus();
  } catch (error) { list.innerHTML = `<li role="alert">${esc(error.message)}</li>`; }
}

// ---------------------------------------------------------------- Day in review

let recapDay = "";
function showRecap(day = "") {
  setNav("recap");
  recapDay = day;
  main.innerHTML = `<section class="hub organize recap timespent" aria-labelledby="recapTitle">
    <div class="org-head"><h1 id="recapTitle" tabindex="-1">${TH("Day in review")}</h1>${reviewViews(false)}</div>
    <div class="ts-week" role="group" aria-label="${TH("Day")}">
      <button type="button" class="btn sm" data-day="prev" aria-label="${TH("Previous day")}" title="${TH("Previous day")}">‹</button>
      <b id="recapDate" aria-live="polite"></b>
      <button type="button" class="btn sm" data-day="next" aria-label="${TH("Next day")}" title="${TH("Next day")}">›</button>
      <button type="button" class="btn sm" data-day="today" hidden>${TH("Today")}</button></div>
    <div id="recapBody"><div class="empty"><span class="spinner"></span></div></div></section>`;
  main.querySelector('[data-review="week"]').onclick = () => {
    showTimeSpent(recapDay);  // the week that holds this day
    main.querySelector('[data-review="week"]').focus();
  };
  return renderRecap();
}

async function renderRecap() {
  const body = $("#recapBody"); if (!body) return;
  const asked = recapDay;
  let r;
  try { r = await api("/api/recap" + (asked ? "?day=" + encodeURIComponent(asked) : "")); }
  catch (error) { return orgFailed(body, error, renderRecap); }
  if (!body.isConnected || asked !== recapDay) return;
  const section = body.closest(".recap");
  const label = new Date(r.date + "T12:00").toLocaleDateString([], {weekday: "long", month: "long", day: "numeric"});
  $("#recapDate").textContent = r.today ? T("Today · {date}", {date: label}) : label;
  section.querySelector('[data-day="next"]').disabled = !r.next;
  section.querySelector('[data-day="today"]').hidden = r.today;
  section.querySelector('[data-day="prev"]').onclick = () => showRecap(r.previous);
  section.querySelector('[data-day="next"]').onclick = () => r.next && showRecap(r.next);
  section.querySelector('[data-day="today"]').onclick = () => showRecap("");
  const span = r.first && r.last ? T("From {start} to {end}", {start: fmtTime(r.first), end: fmtTime(r.last)}) : "";
  const top = Math.max(1, ...r.apps.map(a => a.minutes));
  const appRows = r.apps.map((a, n) => `<li><button type="button" class="ts-row" data-app="${n}" title="${esc(T("Show {name} in Screen history for this day", {name: a.name}))}">
    <span class="ts-name">${esc(a.name)}</span><span class="ts-meter" aria-hidden="true"><span style="width:${(a.minutes / top * 100).toFixed(1)}%"></span></span>
    <span class="ts-time">${esc(orgMinutes(a.minutes))}</span><span class="ts-share muted">${Math.round(a.minutes / Math.max(1, r.minutes) * 100)}%</span></button></li>`).join("");
  const quiet = !r.minutes && !r.meetings.length;
  body.innerHTML = `${quiet ? `<div class="empty org-empty"><p><b>${r.today ? TH("Nothing to recap yet today") : TH("Nothing recorded this day")}</b></p>
      <p class="muted">${TH("Day in review is built from your screen history and meeting notes on this computer.")}</p></div>` : `
    <div class="ts-total"><b>${esc(orgMinutes(r.minutes))}</b> <span>${TH("active on this computer")}</span>
      <p class="muted">${esc(span)}</p></div>
    <div class="recap-cols">
      <section class="org-group" aria-labelledby="rc-work"><h2 id="rc-work">${icon("screen")}${TH("What you worked on")}</h2>
        ${r.worked_on.length ? `<ul class="org-rows">${r.worked_on.map((w, n) => `<li class="org-row"><button type="button" class="org-row-main" data-window="${n}">
          <span class="org-row-title">${esc(w.title)}</span><span class="muted">${esc(w.app)} · ${esc(orgMinutes(w.minutes))}</span></button></li>`).join("")}</ul>`
          : `<p class="muted">${TH("No windows with a few minutes or more.")}</p>`}</section>
      <section class="org-group" aria-labelledby="rc-time"><h2 id="rc-time">${icon("timespent")}${TH("Where the time went")}</h2>
        ${appRows ? `<ol class="ts-list">${appRows}</ol>` : `<p class="muted">${TH("No screen history this day.")}</p>`}
        ${r.sites.length ? `<p class="muted recap-sites">${esc(r.sites.map(s => `${s.site} ${orgMinutes(s.minutes)}`).join(" · "))}</p>` : ""}</section>
      <section class="org-group" aria-labelledby="rc-meet"><h2 id="rc-meet">${icon("meetings")}${TH("Meetings")}</h2>
        ${r.meetings.length ? `<ul class="org-rows">${r.meetings.map(m => `<li class="org-row"><button type="button" class="org-row-main" data-meeting="${esc(m.id)}">
          <span class="org-row-title">${esc(m.title)}</span><span class="muted">${esc(fmtTime(m.started))}${m.summary ? " · " + esc(m.summary.slice(0, 160)) : ""}</span></button></li>`).join("")}</ul>`
          : `<p class="muted">${TH("No meeting notes this day.")}</p>`}</section>
    </div>`}
    <div class="recap-evening"><label class="recap-toggle"><input type="checkbox" id="recapEvening" ${r.evening.enabled ? "checked" : ""}>
      <span>${esc(T("Remind me with this recap at {time} on days I’m at the computer", {time: r.evening.time}))}</span></label>
      <span class="muted" role="status"></span></div>`;
  const openHistory = filter => {
    historyFilter = {...NO_HISTORY_FILTER, from: r.date, to: r.date, ...filter};
    timeline();
  };
  body.querySelectorAll("[data-app]").forEach(b => b.onclick = () => openHistory({app: r.apps[b.dataset.app].app}));
  body.querySelectorAll("[data-window]").forEach(b => b.onclick = () => openHistory({app: r.worked_on[b.dataset.window].raw_app}));
  body.querySelectorAll("[data-meeting]").forEach(b => b.onclick = () => showMeeting(b.dataset.meeting));
  const toggle = $("#recapEvening");
  toggle.onchange = async () => {
    const status = body.querySelector(".recap-evening [role=status]");
    try {
      await api("/api/prefs/all", {recap_evening: toggle.checked});
      status.textContent = toggle.checked ? T("On. You can change the time in Settings.") : T("Off.");
    } catch (error) { toggle.checked = !toggle.checked; reportError(error, status); }
  };
}

// The screenshot viewer's Add to project button.
$("#vproject")?.addEventListener("click", () => {
  if (!viewing) return;
  addToProject("moment", {id: viewing.id, ts: viewing.ts}, viewing.title || appName(viewing.app), {ts: viewing.ts, app: viewing.app || ""});
});
