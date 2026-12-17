"use strict";
// Capy Space hub: one home for every local AI feature, opened by the Copilot key.
const hub = { mode: "auto", chat: [], branches: [], temporary: false, prefs: null };
const HOTKEY_LABEL = (k) => !k ? "" : k === "copilot" ? "Copilot key" : k.split("+").map((p) => p.length === 1 ? p.toUpperCase() : p[0].toUpperCase() + p.slice(1)).join("+");

// Windows and Mac can search, change and open device settings; Linux can't yet.
const settingsHere = () => !window.capyRuntimePlatform || ["windows", "macos"].includes(window.capyRuntimePlatform);
const MODES = [["auto", "Auto"], ["chat", "Chat"], ["files", "Files"], ["recall", "History"], ["create", "Create image"], ["settings", "Settings"]];
const PLACEHOLDER = {
  files: "Find a file or ask about its contents…",
  recall: "Ask about something you saw or saved…",
  settings: "What would you like to change?",
};
const DEFAULT_PLACEHOLDER = "Type a question…";

function mdLite(s) {
  return esc(s).replace(/\*\*(.+?)\*\*/g, "<b>$1</b>").replace(/`([^`]+)`/g, "<code>$1</code>").replace(/^#{1,4}\s+(.*)$/gm, "<b>$1</b>")
    .replace(/^\s*[*-]\s+/gm, "• ");
}

let clearLocalComposer = null;
window.clearCapyAttachment = () => clearLocalComposer?.("Attachment cleared for privacy.");

window.useInCapy = item => {
  if (!item || !["clip", "file", "moment", "selection"].includes(item.kind) || document.hidden || document.querySelector(".lockov")) return false;
  if (item.kind === "file") {
    if (typeof item.id !== "string" || !/^[1-9][0-9]{0,18}\.[0-9a-f]{64}$/.test(item.id)) return false;
  } else if (item.kind === "selection") {
    if (window.chrome?.webview?.platform !== "macos" || typeof item.id !== "string" || !/^[0-9a-f]{32}$/.test(item.id)) return false;
  } else if (!Number.isSafeInteger(item.id) || item.id <= 0) return false;
  const attachment = {kind:item.kind, id:item.id};
  if (item.kind === "moment") {
    if (!Number.isFinite(item.captured_at) || item.captured_at < 0 || item.captured_at >= 1e14) return false;
    attachment.captured_at = item.captured_at;
  }
  const label = typeof item.label === "string" ? item.label.trim().slice(0, 140) : "";
  hub.navFrom = null;
  const preview = item.kind === "selection" && typeof item.preview === "string" ? item.preview.slice(0, 600) : "";
  showHome({attachment, label, preview});
  return true;
};

function mountLocalComposer(item, revision, q, status) {
  const form = q.form, reply = $("#localItemReply"), chip = $("#localItemChip");
  const send = form.querySelector('[type="submit"]');
  const type = {clip:"Clipboard clip", file:"File", moment:"History moment", selection:"Selection"}[item.attachment.kind];
  const events = new AbortController(), signal = events.signal;
  const options = {mode:"same-origin", credentials:"same-origin", redirect:"error", cache:"no-store", signal};
  const bridge = window.chrome?.webview;
  const current = () => !signal.aborted && form.isConnected && navRevision === revision && !document.hidden;
  const lifecycle = new MutationObserver(() => {
    if (!form.isConnected || navRevision !== revision) clear();
    else if (document.querySelector(".lockov")) window.clearCapyAttachment();
  });
  const handoff = event => { if (event.data?.type === "hide") window.clearCapyAttachment(); };
  function clear(message = "") {
    if (signal.aborted) return;
    events.abort();
    lifecycle.disconnect();
    bridge?.removeEventListener?.("message", handoff);
    if (clearLocalComposer === clear) clearLocalComposer = null;
    if (item.attachment.kind === "selection") api("/api/attachments/discard-selection", {id:item.attachment.id}).catch(() => {});
    item = null;
    q.value = ""; chip.replaceChildren(); reply.replaceChildren(); reply.remove();
    $("#localSelectionPreview")?.remove();
    $("#draftSourcePolicy")?.remove();
    if (form.contains(status)) form.after(status);  // the status sits in the form: keep it, and its message, on screen
    form.reset(); form.remove();
    status.textContent = message;
    if (message && status.isConnected && revision === navRevision) {
      const home = document.createElement("button");
      home.className = "btn"; home.textContent = "Back to Ask Capy";
      home.onclick = () => showHome(null, true);
      status.append(" ", home);
      if (!document.hidden && !document.querySelector("dialog:modal")) home.focus();
    }
  }
  async function unlocked() {
    const response = await _fetch("/api/lock/status", options);
    return response.ok && (await response.json()).locked === false;
  }
  clearLocalComposer = clear;
  lifecycle.observe(main, {childList:true});
  lifecycle.observe($("#appNav"), {subtree:true, attributes:true, attributeFilter:["aria-current"]});
  lifecycle.observe(document.body, {childList:true});
  document.addEventListener("visibilitychange", () => { if (document.hidden) clear("Attachment cleared."); }, {signal});
  window.addEventListener("pagehide", () => clear("Attachment cleared."), {signal});
  window.addEventListener("capy-shield-protection", () => clear("Attachment cleared after a privacy change."), {signal});
  bridge?.addEventListener("message", handoff);

  chip.querySelector("button").onclick = () => {
    if (!current()) return;
    clear();
    showHome(null, true);
  };
  q.placeholder = "Ask about this " + ({clip:"clip", file:"file", moment:"moment", selection:"selection"})[item.attachment.kind] + "…";
  let ready = false, asking = false;
  send.disabled = q.disabled = true;
  status.textContent = "Checking access…";
  (async () => {
    try {
      const allowed = await unlocked();
      if (!current()) return;
      if (!allowed) return clear("Unlock Capy and choose the item again.");
      ready = true;
      chip.querySelector("[data-item-label]").textContent = item.label ? type + " · " + item.label : type;
      send.disabled = q.disabled = false;
      status.textContent = "";
      q.focus();
    } catch { if (current()) clear("Couldn’t verify access. Choose the item again."); }
  })();

  form.addEventListener("submit", async event => {
    event.preventDefault();
    const question = q.value.trim();
    if (!current() || !ready || asking || !question) return;
    if ([...question].length > 1800) {
      status.textContent = "Shorten your question to 1,800 characters and try again.";
      q.focus();
      return;
    }
    if (document.activeElement === send) q.focus();
    asking = send.disabled = q.readOnly = true;
    status.textContent = "Reading the selected item…";
    let result;
    try {
      const response = await _fetch("/api/attachments/ask", {...options, method:"POST",
        headers:{"Content-Type":"application/json", "X-MyRecall":"1"},
        body:JSON.stringify({question, attachment:item.attachment})});
      if (!current()) return;
      if ([401,403,423].includes(response.status)) return clear("Access changed. Unlock Capy and choose the item again.");
      if ([404,409,410].includes(response.status)) return clear("This item is no longer available. Choose it again.");
      if ([413,415,422].includes(response.status)) return clear("Capy couldn’t read this item. Choose another item.");
      if (response.ok) result = await response.json();
    } catch { /* A temporary failure leaves the draft available if access still holds. */ }
    if (!current()) return;
    let allowed = false;
    try { allowed = await unlocked(); } catch { /* Unknown access clears the private view. */ }
    if (!current()) return;
    if (!allowed) return clear("Couldn’t verify access. Choose the item again.");
    asking = send.disabled = q.readOnly = false;
    if (typeof result?.answer !== "string" || !result.answer.trim()) {
      status.textContent = "Couldn’t answer from this item. Your question is ready to retry.";
      return;
    }
    const prompt = document.createElement("p"), answer = document.createElement("p");
    prompt.className = "msg me"; prompt.textContent = question;
    answer.className = "msg ai"; answer.textContent = result.answer;
    const atEnd = reply.scrollHeight - reply.clientHeight - reply.scrollTop <= 2;
    status.textContent = "";
    reply.append(prompt, answer);
    reply.tabIndex = 0;
    if (atEnd && document.activeElement !== reply) reply.scrollTop = prompt.offsetTop;
    q.value = "";
  }, {signal});
}

async function showHome(localItem = null, skipBriefing = false, draft = null) {
  clearLocalComposer?.();
  setNav(hub.navFrom || "home");
  hub.navFrom = null;
  const modes = MODES.filter(([id]) => id !== "settings" || settingsHere());
  if (!modes.some(([id]) => id === hub.mode)) hub.mode = "auto";
  const revision = navRevision;
  const preferences = localItem ? null : api("/api/hub/prefs").catch(() => null);
  const hr = new Date().getHours();
  const homeTitle = mode => ({files:"Ask your files",recall:"Ask about your history",settings:"Change a device setting"}[mode] || "Ask Capy");
  main.innerHTML = `<div class="hub home-hub${localItem ? "" : " conversation-home"}">
    <style>
      #recentbox button.doc {min-width:0;text-align:left;color:inherit;font:inherit}
      #recentbox .doc :is(.name,.where) {display:block;white-space:normal;overflow-wrap:anywhere}
      #recentbox .doc img {border-radius:8px;object-fit:cover}
      #conv .msg {min-width:0;overflow-wrap:anywhere}
      #conv .setting .seg {flex-wrap:wrap;max-width:100%}
      #localItemChip {display:flex;align-items:center;gap:8px;max-width:100%;margin:0 0 8px;color:var(--text)}
      #localItemChip span {min-width:0;overflow-wrap:anywhere}
      #localItemChip button {flex:none}
      #localItemReply {position:relative;display:flex;flex-direction:column;gap:8px;max-height:min(40vh,26rem);overflow:auto}
      #localItemReply:focus-visible {outline:2px solid var(--accent);outline-offset:2px}
      #localItemReply .msg {flex:none;margin:0;min-width:0;white-space:pre-wrap;overflow-wrap:anywhere}
      #localSelectionPreview blockquote {max-height:8rem;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;margin:8px 0}
    </style>
    ${localItem ? `<h1 class="chat-title">${localItem.attachment.kind === "selection" ? "Ask about this selection" : "Ask about a saved item"}</h1>
      ${localItem.preview ? `<details id="localSelectionPreview"><summary>Selected text preview</summary><blockquote>${esc(localItem.preview)}</blockquote></details>` : ""}
      <div id="localItemReply" role="log" aria-label="Questions and answers about this item" aria-relevant="additions"></div>` : `
      <div class="chat-thread">
        <div class="chat-header"><h1 class="chat-title">${homeTitle(hub.mode)}</h1>
        <p class="home-lede">Ask about your screen, your files or anything you saw earlier.</p>
        <div class="chat-toolbar">
          <button class="btn sm" id="chatArchiveOpen" type="button">Saved chats</button>
          <button class="btn sm" id="chatNew" type="button">New chat</button>
          <button class="btn sm" id="chatTemporary" type="button" aria-pressed="${hub.temporary}">Temporary chat</button>
          <select class="hkrec" id="chatBranches" aria-label="Switch conversation branch" hidden></select>
          <button class="btn sm" id="chatStop" type="button" hidden>Stop reply</button>
          <button class="btn sm chat-details-toggle" id="chatDetailsToggle" type="button" aria-controls="chatDetails" aria-expanded="false">Answer details</button>
        </div></div>
        <div id="chatTranscript" class="chat-transcript" role="region" aria-label="Conversation" tabindex="0"><div id="conv"></div></div>
        <button type="button" class="btn chat-latest" id="chatLatest" hidden>↓ Jump to latest</button>
      </div>`}
    <div class="chat-composer"><form class="ask" id="hubform">
      ${localItem ? "" : `<div class="composer-drop-hint" aria-hidden="true">${icon("attach")}Drop an image here</div>`}
      ${localItem ? '<div id="localItemChip"><span id="localItemLabel" data-item-label>Local attachment</span><button class="btn sm" type="button" aria-label="Remove attachment">Remove</button></div>' : ""}
      ${localItem ? "" : `<div id="windowContextChip" hidden>
        <div class="window-context-label"><b id="windowContextLabel"></b><span>Included for the next message</span></div>
        <button type="button" class="btn sm" aria-label="Remove window context">Remove</button>
      </div>
      <div id="windowContextActions" class="chat-detail-actions" hidden>
        <button type="button" class="btn sm" data-context-question="Summarize this window.">Summarize</button>
        <button type="button" class="btn sm" data-context-question="What are the main points I should know from this window?">Find key points</button>
        <button type="button" class="btn sm" data-context-kind="pdf" data-context-question="Find one short, relevant quote from this document.">Find a quote</button>
        <button type="button" class="btn sm" data-context-kind="message" data-context-question="Draft a reply based on this window.">Draft a reply</button>
      </div>`}
      <textarea id="hubq" aria-label="Ask Capy" aria-describedby="${localItem ? "localItemLabel draftSourcePolicy" : "draftSourcePolicy"}" rows="2" placeholder="${esc(PLACEHOLDER[hub.mode] || DEFAULT_PLACEHOLDER)}"></textarea>
      <div class="askbar">
        ${localItem ? "" : `<div class="composer-source-controls">
          <label class="mode-picker">${icon("chat")}<select class="compact-mode" id="compactMode" aria-label="Answer mode">${modes.map(([v, label]) => `<option value="${v}" ${hub.mode === v ? "selected" : ""}>${label}</option>`).join("")}</select></label>
          <button class="btn composer-context" type="button" id="hubscr" aria-haspopup="dialog" aria-controls="windowContextReview">${icon("screen")}<span>Add current window</span></button>
        </div>`}
        <div class="row">${localItem ? "" : `<span id="hubimg"></span>
        <button class="btn ib" type="button" id="hubatt" aria-label="Attach an image" title="Attach an image (or paste one into the box)">${icon("attach")}</button>
        <input type="file" id="hubfile" accept="image/*" hidden>
        <button class="btn ib" type="button" id="hubmic" aria-label="Dictate a message" title="Dictate a message">${icon("mic")}</button>
        <button class="btn ib" type="button" popovertarget="answerOptions" aria-label="Answer options" title="Answer options">${icon("settings")}</button>
        <div class="answer-options" id="answerOptions" popover="auto" role="group" aria-label="Answer options">
          <button type="button" id="hubweb" class="${hub.web ? "on" : ""}" aria-pressed="${!!hub.web}" title="Request web sources when Shield permits">${icon("globe")} Use web sources</button>
          <button type="button" id="hubdeep" aria-pressed="${!!hub.deep}" ${window.capyReviewModelAvailable === false ? "hidden" : ""}>${icon("brain")} Deep think</button>
          <button type="button" id="hubspk" aria-pressed="${!!hub.speak}">${icon("speaker")} Read aloud</button>
          <button type="button" id="hubtalk">${icon("talk")} Voice conversation</button>
        </div>`}
        <button class="btn go" type="submit">Send<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M4 12h15m-6-6 6 6-6 6"/></svg></button></div></div>
      <div id="attachmentStatus" class="muted" role="status"></div>
      <p class="draft-source-policy" id="draftSourcePolicy">${localItem ? "On-device answer from the attached item" : "Checking answer sources…"}</p>
    </form>
    ${localItem || document.body.classList.contains("overlay") ? "" : `<nav class="home-shortcuts" aria-label="Quick access">
      <button type="button" data-home-destination="files">${icon("files")}Find files</button>
      <button type="button" data-home-destination="meetings">${icon("meetings")}Meeting notes</button>
      <button type="button" data-home-destination="create">${icon("create")}Create image</button>
    </nav>`}</div>
    ${localItem ? "" : `<dialog id="windowContextReview" aria-labelledby="windowContextTitle">
        <h2 id="windowContextTitle">Add current window</h2>
        <p id="windowContextStatus" role="status">Choose which window to include in your next question.</p>
        <p id="windowContextConsent" class="muted" hidden>Use this window for your next message?</p>
        <div class="chat-detail-actions">
          <button type="button" class="btn sm go" id="confirmWindowContext" hidden>Use window</button>
          <button type="button" class="btn sm" id="chooseWindowContext" hidden>Try again</button>
          <button type="button" class="btn sm" id="windowContextPermission" hidden>Open Mac privacy settings</button>
          <button type="button" class="btn sm" id="clearWindowContext" autofocus>Cancel</button>
        </div>
    </dialog>
    <dialog id="chatDetails" aria-labelledby="chatDetailsTitle">
      <div class="chat-details-heading"><h2 id="chatDetailsTitle" tabindex="-1">Answer details</h2>
        <div class="chat-detail-actions">
          <button type="button" class="btn sm" id="chatDetailsDock" aria-pressed="false">Dock</button>
          <button type="button" class="btn sm" id="chatDetailsClose" aria-label="Close answer details">×</button>
        </div></div>
      <section><label for="chatDetailsTurn"><b>Answer to inspect</b></label>
        <input type="search" id="chatDetailsSearch" class="hkrec" aria-label="Search conversation questions" placeholder="Search questions…">
        <select id="chatDetailsTurn" class="hkrec"><option value="latest">Latest answer</option></select>
        <p class="muted" id="chatDetailsAnswer"></p>
        <button type="button" class="btn sm" id="chatDetailsJump">Jump to answer</button>
        <p class="muted" id="chatDetailsSourceStatus" role="status"></p></section>
      <section><h3>Sources</h3>
        <p id="chatDetailsWindow" hidden></p>
        <p class="muted" id="chatDetailsNoSources">No linked sources for this answer.</p>
        <ul id="chatDetailSources" class="chat-detail-sources" hidden></ul></section>
    </dialog>`}
    ${localItem ? "" : `<details id="homeRecent" class="home-recent home-start"><summary>Recent activity</summary><div id="recentbox"></div>
      <section id="chatImageQueue" hidden><h3>Image jobs</h3><ul class="chat-detail-sources"></ul></section>
    </details>`}<p id="chatAnnouncement" class="sr-only" role="status" aria-atomic="true"></p></div>`;
  const q = $("#hubq");
  q.value = draft ?? (localItem ? "" : hub.draft || "");
  let attachmentVersion = 0, attaching = false;
  const attachmentStatus = $("#attachmentStatus");
  q.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); q.form?.requestSubmit(); } });
  if (localItem) return mountLocalComposer(localItem, revision, q, attachmentStatus);
  hub.draft = q.value;
  const windowContext = mountWindowContext(q);
  updateDraftSourcePolicy();
  for (const shortcut of main.querySelectorAll("[data-home-destination]")) {
    shortcut.onclick = () => openShellDestination(shortcut.dataset.homeDestination);
  }
  q.addEventListener("input", () => { hub.draft = q.value; });
  const recent = document.getElementById("homeRecent");
  const disposeImageQueue = mountRecentImageJobs(recent);
  const details = mountChatDetails();
  const followConversation = watchConversationScroll(() => { details.dispose(); disposeImageQueue(); });
  q.openWindowContext = windowContext.choose;
  renderConv();
  q.focus();
  $("#chatArchiveOpen").onclick = showChatArchive;
  $("#chatNew").onclick = () => {
    if (hub.branches.length && !confirm("Start a new chat and close the current branches?")) return;
    hub.branches.forEach(branch => branch.forEach(message => clearInterval(message.liveTimer)));
    hub.branches = [];
    discardChatFrom(0);
    q.focus({preventScroll:true});
  };
  $("#chatTemporary").onclick = () => {
    if (hub.chat.length && !hub.temporary) {
      attachmentStatus.textContent = "Start a new chat before turning on Temporary chat.";
      return;
    }
    if (hub.temporary) { discardChatFrom(0); setImage(null); hub.draft = q.value = ""; }
    windowContext.clear();
    hub.temporary = !hub.temporary;
    $("#chatTemporary").setAttribute("aria-pressed", String(hub.temporary));
    updateDraftSourcePolicy();
    attachmentStatus.textContent = hub.temporary ? "Temporary chat uses the local model without saved chats, web lookups, or learning." : "Temporary chat ended.";
    renderConv();
    q.focus({preventScroll:true});
  };
  $("#chatBranches").onchange = event => {
    const select = event.currentTarget;
    const branch = hub.branches[Number(select.value)];
    if (!branch || select.value === "" || hub.chat.some(message => message.pending)) return;
    hub.branches.splice(Number(select.value), 1, hub.chat);
    hub.chat = branch;
    renderConv();
    q.focus({preventScroll:true});
  };
  $("#chatStop").onclick = () => {
    const message = hub.chat.findLast(item => item.request && !item.request.signal.aborted);
    if (!message) return;
    message.request.abort();
    message.html = mdLite(message.content) + '<p class="muted" role="status">Reply stopped.</p>';
    renderConv(message);
    q.focus({preventScroll:true});
  };
  $("#hubform").addEventListener("submit", (e) => {
    e.preventDefault(); const t = q.value.trim();
    if (revision !== navRevision || !q.isConnected) return;
    if (attaching || (!t && !hub.image)) return;
    if (windowContext.awaitingConfirmation()) return;
    attachmentVersion++;
    attachmentStatus.textContent = "";
    const image = hub.image;
    const source = image ? null : windowContext.selected();
    windowContext.clear();
    if (image) setImage(null);
    hub.draft = q.value = "";
    handle(t, hub.mode, false, image, source);
    if (q.isConnected) {
      followConversation();
      q.focus({preventScroll: true});
    }
  });
  $("#hubatt").addEventListener("click", () => $("#hubfile").click());
  async function attach(load, pending, failure) {
    const version = ++attachmentVersion;
    const current = () => version === attachmentVersion && revision === navRevision && q.isConnected;
    const send = q.form.querySelector('[type="submit"]');
    attaching = send.disabled = true;
    windowContext.clear();
    setImage(null);
    attachmentStatus.textContent = pending;
    try {
      const image = await load();
      if (!current()) return;
      if (image === null) { attachmentStatus.textContent = "Attachment cancelled."; return; }
      if (!/^data:image\/(?:png|jpeg|webp);base64,/i.test(image || "")) throw Error();
      setImage(image);
      attachmentStatus.textContent = "Image attached.";
    } catch {
      if (current()) attachmentStatus.textContent = failure;
    } finally {
      if (current()) attaching = send.disabled = false;
    }
  }
  const attachFile = (file, preview = false) => attach(async () => {
    const image = await shrinkImage(file);
    if (!preview) return image;
    return previewChatAttachment(image, file.name);
  }, "Reading image…", "Couldn’t read or attach that image.");
  $("#hubfile").addEventListener("change", e => {
    const file = e.target.files[0];
    e.target.value = "";
    if (file) attachFile(file, true);
  });
  const composer = q.closest(".chat-composer");
  let fileDragDepth = 0;
  composer.addEventListener("dragenter", event => {
    if (!event.dataTransfer.types.includes("Files")) return;
    event.preventDefault();
    fileDragDepth++;
    q.form.classList.add("file-over");
  });
  composer.addEventListener("dragover", event => {
    if (!event.dataTransfer.types.includes("Files")) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "copy";
  });
  composer.addEventListener("dragleave", () => {
    if (fileDragDepth > 0 && --fileDragDepth === 0) q.form.classList.remove("file-over");
  });
  composer.addEventListener("drop", event => {
    fileDragDepth = 0;
    q.form.classList.remove("file-over");
    if (!event.dataTransfer.files.length) return;
    event.preventDefault();
    const [file] = event.dataTransfer.files;
    if (file.type.startsWith("image/")) attachFile(file, true);
    else attachmentStatus.textContent = "Use Files to ask about documents. This attachment accepts images.";
  });
  q.addEventListener("paste", e => {
    const file = [...(e.clipboardData?.files || [])].find(x => x.type.startsWith("image/"));
    if (file) { e.preventDefault(); attachFile(file); }
  });
  $("#hubscr").addEventListener("click", () => q.openWindowContext());
  if (hub.image) setImage(hub.image);
  $("#conv").addEventListener("click", e => {
    const button = e.target.closest("[data-reuse-turn]");
    if (!button) return;
    const msg = hub.chat[Number(button.dataset.reuseTurn)];
    if (!msg?.retry) return;
    if (q.value.trim() || hub.image || attaching) {
      attachmentStatus.textContent = "Send or clear your current draft before reusing this question.";
      q.focus();
      return;
    }
    hub.draft = q.value = msg.retry.question;
    if (msg.retry.image) setImage(msg.retry.image);
    selectMode(msg.retry.mode);
  });
  const selectMode = (value, focusComposer = true) => {
    hub.mode = value;
    $("#compactMode").value = value;
    $(".chat-title").textContent = homeTitle(value);
    q.placeholder = PLACEHOLDER[value] || DEFAULT_PLACEHOLDER;
    $("#answerOptions").hidePopover();
    if (focusComposer) q.focus();
  };
  $("#compactMode").onchange = e => selectMode(e.target.value);
  $("#hubmic").addEventListener("click", micToggle);
  $("#hubdeep").addEventListener("click", () => { hub.deep = !hub.deep; $("#hubdeep").setAttribute("aria-pressed", String(hub.deep)); });
  $("#hubweb").addEventListener("click", () => { hub.web = !hub.web; $("#hubweb").classList.toggle("on", hub.web); $("#hubweb").setAttribute("aria-pressed", String(hub.web)); updateDraftSourcePolicy(); $("#answerOptions").hidePopover(); q.focus(); });
  $("#hubtalk").addEventListener("click", () => showTalk());
  $("#hubspk").addEventListener("click", () => { hub.speak = !hub.speak; localStorage.mrSpeak = hub.speak ? "1" : ""; $("#hubspk").setAttribute("aria-pressed", String(hub.speak)); if (!hub.speak) speechSynthesis.cancel(); });
  const prefs = await preferences;
  if (!prefs || revision !== navRevision || !q.isConnected) return;
  hub.prefs = prefs;
  updateDraftSourcePolicy();
  const today = new Date().toDateString();
  if (!skipBriefing && hr >= 4 && hr < 12 && prefs.briefing_auto !== false && localStorage.mrBriefed !== today) {
    setTimeout(() => {
      if (revision !== navRevision || !q.isConnected || hub.chat.length || q.value.trim() || hub.image || windowContext.active()) return;
      localStorage.mrBriefed = today;
      handle("Good morning", "auto");
    }, 300);
  }
}

// ---------------------------------------------------------------- home: recent activity (only when unlocked)
async function renderRecent() {
  const box = $("#recentbox"), details = $("#homeRecent");
  if (!box || !details?.open) return;
  const version = String(Number(box.dataset.load || 0) + 1);
  box.dataset.load = version;
  const current = () => box.isConnected && details.open && box.dataset.load === version;
  box.innerHTML = '<span class="muted" role="status">Loading recent activity…</span>';
  let incomplete = false;
  const read = async path => {
    try {
      const response = await _fetch(path, {headers: {"X-MyRecall": "1"}});
      if (response.status === 423) {
        if (current()) box.dataset.locked = "1";
        return [];
      }
      if (!response.ok) throw Error();
      const data = await response.json();
      if (!Array.isArray(data)) throw Error();
      return data;
    } catch { incomplete = true; return []; }
  };
  const [status, images] = await Promise.all([
    api("/api/status").catch(() => { incomplete = true; return null; }), read("/api/create/recent")
  ]);
  if (!current()) return;
  const row = (attr, id, art, name, where) => `<button type="button" class="doc" data-${attr}="${esc(id)}">${art}<span class="body"><span class="name">${esc(name)}</span><span class="where">${esc(where)}</span></span></button>`;
  const cards = images.slice(0, 2).map(i => row("gen", i.name,
    `<img src="/api/create/img/${encodeURIComponent(i.name)}" alt="" width="44" height="44">`, i.prompt || i.name, "Created image"));
  if (typeof status?.lock?.locked !== "boolean") incomplete = true;
  const canReadPrivate = status?.lock?.locked === false && !box.dataset.locked;
  if (canReadPrivate) {
    const [meetings, clips] = await Promise.all([read("/api/meetings"), read("/api/clips")]);
    if (!current()) return;
    if (!box.dataset.locked) {
      meetings.filter(m => m.status === "done").slice(0, 2).forEach(m => cards.push(row("meet", m.id,
        `<span class="icon">${icon("meetings")}</span>`, m.title, "Meeting · " + new Date(m.started * 1000).toLocaleDateString())));
      clips.slice(0, 2).forEach(c => cards.push(row("clipgo", c.id, `<span class="icon">${icon("clipboard")}</span>`,
        c.text.replace(/\s+/g, " ").slice(0, 70), "Copied from " + (c.app || ""))));
    }
  }
  const locked = status?.lock?.locked || box.dataset.locked;
  box.innerHTML = (cards.length ? `<div class="recent">${cards.join("")}</div>` : "") +
    (locked ? '<p class="muted">Unlock Capy to see recent meetings and copies.</p>' : "") +
    (incomplete ? '<p role="status">Some recent activity couldn’t be loaded.</p><button type="button" class="btn" data-recent-retry>Try again</button>'
      : !cards.length && !locked ? '<span role="status">No recent activity.</span>' : "");
  box.querySelector("[data-recent-retry]")?.addEventListener("click", () => { details.querySelector("summary").focus(); renderRecent(); });
  box.querySelectorAll("[data-meet]").forEach(e => e.onclick = () => showMeeting(e.dataset.meet));
  box.querySelectorAll("[data-clipgo]").forEach(e => e.onclick = () => showClipboard("", +e.dataset.clipgo));
}

// ---------------------------------------------------------------- vision: ask about an image or the screen
async function shrinkImage(blob, max = 1280) {
  const img = new Image(); img.src = URL.createObjectURL(blob);
  try { await img.decode(); } finally { URL.revokeObjectURL(img.src); }
  const s = Math.min(1, max / Math.max(img.width, img.height));
  const c = document.createElement("canvas"); c.width = Math.round(img.width * s); c.height = Math.round(img.height * s);
  c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
  return c.toDataURL("image/jpeg", 0.88);
}

function updateDraftSourcePolicy() {
  const status = $("#draftSourcePolicy");
  if (!status || $("#localItemChip")) return;
  const shield = $("#shieldIndicator")?.dataset.state || "unknown";
  let label = "On-device model";
  if (hub.temporary) label += ". Temporary chat";
  else if ($("#windowContextChip")?.hidden === false) label += ". Selected window included";
  else if (shield === "unknown") label += ". Web access unverified";
  else if (shield === "on") label += ". Shield restricts web lookups";
  else if (hub.web) label += ". Web sources requested";
  else label += ". Public lookups may use the web";
  status.textContent = label;
}
window.addEventListener("capy-shield-protection", updateDraftSourcePolicy);

function setImage(dataUrl) {
  hub.image = dataUrl;
  const slot = $("#hubimg"); if (!slot) return;
  slot.innerHTML = dataUrl ? '<span class="att"><img alt="Attached image"><button type="button" title="Remove">✕</button></span>' : "";
  if (typeof dataUrl === "string" && /^data:image\/(?:png|jpeg|webp);base64,/i.test(dataUrl)) {
    slot.querySelector("img").src = dataUrl;
  }
  slot.querySelector("button")?.addEventListener("click", () => {
    setImage(null);
    $("#attachmentStatus").textContent = "Image removed.";
    $("#hubatt").focus();
  });
  updateDraftSourcePolicy();
}

function previewChatAttachment(image, name) {
  return new Promise(resolve => {
    const dialog = document.createElement("dialog");
    dialog.id = "chatAttachmentPreview";
    dialog.setAttribute("aria-label", "Preview attachment");
    dialog.innerHTML = `<form method="dialog"><h2>Preview attachment</h2><p>${esc(name)}</p>
      <img alt="Selected attachment" style="max-width:min(75vw,600px);max-height:60vh">
      <div class="chat-detail-actions"><button class="btn" value="cancel">Cancel</button>
      <button class="btn primary" value="attach">Attach image</button></div></form>`;
    dialog.querySelector("img").src = image;
    dialog.addEventListener("close", () => { dialog.remove(); resolve(dialog.returnValue === "attach" ? image : null); }, {once:true});
    document.body.append(dialog);
    showShellDialog(dialog);
  });
}

function failedReply(msg, error, question, mode, image = null) {
  const message = error.message || "The request failed.";
  msg.spoken = message;
  msg.retry = {question, mode, image};
  const partial = msg.content ? mdLite(msg.content) + "<br>" : "";
  msg.html = partial + `<p role="status">${esc(message)}</p><button type="button" class="btn" data-reuse-turn="${hub.chat.indexOf(msg)}">Edit and retry</button>`;
  renderConv();
}

function discardChatFrom(index) {
  for (const message of hub.chat.splice(index)) {
    message.request?.abort();
    clearInterval(message.liveTimer);
  }
  renderConv();
}

let chatUnlocked;
window.syncCapyChatAccess = (unlocked, force = false) => {
  const revoke = force || (chatUnlocked !== false && !unlocked);
  chatUnlocked = unlocked;
  if (!revoke) return;
  window.dispatchEvent(new Event("capy-window-context-revoked"));
  $("#chatArchiveDialog")?.close();
  $("#chatAttachmentPreview")?.close();
  $("#capySourcePassage")?.close();
  window.clearCapyWorkspaceFilters?.();
  hub.branches.forEach(branch => branch.forEach(message => clearInterval(message.liveTimer)));
  hub.branches = [];
  if (hub.image) setImage(null);
  const first = hub.chat.findIndex(message => message.privateContext || message.pending);
  if (first < 0) { renderConv(); return; }
  ++_voice.gen;
  _voice.audio?.pause();
  window.speechSynthesis?.cancel();
  // Drop follow-ups too, since Capy may have used the private reply as model context.
  discardChatFrom(hub.chat[first].role === "assistant" ? Math.max(0, first - 1) : first);
};

async function showChatArchive() {
  if ($("#chatArchiveDialog")) return;
  const dialog = document.createElement("dialog");
  dialog.id = "chatArchiveDialog";
  dialog.setAttribute("aria-labelledby", "chatArchiveTitle");
  dialog.innerHTML = `<div class="chat-details-heading"><h2 id="chatArchiveTitle">Saved chats</h2>
    <button class="btn sm" type="button" data-close>Close</button></div>
    <form><label>Title <input class="hkrec" name="title" maxlength="100" required></label>
      <button class="btn" type="submit">Save current chat</button></form>
    <label>Search saved chats <input type="search" class="hkrec" maxlength="200"></label>
    <p class="muted" role="status"></p><ul class="chat-detail-sources"></ul>`;
  const form = dialog.querySelector("form"), list = dialog.querySelector("ul");
  const status = dialog.querySelector("[role=status]");
  form.hidden = hub.temporary || !hub.chat.some(message => message.role === "assistant" && message.content);
  dialog.querySelector("[data-close]").onclick = () => dialog.close();
  dialog.addEventListener("close", () => dialog.remove(), {once:true});
  document.body.append(dialog);
  dialog.showModal();
  const active = () => dialog.isConnected && dialog.open;
  const search = dialog.querySelector('input[type="search"]');
  let loadVersion = 0;
  async function loadList() {
    const version = ++loadVersion;
    const query = search.value.trim();
    const chats = await api("/api/chat-archive" + (query ? "?q=" + encodeURIComponent(query) : ""));
    if (!active() || version !== loadVersion || query !== search.value.trim()) return;
    list.innerHTML = chats.map(chat => `<li><b>${esc(chat.title)}</b>
      <div class="chat-detail-actions">
      <button type="button" class="btn sm" data-action="open" data-id="${esc(chat.id)}">Open</button>
      <button type="button" class="btn sm" data-action="copy" data-id="${esc(chat.id)}">Copy transcript</button>
      <button type="button" class="btn sm" data-action="delete" data-id="${esc(chat.id)}">Delete</button></div></li>`).join("");
    if (!chats.length) list.innerHTML = query ? "<li>No matching saved conversations.</li>" : "<li>No saved conversations.</li>";
  }
  search.addEventListener("input", debounce(() => loadList().catch(() => { if (active()) status.textContent = "Couldn’t search saved chats."; }), 220));
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (hub.temporary) return;
    if (hub.chat.some(message => message.pending)) {
      status.textContent = "Wait for the current reply before saving.";
      return;
    }
    const button = form.querySelector("button");
    button.disabled = true;
    try {
      const messages = hub.chat.map(({role, content}) => ({role, content}));
      await api("/api/chat-archive", {action:"save", title:form.elements.title.value, messages});
      form.reset();
      status.textContent = "Chat saved.";
      await loadList();
    } catch { status.textContent = "Couldn’t save this chat."; }
    finally { button.disabled = false; }
  });
  list.addEventListener("click", async event => {
    const button = event.target.closest("[data-action]");
    if (!button || !active()) return;
    const {action, id} = button.dataset;
    if (action === "open" && (hub.chat.length || hub.temporary)) {
      status.textContent = "Start a regular new chat before opening a saved conversation.";
      return;
    }
    if (action === "delete" && !confirm("Permanently delete this saved conversation?")) return;
    button.disabled = true;
    try {
      if (action === "delete") {
        await api("/api/chat-archive", {action, id});
        status.textContent = "Saved chat deleted.";
        await loadList();
        return;
      }
      const chat = await api("/api/chat-archive?id=" + encodeURIComponent(id));
      if (!active()) return;
      if (action === "copy") {
        const text = chat.messages.map(message => (message.role === "user" ? "You: " : "Capy: ") + message.content).join("\n\n");
        await navigator.clipboard.writeText(text);
        status.textContent = "Transcript copied.";
        return;
      }
      if (hub.chat.length) return;
      hub.chat.push(...chat.messages.map(message => ({...message, privateContext:true})));
      dialog.close();
      renderConv();
      $("#hubq")?.focus({preventScroll:true});
    } catch { status.textContent = "Couldn’t complete that saved chat action."; }
    finally { button.disabled = false; }
  });
  try { await loadList(); }
  catch { if (active()) status.textContent = "Couldn’t load saved chats."; }
}

async function handleVision(q, image) {
  const msg = { role: "assistant", content: "", html: `<span class="spinner"></span>Reading the image…`, via: "Vision",
    privateContext: true, pending: true, request: new AbortController(),
    generation: {question:q, image, deep:!!hub.deep, web:!!hub.web} };
  appendChatTurn({ role: "user", content: q, image }, msg);
  await finishAnswer(msg, () => doChat(msg), q, "chat", image, hub.speak);
}

// The Mac app's notch island shows a reply that finishes while Ask Capy is closed: tell it when one starts and ends.
const islandPost = (message) => { if (window.chrome?.webview?.platform === "macos") window.chrome.webview.postMessage(message); };

async function finishAnswer(msg, run, q, mode, image, readAloud) {
  islandPost("answer-start");
  try {
    await run();
  } catch (error) {
    if (!msg.request?.signal.aborted && hub.chat.includes(msg)) failedReply(msg, error, q, mode, image);
  } finally {
    const stopped = msg.request?.signal.aborted;
    msg.pending = false;
    msg.request = null;
    if (hub.chat.includes(msg)) {
      renderConv(msg);
      if ($("#chatAnnouncement")) $("#chatAnnouncement").textContent = stopped ? "Reply stopped." : "Capy’s reply is ready.";
      if (!stopped && readAloud) speak(msg.spoken || msg.content);
    }
    const reply = String(msg.spoken || msg.content || "").slice(0, 400);
    islandPost(!stopped && !msg.retry && reply.trim() && hub.chat.includes(msg) ? "answer-done:" + reply : "answer-end");
  }
}

// ---------------------------------------------------------------- voice: mic button, Copilot-key inbox, spoken replies
hub.speak = localStorage.mrSpeak === "1";
async function micToggle() {
  const b = $("#hubmic");
  if (!hub.recording) {
    hub.recording = true; b.classList.add("rec"); b.innerHTML = icon("stop") + `<span style="margin-left:6px">Stop</span>`;
    try { await api("/api/voice/start", {}); } catch (e) { hub.recording = false; b.classList.remove("rec"); b.innerHTML = icon("mic"); return alert(e.message); }
    hub.meter = setInterval(async () => { const s = await api("/api/voice/status"); b.style.boxShadow = `0 0 0 ${2 + Math.round(s.level * 10)}px rgba(255,93,93,.35)`; }, 200);
    return;
  }
  clearInterval(hub.meter); b.style.boxShadow = ""; b.classList.remove("rec"); b.innerHTML = `<span class="spinner" style="margin:0"></span>`;
  hub.recording = false;
  const r = await api("/api/voice/stop", {});
  b.innerHTML = icon("mic");
  if (r.text) handle(r.text, hub.mode, true);
  else if (r.error && r.error !== "too short") alert(r.error);
}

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
// Incoming voice messages and app shortcuts. Only while the window is on screen: the Mac menu-bar app and the Windows
// overlay keep this page loaded while hidden, and a request every second kept the CPU and the server awake all day.
// Whatever arrived while hidden is picked up the moment the window shows.
function pollInbox() {
  if (hub.isApp && !document.hidden && !document.body.classList.contains("overlay-hidden")) readInbox();
}
setInterval(pollInbox, 1000);
document.addEventListener("visibilitychange", pollInbox);
async function readInbox() {
  let msgs = [];
  try { msgs = await api("/api/hub/inbox"); } catch { return; }
  for (const m of msgs) {
    if (m.nav === "agent") { showAgent(); continue; }
    if (m.nav === "prefs") { showPrefs(); continue; }
    if (m.nav === "meetings") { showMeetings(); continue; }
    if (m.nav === "clipboard") { showClipboard(); continue; }
    if (m.nav === "similar") { showSimilar(m.path); continue; }
    if (m.nav === "talk") { showTalk(true); continue; }
    if (!$("#conv")) await showHome();
    if (m.link && linkNeedsEnter(m.text)) {  // a capy: link that would act: you confirm it with Enter
      const box = $("#hubq");
      if (box) { hub.draft = box.value = m.text; box.focus(); box.title = "From a capy: link - press Enter to run it"; }
      continue;
    }
    await handle(m.text, "auto", m.voice);
  }
}

function showFileQuestions(draft) {
  hub.mode = "files";
  hub.navFrom = "files";
  hub.image = null;
  return showHome(null, true, draft);
}

const CAPY_UTILITY_VIEWS = {capyplugins: () => showCapyPlugins(), capysend: () => showCapySend(), files: q => showCapyFind(q), askfiles: showFileQuestions, capyshield: (text, image) => showCapyShield(text, image)};
function utilityLockScreen(id, draft = "") {
  if (main.querySelector("[data-utility-locked]")) return;
  if (id === "files") {
    // The pending content-index visit checks the lock before rendering its draft.
    if (main.querySelector("[data-opening-file-questions]")) return;
    const box = main.querySelector(".home-hub #hubq");
    if (box && hub.mode === "files") { id = "askfiles"; draft = box.value; }
  }
  const revision = navRevision;
  main.innerHTML = '<section class="capytools" data-utility-locked><h1>Capy is locked</h1><button type="button" class="btn go">Unlock Capy</button><p role="status"></p></section>';
  const button = main.querySelector("button"), message = main.querySelector("[role=status]");
  button.onclick = async () => {
    if (button.disabled) return;
    button.disabled = true;
    message.textContent = "Waiting for device authentication…";
    try {
      await requireUnlock();
      if (revision === navRevision && button.isConnected) await openCapyUtility(id, draft);
    } catch {
      message.textContent = "Capy is still locked. You can try again.";
    } finally { button.disabled = false; }
  };
}
async function openCapyUtility(id, query = "", image = null) {
  if (id === "capyfind") id = "files";
  setNav(id);
  let revision = navRevision;
  main.innerHTML = '<div class="empty" role="status">Opening tool…</div>';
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
    main.innerHTML = '<section class="empty"><p role="alert">Couldn’t open the tool. ' + esc(e.message) +
      '</p><button type="button" class="btn" data-tool-retry>Try again</button></section>';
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
  if (!response.ok) throw new Error(result.error || "Request failed.");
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

// ---------------------------------------------------------------- conversation + routing
function openWindowContext() {
  if (!$("#hubq")?.openWindowContext) {
    hub.mode = "auto";
    hub.navFrom = null;
    showHome(null, true);
  }
  $("#hubq")?.openWindowContext?.();
}

function mountWindowContext(composer) {
  const chip = $("#windowContextChip"), label = $("#windowContextLabel"), actions = $("#windowContextActions");
  const review = $("#windowContextReview"), status = $("#windowContextStatus");
  const retry = $("#chooseWindowContext"), confirm = $("#confirmWindowContext"), cancel = $("#clearWindowContext");
  const permission = $("#windowContextPermission"), consent = $("#windowContextConsent");
  const pick = $("#hubscr"), pickLabel = pick.querySelector("span");
  const events = new AbortController(), signal = events.signal;
  const bridge = window.chrome?.webview;
  let candidate = null, selected = null, generation = 0, checking = false;

  function showSelection() {
    chip.hidden = actions.hidden = !selected;
    label.textContent = selected ? `${selected.app} · ${selected.title}` : "";
    pickLabel.textContent = selected ? "Change window" : "Add current window";
    actions.querySelector('[data-context-kind="pdf"]').hidden = !selected || !/preview|acrobat|\.pdf\b/i.test(label.textContent);
    actions.querySelector('[data-context-kind="message"]').hidden = !selected || !/mail|message|slack|teams|outlook/i.test(label.textContent);
    updateDraftSourcePolicy();
  }
  function closeReview() {
    generation++;
    checking = false;
    candidate = null;
    status.textContent = "";
    if (review.open) review.close();
  }
  function clear() {
    closeReview();
    selected = null;
    showSelection();
  }
  async function choose() {
    if (checking || document.hidden || signal.aborted) return;
    candidate = null;
    confirm.hidden = consent.hidden = retry.hidden = permission.hidden = true;
    if (hub.temporary || hub.image) {
      status.textContent = hub.temporary ? "End Temporary chat to use a window." : "Remove your image attachment to use a window.";
      if (!review.open) showShellDialog(review);
      return;
    }
    const request = ++generation;
    checking = true;
    status.textContent = "Checking the current window…";
    if (!review.open) showShellDialog(review);
    const current = () => request === generation && !signal.aborted && review.open;
    try {
      let result = await api("/api/context/window");
      if (!current()) return;
      if (result.locked && await requireUnlock() && current()) result = await api("/api/context/window");
      if (!current()) return;
      candidate = result.source ? result : null;
      status.textContent = candidate ? `${candidate.app} · ${candidate.title}` : result.reason || "Capy couldn’t identify a window.";
      permission.hidden = !(result.permission === "screen" && bridge?.platform === "macos");
    } catch {
      if (current()) status.textContent = "Window context is unavailable. Try again.";
    } finally {
      if (current()) {
        checking = false;
        confirm.hidden = consent.hidden = !candidate;
        retry.hidden = !!candidate;
        if (review.contains(document.activeElement)) (candidate ? confirm : retry).focus({preventScroll:true});
      }
    }
  }
  const handoff = event => { if (event.data?.type === "hide") clear(); };
  const observer = new MutationObserver(() => {
    if (composer.isConnected) return;
    clear();
    events.abort();
    observer.disconnect();
    bridge?.removeEventListener?.("message", handoff);
  });
  observer.observe(main, {childList:true});
  retry.onclick = choose;
  confirm.onclick = () => {
    if (!candidate) return;
    selected = candidate;
    closeReview();
    showSelection();
    composer.focus({preventScroll:true});
  };
  const cancelReview = () => { closeReview(); pick.focus({preventScroll:true}); };
  cancel.onclick = cancelReview;
  review.addEventListener("cancel", event => { event.preventDefault(); cancelReview(); });
  permission.onclick = () => bridge?.postMessage("open-privacy");
  chip.querySelector("button").onclick = () => { clear(); composer.focus({preventScroll:true}); };
  actions.onclick = event => {
    const action = event.target.closest("[data-context-question]");
    if (!action || !selected) return;
    if (composer.value.trim()) {
      $("#attachmentStatus").textContent = "Send or clear your draft before starting another question.";
      return;
    }
    hub.draft = composer.value = action.dataset.contextQuestion;
    composer.focus({preventScroll:true});
  };
  document.addEventListener("visibilitychange", () => { if (document.hidden) clear(); }, {signal});
  window.addEventListener("capy-shield-protection", clear, {signal});
  window.addEventListener("capy-window-context-revoked", clear, {signal});
  bridge?.addEventListener("message", handoff);
  return {choose, clear, active: () => review.open || !!selected,
    awaitingConfirmation: () => review.open, selected: () => selected?.source || null};
}

const chatDetailsState = new WeakMap();
function inspectedAnswer(picker) {
  const answer = picker.value === "latest" ? hub.chat.at(-1) : hub.chat[Number(picker.value)];
  return answer?.role === "assistant" ? answer : null;
}

function mountChatDetails() {
  const panel = $("#chatDetails"), toggle = $("#chatDetailsToggle"), dock = $("#chatDetailsDock");
  const picker = $("#chatDetailsTurn"), status = $("#chatDetailsSourceStatus");
  const home = panel.closest(".home-hub");
  const preference = "capy.chatDetails.pinned";
  const state = {turnCount: -1, answer: null, webSources: null, localSources: null};
  chatDetailsState.set(panel, state);
  let pinned = localStorage.getItem(preference) === "1";
  let docked = false;
  const reflect = () => {
    toggle.setAttribute("aria-expanded", String(panel.open));
    dock.setAttribute("aria-pressed", String(pinned));
  };
  const open = () => {
    if (!panel.open) {
      showShellDialog(panel);
      $("#chatDetailsTitle").focus({preventScroll:true});
    }
    reflect();
  };
  const setPinned = value => {
    pinned = value;
    if (value) localStorage.setItem(preference, "1");
    else localStorage.removeItem(preference);
  };
  const layout = () => {
    const focused = panel.contains(document.activeElement) ? document.activeElement : null;
    if (!hub.chat.length && panel.open) {
      panel.close();
      docked = false;
      if (focused) $("#hubq").focus({preventScroll:true});
      reflect();
      return;
    }
    // Leave a full reading column and equal side gutters so docking doesn't move the draft.
    const rootFont = Number.parseFloat(getComputedStyle(document.documentElement).fontSize);
    const style = getComputedStyle(home);
    const rem = name => Number.parseFloat(style.getPropertyValue(name));
    const dockWidth = rootFont * (rem("--reading-width") + 2 * (rem("--inspector-width") + rem("--inspector-gap")));
    const shouldDock = hub.chat.length > 0 && pinned && home.clientWidth >= dockWidth;
    if (shouldDock === docked) return;
    if (panel.open) panel.close();
    docked = shouldDock;
    if (docked) panel.open = true;
    else if (focused && hub.chat.length) open();
    if (panel.open) focused?.focus({preventScroll:true});
    else if (focused) $("#hubq").focus({preventScroll:true});
    reflect();
  };
  const close = () => {
    if (docked) setPinned(false);
    panel.close();
    docked = false;
    reflect();
    toggle.focus({preventScroll:true});
  };
  toggle.addEventListener("click", () => panel.open ? close() : open());
  panel.addEventListener("close", reflect);
  panel.addEventListener("cancel", event => { event.preventDefault(); close(); });
  $("#chatDetailsClose").addEventListener("click", close);
  dock.addEventListener("click", () => {
    setPinned(!pinned);
    layout();
    reflect();
  });
  dock.title = "Keep answer details beside the conversation on wide displays";
  picker.addEventListener("change", updateChatDetails);
  $("#chatDetailsSearch").addEventListener("input", () => {
    state.turnCount = -1;
    updateChatDetails();
  });
  $("#chatDetailSources").addEventListener("click", async event => {
    const button = event.target.closest("[data-chat-evidence]");
    if (!button) return;
    const source = inspectedAnswer(picker)?.evidence?.[Number(button.dataset.chatEvidence)];
    if (!source) return;
    const lock = await api("/api/lock/status").catch(() => null);
    if (lock?.locked !== false || !panel.isConnected || !panel.open ||
        !inspectedAnswer(picker)?.evidence?.includes(source)) return;
    if (panel.matches(":modal")) close();
    try { await openLifeSource(source); }
    catch { status.textContent = "Couldn’t open this source."; }
  });
  $("#chatDetailsJump").addEventListener("click", () => {
    const bubble = conversationRows.get(inspectedAnswer(picker))?.row.querySelector(".msg.ai");
    if (!bubble) return;
    if (panel.matches(":modal")) close();
    const transcript = $("#chatTranscript");
    transcript.scrollTop += bubble.getBoundingClientRect().top - transcript.getBoundingClientRect().top - 8;
    bubble.focus({preventScroll:true});
  });
  $("#conv").addEventListener("click", async event => {
    const button = event.target.closest("[data-answer-action]");
    if (!button) return;
    const row = button.closest(".airow");
    const answer = hub.chat[Number(row.dataset.turn)];
    if (!answer || conversationRows.get(answer)?.row !== row) return;
    const action = button.dataset.answerAction;
    const menu = button.closest("[popover]");
    menu?.hidePopover();
    const announcement = $("#chatAnnouncement");
    const feedback = row.querySelector("output");
    const report = message => {
      feedback.textContent = message;
      clearTimeout(feedback.clearMessage);
      feedback.clearMessage = setTimeout(() => { feedback.textContent = ""; }, 3500);
    };
    if (action === "sources") {
      picker.value = String(hub.chat.indexOf(answer));
      updateChatDetails();
      open();
      $("#chatDetailsTitle").focus({preventScroll:true});
    } else if (action === "copy" && answer.content?.trim()) {
      let message = "Answer text copied.";
      try { await navigator.clipboard.writeText(answer.content.trim()); }
      catch { message = "Couldn’t copy the answer text."; }
      if (row.isConnected) report(message);
    } else if (action === "regenerate" && answer.generation && !answer.generation.windowSource && !answer.pending && answer === hub.chat.at(-1)) {
      $("#hubq").focus({preventScroll:true});
      restartChatAnswer(answer);
    } else if (action === "branch" && answer.content && !hub.temporary && !hub.chat.some(message => message.pending)) {
      if (hub.branches.length >= 6) {
        report("Save or start a new conversation before making another branch.");
        return;
      }
      hub.branches.push(hub.chat);
      hub.chat = hub.chat.slice(0, hub.chat.indexOf(answer) + 1).map(message => ({...message, liveTimer:null}));
      picker.value = "latest";
      renderConv();
      $("#hubq").focus({preventScroll:true});
      announcement.textContent = "Branch started. Use the conversation selector to return to the original.";
    } else if (action === "export" && answer.content && !answer.pending && !hub.temporary) {
      exportChatAnswer(answer);
      report("Markdown export requested.");
    } else if (action === "pin") {
      answer.pinned = !answer.pinned;
      state.turnCount = -1;
      if (answer.pinned) picker.value = String(hub.chat.indexOf(answer));
      updateChatDetails();
      syncAnswerActions(answer, row);
      report(answer.pinned ? "Answer pinned." : "Answer unpinned.");
    }
  });
  const observer = new ResizeObserver(layout);
  observer.observe(home);
  state.layout = layout;
  return {dispose: () => observer.disconnect()};
}

function exportChatAnswer(answer) {
  const prior = hub.chat[hub.chat.indexOf(answer) - 1];
  const web = (answer.web?.sources || []).filter(source => /^https?:\/\/[^\s<>]+$/i.test(source.url));
  const local = (answer.evidence || []).map(source => `${source.label || source.type}${source.page ? ` · page ${source.page}` : ""}`);
  const refs = web.map(source => `${source.title || source.site || "Web source"} <${source.url}>`).concat(local);
  const markdown = [`## You\n\n${prior?.content || ""}`, `## Capy\n\n${answer.content}`,
    ...(refs.length ? ["### Sources\n\n" + refs.map(ref => "- " + ref.replace(/[\r\n]/g, " ")).join("\n")] : [])].join("\n\n");
  const url = URL.createObjectURL(new Blob([markdown], {type:"text/markdown"}));
  const link = document.createElement("a");
  link.href = url; link.download = "capy-conversation.md";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 30000);
}

