"use strict";
// Capy Space app, part 3 of 3: the image viewer, status polling and page-wide events.
// Loaded after app.js and app-images.js.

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
  image.alt = T("Screen snapshot");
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
  $("#prefShieldState").textContent = {on:T("Protection on"), off:T("Protection off"), unknown:T("Protection unverified")}[state];
}

function displayShield(policy) {
  const previous = confirmedShield;
  confirmedShield = policy?.healthy === true && typeof policy.enabled === "boolean" ? policy.enabled : null;
  const state = confirmedShield === true ? "on" : confirmedShield === false ? "off" : "unknown";
  const label = confirmedShield === null ? T("Shield unverified") : "Shield " + state;
  if (shieldIndicator.dataset.state !== state) {
    shieldIndicator.dataset.state = state;
    shieldIndicator.querySelector("[data-shield-icon]").innerHTML = icon(state === "on" ? "lock" : state === "off" ? "shieldoff" : "capyshield");
    shieldIndicator.querySelector("[data-shield-label]").textContent = label;
    shieldIndicator.setAttribute("aria-label", label + ". Open Capy Shield settings");
    shieldIndicator.title = label;
    syncPrivacyPill();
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
    ? T("Protection could not be verified. Check that Capy is running.")
    : confirmedShield
      ? T("Web searches leave out your private details. Personal details are hidden from cloud models and connected AI apps, and nothing goes to a cloud model until you confirm it. Live translation and meeting transcription are paused.")
      : T("Web lookups are available. To send a custom question or image to a cloud model, review the exact request and approve it.");
}

function showShieldSettings() {
  setNav("capyshield");
  editingShield = false;
  main.innerHTML = `<section class="shield-settings" id="shieldSettings" aria-labelledby="appShieldTitle">
    <button type="button" class="btn" id="shieldPrefsBack">‹ Settings</button>
    <h1 id="appShieldTitle">${TH("Capy Shield")}</h1>
    <div class="policy-card"><div class="policy-title"><label><input type="checkbox" role="switch" id="shieldSwitch" disabled> ${TH("Protect outgoing data")}</label>
      <button type="button" class="btn go" id="applyShield" disabled>${TH("Apply")}</button></div>
      <p id="shieldPolicyHelp">${TH("Checking protection on this device…")}</p><span id="shieldFeedback" role="status"></span></div>
    <div class="policy-card"><div class="policy-title"><b>${TH("Ask a cloud AI safely")}</b>
      <button type="button" class="btn" id="openShieldReview">${TH("Open")}</button></div>
      <p>${TH("Capy hides personal details from your question on this device and shows you exactly what would be sent. Your Always hide list and connected AI apps are here too.")}</p></div></section>`;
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
      if (panel.isConnected) feedback.textContent = p.healthy ? T("Setting saved.") : T("Protection requires attention.");
    } catch {
      applyingShield = editingShield = false;
      displayShield(null);
      if (panel.isConnected) feedback.textContent = T("Could not verify the change. Check Capy’s connection and try again.");
    }
  };
  const check = ++shieldCheckVersion;
  api("/api/shield/status").then(p => { if (check === shieldCheckVersion) displayShield(p); })
    .catch(() => { if (check === shieldCheckVersion) displayShield(null); });
}
shieldIndicator.onclick = showShieldSettings;

const capturePresentation = {
  permission: [T("Access needed"), T("Screen Recording access needed. If Capy Space is already enabled, remove and re-add it from Applications, then reopen it.")],
  viewer: [T("History viewer"), T("Screen recording is unavailable on this platform.")],
  unavailable: [T("History unavailable"), T("Screen recording is unavailable on this device.")],
  settings: [T("History unavailable"), T("Restore your Capy Space settings before resuming recording.")],
  paused: ["Paused", "", "dot paused"],
  low_power: [T("Paused for energy saver"), T("Recording will resume when energy saver ends.")],
  idle: [T("History idle"), T("Recording will resume when you use your computer.")],
  unchanged: [T("History on"), T("No screen changes to save.")],
  waiting: [T("History on"), T("Waiting for a capturable window.")],
  retrying: [T("History waiting"), T("A capture failed. Capy Space will retry.")],
  skipped: [T("History on"), T("Current window skipped by your privacy settings.")],
  on: [T("History on"), "", "dot rec"],
};
const captureDateFormat = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

