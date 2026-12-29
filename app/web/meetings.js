"use strict";
// Capy Space Meeting notes: live transcript (mic = You, PC sound = Others) and NPU-written notes. Text only, encrypted.
const MT = { since: 0, segs: [], timer: null, sources: localStorage.mrMeetSrc || "both" };
const mmss = (s) => { s = Math.max(0, Math.round(s)); const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60, x = s % 60;
  return (h ? h + ":" + String(m).padStart(2, "0") : m) + ":" + String(x).padStart(2, "0"); };
// A voice's shown name: the one the user or the notes gave it ("Speaker 2" -> "Dana"), otherwise its label.
const speakerName = (m, who) => m?.speakers?.[who]?.name || who;
const whoTag = (who, name = who) => `<span class="who ${esc(who.split(" ")[0])}" ${/^Speaker \d+$/.test(who) ? `data-voice="${(Number(who.split(" ")[1]) - 1) % 6 + 1}"` : ""}
  ${name !== who ? `title="${esc(who)}"` : ""}>${esc(name)}</span>`;
const segLine = (s, cls = "", index = null, m = null) => `<div class="seg-line ${cls}" ${index === null ? "" : `id="meet-line-${index}" tabindex="-1"`}>
  <span class="ts">${mmss(s.t)}</span>${whoTag(s.who, speakerName(m, s.who))}<span>${esc(s.text)}${index === null ? "" :
  ` <button type="button" class="btn sm" data-segment-edit="${index}" aria-label="Edit transcript at ${mmss(s.t)}">${TH("Edit")}</button>`}</span></div>`;