function mountRecentImageJobs(recent) {
  const queue = $("#chatImageQueue");
  let queueRequest = false;
  const poll = async () => {
    if (!recent.open || !recent.offsetParent || queueRequest || document.hidden || document.body.classList.contains("overlay-hidden")) return;
    queueRequest = true;
    try {
      const jobs = await api("/api/create/queue");
      if (!queue.isConnected || !Array.isArray(jobs)) return;
      const list = queue.querySelector("ul");
      const byId = new Map([...list.children].map(row => [row.dataset.id, row]));
      for (const job of jobs) {
        if (!/^[a-f0-9]{12}$/.test(job.id)) continue;
        let row = byId.get(job.id);
        byId.delete(job.id);
        if (!row) {
          row = document.createElement("li"); row.dataset.id = job.id;
          row.innerHTML = '<span></span> <button class="btn sm" type="button">Cancel</button>';
          bindImageCancel(row.querySelector("button"), job.id);
          list.append(row);
        }
        const label = `${job.phase || job.status} · ${Math.round((job.progress || 0) * 100)}%`;
        if (row.firstChild.textContent !== label) row.firstChild.textContent = label;
      }
      for (const row of byId.values()) {
        if (row.contains(document.activeElement)) recent.querySelector("summary").focus({preventScroll:true});
        row.remove();
      }
      queue.hidden = !list.childElementCount;
    } catch { /* Keep the last observed queue if a poll failed. */ }
    finally { queueRequest = false; }
  };
  const timer = setInterval(poll, 5000);
  recent.ontoggle = () => { if (recent.open) { renderRecent(); poll(); } };
  return () => clearInterval(timer);
}