// One privacy pill in the toolbar: Shield's state as its icon, screen history's state as its text. It opens the
// privacy controls (Shield and history). Red stays reserved for recording audio, so the pill shows no red dot.
function syncPrivacyPill() {
  const button = $("#status");
  if (!button) return;
  const state = shieldIndicator.dataset.state || "unknown";
  const shieldLabel = state === "on" ? "Shield on" : state === "off" ? "Shield off" : "Shield unverified";
  const glyph = button.querySelector("[data-privacy-shield]");
  if (glyph && glyph.dataset.state !== state) {
    glyph.dataset.state = state;
    glyph.innerHTML = icon(state === "on" ? "lock" : state === "off" ? "shieldoff" : "capyshield");
  }
  const name = `${shieldLabel}. ${button.dataset.history || "Offline"}. Open privacy controls`;
  if (button.title !== name) button.title = name;
  if (button.getAttribute("aria-label") !== name) button.setAttribute("aria-label", name);
}

function displayHistoryStatus(status) {
  window.setCapyMood?.("offline", !status);
  window.setCapyMood?.("asleep", !!status?.paused);
  let label = "Offline", detail = "", dotClass = "dot", explanation = "";
  const mode = status?.capture_state;
  if (Object.hasOwn(capturePresentation, mode)) {
    [label, explanation, dotClass = "dot"] = capturePresentation[mode];
  } else if (status?.capture_available === false) {
    label = T("History viewer");
  } else if (status?.paused) {
    label = "Paused";
    dotClass = "dot paused";
  } else if (status) {
    const reason = status.skip_reason;
    if (reason === "energy saver") label = T("Paused for energy saver");
    else if (/Capy (?:Space|Here)/i.test(reason || "")) {
      label = T("History on");
      detail = " (not this window)";
    } else if (reason && reason !== "no visual change" && reason !== "no text change") {
      label = "Skipping: " + reason;
    } else {
      label = T("History on");
      dotClass = "dot rec";
    }
  }
  if (status?.private_until) {
    label = T("Private mode");
    explanation = T("Screen history, clipboard capture and automatic learning are paused.");
    dotClass = "dot paused";
  }
  const button = $("#status"), dot = button.querySelector(".dot"), caption = button.lastElementChild;
  // Keep the focused button and its children stable across identical polling results.
  if (dot.className !== dotClass) dot.className = dotClass;
  if (caption.textContent !== label) caption.textContent = label;
  if (button.dataset.history !== label + detail) button.dataset.history = label + detail;
  syncPrivacyPill();

  const timestamp = status?.last_saved ?? status?.newest;
  const lastSaved = Number.isFinite(timestamp) && timestamp > 0 ? new Date(timestamp * 1000) : null;
  const summary = $("#captureDetail");
  const saved = $("#lastSavedCapture");
  if (summary.textContent !== explanation) summary.textContent = explanation;
  summary.hidden = !explanation;
  if (status) {
    const message = lastSaved && !Number.isNaN(lastSaved.getTime())
      ? `Last saved ${captureDateFormat.format(lastSaved)}` : T("No captures saved yet");
    if (saved.textContent !== message) saved.textContent = message;
  }
  saved.hidden = !status;
  $("#historyPrivacySettings").hidden = mode !== "permission" || window.chrome?.webview?.platform !== "macos";
  $("#toggle").hidden = !!status?.private_until || (mode === "permission" && status.paused);
  if (status && $("#privateToggle")) {
    const end = status.private_until || 0;
    window.capyPrivate = !!end;
    $("#privateToggle").textContent = end ? T("End private mode") : T("Start private mode");
    $("#privateDuration").disabled = !!end;
    $("#privateStatus").textContent = end > 0 ? T("Until {time}", {time:new Date(end * 1000).toLocaleTimeString()}) :
      end ? T("On until you turn it off") : T("Shortcut inside Capy · Control + Shift + P");
  }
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
    if (s.platform && s.platform !== window.capyRuntimePlatform) {
      window.capyRuntimePlatform = s.platform;
      applyDestinationNames();  // "Mac settings" or "Windows settings"
    }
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
      window.capyUnlocked = s.lock?.locked === false;
      if (!window.capyUnlocked || s.private_until) {
        if (window.chrome?.webview?.platform === "macos") window.chrome.webview.postMessage("draft:");
      }
      setMomentAccess(s.lock?.locked === false);
      window.syncCapyChatAccess?.(s.lock?.locked === false);
    }
    window.applyWindowsTransparency?.(s.transparency_reduced === true);
    const mode = $("#pref-hub_style");
    if (mode && s.hub_style && mode.value === mode.dataset.applied) {
      mode.value = mode.dataset.applied = s.hub_style;
    }
    if (check === shieldCheckVersion) {
      displayShield(s.shield);
      if (s.web_prefs) window.dispatchEvent(new CustomEvent("capy-web-preferences", {detail:s.web_prefs}));
    }
    // Capy Space was updated while this window stayed open: reload it, unless a conversation is in progress
    window._uiv = window._uiv || s.ui_version;
    if (s.ui_version !== window._uiv && !(typeof hub !== "undefined" && hub.chat.length) && !document.querySelector("#localItemChip, #edstage, #cstatus .spinner, #shield-custom, #shieldSettings") && !$("#hubq")?.value) location.reload();
    displayHistoryStatus(s);
    $("#toggleLbl").textContent = s.paused ? T("Resume history") : T("Pause history");
    if ($("#toggle").dataset.paused !== (s.paused ? "1" : "") || !$("#toggle .tgl").innerHTML) $("#toggle .tgl").innerHTML = icon(s.paused ? "play" : "pause");
    $("#toggle").dataset.paused = s.paused ? "1" : "";
    const since = s.oldest ? `since ${new Date(s.oldest * 1000).toLocaleDateString()}` : "";
    if (s.theme && s.theme !== document.documentElement.dataset.theme) applyTheme(s.theme);
    if ((s.density && s.density !== document.documentElement.dataset.density) ||
        (s.text_size && s.text_size !== document.documentElement.dataset.textSize)) applyReading({density:s.density, text_size:s.text_size});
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
    if (lk.locked && !$("#shieldSettings") && ["files", "capyshield"].includes(activeTool) && typeof utilityLockScreen === "function")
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
        : T("Screen capture is off in this host");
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
    const recent = $("#recentbox");
    if (recent) {
      recent.dataset.locked = "1";
      recent.replaceChildren();
    }
    displayShield(null);
    displayHistoryStatus(null);
  }
}

