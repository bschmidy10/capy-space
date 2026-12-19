"use strict";
// Capy Space hub, part 2 of 5: voice (mic, spoken replies), the Copilot-key inbox and the Capy utility views.
// Loaded after hub.js, which holds the shared state (hub) and the home view.

// ---------------------------------------------------------------- voice: mic button, Copilot-key inbox, spoken replies
hub.speak = localStorage.mrSpeak === "1";
// Dictation. The level meter polls while recording; leaving Ask Capy (the composer goes away) or hiding Capy ends the
// recording and drops what was said, so the microphone never stays open behind your back.
function micIdle(b) {
  if (!b) return;
  b.style.boxShadow = ""; b.classList.remove("rec"); b.disabled = false; b.innerHTML = icon("mic");
}
function endRecording(b) {
  hub.recording = false;
  window.setCapyMood?.("listening", false);
  hub.meter?.stop(); hub.meter = null;
  hub.micWatch?.disconnect(); hub.micWatch = null;
  micIdle(b);
}
function abandonRecording() {
  if (!hub.recording) return;
  endRecording($("#hubmic"));
  api("/api/voice/stop", {}).catch(() => {});  // close the microphone; the words aren't used
}
async function micToggle() {
  const b = $("#hubmic");
  if (!b || b.disabled) return;
  if (!hub.recording) {
    hub.recording = true; window.setCapyMood?.("listening", true); b.classList.add("rec"); b.innerHTML = icon("stop") + `<span style="margin-left:6px">${TH("Stop")}</span>`;
    try { await api("/api/voice/start", {}); } catch (e) { endRecording(b); return alert(e.message); }
    if (!hub.recording) return;
    if (!b.isConnected || !capyOnScreen()) return abandonRecording();
    hub.meter = schedulePoll(async () => {
      const s = await api("/api/voice/status");
      if (b.isConnected && hub.recording) b.style.boxShadow = `0 0 0 ${2 + Math.round((Number(s.level) || 0) * 10)}px rgba(255,93,93,.35)`;
    }, 200);
    hub.micWatch = new MutationObserver(() => { if (!b.isConnected || !capyOnScreen()) abandonRecording(); });
    hub.micWatch.observe(main, {childList: true, subtree: true});
    hub.micWatch.observe(document.body, {attributes: true, attributeFilter: ["class"]});
    return;
  }
  endRecording(b);
  b.disabled = true; b.innerHTML = `<span class="spinner" style="margin:0"></span>`;
  let r;
  try { r = await api("/api/voice/stop", {}); }
  catch (e) { micIdle(b); return alert(e.message || T("Couldn’t finish the recording. Try again.")); }
  micIdle(b);
  if (r.text) { if (b.isConnected) handle(r.text, hub.mode, true); }
  else if (r.error && r.error !== "too short") alert(r.error);
}
document.addEventListener("visibilitychange", () => { if (document.hidden) abandonRecording(); });