const fmtMeet = (ts) => new Date(ts * 1000).toLocaleString([], { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
const SOURCES = [["both", "Call", T("Microphone and system audio")], ["mic", T("In person"), T("Microphone only")], ["system", T("System audio only"), T("For example, a webinar")]];

// Wait for each poll to finish before scheduling another. A detached view owns no more polls.
function pollMeetingView(view, tick, delay) {
  const poll = async () => {
    if (!view.isConnected) return;
    try { await tick(); }
    finally { if (view.isConnected) MT.timer = setTimeout(poll, delay); }
  };
  if (view.isConnected) MT.timer = setTimeout(poll, delay);
}

async function showMeetings(q = "") {
  clearInterval(MT.timer);
  setNav("meetings");
  main.innerHTML = `<div class="hub"><h1>${TH("Meeting notes")}</h1>
    <p class="muted">Capy transcribes your microphone (<b class="who You">${TH("You")}</b>) and system audio (<b class="who Others">${TH("Others")}</b>) on this device, then writes a summary,
      decisions and action items. Capy encrypts transcripts and discards the audio. Let people know you are transcribing the meeting.</p>
    <div class="mrec" id="mrec"></div>
    <div class="mlist-head">
      <h2>${TH("Past meetings")}</h2>
      <label class="msearch"><span class="sr-only">${TH("Search meetings")}</span>
        <input id="msearch" type="search" placeholder="${TH("Search meetings")}" value="${esc(q)}"></label></div>
    <div class="mlist" id="mlist"><div class="empty"><span class="spinner"></span></div></div></div>`;
  const search = $("#msearch"), recorder = $("#mrec");
  search.addEventListener("input", debounce(() => {
    if (search.isConnected) renderMeetingList(search.value.trim());
  }, 300));
  await Promise.all([renderRecorder(), renderMeetingList(q)]);
  pollMeetingView(recorder, meetingTick, 1000);
}

// Where Export menus can send things in one step besides the clipboard and a file (Apple Notes on a Mac).
let exportTargetsRequest = null;
function exportTargets() {
  exportTargetsRequest ??= api("/api/export/targets").catch(() => { exportTargetsRequest = null; return {}; });
  return exportTargetsRequest;
}

function debounce(fn, ms) { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }

async function renderRecorder() {
  const box = $("#mrec"); if (!box) return;
  let st;
  try { st = await api("/api/meetings/status"); }
  catch {
    if (!box.isConnected) return;
    box.innerHTML = '<p role="status">Couldn’t check the recorder.</p><button class="btn">Try again</button>';
    box.querySelector("button").onclick = renderRecorder;
    return;
  }
  if (!box.isConnected) return;
  MT.recording = st.recording;
  box.classList.toggle("on", st.recording);
  if (!st.recording) {
    box.innerHTML = `<div class="row mrec-main"><input type="text" id="mtitle" aria-label="${TH("Meeting name")}" placeholder="${TH("Meeting name (optional), e.g. Weekly sync with design")}">
        <button class="btn recgo" id="mstart"><span class="rec-dot" aria-hidden="true"></span>${TH("Start taking notes")}</button></div>
      <div class="row mrec-options"><span class="seg" id="msrc">${SOURCES.map(([v, l, d]) => `<button type="button" data-v="${v}" title="${d}" class="${MT.sources === v ? "on" : ""}">${l}</button>`).join("")}</span>
        <label id="mmicLabel">${TH("Microphone")} <select class="btn" id="mmic"><option value="">${TH("System default")}</option></select></label></div>
      <p class="muted" role="status"></p>
      <p class="muted mrec-hint">${TH("You can also say “start meeting notes”. Headphones give the cleanest separation between your microphone and system audio.")}</p>`;
    const start = $("#mstart"), note = box.querySelector("[role=status]");
    const mic = $("#mmic");
    let inputs = [];
    api("/api/meetings/inputs").then(devices => {
      if (!mic.isConnected || !Array.isArray(devices)) return;
      inputs = devices;
      mic.append(...devices.map((device, index) => new Option(device.name, index)));
    }).catch(() => {});
    const showReadiness = () => {
      $("#mmicLabel").hidden = MT.sources === "system";
      box.querySelectorAll("#msrc button").forEach(button => button.setAttribute("aria-pressed", String(button.dataset.v === MT.sources)));
      const reasons = Object.entries(st.audio_readiness || {}).filter(([source]) => MT.sources === "both" || source === MT.sources);
      note.textContent = reasons.map(([, reason]) => reason).join(" ");
    };
    showReadiness();
    box.querySelectorAll("#msrc button").forEach((b) => b.addEventListener("click", () => {
      MT.sources = b.dataset.v; localStorage.mrMeetSrc = MT.sources;
      box.querySelectorAll("#msrc button").forEach((x) => x.classList.toggle("on", x === b));
      showReadiness();
    }));
    start.addEventListener("click", async () => {
      box.dataset.pending = "start";
      start.disabled = true; start.innerHTML = `<span class="spinner"></span>Starting…`;
      const microphone = MT.sources !== "system" && mic.value !== "" ? inputs[Number(mic.value)] : null;
      try { await api("/api/meetings/start", { sources: MT.sources, title: $("#mtitle").value, ...(microphone ? {microphone} : {}) }); }
      catch (error) {
        if (start.isConnected) {
          start.disabled = false;
          start.textContent = T("Try starting notes again");
          note.textContent = error.message || T("Couldn’t start recording. Check microphone and system audio permissions.");
        }
        return;
      } finally { delete box.dataset.pending; }
      if (!box.isConnected) return;
      MT.since = 0; MT.segs = [];
      renderRecorder();
    });
    return;
  }
  box.innerHTML = `<div class="row"><span class="mclock" id="mclock">${mmss(st.elapsed)}</span>
      <span id="mmeters" class="row" style="flex:1"></span>
      <button class="btn primary" id="mstop">■ Stop and write notes</button></div>
    <span role="status"></span><div class="mlive" id="mlive"><div class="muted">${TH("Listening… words appear a second or two after they're spoken.")}</div></div>`;
  const stop = $("#mstop");
  stop.addEventListener("click", async () => {
    box.dataset.pending = "stop";
    stop.disabled = true; stop.innerHTML = `<span class="spinner"></span>Stopping…`;
    let r;
    try { r = await api("/api/meetings/stop", {}); }
    catch {
      if (stop.isConnected) {
        stop.disabled = false; stop.textContent = T("Stop and write notes");
        box.querySelector("[role=status]").textContent = T("Couldn’t confirm that recording stopped. Try again.");
      }
      return;
    } finally { delete box.dataset.pending; }
    if (!stop.isConnected) return;
    MT.recording = false;
    if (r.id) showMeeting(r.id); else showMeetings();
  });
  MT.since = 0; MT.segs = [];
}

async function meetingTick() {
  const box = $("#mrec"), live = $("#mlive");
  if (!box || box.dataset.pending) return;
  const lv = await api(`/api/meetings/live?since=${MT.since}`).catch(() => null);
  if (!lv || !box.isConnected || box.dataset.pending || live !== $("#mlive")) return;
  if (lv.recording !== !!MT.recording) return Promise.all([renderRecorder(), renderMeetingList($("#msearch").value.trim())]);
  if (MT.listBusy) { MT.listBusy = false; renderMeetingList($("#msearch")?.value.trim() || ""); }
  if (!lv.recording || !live) return;
  MT.segs.push(...lv.segments); MT.since += lv.segments.length;
  $("#mclock").textContent = mmss(lv.elapsed);
  $("#mmeters").innerHTML = lv.tracks.map((t) => `<span class="meter"><b class="who ${esc(t.who)}">${esc(t.who === "Others" ? T("System audio") : t.who === "Speaker" ? "Microphone" : t.who)}</b><i aria-hidden="true"><b style="--level:${Math.min(1, Math.max(0, Number(t.level) || 0))}"></b></i>${t.error ? `<span style="color:var(--rec)">${esc(t.error)}</span>` : ""}</span>`).join("");
  const atEnd = live.scrollHeight - live.scrollTop - live.clientHeight < 40;
  const partials = lv.tracks.filter((t) => t.partial).map((t) => segLine({ t: lv.elapsed, who: t.who, text: t.partial }, "partial"));
  live.innerHTML = (MT.segs.length || partials.length) ? MT.segs.slice(-200).map((s) => segLine(s)).join("") + partials.join("")
    : `<div class="muted">${TH("Listening… words appear a second or two after they're spoken.")}</div>`;
  if (atEnd) live.scrollTop = live.scrollHeight;
}

async function renderMeetingList(q) {
  const list = $("#mlist"); if (!list) return;
  const search = $("#msearch");
  const current = () => list.isConnected && search.value.trim() === q;
  let rows;
  try { rows = await api(`/api/meetings${q ? "?q=" + encodeURIComponent(q) : ""}`); }
  catch {
    if (current()) {
      list.innerHTML = '<p role="status">Couldn’t load meetings.</p><button class="btn">Try again</button>';
      list.querySelector("button").onclick = () => renderMeetingList(search.value.trim());
    }
    return;
  }
  if (!current()) return;
  MT.listBusy = rows.some((r) => r.status === "processing" || r.phase);
  if (!rows.length && q) { list.innerHTML = `<div class="empty">${TH("No meetings match that.")}</div>`; return; }
  if (!rows.length) {
    list.replaceChildren(emptyState({scene:"meetings", title:T("No meetings yet"),
      text:T("Start notes when a call begins. Capy writes the summary, decisions and action items when it ends."),
      action:T("Name your next meeting"), run:() => { const name = $("#mtitle"); name?.scrollIntoView({block:"nearest"}); name?.focus(); }}));
    return;
  }
  list.innerHTML = rows.map((r) => {
    const chip = r.status === "recording" ? `<span class="chip err">● recording</span>`
      : (r.phase || r.status === "processing") ? `<span class="chip busy"><span class="spinner" style="width:9px;height:9px"></span>${esc(r.phase || "writing notes")}</span>`
      : r.status === "error" ? `<span class="chip err">notes failed</span>` : r.actions ? `<span class="chip">${r.actions} action item${r.actions > 1 ? "s" : ""}</span>` : "";
    return `<button type="button" class="mitem" style="text-align:left" data-mid="${r.id}"><span class="row" style="display:flex;justify-content:space-between;gap:10px"><b>${esc(r.title)}</b>${chip}</span>
      <div class="t"><span>${esc(fmtMeet(r.started))} · ${Math.max(1, Math.round(r.duration / 60))} min · ${r.words} words${r.people?.length ? ` · with ${esc(r.people.join(", "))}` : ""}</span></div>
      ${r.snippet ? `<span class="s">“${esc(r.snippet)}”</span>` : r.summary ? `<span class="s">${esc(r.summary)}</span>` : ""}</button>`;
  }).join("");
  list.querySelectorAll("[data-mid]").forEach((el) => el.addEventListener("click", () => showMeeting(el.dataset.mid)));
}

// ---------------------------------------------------------------- one meeting
async function showMeeting(id, focusAt = null) {
  clearInterval(MT.timer);
  setNav("meetings");
  const revision = navRevision;
  main.innerHTML = '<div class="empty" role="status">Opening meeting…</div>';
  let m;
  try { m = await api(`/api/meetings/${id}`); } catch { if (revision === navRevision) return showMeetings(); return; }
  if (revision !== navRevision) return;
  if (m.status === "recording") return showMeetings();  // still live: the recorder panel shows it
  MT.detail = id; MT.detailStatus = m.status + (m.phase || "");
  const n = m.notes || {};
  const list = (arr) => arr?.length ? `<ul>${arr.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : `<span class="muted">${TH("None")}</span>`;
  const busy = !!(m.status === "processing" || m.phase);
  MT.detailBusy = busy;
  const voices = [...new Set(m.segments.map((segment) => segment.who))];
  const notes = busy ? `<div class="mrec"><span class="spinner"></span>Preparing meeting notes… ${esc(m.phase || "")}</div>`
    : m.status === "error" ? `<div class="mrec" style="border-color:var(--rec)">Couldn't write notes: ${esc(m.error || "")} <button class="btn" id="mredo2">${TH("Try again")}</button></div>`
    : `<div class="mnotes">
      <section class="wide"><h3>${TH("Summary")}</h3>${esc(n.summary || "")}</section>
      <section class="wide"><h3>${TH("Action items")}</h3>${(n.action_items || []).length ? n.action_items.map((a, i) => `<label class="act ${a.done ? "done" : ""}">
        <input type="checkbox" data-ai="${i}" ${a.done ? "checked" : ""}><span>${esc(a.task)}${a.owner ? `<small>👤 ${esc(a.owner)}</small>` : ""}${a.due ? `<small>📅 ${esc(a.due)}</small>` : ""}</span></label>`).join("") : `<span class="muted">${TH("None")}</span>`}</section>
      <section><h3>${TH("Decisions")}</h3>${list(n.decisions)}</section>
      <section><h3>${TH("Open questions")}</h3>${list(n.open_questions)}</section>
      <section class="wide"><h3>${TH("Key points")}</h3>${list(n.key_points)}</section></div>`;
  main.innerHTML = `<div class="hub" id="mdetail">
    <div class="row" style="display:flex;gap:8px;align-items:center;margin-top:10px"><button class="btn" id="mback">← All meetings</button><span style="flex:1"></span>
      <button type="button" class="btn" id="mexport" popovertarget="mexportMenu" aria-haspopup="true">Export ▾</button>
      <div class="answer-options answer-action-menu" id="mexportMenu" popover="auto" role="group" aria-label="${TH("Export this meeting")}">
        <button type="button" data-export="copy">${TH("Copy notes")}</button>
        <button type="button" data-export="copy-all">${TH("Copy notes and transcript")}</button>
        <a href="/api/meetings/${id}.md" download data-export="download">Download Markdown (.md)</a>
        <button type="button" data-export="notes" hidden>${TH("Send to Apple Notes")}</button>
      </div>
      <span id="mexportStatus" class="muted" role="status"></span>
      <button class="btn" id="mredo" ${busy ? "disabled" : ""}>${TH("Rewrite notes")}</button>
      <button class="btn" data-note-field="summary" ${busy ? "disabled" : ""}>${TH("Rewrite summary")}</button>
      <button class="btn" data-note-field="action_items" ${busy ? "disabled" : ""}>${TH("Rewrite action items")}</button>
      <button class="btn danger" id="mdel">${TH("Delete")}</button></div>
    <h1 id="mttl" title="${TH("Click to rename")}">${esc(m.title || n.title || T("Untitled meeting"))}</h1>
    <div class="muted">${esc(fmtMeet(m.started))} · ${Math.max(1, Math.round(m.duration / 60))} min · ${m.segments.length} lines ·
      ${m.sources === "both" ? "microphone + system audio" : m.sources === "mic" ? "microphone only" : "system audio only"}</div>
    ${m.calendar?.attendees?.length ? `<div class="mpeople muted"><span aria-hidden="true">📅</span> From ${esc(m.calendar.source || "your calendar")}${m.calendar.title && m.calendar.title !== m.title ? ` (“${esc(m.calendar.title)}”)` : ""} ·
      Invited: ${m.calendar.attendees.map((a) => `<span title="${esc(a.email || "")}">${esc(a.me ? "you" : a.name)}${a.name === m.calendar.organizer ? " (organizer)" : ""}</span>`).join(", ")}</div>` : ""}
    ${voices.length ? `<div class="mspeakers" role="group" aria-label="Speakers"><span class="muted">${TH("Speakers")}</span>
      ${voices.map((who) => `<button type="button" class="btn sm" data-speaker="${esc(who)}" ${busy ? "disabled" : ""}
        aria-label="Name ${esc(speakerName(m, who))}">${whoTag(who, speakerName(m, who))}${speakerName(m, who) !== who ? `<small class="muted">${esc(who)}</small>` : ""}<span aria-hidden="true"> ✎</span></button>`).join("")}
      <span class="muted mspeakers-hint">${TH("Click a speaker to name them everywhere they speak.")}</span></div>` : ""}
    ${notes}
    <form class="mask" id="mask"><input id="maskq" placeholder="${TH("Ask about this meeting… e.g. what did we agree about the budget? who owns the timeline?")}" ${busy ? "disabled" : ""}>
      <button class="btn primary">${TH("Ask")}</button></form><div id="mans"></div>
    <details class="mtrans" ${n.summary && focusAt === null ? "" : "open"}><summary>Transcript (${m.segments.length} lines)</summary>
      <input id="mfilter" class="hkrec" style="width:260px;margin-top:10px" placeholder="${TH("Find in transcript…")}">
      <p id="mtransStatus" class="muted" role="status"></p>
      <div class="lines" id="mlines">${m.segments.map((s, i) => segLine(s, "", busy ? null : i, m)).join("") || `<span class="muted">${TH("No speech was heard.")}</span>`}</div></details></div>`;
  $("#mback").addEventListener("click", () => showMeetings());
  $("#mttl").addEventListener("click", async () => {
    const title = $("#mttl"), t = prompt(T("Rename meeting"), title.textContent); if (!t) return;
    const r = await api(`/api/meetings/${id}/rename`, {title:t}); title.textContent = r.title;
  });
  exportTargets().then((targets) => { const b = main.querySelector('[data-export="notes"]'); if (b) b.hidden = !targets.apple_notes; });
  $("#mexportMenu").addEventListener("click", async (event) => {
    const item = event.target.closest("[data-export]");
    if (!item) return;
    const status = $("#mexportStatus"), kind = item.dataset.export;
    $("#mexportMenu").hidePopover();
    if (kind === "download") { status.textContent = T("Markdown file downloaded."); return; }
    status.textContent = kind === "notes" ? T("Sending to Apple Notes…") : "Copying…";
    try {
      if (kind === "notes") {
        await api(`/api/meetings/${id}/export`, {to: "notes"});
        if (status.isConnected) status.textContent = T("Added to Apple Notes, in the Capy Space folder.");
        return;
      }
      const response = await fetch(`/api/meetings/${id}.md${kind === "copy" ? "?transcript=0" : ""}`);
      if (!response.ok) throw new Error();
      await navigator.clipboard.writeText(await response.text());
      if (status.isConnected) status.textContent = kind === "copy" ? T("Notes copied as Markdown.") : T("Notes and transcript copied.");
    } catch (error) {
      if (status.isConnected) status.textContent = error.message || (kind === "notes" ? T("Couldn’t reach Apple Notes. Try again.") : T("Couldn’t copy. Try again."));
    }
  });
  const redo = async event => {
    const button = event.currentTarget, field = button.dataset.noteField;
    button.disabled = true;
    try { await api(`/api/meetings/${id}/renotes`, field ? {field} : {}); if (revision === navRevision) showMeeting(id); }
    catch { if (button.isConnected) { button.disabled = false; button.textContent = T("Retry rewriting notes"); } }
  };
  $("#mredo").addEventListener("click", redo); $("#mredo2")?.addEventListener("click", redo);
  main.querySelectorAll("[data-note-field]").forEach(button => button.addEventListener("click", redo));
  $("#mdel").addEventListener("click", async () => {
    if (!confirm("Delete this meeting's notes and transcript permanently?")) return;
    await api(`/api/meetings/${id}/delete`, {}); if (revision === navRevision) showMeetings();
  });
  main.querySelectorAll("[data-ai]").forEach(cb=>{
    const a=n.action_items[+cb.dataset.ai], b=document.createElement("button");
    b.type="button"; b.className="btn sm"; b.textContent=T("Track follow-up");
    b.onclick=()=>capyWork.follow(a.task,a.owner);
    cb.closest(".act").after(b);
  });
  main.querySelectorAll("[data-ai]").forEach((cb) => cb.addEventListener("change", async () => {
    await api(`/api/meetings/${id}/action`, { i: +cb.dataset.ai, done: cb.checked });
    cb.closest(".act").classList.toggle("done", cb.checked);
  }));
  main.querySelectorAll("[data-speaker]").forEach((button) => button.addEventListener("click", async () => {
    const label = button.dataset.speaker;
    const name = prompt(`Who is ${label}? Leave empty to go back to “${label}”.`, speakerName(m, label) === label ? "" : speakerName(m, label));
    if (name === null) return;
    button.disabled = true;
    try { await api(`/api/meetings/${id}/speaker`, {label, name}); if (revision === navRevision) showMeeting(id); }
    catch { if (button.isConnected) { button.disabled = false; $("#mtransStatus").textContent = T("Couldn’t rename that speaker. Try again."); } }
  }));
  $("#mfilter").addEventListener("input", () => {
    const f = $("#mfilter").value.trim().toLowerCase();
    $("#mlines").innerHTML = m.segments.map((s, i) => (!f || s.text.toLowerCase().includes(f) || s.who.toLowerCase() === f
      || speakerName(m, s.who).toLowerCase() === f) ? segLine(s, "", busy ? null : i, m) : "").join("") || `<span class="muted">${TH("No lines match.")}</span>`;
  });
  $("#mlines").onclick = async event => {
    const button = event.target.closest("[data-segment-edit]");
    if (!button || busy) return;
    const i = Number(button.dataset.segmentEdit), segment = m.segments[i];
    const speaker = prompt(T("Speaker name"), segment.who);
    if (speaker === null) return;
    const seconds = prompt(T("Timestamp in seconds"), String(segment.t));
    if (seconds === null) return;
    button.disabled = true;
    try {
      await api(`/api/meetings/${id}/segment`, {i, speaker, seconds:Number(seconds), revision:m.transcript_revision || 0});
      if (button.isConnected) showMeeting(id, Number(seconds));
    } catch { if (button.isConnected) { button.disabled = false; $("#mtransStatus").textContent = T("Couldn’t update this line. Check the timestamp or reopen the meeting."); } }
  };
  if (focusAt !== null && !busy) {
    const i = m.segments.findIndex(segment => Math.abs(segment.t - focusAt) <= 1);
    const line = document.getElementById(`meet-line-${i}`);
    if (line) { line.scrollIntoView({block:"center"}); line.focus({preventScroll:true}); }
    else $("#mtransStatus").textContent = T("That timestamp has no matching transcript line.");
  }
  $("#mask").addEventListener("submit", (e) => { e.preventDefault(); const q = $("#maskq").value.trim(); if (q) askMeeting(id, q, $("#mans")); });
  if (busy) pollMeetingView($("#mdetail"), meetingDetailTick, 2000);
}

async function meetingDetailTick() {
  if (!MT.detailBusy) return;
  const revision = navRevision;
  const m = await api(`/api/meetings/${MT.detail}`).catch(() => null);
  if (revision === navRevision && m && m.status + (m.phase || "") !== MT.detailStatus) return showMeeting(MT.detail);
}

async function askMeeting(id, q, box, msg = null) {
  const answer = document.createElement("div");
  answer.className = "manswer";
  answer.textContent = T("Reading the meeting…");
  box?.replaceChildren(answer);
  try {
    const r = await fetch(`/api/meetings/${id}/ask`, {method:"POST",
      headers:{"Content-Type":"application/json", "X-MyRecall":"1"}, body:JSON.stringify({q})});
    return await readToolAnswer(r, text => {
      const html = mdLite(text).replace(/\[(\d{1,3}):(\d\d)(?::(\d\d))?\]/g, (quote, a, b, c) => {
        const time = c === undefined ? Number(a) * 60 + Number(b) : Number(a) * 3600 + Number(b) * 60 + Number(c);
        return `<button type="button" class="btn sm" data-meeting-at="${time}" data-meeting-id="${esc(id)}">${quote}</button>`;
      });
      if (box && answer.isConnected) answer.innerHTML = html;
      if (msg) { msg.content = text; msg.html = html; renderConv(); }
    });
  } catch (error) {
    if (!box) throw error;
    answer.textContent = T("Couldn’t answer from this meeting. Try again.");
  }
}

document.addEventListener("click", event => {
  const button = event.target.closest("[data-meeting-at]");
  if (button) showMeeting(button.dataset.meetingId, Number(button.dataset.meetingAt));
});

// ---------------------------------------------------------------- hub integration ("start meeting notes", "what did we decide…")
function meetingRoute(s) {
  if (/\b(start|begin|take|taking|record)\b.*\b(meeting notes|notes|minutes|transcri\w*)\b/.test(s) || /\brecord (this|the) (meeting|call)\b/.test(s)) return "meetstart";
  if (/\b(stop|end|finish)\b.*\b(meeting notes|notes|transcri\w*|recording the (meeting|call))\b/.test(s)) return "meetstop";
  if (/\b(meeting|meetings|standup|stand-up|(?:the|my|our|this|that|last|latest|today'?s|yesterday'?s|on a|sales|phone|zoom|team) (?:\w+ )?(?:call|sync)|1:1 with|one on one)\b/.test(s) && /\b(what|who|when|did|decide|decided|agree|agreed|action items?|summar\w*|said|say|todo|to-do|follow.?ups?|recap)\b/.test(s)) return "meetask";
  return null;
}

async function doMeetingInline(kind, q, msg) {
  if (kind === "meetstart") {
    const st = await api("/api/meetings/start", { sources: MT.sources, title: "" });
    msg.content = T("Taking meeting notes."); msg.spoken = "Okay, I'm taking notes. Say stop meeting notes when you're done.";
    msg.html = `${st.recording ? "● Taking meeting notes (microphone + system audio)." : T("Couldn't start.")} <a id="mopen">${TH("Open the live transcript")}</a>`;
    renderConv(); $("#mopen")?.addEventListener("click", () => showMeetings());
    return;
  }
  if (kind === "meetstop") {
    const r = await api("/api/meetings/stop", {});
    msg.content = r.id ? "Stopped. Writing your notes." : T("No meeting was being recorded.");
    msg.spoken = r.id ? "Stopped. I'm writing your notes now." : msg.content;
    msg.html = esc(msg.content) + (r.id ? ` <a id="mopen">${TH("Open them")}</a>` : "");
    renderConv(); $("#mopen")?.addEventListener("click", () => showMeeting(r.id));
    return;
  }
  const latest = /\b(last|latest|most recent|today'?s|this morning'?s|just now|that)\b/.test(q.toLowerCase());
  const stop = new Set(["meeting", "meetings", "call", "what", "did", "we", "the", "in", "about", "decide", "decided", "agree", "agreed", "who", "last", "latest", "say", "said", "from", "my", "our"]);
  const terms = q.toLowerCase().replace(/[^\w\s]/g, " ").split(/\s+/).filter((w) => w.length > 2 && !stop.has(w)).join(" ");
  let rows = (!latest && terms) ? await api(`/api/meetings?q=${encodeURIComponent(terms)}`) : [];
  if (!rows.length) rows = await api("/api/meetings");
  rows = rows.filter((r) => r.status === "done");
  if (!rows.length) { msg.html = "I don't have any finished meeting notes yet."; msg.content = msg.html; return renderConv(); }
  const m = rows[0];
  msg.via = `Meeting notes · ${m.title} · ${fmtMeet(m.started)}`;
  await askMeeting(m.id, q, null, msg);
  msg.html = mdLite(msg.content) + `<div><a id="mopen${m.id}">${TH("Open the full notes")}</a></div>`;
  renderConv(); $(`#mopen${m.id}`)?.addEventListener("click", () => showMeeting(m.id));
}