function updateChatDetails() {
  const panel = $("#chatDetails");
  const state = chatDetailsState.get(panel);
  if (!state) return;
  const picker = $("#chatDetailsTurn");
  if (state.turnCount !== hub.chat.length) {
    const selected = picker.value;
    const search = $("#chatDetailsSearch").value.trim().toLowerCase();
    const pinned = [], options = [];
    for (let i = hub.chat.length - 1; i >= 0; i--) {
      if (hub.chat[i].role !== "assistant") continue;
      const question = hub.chat[i - 1]?.content?.trim().replace(/\s+/g, " ") || "Image question";
      if (search && !question.toLowerCase().includes(search) && String(i) !== selected) continue;
      const label = question.length > 64 ? question.slice(0, 64) + "…" : question;
      const choice = `<option value="${i}">${Math.ceil(i / 2)}. ${esc(label)}</option>`;
      (hub.chat[i].pinned ? pinned : options).push(choice);
    }
    picker.innerHTML = '<option value="latest">Latest answer</option>' +
      (pinned.length ? `<optgroup label="Pinned answers">${pinned.join("")}</optgroup>` : "") + options.join("");
    picker.value = hub.chat[Number(selected)]?.role === "assistant" ? selected : "latest";
    state.turnCount = hub.chat.length;
  }
  const answer = inspectedAnswer(picker);
  if (state.answer !== answer) {
    $("#chatDetailsSourceStatus").textContent = "";
    state.answer = answer;
  }
  const provider = $("#chatDetailsAnswer");
  const via = [answer?.via, answer?.workLabel].filter(Boolean).join(" · ") || (answer?.pending ? "Answer in progress…" : "");
  if (provider.textContent !== via) provider.textContent = via;
  $("#chatDetailsJump").disabled = !answer;
  const screen = $("#chatDetailsWindow");
  const windowLabel = [answer?.screen?.app, answer?.screen?.title].filter(Boolean).join(" · ");
  if (screen.textContent !== windowLabel) screen.textContent = windowLabel;
  screen.hidden = !windowLabel;
  const list = $("#chatDetailSources");
  const empty = $("#chatDetailsNoSources");
  empty.hidden = !list.hidden || !!windowLabel;
  const sources = answer?.web?.sources || null, local = answer?.evidence || null;
  if (state.webSources === sources && state.localSources === local) return;
  state.webSources = sources;
  state.localSources = local;
  const links = (sources || []).filter(s => /^https?:\/\//i.test(s.url || "")).slice(0, 8);
  list.hidden = !(links.length || local?.length);
  empty.hidden = !list.hidden || !!windowLabel;
  list.innerHTML = links.map(s => `<li><a ${sourceLink(s.url)}>${esc(s.title || s.site || "Source")}</a></li>`).join("") +
    (local || []).map((s,i) => `<li><button class="btn sm" type="button" data-chat-evidence="${i}">${esc(s.label)}${s.page ? ` · page ${esc(s.page)}` : ""}</button></li>`).join("");
}

function watchConversationScroll(disposeDetails) {
  const transcript = $("#chatTranscript"), conversation = $("#conv"), latest = $("#chatLatest");
  let following = true, lastTop = 0;
  const nearEnd = () => transcript.scrollHeight - transcript.scrollTop - transcript.clientHeight <= 32;
  const updateLatest = () => { latest.hidden = nearEnd() && document.activeElement !== latest; };
  const scrollToEnd = () => {
    transcript.scrollTop = transcript.scrollHeight;
    lastTop = transcript.scrollTop;
  };
  const follow = () => {
    following = true;
    scrollToEnd();
    updateLatest();
  };
  transcript.addEventListener("scroll", () => {
    const top = transcript.scrollTop;
    // A queued event from our own scroll may arrive after more text has streamed in.
    if (nearEnd()) following = true;
    else if (top < lastTop) following = false;
    lastTop = top;
    updateLatest();
  }, {passive: true});
  latest.addEventListener("blur", () => { latest.hidden = nearEnd(); });
  latest.addEventListener("click", () => {
    transcript.focus({preventScroll: true});
    follow();
  });
  const observer = new ResizeObserver(() => {
    if (!transcript.isConnected) {
      disposeDetails();
      observer.disconnect();
      return;
    }
    // Replies stream and images load after a row is added. Follow their height
    // changes only while the reader is at the end of the conversation.
    if (following && !conversation.contains(document.activeElement)) {
      scrollToEnd();
    }
    updateLatest();
  });
  observer.observe(transcript);
  observer.observe(conversation);
  return follow;
}

// A turn owns its row. Keep focus, staged setting choices and Undo handlers across paints.
const conversationRows = new WeakMap();
function syncAnswerActions(message, row) {
  const action = name => row.querySelector(`[data-answer-action="${name}"]`);
  const sourceCount = (message.web?.sources || []).filter(source => /^https?:\/\//i.test(source.url || "")).length +
    (message.evidence?.length || 0);
  const sourceButton = row.querySelector(".answer-sources");
  const label = sourceCount === 1 ? "1 source" : `${sourceCount} sources`;
  sourceButton.hidden = !sourceCount;
  if (sourceButton.textContent !== label) sourceButton.textContent = label;
  action("copy").disabled = !message.content?.trim();
  action("export").disabled = !message.content || message.pending || hub.temporary;
  action("regenerate").hidden = !message.generation || !!message.generation.windowSource ||
    message.pending || message !== hub.chat.at(-1);
  const pin = action("pin");
  const pinLabel = message.pinned ? "Unpin answer" : "Pin answer";
  if (pin.textContent !== pinLabel) pin.textContent = pinLabel;
}

function renderReply(message, entry) {
  const content = aiBody(message);
  syncAnswerActions(message, entry.row);
  if (content === entry.content) return;
  const bubble = entry.row.querySelector(".msg.ai");
  bubble.innerHTML = content;
  entry.content = content;
  if (message.settingCards) wireSettingCards(bubble);
}

function appendChatTurn(question, answer) {
  hub.chat.push(question, answer);
  renderConv(null, question);
}

function renderConv(changed = null, newQuestion = null) {
  const c = $("#conv"); if (!c) return;
  if (newQuestion) c.querySelector(".new-question")?.classList.remove("new-question");
  const home = c.closest(".home-hub");
  const inChat = hub.chat.length > 0;
  if (home.classList.contains("in-chat") !== inChat) {
    home.classList.toggle("in-chat", inChat);
    chatDetailsState.get($("#chatDetails"))?.layout();
  }
  const stop = $("#chatStop");
  if (stop) stop.hidden = !hub.chat.some(message => message.request && !message.request.signal.aborted);
  const branches = $("#chatBranches");
  if (branches) {
    branches.hidden = hub.temporary || !hub.branches.length;
    branches.disabled = hub.chat.some(message => message.pending);
    if (branches.options.length !== hub.branches.length + 1) {
      branches.replaceChildren(new Option("Current conversation", ""), ...hub.branches.map((_, i) => new Option(`Branch ${i + 1}`, i)));
    }
    branches.value = "";
  }
  if ($("#chatArchiveOpen")) $("#chatArchiveOpen").disabled = hub.temporary;
  if (changed) {
    const entry = conversationRows.get(changed);
    if (entry?.row.parentElement === c) renderReply(changed, entry);
    updateChatDetails();
    return;
  }
  const visible = new Set();
  hub.chat.forEach((m, i) => {
    let entry = conversationRows.get(m);
    if (!entry) {
      const row = document.createElement("div");
      row.className = m.role === "user" ? "msg me" : "airow";
      row.innerHTML = m.role === "user"
        ? (m.image ? `<img class="msgimg" src="${esc(m.image)}" alt="Attached image">` : "") + esc(m.content)
        : `<div class="msg ai" id="m${i}" role="group" aria-label="Answer ${Math.ceil(i / 2)} from Capy" tabindex="-1"></div>
          <div class="answer-tools">
            <button type="button" class="btn sm answer-sources" data-answer-action="sources" hidden></button>
            <output id="answerActionStatus${i}"></output>
            <button type="button" class="btn sm" popovertarget="answerActions${i}" aria-label="Actions for answer ${Math.ceil(i / 2)}" title="Answer actions">•••</button>
            <div class="answer-options answer-action-menu" id="answerActions${i}" popover="auto" role="group" aria-label="Answer actions">
              <button type="button" data-answer-action="copy">Copy text</button>
              <button type="button" data-answer-action="sources">Inspect answer</button>
              <button type="button" data-answer-action="branch">Branch here</button>
              <button type="button" data-answer-action="export">Export Markdown</button>
              <button type="button" data-answer-action="regenerate" hidden>Regenerate</button>
              <button type="button" data-answer-action="pin">Pin answer</button>
            </div>
          </div>`;
      if (m === newQuestion && matchMedia("(prefers-reduced-motion: no-preference)").matches) {
        row.classList.add("new-question");
        row.addEventListener("animationend", () => row.classList.remove("new-question"), {once:true});
      }
      entry = {row};
      conversationRows.set(m, entry);
      const menu = row.querySelector(".answer-action-menu");
      menu?.addEventListener("beforetoggle", event => {
        if (event.newState !== "open") return;
        menu.querySelector('[data-answer-action="branch"]').disabled =
          !m.content || hub.temporary || hub.chat.some(item => item.pending);
      });
    }
    entry.row.dataset.turn = i;
    visible.add(entry.row);
    if (entry.row.parentElement !== c) c.appendChild(entry.row);
    if (m.role === "assistant") renderReply(m, entry);
  });
  for (const row of Array.from(c.children || [])) if (!visible.has(row)) row.remove();
  updateChatDetails();
}

function aiBody(m) {
  const text = m.html || (m.web ? citeLinks(mdLite(m.content || ""), m.web.sources) : mdLite(m.content || ""));
  const fb = m.trace && !m.html ? `<span class="fb">${m.fb
    ? `<span role="status">Feedback saved</span><button type="button" data-fb="remove" data-tr="${esc(m.trace)}" title="Remove this feedback from Capy’s learning history">Remove feedback</button>`
    : `<button type="button" data-fb="good" data-tr="${esc(m.trace)}">Helpful</button><button type="button" data-fb="bad" data-tr="${esc(m.trace)}">Not helpful</button>`}${m.fbError ? `<span role="status">${esc(m.fbError)}</span>` : ""}</span>` : "";
  const mem = (m.mem || []).map((x) => `<div class="memchip ${x.undone ? "undone" : ""}">${x.undone ? "Forgotten" : x.learned ? "Saved to memory" : "Remembered"}: ${esc(x.text)}
    ${x.undone ? "" : `<button type="button" data-memundo="${esc(x.id)}">Undo</button>`}</div>`).join("");
  if (m.briefing) return briefingCard(m.briefing, text) + mem + (m.via || fb ? `<div class="via">${esc(m.via || "")}${fb}</div>` : "");
  const see = m.screen ? `<div class="seechip">${m.screen.thumb ? `<img src="${m.screen.thumb}" alt="">` : ""}<span>Window source
    <b>${esc((m.screen.title || "").slice(0, 70))}</b><i>${esc((m.screen.app || "").replace(/\.exe$/i, ""))}</i></span></div>` : "";
  const scoresSetup = m.web?.kind === "scoreboard" && m.web.outcome === "source_disabled" ?
    '<div class="row"><button type="button" class="btn" data-scoreboard-settings>Choose leagues</button></div>' : "";
  const scoreboard = m.web?.kind === "scoreboard" ? liveScoreHeader(m) : "";
  return see + scoreboard + (m.web ? webCards(m.web.cards) : "") + text + scoresSetup + (m.web ? webSources(m.web.sources) : "") + mem +
    (m.via || fb ? `<div class="via">${esc(m.via || "")}${fb}</div>` : "");
}

function briefingCard(b, intro) {  // ☀️ the morning briefing: Capy's opener, then your day at a glance
  const y = b.yesterday;
  return `<div class="brief"><div class="briefhead">${capy(38, "still")}<div><b>${esc(b.hello)}</b><span>${esc(b.date)}</span></div></div>
    <div class="briefintro">${intro}</div>
    ${webCards(b.cards)}
    ${y && y.apps && y.apps.length ? `<div class="wcard"><div class="wh">${esc(y.label)}</div>
      <div class="briefrow">${y.apps.map(([a, m]) => `<span class="pill2">${esc(a)} · ${m >= 60 ? (m / 60).toFixed(1) + " h" : m + " min"}</span>`).join("")}</div>
      ${y.last ? `<div class="muted" style="margin-top:6px">Last thing open: ${esc(y.last)}</div>` : ""}
      ${y.meetings && y.meetings.length ? `<div class="muted">Meetings: ${y.meetings.map(esc).join(", ")}</div>` : ""}</div>` : ""}
    ${b.reminders && b.reminders.length ? `<div class="wcard"><div class="wh">Reminders</div>${b.reminders.map((r) => `<div class="remrow ${r.done ? "done" : ""}">
      <span>${esc(r.text.replace(/^Reminder:\s*/, ""))}</span>${r.done ? "" : `<button type="button" class="btn" data-remdone="${esc(r.id)}">Done</button>`}</div>`).join("")}</div>` : ""}
    ${b.locked ? `<div class="muted">Unlock Capy Space to add what you worked on yesterday and your reminders.</div>` : ""}
    ${b.setup && b.setup.length ? `<div class="muted">Set your ${b.setup.map(esc).join(", ")} in Settings → Web answers.</div>` : ""}</div>`;
}

document.addEventListener("click", async (e) => {  // a reminder in the briefing: done -> forgotten
  const b = e.target.closest("[data-remdone]");
  if (!b) return;
  await api("/api/memory/delete", { id: b.dataset.remdone });
  hub.chat.forEach((m) => (m.briefing?.reminders || []).forEach((r) => { if (r.id === b.dataset.remdone) r.done = true; }));
  renderConv();
});

document.addEventListener("click", async (e) => {  // undo a memory right from the chat
  const b = e.target.closest("[data-memundo]");
  if (!b) return;
  await api("/api/memory/delete", { id: b.dataset.memundo });
  hub.chat.forEach((m) => (m.mem || []).forEach((x) => { if (x.id === b.dataset.memundo) x.undone = true; }));
  renderConv();
});

document.addEventListener("click", async (e) => {  // 👍 / 👎 on an answer -> SIM's evidence
  const b = e.target.closest("[data-fb]");
  if (!b) return;
  const m = hub.chat.find((x) => x.trace === b.dataset.tr);
  if (!m) return;
  const remove = b.dataset.fb === "remove";
  if (remove && !confirm("Remove this answer and its feedback from Capy’s learning data?")) return;
  const good = b.dataset.fb === "good";
  const note = remove || good ? "" : prompt("What was wrong with this answer? (optional)");
  if (note === null) return;
  b.disabled = true;
  try {
    const r = remove ? await api("/api/sim/feedback/remove", {trace: m.trace})
                     : await api("/api/sim/feedback", {trace: m.trace, good, note});
    if (!r.ok) throw Error(r.error || "The feedback change could not be saved.");
    m.fbError = "";
    if (remove) { m.trace = null; m.fb = null; }
    else m.fb = good ? "good" : "bad";
  } catch (e) {
    m.fbError = e.message || String(e);
  } finally { b.disabled = false; }
  const el = document.getElementById(`m${hub.chat.indexOf(m)}`);
  if (el) el.innerHTML = aiBody(m);
});

// ---------------------------------------------------------------- live web answers: cards, sources, refreshing scores
const WEB_LABEL = { sports: "Live scores · ESPN", weather: "Weather · Open-Meteo", news: "News · Google News", markets: "Markets", web: "Web" };
// Keep destinations inert until a user click clears the server-side policy.
const sourceLink = url => /^https?:\/\//i.test(url || "")
  ? `href="#" data-source-url="${esc(url)}"` : `aria-disabled="true"`;
main.addEventListener("click", async event => {
  const refresh = event.target.closest("[data-refresh-live-scores]");
  if (refresh) {
    const index = Number(refresh.closest(".msg.ai")?.id.slice(1));
    const message = hub.chat[index];
    if (message?.web?.kind === "scoreboard" && !message.pending && message.generation) {
      await restartChatAnswer(message, true);
      document.getElementById("m" + index)?.querySelector("[data-refresh-live-scores]")?.focus({preventScroll:true});
    }
    return;
  }
  if (event.target.closest("[data-scoreboard-settings]")) {
    await showScoreboard();
    return;
  }
  const link = event.target.closest("[data-source-url]");
  if (!link) return;
  event.preventDefault();
  try {
    const r = await _fetch("/api/open-source-link", {method:"POST",
      headers:{"X-MyRecall":"1","Content-Type":"application/json"}, body:JSON.stringify({url:link.dataset.sourceUrl})});
    if (!r.ok) throw new Error((await r.json()).error || "The source could not be opened.");
  } catch (err) { alert(err.message); }
});
function liveScoreHeader(msg) {
  const freshness = msg.web.freshness;
  const checkedAt = Number(freshness?.checked_at);
  const time = checkedAt > 0 ? new Date(checkedAt * 1000).toLocaleTimeString([], {hour:"numeric", minute:"2-digit", second:"2-digit"}) : "";
  const coverage = [...(freshness?.missing || []), ...(freshness?.partial || [])];
  const state = time ? "Checked " + time : "Fresh result unavailable";
  return `<div class="chat-detail-actions"><b>ESPN live scores</b>
    <span class="muted">${esc(state)}${coverage.length ? " · Incomplete coverage for " + esc(coverage.join(", ")) : ""}</span>
    ${msg.generation ? `<button class="btn sm" type="button" data-refresh-live-scores ${msg.pending ? "disabled" : ""}>Refresh live scores</button>` : ""}</div>`;
}
const logo = (u) => u ? `<img class="tlogo" src="/api/web/img?u=${encodeURIComponent(u)}" alt="" loading="lazy">` : `<span class="tlogo"></span>`;

function gameStatus(g) {
  if (g.state === "in") return `<span class="live">● LIVE</span> ${esc(g.detail)}`;
  if (g.state === "post") return esc(g.detail || "Final");
  const d = new Date(g.date), today = new Date();
  const day = d.toDateString() === today.toDateString() ? "Today" : d.toDateString() === new Date(Date.now() + 864e5).toDateString() ? "Tomorrow"
    : d.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" });
  return `${day} ${d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}`;
}

function webCards(cards) {
  return (cards || []).map((c) => {
    if (c.type === "scores") return `<div class="wcard"><div class="wh">${esc(c.title)}</div><div class="games">${c.games.map((g) => {
      const side = (t) => t ? `<div class="team ${g.state === "post" && t.winner ? "won" : ""} ${g.state === "post" && t.winner === false ? "lost" : ""}">${logo(t.logo)}
        <b>${esc(t.name || "")}</b><span class="rec">${esc(t.record || "")}</span><span class="sc">${g.state === "pre" ? "" : esc(t.score ?? "")}</span></div>` : "";
      return `<div class="game ${g.state}" data-gid="${esc(g.id)}"><div class="gt">${esc(g.label)} · ${gameStatus(g)}</div>${side(g.away)}${side(g.home)}
        ${g.tv && g.state !== "post" ? `<div class="gtv">📺 ${esc(g.tv)}</div>` : ""}</div>`; }).join("")}</div></div>`;
    if (c.type === "weather") return `<div class="wcard weather"><div class="wnow"><span class="wic">${c.icon}</span><div>
        <div class="wt">${c.temp}${esc(c.deg)}</div><div>${esc(c.cond)} · feels ${c.feels}${esc(c.deg)}</div>
        <div class="muted">${esc(c.place)} · wind ${c.wind} ${esc(c.windu)} · humidity ${c.humidity}%${c.uv != null ? ` · UV ${Math.round(c.uv)}` : ""}</div></div></div>
      <div class="whours">${(c.hours || []).map((h) => `<div><span>${esc(h.h)}</span><b>${h.icon}</b><span>${h.t}°</span><span class="rain">${h.rain ?? 0}%</span></div>`).join("")}</div>
      <div class="wdays">${c.days.map((d) => `<div><span>${esc(d.day)}</span><b>${d.icon}</b><span>${d.hi}° <i>${d.lo}°</i></span><span class="rain">${d.rain ?? 0}%</span></div>`).join("")}</div></div>`;
    if (c.type === "news") return `<div class="wcard"><div class="wh">📰 ${esc(c.title)}</div><div class="news">${c.items.map((n) =>
      `<a ${sourceLink(n.url)}><b>${esc(n.title)}</b><span>${esc(n.source)}${n.age ? " · " + esc(n.age) : ""}</span></a>`).join("")}</div></div>`;
    if (c.type === "quote") return `<div class="wcard"><div class="quotes">${c.items.map((x) => `<div class="quote"><span class="qn">${esc(x.name)} <i>${esc(x.symbol)}</i></span>
        <b>${Number(x.price).toLocaleString([], { maximumFractionDigits: x.price < 10 ? 4 : 2 })} <small>${esc(x.currency)}</small></b>
        ${x.pct != null ? `<span class="${x.pct >= 0 ? "up" : "down"}">${x.change != null ? (x.change >= 0 ? "+" : "") + x.change + " " : ""}(${x.pct >= 0 ? "+" : ""}${x.pct}%)</span>` : ""}
        <span class="muted">${esc(x.note || (x.time ? "as of " + x.time : ""))}</span></div>`).join("")}</div></div>`;
    return "";
  }).join("");
}

function webSources(src) {
  if (!src || !src.length) return "";
  return `<div class="wsrc">${src.slice(0, 8).map((s, i) => `<a ${sourceLink(s.url)} title="${esc(s.title)}">
    <i>${s.n || i + 1}</i>${esc((s.site || "").replace(/^www\./, ""))}</a>`).join("")}</div>`;
}

function citeLinks(html, src) {
  if (!src || !src.length) return html;
  const link = (n) => {
    const s = src.find((x) => (x.n || 0) === +n) || src[+n - 1];
    return s ? `<a class="cite" ${sourceLink(s.url)} title="${esc(s.title)}">${n}</a>` : "";
  };
  return html.replace(/\[(\d{1,2}(?:\s*,\s*\d{1,2})*)\]/g, (all, list) => {  // [2] and [1, 2, 4]
    const out = list.split(",").map((n) => link(n.trim())).join("");
    return out || all;
  });
}

function watchLive(msg) {  // live games refresh themselves every 30 s while the message is on screen
  if (msg.web?.kind === "scoreboard") return;
  const card = (msg.web?.cards || []).find((c) => c.type === "scores" && c.live && c.live.ids.length);
  if (!card || msg.liveTimer) return;
  msg.liveTimer = setInterval(async () => {
    const el = document.getElementById(`m${hub.chat.indexOf(msg)}`);
    if (!el) { clearInterval(msg.liveTimer); msg.liveTimer = null; return; }
    try {
      const r = await api(`/api/web/live?league=${encodeURIComponent(card.live.league)}&ids=${card.live.ids.join(",")}`);
      (r.games || []).forEach((g) => { const i = card.games.findIndex((x) => x.id === g.id); if (i >= 0) card.games[i] = g; });
      if (!card.games.some((g) => g.state === "in" || g.state === "pre")) { clearInterval(msg.liveTimer); msg.liveTimer = null; }
      el.innerHTML = aiBody(msg);
    } catch { /* try again next time */ }
  }, 30000);
}

const isQuestion = (s) => /\?\s*$/.test(s) || /^(what|what's|whats|when|where|which|who|how|does|do|did|is|are|can|should|according|summari[sz]e|explain|list)\b/.test(s);
const DOC_NOUNS = /\b(files?|documents?|docs?|pdfs?|notes|lease|contract|polic(y|ies)|manual|invoices?|receipts?|statements?|resume|cv|warrant(y|ies)|agreement|reports?|letters?|bills?|insurance|tax(es)?|w-?2|1099|pay ?stubs?|payslips?|syllabus|handbook|spreadsheets?|presentations?|slides|itinerar(y|ies)|bookings?|reservations?|quotes?|estimates?|prescriptions?|paperwork|terms|guide|datasheet|specs?|release notes)\b/;

const BRIEF_RE = /^\s*(?:hey,?\s+)?(?:capy,?\s+)?(good morning|morning|gm|brief me|morning brief(?:ing)?|daily brief(?:ing)?|(?:my|today'?s) briefing|what'?s (?:on )?my day|what'?s up today|catch me up)\b/i;

function route(q, priorWeb) {
  const s = q.toLowerCase();
  if (BRIEF_RE.test(s)) return "chat";  // the morning briefing (built by the server)
  const meet = meetingRoute(s);
  if (meet) return meet;
  // a question about documents ("…according to the release notes?") beats a setting word like "uninstall"
  if (isQuestion(s) && DOC_NOUNS.test(s) && !/^(where|which)\b.*\b(is|are)\b/.test(s)) return "askfiles";
  if (settingsHere() && /\b(turn (on|off)|switch (on|off)|brightness|volume|mute|unmute|dark mode|light mode|bluetooth|wi-?fi|night (light|shift)|do not disturb|wallpaper|notifications?|settings?|screen (is )?too|too (bright|dim|loud|quiet)|battery|power (mode|saving|saver)|performance mode|max(imum)? performance|save power|uninstall|startup apps|default (app|browser)|text (is )?too small|blur my background|background blur|eye contact|background noise|webcam|camera effects?)\b/.test(s)) return "settings";
  if (/^(draw|paint|sketch|imagine|illustrate)\b/.test(s) || /\b(create|make|generate|design)\b.*\b(image|picture|photo|drawing|painting|illustration|art|logo|wallpaper|poster|icon)\b/.test(s)) return "create";
  if (/\b(find|open|where('?s| is| are)|locate|look for|search for|show me)\b.*\b(file|files|document|pdf|doc|docx|photo|photos|picture|pictures|image|images|screenshot|spreadsheet|presentation|slides|folder|download|installer|zip)\b/.test(s)) return "files";
  // Match the server's historical_weather_route before sports and generic Recall.
  const weatherQuestion = s.trim().replace(/^i (?:was wondering|wonder|want to know|would like to know)\s+/, "");
  if (/\b(was|were|did|had|yesterday|ago|earlier today|last (night|week|weekend|month|year|monday|tuesday|wednesday|thursday|friday|saturday|sunday))\b/.test(weatherQuestion) &&
      /\b(weather|forecast|temperatures?|precipitation|rain(fall|ed|ing|y)?|snow(fall|ed|ing|y)?|humidity|wind (speed|chill)|how (hot|cold|warm|windy)|was it (hot|cold|warm|windy|sunny|cloudy))\b/.test(weatherQuestion) &&
      !/\b(revenue|sales|earnings|financial|election|economic) forecasts?\b|\brain check\b|\bcold (brew|call|case)\b/.test(weatherQuestion) &&
      !/^(?:please\s+)?(?:write|compose|draft|invent|create|generate)\s+(?:(?:me|a|an|the|short|new|brief)\s+){0,3}(?:poem|story|haiku|song|fiction|joke)\b/.test(weatherQuestion)) {
    if (/\b(i|we|my|our|mine|ours|screen(?:shot)?s?|photos?|videos?|clipboard|calendar|inbox|emails?|messages?|browsing history|thermostat|thermometer|sensor|oven|fridge|cpu|gpu|body temperature|room temperature|weather (app|widget))\b/.test(weatherQuestion)) return "recall";
    if (!/\b(scores?|scoreline|won|win|lost|lose|beat|goals?|touchdowns?)\b/.test(weatherQuestion)) return "chat";
  }
  if (!/\b(my screen|my history|did i|when did i|i saw)\b/.test(s) &&
      (/\b(nfl|nba|nhl|mlb|wnba)\b/.test(s) ||
       /\bhow did .{1,55} (?:do|play|finish) (?:last night|yesterday|today)\b/.test(s))) return "chat";
  if (/^(?:and )?(?:what(?:'s| is| was) )?(?:their|its|the) (?:current |season )?record\b/i.test(s) ||
      (priorWeb && /^(?:and |what about |how about )?(?:their |the )?(?:tally|scoreline|final score)\b/i.test(s)) ||
      (!/\b(my|i|me)\b/.test(s) && /\b(game|score|won|win|season record)\b/.test(s))) return "chat";
  if (/\b(what was|what did i|when did i|did i see|i saw|was i (looking|reading)|earlier today|yesterday|last week|on my screen|remind me what)\b/.test(s)) return "recall";
  return "chat";
}

async function handle(q, mode, voice = false, image = null, windowSource = null) {
  if (windowSource) {
    const msg = {role:"assistant", content:"", html:thinking(), via:"Current window", pending:true,
      privateContext:true, windowContext:true, request:new AbortController(),
      generation:{question:q, image:null, windowSource, web:false, deep:false}};
    appendChatTurn({role:"user", content:q, question:q, privateContext:true, windowContext:true}, msg);
    return finishAnswer(msg, () => doChat(msg), q, "chat", null, false);
  }
  if (hub.temporary) {
    const question = q || "Describe this image.";
    const msg = {role:"assistant", content:"", html:thinking(), pending:true, privateContext:true,
      request:new AbortController(), generation:{question, image, temporary:true, web:false, deep:!!hub.deep}};
    appendChatTurn({role:"user", content:question, image, privateContext:true}, msg);
    return finishAnswer(msg, () => doChat(msg), question, "chat", image, false);
  }
  const shield = /^(?:open\s+)?capy\s+shield\s*(?::\s*([\s\S]*))?$/i.exec(q.trim());
  if (shield) return openCapyUtility("capyshield", shield[1] || "", image);
  if (image) return handleVision(q || "Describe this image.", image);
  if (mode === "auto") {
    if (/^(?:(?:open|show) (?:the )?(?:private scoreboard|scoreboard|sports scores(?: plugin)?)|(?:set up|enable|configure) sports scores)[.!]?$/i.test(q.trim())) {
      return showScoreboard();
    }
    const tool = /^(?:open\s+)?capy\s+(send|find)\b(?:\s*:\s*|\s+)?(.*)$/i.exec(q.trim());
    if (tool && (tool[1].toLowerCase() === "find" || !tool[2])) {
      return openCapyUtility("capy" + tool[1].toLowerCase(), tool[2]);
    }
  }
  let kind = mode === "auto" ? route(q, hub.chat.at(-1)?.web) : mode;
  if (kind === "files" && isQuestion(q.toLowerCase()) && !/^(where|which)\b/i.test(q)) kind = "askfiles";  // a question, not a lookup
  const msg = { role: "assistant", content: "", html: thinking(), via: "", pending: true,
    privateContext: ["files", "askfiles", "recall", "meetstart", "meetstop", "meetask"].includes(kind),
    request: kind === "chat" ? new AbortController() : null,
    generation: kind === "chat" ? {question:q, image:null, deep:!!hub.deep, web:!!hub.web} : null };
  appendChatTurn({role:"user", content:q, question:q}, msg);
  const label = { chat: "", recall: "Saved history", files: "File search", create: "Image Creator", settings: window.capyRuntimePlatform === "macos" ? "System Settings" : "Windows Settings",
    meetstart: "Meeting notes", meetstop: "Meeting notes", meetask: "Meeting notes", askfiles: "Indexed files" }[kind];
  msg.via = label || "";
  await finishAnswer(msg, () => {
    if (kind.startsWith("meet")) return doMeetingInline(kind, q, msg);
    if (kind === "askfiles") return doAskFilesInline(q, msg);
    if (kind === "chat") return doChat(msg);
    if (kind === "settings") return doSettings(q, msg);
    if (kind === "files") return doFilesInline(q, msg);
    if (kind === "recall") return doLifeInline(q, msg);
    if (kind === "create") return doCreateInline(q, msg);
  }, q, mode, null, voice || hub.speak);
}

function workLabel(work) {
  return [work?.model, work?.backend, work?.device, work?.ms != null ? work.ms + " ms" : ""].filter(Boolean).join(" · ");
}

async function restartChatAnswer(answer, scoresOnly = false) {
  const index = hub.chat.indexOf(answer);
  if (index < 0) return;
  const {question, image} = answer.generation;
  clearInterval(answer.liveTimer);
  const next = {role:"assistant", content:"", html:thinking(), via:answer.via, pinned:answer.pinned,
    privateContext:answer.privateContext, generation:answer.generation, pending:true, request:new AbortController()};
  hub.chat[index] = next;
  renderConv();
  await finishAnswer(next, () => doChat(next, scoresOnly), question, "chat", image, hub.speak);
}

async function doChat(msg, scoresOnly = false) {
  const signal = msg.request?.signal;
  const turn = hub.chat.indexOf(msg);
  const isolated = !!msg.generation?.windowSource;
  const prior = hub.chat.slice(isolated ? turn - 1 : Math.max(0, turn - 12), turn)
    .filter((m, index, recent) => (isolated || index === recent.length - 1 || !m.windowContext)
      && (m.role === "user" || (m.content && !m.html?.includes("card"))));
  const last = prior[prior.length - 1];
  // only the newest image is sent (older ones would waste the model's context)
  const history = prior.map((m) => (m === last && m.image)
    ? { role: m.role, content: [{ type: "text", text: m.content }, { type: "image_url", image_url: { url: m.image } }] }
    : { role: m.role, content: m.question || m.content });
  const lastQ = String(last?.question || last?.content || "");
  const web = msg.generation?.web ?? !!hub.web;
  const deep = !!((msg.generation?.deep ?? hub.deep) || /\b(think (hard|carefully|deeply|it through)|deep think|step by step|take your time|prove|derive)\b/i.test(lastQ));
  const research = !msg.generation?.temporary && (/^\s*(deep research|research|investigate|dig into|do (some )?research on)\b/i.test(lastQ) || (deep && web));
  if (deep && !research) { msg.via = "Deep think"; msg.html = `<span class="spinner"></span>Preparing the model…`; renderConv(); }
  if (research) { msg.html = `<span class="spinner"></span>Searching the web…`; renderConv(); }
  const previousReply = hub.chat[hub.chat.indexOf(msg) - 2];
  const previousTurn = previousReply?.role === "assistant" ? previousReply.web?.turn : null;
  const r = await fetch("/api/webchat", { method: "POST", headers: { "Content-Type": "application/json", "X-MyRecall": "1" }, signal,
    body: JSON.stringify({ messages: history, deep, web, scores_only:scoresOnly, previous_turn: previousTurn,
      ...(msg.generation?.temporary ? {temporary:true} : {}),
      ...(msg.generation?.windowSource ? {window_source:msg.generation.windowSource} : {}),
      fresh: turn === 1 }) });
  if (signal?.aborted) return;
  if (!r.ok) throw new Error(r.status === 423 ? "Unlock Capy and try again." : `Capy couldn’t load the answer (HTTP ${r.status}).`);
  if (!r.body) throw new Error("Capy returned an empty reply. Try again.");
  const reader = r.body.getReader(), dec = new TextDecoder();
  let buf = "";
  msg.content = "";
  const replyId = "m" + turn;
  let pendingPaint = 0;
  const paint = () => {
    if (pendingPaint) return;
    pendingPaint = requestAnimationFrame(() => {
      pendingPaint = 0;
      if (signal?.aborted) return;
      const el = document.getElementById(replyId);
      if (el && hub.chat[turn] === msg) el.innerHTML = aiBody(msg);
      updateChatDetails();
    });
  };
  for (;;) {
    const { value, done } = await reader.read();
    if (signal?.aborted) { await reader.cancel(); return; }
    buf += done ? dec.decode() + "\n" : dec.decode(value, {stream: true});
    let nl;
    while ((nl = buf.indexOf("\n")) >= 0) {
      const line = buf.slice(0, nl); buf = buf.slice(nl + 1);
      if (!line.trim()) continue;
      let ev; try { ev = JSON.parse(line); } catch { throw new Error("Capy returned an incomplete reply. Try again."); }
      if (ev.private_context || ev.screen || ev.briefing || ev.memory) msg.privateContext = true;
      if (ev.web) {  // the live data is here: show the cards right away, the AI's sentence follows
        msg.web = ev.web;
        const w = ev.web, n = (w.sources || []).length;
        msg.via = w.kind === "scoreboard" ? "Scores from ESPN" : w.research ? "Web research" : WEB_LABEL[w.kind] || "Web";
        msg.html = w.research ? `<span class="spinner"></span>Writing the report from ${n} sources…` : null;
        paint(); watchLive(msg);
      } else if (ev.model_work || ev.grounding) {
        const work = ev.model_work || ev.grounding.work?.at(-1);
        if (workLabel(work)) msg.workLabel = workLabel(work);
        paint();
      } else if (ev.note) {
        msg.note = ev.note;
      } else if (ev.trace) {
        msg.trace = ev.trace;
      } else if (ev.screen) {  // 👀 Capy read the window you were using
        msg.screen = ev.screen;
        msg.via = "";
        msg.html = thinking("Reading the selected window…");
        paint();
        msg.html = null;
      } else if (ev.briefing) {  // ☀️ the morning briefing's data arrives first; Capy's opener streams after it
        msg.briefing = ev.briefing;
        msg.via = "";
        msg.html = null;
        paint();
      } else if (ev.memory) {  // Capy saved something: always shown, always undoable
        msg.mem = [...(msg.mem || []), ...(ev.memory.saved || []), ...(ev.memory.learned || []).map((x) => ({ ...x, learned: true }))];
        paint();
      } else if (ev.t != null) {
        msg.content += ev.t;
        const shown = msg.content.replace(/⁣/g, "");
        if ((deep || research) && !shown.trim()) { if (!msg.web) { msg.html = thinking(); paint(); } continue; }
        msg.html = null;
        paint();
      }
    }
    if (done) break;
  }
  if (pendingPaint) cancelAnimationFrame(pendingPaint);
  if (!msg.content.trim() && !msg.web && !msg.briefing && !msg.mem?.length && !msg.note) {
    throw new Error("Capy returned an empty reply. Try again.");
  }
  msg.content = (msg.note ? msg.note + "\n\n" : "") + msg.content.replace(/⁣/g, "");
  msg.html = null;
  msg.spoken = msg.content.replace(/\s*\[\d{1,2}\]/g, "");
  renderConv(msg);
}

async function doSettings(q, msg) {
  const res = await api(`/api/settings/search?q=${encodeURIComponent(q)}`);
  const top = res.filter((r, i) => i === 0 || r.score >= res[0].score - 0.06).slice(0, 3);
  msg.content = `Settings for: ${q}`;
  msg.spoken = top.length ? `Here's the ${top[0].title} setting.${top[0].action ? " Press Apply to change it." : ""}` : "I couldn't find a matching setting.";
  msg.settingCards = !!top.length;
  msg.html = !top.length ? "No matching setting found. Try a setting name such as brightness or volume." : `<div>Here's what matches <i>${esc(q)}</i>. Nothing changes until you press <b>Apply</b>.</div>` +
    top.map((r, i) => settingCard(r, `${hub.chat.indexOf(msg)}-${i}`)).join("");
  renderConv();
}

function settingCard(r, key) {
  let ctl = "";
  const v = r.suggest;
  if (r.action === "theme") ctl = `<span class="seg">${["dark", "light"].map((t) => `<button type="button" data-val="${t}" class="${v === t ? "on" : ""}">${t === "dark" ? "Dark" : "Light"}</button>`).join("")}</span>`;
  else if (r.action === "power_mode") ctl = `<span class="seg">${Object.entries(PWR_LABEL).map(([m, l]) => `<button type="button" data-val="${m}" class="${v === m ? "on" : ""}">${l}</button>`).join("")}</span>`;
  else if (r.action === "brightness" || r.action === "volume") ctl = `<input type="range" min="0" max="100" value="${v ?? 50}" aria-label="${esc(r.title)}" class="sv"><b class="svn">${v ?? 50}%</b>`;
  else if (["mute", "bluetooth", "wifi", "dnd"].includes(r.action)) {
    const on = r.action === "mute" ? ["Muted", "Sound on"] : ["On", "Off"];
    const vals = r.action === "mute" ? [true, false] : [true, false];
    ctl = `<span class="seg">${vals.map((x, i) => `<button type="button" data-val="${x}" class="${v === x ? "on" : ""}">${on[i]}</button>`).join("")}</span>`;
  }
  return `<div class="card setting" data-key="${key}" data-action="${r.action || ""}" data-uri="${esc(r.uri)}">
    <div class="meta"><div class="title">${esc(r.title)}</div><div class="snip">${esc(r.description)}</div>
    <div class="row">${ctl}${r.action ? `<button type="button" class="btn primary sapply">Apply</button>` : ""}
      <button type="button" class="btn sopen">Open Settings page</button><span class="sres" role="status"></span></div></div></div>`;
}

function wireSettingCards(root) {
  root.querySelectorAll(".card.setting:not([data-wired])").forEach((c) => {
    c.dataset.wired = "1";
    const action = c.dataset.action;
    const buttons = [...c.querySelectorAll(".seg button")];
    const slider = c.querySelector(".sv"), apply = c.querySelector(".sapply");
    const open = c.querySelector(".sopen"), res = c.querySelector(".sres");
    const sync = () => {
      buttons.forEach(b => b.setAttribute("aria-pressed", b.classList.contains("on")));
      if (apply) apply.disabled = !slider && !buttons.some(b => b.classList.contains("on"));
    };
    sync();
    buttons.forEach(b => b.onclick = () => {
      buttons.forEach(x => x.classList.toggle("on", x === b)); sync();
    });
    slider?.addEventListener("input", () => { c.querySelector(".svn").textContent = slider.value + "%"; });
    // Keep the confirmed receipt if opening Settings or an Undo attempt fails.
    const notice = document.createElement("span");
    notice.setAttribute("role", "status");
    res.after(notice);
    open.onclick = async () => {
      open.disabled = true;
      try { await api("/api/settings/open", {uri: c.dataset.uri}); notice.textContent = ""; }
      catch { notice.textContent = "Couldn’t open Settings. Try again."; }
      finally { open.disabled = false; }
    };
    apply?.addEventListener("click", async () => {
      const picked = buttons.find(b => b.classList.contains("on"))?.dataset.val;
      const value = slider ? +slider.value : picked === "true" ? true : picked === "false" ? false : picked;
      if (value == null || apply.disabled) return;
      const controls = [...buttons, ...c.querySelectorAll(".sv,.sapply,.sundo")];
      controls.forEach(el => el.disabled = true);
      notice.textContent = "Applying…";
      try {
        const result = await api("/api/settings/apply", {action, value});
        if (result.error) throw Error(result.error);
        const say = x => esc(String(action === "power_mode" ? PWR_LABEL[x] || x : x));
        res.innerHTML = `Applied: ${say(result.before)} → <b>${say(result.after)}</b> <button type="button" class="btn sundo">Undo</button>`;
        notice.textContent = "";
        const undo = res.querySelector(".sundo");
        undo.onclick = async () => {
          controls.forEach(el => el.disabled = true);
          undo.disabled = true;
          notice.textContent = "Undoing…";
          try {
            const restored = await api("/api/settings/apply", {action, value: result.before});
            if (restored.error) throw Error(restored.error);
            res.textContent = "Restored to " + String(restored.after) + ".";
            notice.textContent = "";
            apply.disabled = false;
            if (c.isConnected) apply.focus();
          } catch { notice.textContent = "Couldn’t undo the change. Try Undo again."; }
          finally { controls.forEach(el => el.disabled = false); undo.disabled = false; sync(); }
        };
      } catch (e) { notice.textContent = "Couldn’t change the setting. " + e.message; }
      finally { controls.forEach(el => el.disabled = false); sync(); }
    });
  });
}

async function doFilesInline(q, msg) {
  const r = await api(`/api/files?q=${encodeURIComponent(q)}`);
  msg.content = `Files for: ${q}`;
  const nFound = r.files.length + r.images.length;
  msg.spoken = nFound ? `I found ${Math.min(r.files.length, 5) + Math.min(r.images.length, 6)} matches. The top one is ${(r.files[0] || r.images[0]).name.replace(/[_-]+/g, " ").replace(/\.\w+$/, "")}.` : "I couldn't find matching files.";
  const docs = r.files.slice(0, 5).map((f) => `<div class="doc"><div class="icon ${f.kind}">${KIND[f.kind] || "FILE"}</div><div class="body">
      <div class="name" data-open="${f.id}">${esc(f.name)}</div><div class="where">${esc(f.folder)}</div></div>
      <div class="acts"><button class="btn" data-open="${f.id}">Open</button><button class="btn" data-reveal="${f.id}">Show in folder</button></div></div>`).join("");
  const imgs = r.images.slice(0, 6).map((f) => `<div class="card" data-open="${f.id}"><img loading="lazy" src="/api/files/thumb/${f.id}" alt=""><div class="meta"><div class="title">${esc(f.name)}</div></div></div>`).join("");
  msg.html = (docs || imgs) ? `${docs ? `<div class="docs">${docs}</div>` : ""}${imgs ? `<div class="grid" style="margin-top:10px">${imgs}</div>` : ""}`
    : `I couldn't find files matching that.`;
  renderConv();
}

// ---------------------------------------------------------------- Ask my files: answer from passages, cite [n]
function sourceList(ps, only) {
  const snip = (t) => { t = t.replace(/\(page \d+\)/g, " ").replace(/\s+/g, " ").trim(); return esc(t.slice(0, 240)) + (t.length > 240 ? "…" : ""); };
  return `<div class="docs srcs">${ps.map((p, i) => (only && !only.has(i + 1)) ? "" : `<div class="doc">` +
    `<div class="icon ${p.kind}">${KIND[p.kind] || "FILE"}</div><div class="body">` +
    `<div class="name">[${i + 1}] ${esc(p.name)}${p.page ? ` · page ${p.page}` : ""}</div>` +
    `<div class="where">${esc(p.folder)}${p.mtime ? ` · Indexed file modified ${esc(fmtFull(p.mtime))}` : ""}</div><div class="snip">${snip(p.text)}</div></div>` +
    `<div class="acts"><button class="btn" data-file-citation="${i}">View passage</button>` +
    `<button class="btn" data-reveal="${p.file_id}">Show in folder</button></div></div>`).join("")}</div>`;
}

async function doAskFilesInline(q, msg) {
  const {passages: ps, receipt} = await api(`/api/files/passages?q=${encodeURIComponent(q)}`);
  if (!ps.length) {
    msg.content = "I couldn't find anything about that in your indexed files.";
    msg.html = esc(msg.content) + ` <span class="muted">Indexed folders are set in Preferences & privacy.</span>`;
    return renderConv();
  }
  const nFiles = new Set(ps.map((p) => p.file_id)).size;
  msg.fileCitations = ps.map(p => ({type:"file", id:p.file_id, page:p.page, label:p.name, ts:p.mtime, text:p.text}));
  msg.html = `<span class="spinner"></span>Reading ${ps.length} passages from ${nFiles} file${nFiles > 1 ? "s" : ""}…` + sourceList(ps);
  renderConv();
  const r = await fetch("/api/files/answer", { method: "POST", headers: { "Content-Type": "application/json", "X-MyRecall": "1" },
    body: JSON.stringify({q, receipt, deep:!!hub.deep}), signal:msg.request?.signal });
  if (r.status === 423) { msg.html = msg.content = "Your files are locked. Unlock Capy to ask about them."; return renderConv(); }
  if (r.status === 409) throw new Error("The cited passages expired. Ask again to refresh them.");
  if (!r.ok) throw new Error("File answer failed (" + r.status + ")");
  const work = JSON.parse(r.headers?.get("X-Grounding") || "{}").work?.at(-1);
  if (workLabel(work)) msg.workLabel = workLabel(work);
  const reader = r.body.getReader(), dec = new TextDecoder();
  let text = "";
  const cite = (s) => mdLite(s).replace(/\[(\d{1,2})\]/g, (m, n) => {
    const p = ps[+n - 1];
    return p ? `<button class="btn sm" type="button" data-file-citation="${+n - 1}" title="${esc(p.name)}${p.page ? " · page " + p.page : ""}">[${n}]</button>` : m;
  });
  for (;;) {
    const { value, done } = await reader.read(); if (done) break;
    text += dec.decode(value, { stream: true });
    msg.html = cite(text) + sourceList(ps);
    const el = document.getElementById(`m${hub.chat.indexOf(msg)}`);
    if (el) el.innerHTML = msg.html + `<div class="via">${esc(msg.via)}</div>`;
  }
  const used = new Set([...text.matchAll(/\[(\d{1,2})\]/g)].map((m) => +m[1]));
  msg.evidence = msg.fileCitations.filter((_, i) => used.has(i + 1));
  msg.content = text;
  msg.spoken = text.replace(/\[\d+\]/g, "");
  msg.html = cite(text.trim()) + (used.size ? `<div class="muted" style="margin-top:10px;font-size:12.5px">Sources</div>` + sourceList(ps, used)
    : `<details style="margin-top:8px"><summary class="muted">Closest passages</summary>${sourceList(ps)}</details>`);
  renderConv();
}

document.addEventListener("click", event => {
  const citation = event.target.closest("[data-file-citation]");
  const bubble = citation?.closest(".msg.ai");
  const source = bubble && hub.chat[Number(bubble.id.slice(1))]?.fileCitations?.[Number(citation.dataset.fileCitation)];
  if (source) openLifeSource(source).catch(() => {});
});

async function doRecallInline(q, msg) {
  const r = await api("/api/ask", { q });
  msg.content = r.answer;
  msg.html = mdLite(r.answer).replace(/\[#(\d+)\]/g, (m, id) => `<a data-id="${id}">[#${id}]</a>`) +
    (r.sources?.length ? `<div class="grid" style="margin-top:10px">${r.sources.slice(0, 4).map((f) => card(f)).join("")}</div>` : "");
  renderConv();
}

async function doCreateInline(q, msg) {
  const prompt = q.replace(/^(please\s+)?(draw|paint|sketch|imagine|illustrate|create|make|generate|design)\s+(me\s+)?(an?\s+)?(image|picture|photo|drawing|painting|illustration)?\s*(of\s+)?/i, "") || q;
  const job = await api("/api/create", { prompt, count: 1 });
  let state = job;
  while (state.status === "running" || state.status === "queued") {
    const queued = state.status === "queued" || state.phase === "queued";
    const percent = Number.isFinite(state.progress) ? " " + Math.round(state.progress * 100) + "%" : "";
    msg.html = `<span role="status"><span class="spinner"></span>${queued ? "Image queued…" : "Creating image…" + percent}</span>`;
    renderConv();
    await new Promise(resolve => setTimeout(resolve, 500));
    try { state = await api(`/api/create/job/${encodeURIComponent(job.id)}`); }
    catch {
      msg.content = "Couldn’t check the image job. Open Create image to check its status.";
      msg.spoken = msg.content; msg.html = null;
      return renderConv();
    }
  }
  const cards = (state.images || []).map(im => genCard({...im, prompt})).join("");
  if (state.status === "done" && cards) {
    msg.content = `Image: ${prompt}`;
    msg.spoken = "Here’s your image.";
    msg.html = `<div class="grid gen">${cards}</div>`;
  } else {
    msg.content = state.status === "cancelled" ? "Image creation cancelled."
      : "Couldn’t create the image." + (state.error ? " " + state.error : " You can try again.");
    msg.spoken = msg.content;
    msg.html = cards ? `<p>${esc(msg.content)}</p><div class="grid gen">${cards}</div>` : null;
  }
  renderConv();
}

// ---------------------------------------------------------------- entry
function goHome() { hub.mode = "auto"; hub.navFrom = null; showHome(); }
document.querySelector(".brand-home").addEventListener("click", goHome);
$("#homeBtn").addEventListener("click", goHome);
const _view = new URLSearchParams(location.search).get("view");
if (_view === "capyshield") window.addEventListener("DOMContentLoaded", showShieldSettings);
else if (["files", "capyfind", "find", "askfiles"].includes(_view)) window.addEventListener("DOMContentLoaded",
  () => openCapyUtility(_view === "askfiles" ? "askfiles" : "files", new URLSearchParams(location.search).get("q") || ""));
else if (Object.hasOwn(CAPY_UTILITY_VIEWS, _view)) window.addEventListener("DOMContentLoaded", () => openCapyUtility(_view));
else if (_view === "home") showHome();
else if (_view === "rewind" || _view === "timeline") openTile("timeline");
else if (_view === "prefs") showPrefs();
else if (_view === "agent") window.addEventListener("DOMContentLoaded", () => showAgent());
else if (_view === "meetings") window.addEventListener("DOMContentLoaded", () => showMeetings());  // meetings.js loads after this file
else if (_view === "clipboard") window.addEventListener("DOMContentLoaded", () => showClipboard());