// natural on-device voice (Kokoro): one sentence at a time, the next one made while the current one plays
const _voice = { gen: 0, audio: null, natural: true };
async function speak(text) {
  if (!text) return;
  const g = ++_voice.gen; _voice.audio?.pause(); if (window.speechSynthesis) speechSynthesis.cancel();
  const parts = String(text).replace(/\[\d+(?:\s*,\s*\d+)*\]|\[#\d+\]/g, "").replace(/[*_`#>|]/g, " ").replace(/\s+/g, " ")
    .match(/[^.!?]+[.!?]*\s*/g)?.reduce((a, s) => { if (a.length && a[a.length - 1].length < 40) a[a.length - 1] += s; else a.push(s); return a; }, []).slice(0, 12) || [];
  const fetchWav = (t) => fetch("/api/tts", { method: "POST", headers: { "Content-Type": "application/json", "X-MyRecall": "1" }, body: JSON.stringify({ text: t }) })
    .then((r) => r.ok ? r.blob() : Promise.reject(r.status));
  try {
    let next = parts.length ? fetchWav(parts[0]) : null;
    for (let i = 0; i < parts.length && g === _voice.gen; i++) {
      const blob = await next; next = i + 1 < parts.length ? fetchWav(parts[i + 1]) : null;
      if (g !== _voice.gen) return;
      _voice.audio = new Audio(URL.createObjectURL(blob));
      await new Promise((res) => { _voice.audio.onended = res; _voice.audio.onerror = res; _voice.audio.play().catch(res); });
    }
  } catch { if (g === _voice.gen) speakWindows(text); }  // natural voice not installed: Windows voices
}
function speakWindows(text) {
  if (!text || !window.speechSynthesis) return;
  speechSynthesis.cancel();
  const clean = String(text).replace(/\[#\d+\]/g, "").replace(/[*_`#>]/g, "").replace(/\s+/g, " ").slice(0, 600);
  const u = new SpeechSynthesisUtterance(clean);
  const local = speechSynthesis.getVoices().filter((v) => v.localService);  // never the cloud "Natural" voices
  u.voice = local.find((v) => /en/i.test(v.lang)) || local[0] || null;
  if (!u.voice) return;  // no local voice: stay silent rather than use an online one
  u.rate = 1.05;
  speechSynthesis.speak(u);
}

hub.isApp = new URLSearchParams(location.search).has("view");  // the Copilot-key app window, not a browser tab

// capy: links can come from any web page: questions run, but anything that records, remembers, changes or acts waits for Enter
function linkNeedsEnter(t) {
  const s = String(t).toLowerCase();
  const kind = route(s);
  return kind !== "chat" && kind !== "askfiles" && kind !== "files" && kind !== "recall" ||
    /^\s*(?:hey,?\s+)?(?:capy,?\s+)?(remember|note|forget|don'?t forget|make a note|keep in mind|stop remembering|delete|my name is|call me|i live|i'?m based|my (favou?rite )?teams?|i (root|cheer) for|do it for me|go ahead|run|open|start|record|draw|paint|create|make|generate|turn|switch|set|change)\b/.test(s);
}
// Incoming voice messages and app shortcuts. Only while the window is on screen (schedulePoll pauses while hidden): the
// Mac menu-bar app and the Windows overlay keep this page loaded while hidden, and a request every second kept the CPU
// and the server awake all day. Whatever arrived while hidden is picked up the moment the window shows.
if (hub.isApp) schedulePoll(readInbox, 1000, {immediate: true});
const INBOX_VIEWS = {
  agent: () => showAgent(), prefs: () => showPrefs(), meetings: () => showMeetings(), clipboard: () => showClipboard(),
  similar: m => showSimilar(m.path), filefix: () => openTile("filefix"), talk: () => showTalk(true),
  capyshield: () => openCapyUtility("capyshield"),  // another AI app asks to search: its request waits on this page
  // The browser extension sent a page (browserpages.py): ask about it, with the popup's question if it had one.
  page: m => window.useInCapy?.({...(m.page || {}), kind:"page", question:m.question}),
};
async function readInbox() {
  let msgs = [];
  try { msgs = await api("/api/hub/inbox"); } catch { return; }
  for (const m of Array.isArray(msgs) ? msgs : []) {
    // One message that can't be shown must not lose the ones after it.
    try { await readInboxMessage(m); } catch (error) { console.warn("Capy inbox message skipped", error); }
  }
}
async function readInboxMessage(m) {
  if (!m || typeof m !== "object") return;
  if (Object.hasOwn(INBOX_VIEWS, m.nav)) return INBOX_VIEWS[m.nav](m);
  if (typeof m.text !== "string" || !m.text.trim()) return;  // an unknown page or an empty question: nothing to run
  if (!$("#conv")) await showHome();
  if (m.link && linkNeedsEnter(m.text)) {  // a capy: link that would act: you confirm it with Enter
    const box = $("#hubq");
    if (box) { hub.draft = box.value = m.text; box.focus(); box.title = T("From a capy: link - press Enter to run it"); }
    return;
  }
  await handle(m.text, "auto", m.voice);
}

function showFileQuestions(draft) {
  hub.mode = "files";
  hub.navFrom = "files";
  hub.image = null;
  return showHome(null, true, draft);
}

const CAPY_UTILITY_VIEWS = {capyplugins: () => showCapyPlugins(), capysend: () => showCapySend(), files: q => showCapyFind(q), askfiles: showFileQuestions, capyshield: (text, image) => showCapyShield(text, image), filefix: () => showFileFix()};
function utilityLockScreen(id, draft = "") {
  if (main.querySelector("[data-utility-locked]")) return;
  if (id === "files") {
    // The pending content-index visit checks the lock before rendering its draft.
    if (main.querySelector("[data-opening-file-questions]")) return;
    const box = main.querySelector(".home-hub #hubq");
    if (box && hub.mode === "files") { id = "askfiles"; draft = box.value; }
  }
  const revision = navRevision;
  main.innerHTML = `<section class="capytools" data-utility-locked><h1>${TH("Capy is locked")}</h1><button type="button" class="btn go">${TH("Unlock Capy")}</button><p role="status"></p></section>`;
  const button = main.querySelector("button"), message = main.querySelector("[role=status]");
  button.onclick = async () => {
    if (button.disabled) return;
    button.disabled = true;
    message.textContent = T("Waiting for device authentication…");
    try {
      await requireUnlock();
      if (revision === navRevision && button.isConnected) await openCapyUtility(id, draft);
    } catch {
      message.textContent = T("Capy is still locked. You can try again.");
    } finally { button.disabled = false; }
  };
}
async function openCapyUtility(id, query = "", image = null) {
  if (id === "capyfind") id = "files";
  setNav(id);
  let revision = navRevision;
  main.innerHTML = `<div class="empty" role="status">${TH("Opening tool…")}</div>`;
  const opening = main.firstElementChild;
  if (id === "askfiles") opening.dataset.openingFileQuestions = "";
  try {
    const files = id === "files" || id === "askfiles";
    const lock = files ? await api("/api/lock/status") : (await api("/api/status")).lock;
    if (revision !== navRevision || !opening.isConnected) return;
    if (lock?.locked || ((files || id === "capyshield" || id === "capyplugins") && lock?.locked !== false))
      return utilityLockScreen(id, id === "askfiles" ? query : "");
    const load = CAPY_UTILITY_VIEWS[id](query, image);
    revision = navRevision; // The utility selects its route synchronously.
    await load;
    if (revision !== navRevision) return;
    const title = main.querySelector(".capytools h1");
    if (title && document.querySelector('.nav [data-nav="' + id + '"].on')) {
      title.classList.add("utility-heading");
      const mark = document.createElement("span");
      mark.className = "utility-mark " + id;
      mark.innerHTML = icon(id);
      title.prepend(mark);
    }
  } catch (e) {
    if (revision !== navRevision || main.querySelector("[data-utility-locked]")) return;
    main.innerHTML = `<section class="empty"><p role="alert">${TH("Couldn’t open the tool. {error}", {error: e.message})}</p>` +
      `<button type="button" class="btn" data-tool-retry>${TH("Try again")}</button></section>`;
    const retry = main.querySelector("[data-tool-retry]");
    retry.onclick = () => openCapyUtility(id, query, image);
    retry.focus();
  }
}
async function capyToolRequest(tool, action, body = {}) {
  const revision = navRevision;
  const response = await _fetch("/api/utilities/" + encodeURIComponent(tool) + "/" + encodeURIComponent(action), {
    method: "POST", headers: {"X-MyRecall": "1", "Content-Type": "application/json"}, body: JSON.stringify(body)
  });
  const result = await response.json();
  const route = tool === "find" ? "files" : "capy" + tool;
  if (response.status === 423 && revision === navRevision && document.querySelector('.nav [data-nav="' + route + '"].on')) {
    utilityLockScreen(route);
  }
  if (!response.ok) throw new Error(result.error || T("Request failed."));
  return result;
}

function openTile(id) {
  if (id === "rewind") id = "timeline";
  if (id === "capyfind") id = "files";
  if (id === "capyshield") return showShieldSettings();
  if (Object.hasOwn(CAPY_UTILITY_VIEWS, id)) return openCapyUtility(id);
  const setMode = (m) => document.querySelector(`.modes button[data-mode="${m}"]`)?.click();
  if (!["clicktodo", "captions", "camera"].includes(id)) setNav(id === "chat" ? "home" : id);  // pop-ups keep the page
  if (id === "chat" || id === "recall" || id === "settings") {
    setNav(id === "chat" ? "home" : id);
    hub.mode = id; hub.navFrom = id === "chat" ? null : id; showHome(); return;
  }
  if (id === "timeline") { setMode("search"); $("#q").value = ""; return timeline(); }
  if (id === "create") return showCreate();
  if (id === "edit") return showEditor();
  if (id === "upscale") return showUpscale();
  if (id === "clicktodo") return api("/api/hub/trigger", { what: "clicktodo" });
  if (id === "captions") {
    if (window.chrome?.webview?.platform === "macos") return window.chrome.webview.postMessage("toggle-captions");
    return api("/api/hub/trigger", { what: "captions" });
  }
  if (id === "prefs") return showPrefs();
  if (id === "meetings") return showMeetings();
  if (id === "clipboard") return showClipboard();
  if (id === "camera") return api("/api/settings/open", { uri: "ms-settings:camera" });
}