// ---------------------------------------------------------------- events
document.querySelectorAll(".modes button").forEach((b) => b.addEventListener("click", () => {
  mode = b.dataset.mode;
  document.querySelectorAll(".modes button").forEach((x) => x.classList.toggle("on", x === b));
  $("#q").placeholder = mode === "ask" ? "Ask about anything you've seen… e.g. what was the price on that page yesterday?"
    : mode === "files" ? T("Describe the file or picture you want… e.g. old photo of a building, tax PDF from last year")
    : historySearchPlaceholder;
  $("#q").focus();
}));
$("#form").addEventListener("submit", (e) => {
  e.preventDefault();
  const q = $("#q").value.trim();
  if (!q) return mode === "files" ? (main.innerHTML = `<div class="empty">${TH("Type what you're looking for.")}</div>`) : timeline();
  (mode === "ask" ? doAsk : mode === "files" ? doFiles : doSearch)(q);
});
$("#q").addEventListener("input", (e) => { if (!e.target.value.trim()) timeline(); });
main.addEventListener("click", (e) => {
  if (e.target.id === "more") return timeline(true);
  const index = e.target.closest("[data-files-index]");
  if (index?.dataset.filesIndex === "folders") return turnOnFeature({fileindex:true}, index, () => openPrefsField("prefs-features", "pref-files_roots"));
  if (index) return turnOnFeature({fileindex:true}, index, () => { index.textContent = T("On. Capy is reading your files now. Ask again in a minute."); });
  if (e.target.closest("[data-shots-enable]")) {
    const button = e.target.closest("[data-shots-enable]");
    button.disabled = true;
    return api("/api/prefs/all", { screenshot_search: true })
      .then(() => { button.textContent = "On. Capy is reading your screenshots now. Ask again in a minute."; })
      .catch((err) => { button.disabled = false; alert(err.message); });
  }
  const shot = e.target.closest("[data-shot-reveal]") || e.target.closest("[data-shot]");
  if (shot) {
    const reveal = shot.hasAttribute("data-shot-reveal");
    return api("/api/screenshots/open", { id: +(reveal ? shot.dataset.shotReveal : shot.dataset.shot), reveal }).catch((err) => alert(err.message));
  }
  const op = e.target.closest("[data-open]"), rv = e.target.closest("[data-reveal]");
  if (op || rv) return api("/api/files/open", { id: +(op || rv).dataset[op ? "open" : "reveal"], reveal: !!rv, page: +(op?.dataset.page || 0) }).catch((err) => alert(err.message));
  const a = e.target.closest("[data-id]");
  if (a) openViewer(a.dataset.id, a.hasAttribute("data-ts") ? Number(a.dataset.ts) : undefined);
});
main.addEventListener("keydown", event => {
  if (event.target.matches('.card[role="button"][data-id], .card[role="button"][data-shot]') && ["Enter"," "].includes(event.key)) {
    event.preventDefault();
    event.target.click();
  }
});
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
    feedback.textContent = error.message || T("Couldn’t change screen history.");
  }
});
let changingPrivacy = false;
async function changePrivateMode() {
  if (changingPrivacy) return;
  changingPrivacy = true;
  const feedback = $("#historyControlFeedback");
  try {
    const active = window.capyPrivate;
    const result = await api(active ? "/api/privacy/resume" : "/api/privacy/start",
      active ? {} : {minutes:Number($("#privateDuration").value)});
    window.capyPrivate = !!result.private_until;
    feedback.textContent = window.capyPrivate ? T("Private mode is on.") : T("Previous capture settings restored.");
    await refreshStatus();
    if (window.capyPrivate) {
      window.dispatchEvent(new Event("capy-private-start"));
    }
  } catch (error) { feedback.textContent = error.message || T("Check privacy settings and try again."); }
  finally { changingPrivacy = false; }
}
$("#privateToggle")?.addEventListener("click", changePrivateMode);
document.addEventListener("keydown", event => {
  if (event.defaultPrevented || event.isComposing || !event.ctrlKey || !event.shiftKey ||
      event.metaKey || event.altKey || event.code !== "KeyP" || document.querySelector("dialog[open]")) return;
  event.preventDefault();
  if (!event.repeat) changePrivateMode();
});
$("#forgetHour")?.addEventListener("click", async () => {
  const feedback = $("#historyControlFeedback");
  try {
    const {counts:c, token, end} = await api("/api/privacy/preview", {});
    const names = {moments:"Screen snapshots", copies:"Unpinned copies", bin:"Recently deleted snapshots and clips",
      memories:"Automatically learned memories"};
    if (!Object.values(c).some(Boolean)) { feedback.textContent = T("Nothing to forget in the last hour."); return; }
    const rows = Object.entries(names).map(([k, label]) => T(label) + " · " + c[k]).join("\n");
    const period = [end - 3600, end].map(t => new Date(t * 1000).toLocaleTimeString()).join(" – ");
    if (!confirm(T("Permanently forget this hour?") + "\n" + period + "\n\n" + rows + "\n\n" +
      T("Includes matching search entries. Pinned copies, saved chats, explicit memories, meetings, backups, files and the system clipboard stay in place. This cannot be undone."))) return;
    await api("/api/privacy/forget", {token});
    closeViewer();
    window.hideClipboard?.();
    window.syncCapyChatAccess?.(false, true);
    if (typeof showHome === "function") await showHome(null, true);
    feedback.textContent = T("Removed the reviewed items.");
    await refreshStatus();
  } catch (error) { feedback.textContent = error.message || T("Review the last hour again."); }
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
  if ("clearAllHistory" in b.dataset) return window.showClearHistory?.("screen", "all");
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
  const name = prompt(T("Bookmark label"), snapshot.title?.slice(0, 80) || "Snapshot");
  if (!name?.trim() || snapshot !== viewing) return;
  try { await api("/api/workspaces", {kind:"bookmarks", action:"save", name, id:snapshot.id, ts:snapshot.ts}); }
  catch { if (snapshot === viewing) status.textContent = T("Couldn’t save the bookmark."); return; }
  if (snapshot === viewing) status.textContent = T("Bookmark saved.");
  $("#historyFilters")?.dispatchEvent(new Event("capy-refresh-filters"));
});
$("#vcopy").addEventListener("click", () => navigator.clipboard.writeText($("#vtext").textContent));
$("#vdel").addEventListener("click", async () => {
  if (!viewing || !confirm(T("Delete this snapshot? You can restore it from Recently deleted for 7 days."))) return;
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
    const field = document.getElementById(workspaceSearch[document.body.dataset.workspace]);
    if (field?.checkVisibility()) {
      if (!field.disabled) { field.focus(); field.select(); }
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
if (startQ && !["files","find","capyfind","askfiles"].includes(params.get("view"))) { $("#q").value = startQ; (mode === "files" ? doFiles : doSearch)(startQ); }
else if (mode === "files") main.innerHTML = `<div class="empty">${TH("Describe the file or picture you want, then press Enter.")}</div>`;
else if (!params.get("view")) window.addEventListener("DOMContentLoaded", () => showHome(), {once:true});  // open on Ask Capy
refreshStatus();
schedulePoll(refreshStatus, 5000);  // paused while Capy is hidden; runs as soon as it shows again
