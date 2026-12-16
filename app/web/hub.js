"use strict";
// Capy Space hub: one home for every local AI feature, opened by the Copilot key.
const hub = { mode: "auto", chat: [], branches: [], temporary: false, prefs: null };
const HOTKEY_LABEL = (k) => !k ? "" : k === "copilot" ? "Copilot key" : k.split("+").map((p) => p.length === 1 ? p.toUpperCase() : p[0].toUpperCase() + p.slice(1)).join("+");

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
  const modes = MODES.filter(([id]) => id !== "settings" ||
    !window.capyRuntimePlatform || window.capyRuntimePlatform === "windows");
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

async function finishAnswer(msg, run, q, mode, image, readAloud) {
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
  if ((!window.capyRuntimePlatform || window.capyRuntimePlatform === "windows") && /\b(turn (on|off)|switch (on|off)|brightness|volume|mute|unmute|dark mode|light mode|bluetooth|wi-?fi|night light|wallpaper|notifications?|settings?|screen (is )?too|too (bright|dim|loud|quiet)|battery|power (mode|saving|saver)|performance mode|max(imum)? performance|save power|uninstall|startup apps|default (app|browser)|text (is )?too small|blur my background|background blur|eye contact|background noise|webcam|camera effects?)\b/.test(s)) return "settings";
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
  const label = { chat: "", recall: "Saved history", files: "File search", create: "Image Creator", settings: "Windows Settings",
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
  else if (["mute", "bluetooth", "wifi"].includes(r.action)) {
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
      catch { notice.textContent = "Couldn’t open Windows Settings. Try again."; }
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

// ---------------------------------------------------------------- shortcuts / preferences
async function showPrefs() {
  setNav("prefs");
  const revision = navRevision;
  const nativeMac = window.chrome?.webview?.platform === "macos";
  const appBuild = window.chrome?.webview?.appBuild;
  const versionLabel = [appBuild?.version && `Version ${appBuild.version}`, appBuild?.build && `Build ${appBuild.build}`].filter(Boolean).join(" · ");
  main.innerHTML = `<section id="preferences" class="hub" aria-labelledby="prefsTitle">
    <div class="prefs-heading">
      <h1 id="prefsTitle">Settings</h1>
      <div class="prefs-heading-actions">
      ${nativeMac ? `<div class="prefs-update"><button type="button" class="btn" id="prefUpdates">Check for Updates…</button>
      ${versionLabel ? `<span class="prefs-build" id="prefAppVersion">${esc(versionLabel)}</span>` : ""}</div>` : ""}
      <button type="button" id="prefShield">
        <span class="shield-core" aria-hidden="true">${icon("capyshield")}</span>
        <span class="shield-copy"><b>Capy Shield</b><small id="prefShieldState">Checking protection…</small></span>
        <span aria-hidden="true">›</span>
      </button>
      </div>
    </div>
    <div class="pref-searchbar">${icon("search")}<input type="search" id="prefSearch" disabled aria-label="Search settings"
      placeholder="Search settings" autocomplete="off" spellcheck="false">
      <button type="button" class="btn" id="prefClearSearch" aria-label="Clear settings search" hidden>Clear</button></div>
    <div class="settings-layout">
      <aside class="pref-directory" hidden aria-label="Settings directory">
        <nav id="prefSections" aria-label="Settings sections"></nav>
        <label class="pref-mobile-section">Section<select id="prefSectionSelect"><option value="" disabled hidden>Search results</option></select></label>
      </aside>
      <div id="prefGroups"><span class="muted" role="status">Loading preferences…</span></div>
    </div></section>`;
  if (typeof updatePrefsShield === "function") updatePrefsShield();
  $("#prefShield").onclick = showShieldSettings;
  $("#prefUpdates")?.addEventListener("click", () => window.chrome.webview.postMessage("check-for-updates"));
  let p, settings;
  try {
    settings = await api("/api/prefs/all");
    if ((settings.platform || window.capyRuntimePlatform || "windows") === "windows") {
      p = await api("/api/hub/prefs");
    }
  } catch {
    if (revision !== navRevision) return;
    $("#prefGroups").innerHTML = `<p role="status">Preferences couldn’t be loaded.</p><button class="btn" id="prefsRetry">Try again</button>`;
    $("#prefsRetry").onclick = showPrefs;
    return;
  }
  if (revision !== navRevision) return;
  if (!p) {
    const mac = nativeMac ? await api("/api/hub/prefs").catch(() => null) : null;
    if (revision !== navRevision) return;
    const check = `<div class="prefs"><div class="pref"><span>Check your global shortcut and double-tap Command.</span>
      <button type="button" class="btn" id="prefShortcutKey">Check shortcuts…</button></div></div>`;
    const shortcuts = !nativeMac ? "" : mac?.platform === "macos" ? macShortcutEditor(mac) + check
      : `<h3>Keyboard shortcuts</h3>${check}`;
    renderMorePrefs(settings, shortcuts);
    $("#prefShortcutKey")?.addEventListener("click", () => window.chrome.webview.postMessage("check-shortcuts"));
    if (mac?.platform === "macos") wireMacShortcuts(mac, revision);
    return;
  }
  const rows = [["hub_hotkey", "Open Capy Space (this window)", true], ["clicktodo_hotkey", "Click to Do", false],
    ["captions_hotkey", "Live captions", false], ["files_hotkey", "Files", false], ["clipboard_hotkey", "Clipboard picker", false], ["minibar_hotkey", "Mini ask bar (over any app)", false]];
  const shortcuts = `<h3>Keyboard shortcuts</h3>
    <p class="muted" id="shortcutHelp">Focus a box, press your shortcut, then save. Delete turns off the Clipboard shortcut.</p>
    ${(p.failed || []).length ? `<p class="pref-warning" role="status">Unavailable shortcuts: ${esc(p.failed.map(HOTKEY_LABEL).join(", "))}</p>` : ""}
    <div class="prefs">${rows.map(([k, label, copilot]) => `<div class="pref"><b>${label}</b>
      ${copilot ? `<label><input type="radio" name="hubkey" value="copilot" ${p[k] === "copilot" ? "checked" : ""}> Copilot key</label>
        <label><input type="radio" name="hubkey" value="custom" ${p[k] !== "copilot" ? "checked" : ""}> Custom:</label>` : ""}
      <input class="hkrec" ${copilot ? 'id="prefShortcutKey"' : ""} data-key="${k}" readonly aria-label="${esc(label)} shortcut" aria-describedby="shortcutHelp"
        value="${esc(p[k] === "copilot" ? "" : HOTKEY_LABEL(p[k]))}" placeholder="Press keys…"></div>`).join("")}</div>
    <div class="row"><button class="btn go" id="psave">Save shortcuts</button><span id="pmsg" class="muted" role="status"></span></div>`;
  renderMorePrefs(settings, shortcuts);
  const shortcutInputs = [...main.querySelectorAll(".hkrec[data-key]")];
  const saveShortcuts = $("#psave"), shortcutStatus = $("#pmsg");
  const copilot = main.querySelector('input[name=hubkey][value=copilot]');
  let shortcutSaving = false;
  const shortcutChanges = () => {
    const body = {};
    for (const input of shortcutInputs) {
      const key = input.dataset.key;
      const value = key === "hub_hotkey" && copilot.checked ? "copilot" : input.dataset.combo;
      if (value && value !== p[key]) body[key] = value;
    }
    return body;
  };
  const shortcutEdited = () => {
    const needsKey = !copilot.checked && p.hub_hotkey === "copilot" && !shortcutInputs[0].dataset.combo;
    const dirty = !!Object.keys(shortcutChanges()).length;
    saveShortcuts.disabled = shortcutSaving || needsKey || !dirty;
    if (!shortcutSaving) shortcutStatus.textContent = needsKey ? "Press a custom shortcut first."
      : dirty ? "Unsaved shortcut changes." : "";
  };
  main.querySelectorAll("input[name=hubkey]").forEach(radio => radio.onchange = shortcutEdited);
  for (const input of shortcutInputs) {
    const value = p[input.dataset.key];
    if (value && value !== "copilot") input.dataset.combo = value;
    if (input.dataset.key === "clipboard_hotkey") input.title = "Press a shortcut, or Delete to turn it off.";
  }
  shortcutEdited();
  shortcutInputs.forEach((inp) => {
    inp.addEventListener("keydown", (e) => {
      if (["Tab", "Escape", "Control", "Alt", "Shift", "Meta"].includes(e.key)) return;
      if (inp.dataset.key === "clipboard_hotkey" && ["Delete", "Backspace"].includes(e.key)) {
        e.preventDefault();
        inp.dataset.combo = "off"; inp.value = "Off";
        shortcutEdited(); return;
      }
      e.preventDefault();
      const key = e.key === " " ? "space" : /^(?:[a-z0-9]|F\d{1,2})$/i.test(e.key) ? e.key.toLowerCase() : null;
      if (!key || !(e.ctrlKey || e.altKey)) { $("#pmsg").textContent = "Use Ctrl or Alt plus a letter, number, F-key or Space."; return; }
      const combo = [e.ctrlKey && "ctrl", e.altKey && "alt", e.shiftKey && "shift", key].filter(Boolean).join("+");
      inp.dataset.combo = combo; inp.value = HOTKEY_LABEL(combo);
      if (inp.dataset.key === "hub_hotkey") main.querySelector('input[name=hubkey][value=custom]').checked = true;
      shortcutEdited();
    });
  });
  saveShortcuts.addEventListener("click", async () => {
    if (saveShortcuts.disabled) return;
    const body = shortcutChanges();
    shortcutStatus.textContent = "Saving shortcuts…";
    shortcutSaving = saveShortcuts.disabled = true;
    let r;
    try { r = await api("/api/hub/prefs", body); }
    catch {
      if (revision === navRevision) $("#pmsg").textContent = "Couldn’t save shortcuts. Try again.";
      return;
    } finally { shortcutSaving = false; saveShortcuts.disabled = false; }
    if (revision !== navRevision) return;
    for (const key of Object.keys(body)) p[key] = r[key] ?? body[key];
    shortcutEdited();
    const newer = !saveShortcuts.disabled;
    const bad = (r.failed || []).map(HOTKEY_LABEL);
    $("#pmsg").innerHTML = (bad.length ? `<b style="color:var(--warn)">⚠ ${esc(bad.join(", "))} ${bad.length > 1 ? "are" : "is"} already used by another app - pick a different shortcut.</b><br>` : "") +
      (newer ? "Saved. Newer shortcuts still need saving." : "Shortcuts saved.");
  });
}

// ---------------------------------------------------------------- Mac shortcut editor
// The Mac app registers its own global shortcuts from config.json. Settings records new keys, the server saves them,
// and the app registers them again at once and reports any that another app already holds.
const MAC_SHORTCUTS = [["mac_hotkey", "Open Capy Space"], ["mac_minibar_hotkey", "Ask Capy (mini bar)"],
  ["mac_clipboard_hotkey", "Clipboard picker"], ["mac_captions_hotkey", "Live captions"], ["mac_clicktodo_hotkey", "Click to Do"]];
const MAC_KEY_GLYPH = {ctrl:"⌃", option:"⌥", shift:"⇧", cmd:"⌘"};
function macShortcutLabel(combo) {
  if (!combo) return "";
  if (combo === "off") return "Off";
  const parts = combo.split("+"), key = parts.pop();
  return parts.map(part => MAC_KEY_GLYPH[part] || "").join("") +
    (key === "space" ? "Space" : /^f\d+$/.test(key) ? key.toUpperCase() : key.toUpperCase());
}
function macComboFromEvent(e) {
  const code = e.code || "";
  const key = code === "Space" ? "space" : /^Key[A-Z]$/.test(code) ? code.slice(3).toLowerCase()
    : /^Digit\d$/.test(code) ? code.slice(5) : /^F\d{1,2}$/.test(code) ? code.toLowerCase()
    : ({Minus:"-", Equal:"=", BracketLeft:"[", BracketRight:"]", Semicolon:";", Quote:"'", Comma:",", Period:".",
      Slash:"/", Backquote:"`", Backslash:"\\"})[code];
  if (!key) return null;
  const mods = [e.ctrlKey && "ctrl", e.altKey && "option", e.shiftKey && "shift", e.metaKey && "cmd"].filter(Boolean);
  if (!/^f\d+$/.test(key) && !mods.some(mod => mod !== "shift")) return null;
  return [...mods, key].join("+");
}
function macShortcutEditor(prefs) {
  return `<h3 id="macShortcutsTitle">Keyboard shortcuts</h3>
    <p class="muted" id="macShortcutHelp">Click a shortcut and press the new keys. Delete turns it off.</p>
    <div class="prefs shortcut-editor" role="group" aria-labelledby="macShortcutsTitle">
    ${MAC_SHORTCUTS.map(([key, label]) => `<div class="pref"><b id="label-${key}">${label}</b>
      <span class="shortcut-field"><input class="hkrec shortcut-recorder" data-mac-key="${key}" readonly
        aria-labelledby="label-${key}" aria-describedby="macShortcutHelp" value="${esc(macShortcutLabel(prefs[key]))}">
      <button type="button" class="btn sm shortcut-reset" data-reset="${key}" aria-label="Restore the default ${esc(label)} shortcut"
        ${prefs[key] === prefs.defaults?.[key] ? "hidden" : ""}>Default</button></span></div>`).join("")}</div>
    <div class="row"><button type="button" class="btn go" id="macShortcutSave" disabled>Save shortcuts</button>
      <span id="macShortcutStatus" class="muted" role="status"></span></div>`;
}
function wireMacShortcuts(prefs, revision) {
  const inputs = [...main.querySelectorAll("[data-mac-key]")], save = $("#macShortcutSave"), status = $("#macShortcutStatus");
  const draft = Object.fromEntries(MAC_SHORTCUTS.map(([key]) => [key, prefs[key]]));
  let saving = false;
  const label = key => MAC_SHORTCUTS.find(([k]) => k === key)[1];
  const changes = () => Object.fromEntries(Object.entries(draft).filter(([key, value]) => value !== prefs[key]));
  const refresh = () => {
    const used = Object.entries(draft).filter(([, value]) => value !== "off");
    const clash = used.find(([key, value]) => used.some(([other, v]) => other !== key && v === value));
    for (const input of inputs) {
      const key = input.dataset.macKey;
      input.value = macShortcutLabel(draft[key]);
      input.setAttribute("aria-invalid", String(!!clash && draft[key] === clash[1]));
      main.querySelector(`[data-reset="${key}"]`).hidden = draft[key] === prefs.defaults?.[key];
    }
    const dirty = Object.keys(changes()).length > 0;
    save.disabled = saving || !dirty || !!clash;
    if (!saving) status.textContent = clash ? `${label(clash[0])} uses the same keys as another shortcut.`
      : dirty ? "Unsaved shortcut changes." : "";
  };
  for (const input of inputs) {
    const key = input.dataset.macKey;
    input.addEventListener("keydown", e => {
      if (["Tab", "Escape"].includes(e.key) || ["Control", "Alt", "Shift", "Meta"].includes(e.key)) return;
      e.preventDefault();
      if (["Delete", "Backspace"].includes(e.key) && !e.metaKey && !e.ctrlKey && !e.altKey) {
        if (key === "mac_hotkey") { status.textContent = "Capy always needs a shortcut to open it."; return; }
        draft[key] = "off"; refresh(); return;
      }
      const combo = macComboFromEvent(e);
      if (!combo) { status.textContent = "Use ⌘, ⌃ or ⌥ with a letter, number, F-key or Space."; return; }
      draft[key] = combo; refresh();
    });
  }
  for (const reset of main.querySelectorAll("[data-reset]")) {
    reset.onclick = () => {
      draft[reset.dataset.reset] = prefs.defaults[reset.dataset.reset];
      refresh();
      main.querySelector(`[data-mac-key="${reset.dataset.reset}"]`).focus();
    };
  }
  const applied = failed => new Promise(resolve => {
    const bridge = window.chrome?.webview;
    if (!bridge?.addEventListener) return resolve(failed);
    const done = value => { clearTimeout(timer); bridge.removeEventListener("message", listen); resolve(value); };
    const listen = e => { if (e.data?.type === "shortcuts-applied") done(Array.isArray(e.data.failed) ? e.data.failed : []); };
    const timer = setTimeout(() => done(failed), 4000);
    bridge.addEventListener("message", listen);
    bridge.postMessage("reload-shortcuts");
  });
  save.addEventListener("click", async () => {
    if (save.disabled) return;
    const body = changes();
    saving = save.disabled = true;
    status.textContent = "Saving shortcuts…";
    let result;
    try { result = await api("/api/hub/prefs", body); }
    catch { result = {error: "Couldn’t save shortcuts. Try again."}; }
    if (revision !== navRevision) return;
    if (result.error) {
      saving = false; refresh(); status.textContent = result.error; return;
    }
    for (const [key] of MAC_SHORTCUTS) if (key in result) prefs[key] = result[key];
    const failed = await applied([]);
    if (revision !== navRevision) return;
    saving = false;
    refresh();
    status.textContent = failed.length
      ? `Another app already uses the keys for ${failed.map(key => MAC_SHORTCUTS.find(([k]) => k === key)?.[1] || key).join(" and ")}. Pick different keys.`
      : "Shortcuts saved.";
  });
  refresh();
}

function wirePreferenceNavigation(box) {
  const workspace = box.closest("#preferences");
  const search = workspace.querySelector("#prefSearch");
  const nav = workspace.querySelector("#prefSections");
  const picker = workspace.querySelector("#prefSectionSelect");
  const results = box.querySelector("#prefResults");
  const count = results.querySelector("[role=status]");
  const list = results.querySelector(".pref-matches");
  const groups = [...box.querySelectorAll(".pref-group")];
  const entries = [];
  const aliases = {
    interval_seconds:"screen capture frequency", retention_days:"history retention duration",
    exclude_processes:"excluded apps applications", exclude_sites:"excluded websites domains",
    exclude_title_keywords:"excluded windows titles", theme:"light mode dark mode color scheme",
    dnd:"mute pause notifications", web_units:"celsius fahrenheit", files_roots:"indexed folders directories"
  };
  let active = groups[0];
  let matches = [];
  const normalize = value => value.toLowerCase().replace(/[_-]/g, " ").replace(/\s+/g, " ").trim();

  function index(title, target, group, details = "") {
    const section = group?.querySelector("h2").textContent.trim() || "Settings";
    const sub = target.closest(".pref-sub")?.querySelector("summary").textContent.trim();
    const path = sub && sub !== title ? section + " › " + sub : section;
    entries.push({title, target, group, path, words:normalize([title, path, details].join(" "))});
  }

  for (const group of groups) {
    const heading = group.querySelector("h2");
    const title = heading.textContent.trim();
    const button = document.createElement("button");
    button.type = "button";
    button.dataset.section = group.id;
    button.setAttribute("aria-controls", group.id);
    button.innerHTML = icon(group.dataset.icon) + "<span>" + esc(title) + "</span>";
    nav.append(button);
    picker.add(new Option(title, group.id));
    index(title, heading, group);
    for (const summary of group.querySelectorAll(".pref-sub > summary")) {
      const terms = summary.parentElement.id === "prefs-devicechecks" ? "test microphone audio input speech verify authentication" : "";
      index(summary.textContent.trim(), summary, group, terms);
    }
    for (const row of group.querySelectorAll(".pref")) {
      const control = row.querySelector("[data-pk], [data-key], #helloDuration, #webclear, #pdelc");
      const label = row.querySelector("b");
      if (!control || !label) continue;
      const title = [...label.childNodes].filter(n => n.nodeType === Node.TEXT_NODE)
        .map(n => n.textContent).join(" ").trim();
      // Index static UI copy only. Textarea contents, option values and loaded records can be private.
      const help = row.querySelector(".pref-copy > .muted, :scope > .muted")?.textContent || "";
      const key = control.dataset.pk || control.dataset.key || "";
      index(title, control, group, key + " " + help + " " + (aliases[key] || "") + (control.dataset.key ? " keyboard shortcut hotkey" : ""));
    }
  }
  index("Capy Shield", workspace.querySelector("#prefShield"), null, "protection privacy");
  const setVisibleGroup = () => {
    for (const group of groups) group.hidden = !results.hidden || group !== active;
    for (const button of nav.querySelectorAll("button")) {
      if (results.hidden && button.dataset.section === active.id) button.setAttribute("aria-current", "page");
      else button.removeAttribute("aria-current");
    }
    picker.value = results.hidden ? active.id : "";
  };

  function reveal(target) {
    search.value = "";
    results.hidden = true;
    workspace.querySelector("#prefClearSearch").hidden = true;
    active = target.closest(".pref-group") || active;
    setVisibleGroup();
    for (let parent = target.closest("details"); parent; parent = parent.parentElement.closest("details")) {
      parent.open = true;
    }
    target.focus({preventScroll:true});
    target.scrollIntoView({block:"nearest"});
  }
  function select(id) {
    const group = groups.find(item => item.id === id);
    if (group) reveal(group.querySelector("h2"));
  }

  function find() {
    const words = normalize(search.value).split(" ").filter(Boolean);
    results.hidden = !words.length;
    workspace.querySelector("#prefClearSearch").hidden = !search.value;
    setVisibleGroup();
    if (!words.length) return;
    matches = entries.filter(entry => words.every(word => entry.words.includes(word)));
    const rank = entry => words.filter(word => normalize(entry.title).includes(word)).length;
    matches.sort((a,b) => rank(b) - rank(a));
    count.textContent = matches.length === 1 ? "1 match" : matches.length + " matches";
    list.replaceChildren();
    for (const [i, match] of matches.entries()) {
      const button = document.createElement("button");
      button.type = "button";
      button.dataset.match = i;
      button.innerHTML = "<span>" + esc(match.title) + "</span><small>" + esc(match.path) + "</small>";
      list.append(button);
    }
    results.querySelector(".pref-empty").hidden = !!matches.length;
  }
  nav.onclick = event => { const button = event.target.closest("[data-section]"); if (button) select(button.dataset.section); };
  picker.onchange = () => select(picker.value);
  search.oninput = find;
  workspace.querySelector("#prefClearSearch").onclick = () => { search.value = ""; find(); search.focus(); };
  search.onkeydown = event => {
    if (event.isComposing || results.hidden) return;
    if (event.key === "ArrowDown" && list.firstElementChild) {
      event.preventDefault(); list.firstElementChild.focus();
    } else if (event.key === "Enter" && matches[0]) {
      event.preventDefault(); reveal(matches[0].target);
    } else if (event.key === "Escape") {
      event.preventDefault(); event.stopPropagation(); search.value = ""; find();
    }
  };
  list.onclick = event => {
    const button = event.target.closest("[data-match]");
    if (button) reveal(matches[Number(button.dataset.match)].target);
  };
  // Existing links may name a category, disclosure or individual preference.
  const params = new URLSearchParams(location.search);
  const directDeviceCheck = params.get("view") === "prefs" && params.get("section") === "device-checks";
  const target = document.getElementById(directDeviceCheck ? "prefs-devicechecks" : location.hash.slice(1));
  if (target && box.contains(target) && target.closest(".pref-group")) {
    reveal(target.matches("details") ? target.querySelector("summary") :
      target.matches(".pref-group") ? target.querySelector("h2") : target);
  } else setVisibleGroup();
  workspace.querySelector(".pref-directory").hidden = false;
  search.disabled = false;
  return reveal;
}


// ---------------------------------------------------------------- preferences, privacy, health
function renderMorePrefs(p, shortcuts) {
  const lines = (a) => esc((a || []).join("\n"));
  const tog = (k, label, desc) => `<label class="pref pref-switch"><span class="pref-copy"><b id="label-${k}">${label}</b><span id="help-${k}" class="muted">${desc}</span></span>
    <input type="checkbox" id="pref-${k}" data-pk="${k}" aria-labelledby="label-${k}" aria-describedby="help-${k}" ${p[k] ? "checked" : ""}></label>`;
  const box = $("#prefGroups");
  const mac = p.platform === "macos" || p.auth_method === "Touch ID";
  const windows = p.platform ? p.platform === "windows" : !mac;
  box.innerHTML = `
    <section class="pref-group" id="prefs-privacy" data-icon="lock" aria-labelledby="prefs-privacy-title" hidden><h2 id="prefs-privacy-title" tabindex="-1"><span class="section-glyph" aria-hidden="true">${icon("lock")}</span>Privacy &amp; recording</h2>
    <div class="pref-body">
    <h3>Device lock</h3><div class="prefs">
      ${tog("lock_with_hello", mac ? "Lock with Touch ID or Mac password" : "Lock with Windows Hello",
        mac ? "Authenticate once to view protected history and files. Capy pauses access while your Mac is locked."
          : "Ask for your face, fingerprint or PIN before showing screen history, meeting notes or answers from your files")}
      <div class="pref"><label for="helloDuration"><b>Stay unlocked</b></label>
        <select id="helloDuration" class="hkrec">
          <option value="session" ${p.lock_minutes > 0 ? "" : "selected"}>${mac ? "Until Capy quits or you sign out" : "Until Windows locks or restarts"}</option>
          <option value="timed" ${p.lock_minutes > 0 ? "selected" : ""}>For a set time</option>
        </select>
        <label id="helloTimed" ${p.lock_minutes > 0 ? "" : "hidden"}><input type="number" id="helloMinutes" min="1" max="240"
          value="${p.lock_minutes > 0 ? p.lock_minutes : 15}" aria-label="Unlock duration in minutes" class="hkrec" style="width:80px"> minutes</label></div>
    </div>
    <h3>Screen history</h3><div class="prefs">
      <div class="pref"><label for="pref-retention_days"><b>Keep screen history for</b></label><span class="pref-measure"><input type="number" id="pref-retention_days" data-pk="retention_days" min="1" max="3650" value="${p.retention_days}" class="hkrec" style="width:80px"> days</span></div>
      ${tog("exclude_private", "Skip private browsing", mac ? "Skip private windows and browser windows whose privacy mode Capy can’t verify." : "Skip InPrivate, Incognito, and private browsing windows.")}
      ${tog("redact_secrets", "Blank out secrets", "Cover card numbers, IBANs, ID numbers, API keys and passwords in snapshots before they're saved")}
    </div>
    <div class="prefs">
      ${tog("screen_aware", "Allow window context", "Include a verified window in a local answer. Recording exclusions apply.")}
    </div>
    <details class="pref-sub" id="prefs-capture-advanced"><summary>Advanced capture</summary>
    <div class="prefs">
      <div class="pref app-rules-pref"><div class="pref-copy"><b id="app-rules-title">Per-app rules</b><span class="muted">Check some apps more or less often, or keep their history for a different time.</span></div>
        <textarea id="pref-app-history" data-pk="app_history_rules" data-list="1" hidden aria-hidden="true" tabindex="-1">${lines(p.app_history_rules)}</textarea>
        <div class="app-rules" role="group" aria-labelledby="app-rules-title"><div class="app-rules-list"></div>
          <datalist id="app-rules-apps"></datalist>
          <button type="button" class="btn sm app-rule-add">Add app</button></div></div>
      <div class="pref"><label for="pref-interval_seconds"><b>Check the screen every</b></label><span class="pref-measure"><input type="number" id="pref-interval_seconds" data-pk="interval_seconds" min="1" max="60" value="${p.interval_seconds}" class="hkrec" style="width:80px"> seconds</span></div>
      <div class="pref"><label for="pref-idle_pause_seconds"><b>Pause after no activity for</b></label><span class="pref-measure"><input type="number" id="pref-idle_pause_seconds" data-pk="idle_pause_seconds" min="30" max="7200" value="${p.idle_pause_seconds}" class="hkrec" style="width:90px"> seconds</span></div>
    </div>
    </details>
    <details class="pref-sub" id="prefs-exclusions"><summary>Recording exclusions</summary>
    <div class="prefs"><div class="pref" style="align-items:flex-start"><label for="pref-exclude_processes"><b>Never record these apps<br><span class="muted" style="font-weight:400">One app name per line</span></b></label>
        <textarea id="pref-exclude_processes" data-pk="exclude_processes" data-list="1" rows="5" class="hkrec" style="width:340px">${lines(p.exclude_processes)}</textarea></div>
      <div class="pref" style="align-items:flex-start"><label for="pref-exclude_title_keywords"><b>Never record windows whose title contains<br><span class="muted" style="font-weight:400">one per line, e.g. your bank's name</span></b></label>
        <textarea id="pref-exclude_title_keywords" data-pk="exclude_title_keywords" data-list="1" rows="5" class="hkrec" style="width:340px">${lines(p.exclude_title_keywords)}</textarea></div>
      <div class="pref" style="align-items:flex-start"><label for="pref-exclude_sites"><b>Never record these websites<br><span class="muted" style="font-weight:400">one per line, e.g. mybank.com (includes its subdomains)</span></b></label>
        <textarea id="pref-exclude_sites" data-pk="exclude_sites" data-list="1" rows="4" class="hkrec" style="width:340px" placeholder="mybank.com&#10;mail.google.com">${lines(p.exclude_sites)}</textarea></div></div>
    </details>
    <details class="pref-sub" id="prefs-backup"><summary>Backup &amp; restore</summary>
    <div class="prefs" id="bkbox"></div>
    </details>
    <details class="pref-sub" id="prefs-delete"><summary>Delete history</summary>
    <div class="prefs"><div class="pref"><b>Delete all screen history</b>
      <span class="muted" style="flex:1">Removes every snapshot and its text. Your files, creations and settings stay.</span>
      <input class="hkrec" id="pdelc" aria-label="Type DELETE to confirm" placeholder="type DELETE" style="width:130px"><button class="btn danger" id="pdel">Delete all</button></div></div>
    </details>
    </div></section>
    <section class="pref-group" id="prefs-appearance" data-icon="screen" aria-labelledby="prefs-appearance-title" hidden><h2 id="prefs-appearance-title" tabindex="-1"><span class="section-glyph" aria-hidden="true">${icon("screen")}</span>Appearance &amp; shortcuts</h2>
    <div class="pref-body">
    <div class="prefs">
      <div class="pref"><div class="pref-copy"><label for="pref-theme"><b>Theme</b></label><span class="muted" style="flex:1">Automatic follows your system appearance</span></div>
        <select id="pref-theme" data-pk="theme" class="hkrec" style="width:200px">${[["auto", "Automatic"], ["dark", "Dark"], ["light", "Light"]].map(([v, l]) => `<option value="${v}" ${(p.theme || "auto") === v ? "selected" : ""}>${l}</option>`).join("")}</select></div>
      <div class="pref"><div class="pref-copy"><label for="pref-hub_style"><b>Window mode</b></label><span class="muted" style="flex:1">${windows ? "Hold your Capy shortcut to switch Active Overlay on or off." : (p.hub_styles || []).includes("active") ? "Full-screen glass, a resizable window, or Active Overlay, a small Capy that follows your pointer and answers about the window under it." : "Choose a full-screen overlay or a resizable window."}</span></div>
        <select id="pref-hub_style" data-pk="hub_style" data-applied="${esc(p.hub_style || "overlay")}" class="hkrec" style="width:200px">${[["overlay", "Full-screen glass"], ["active", "Active Overlay"], ["window", "Window"]].filter(([v]) => !p.hub_styles || p.hub_styles.includes(v)).map(([v, l]) => `<option value="${v}" ${(p.hub_style || "overlay") === v ? "selected" : ""}>${l}</option>`).join("")}</select></div>
    </div>
    ${shortcuts}
    </div></section>
    <section class="pref-group" id="prefs-answers" data-icon="brain" aria-labelledby="prefs-answers-title" hidden><h2 id="prefs-answers-title" tabindex="-1"><span class="section-glyph" aria-hidden="true">${icon("brain")}</span>Answers &amp; memory</h2>
    <div class="pref-body">
    <details class="pref-sub" id="prefs-web"><summary>Web answers</summary>
    <div class="prefs">
      ${tog("web_auto", "Go online for live questions", "When Shield permits, Capy sends your question or lookup terms to a web service.")}
      <div class="pref"><div class="pref-copy"><label for="pref-web_home_city"><b>Home city</b></label><span class="muted" style="flex:1">For weather when you don't name a place</span></div>
        <input id="pref-web_home_city" data-pk="web_home_city" class="hkrec" style="width:220px" placeholder="e.g. Chicago, IL" value="${esc(p.web_home_city || "")}"></div>
      <div class="pref"><div class="pref-copy"><label for="pref-web_units"><b>Units</b></label><span class="muted" style="flex:1">Weather temperature and wind</span></div>
        <select id="pref-web_units" data-pk="web_units" class="hkrec" style="width:200px">${[["us", "°F, mph"], ["metric", "°C, km/h"]].map(([v, l]) => `<option value="${v}" ${(p.web_units || "us") === v ? "selected" : ""}>${l}</option>`).join("")}</select></div>
      <div class="pref" style="align-items:flex-start"><label for="pref-web_teams"><b>Teams you follow<br><span class="muted" style="font-weight:400">one per line, e.g. Lakers; kept fresh so answers are instant</span></b></label>
        <textarea id="pref-web_teams" data-pk="web_teams" data-list="1" rows="3" class="hkrec" style="width:340px">${lines(p.web_teams)}</textarea></div>
      <div class="pref" style="align-items:flex-start"><label for="pref-web_topics"><b>News topics you follow<br><span class="muted" style="font-weight:400">one per line, e.g. NASA, AI chips</span></b></label>
        <textarea id="pref-web_topics" data-pk="web_topics" data-list="1" rows="3" class="hkrec" style="width:340px">${lines(p.web_topics)}</textarea></div>
      <div class="pref"><div class="pref-copy"><label for="pref-web_brave_key"><b>Brave Search API key</b></label><span class="muted" style="flex:1">Optional key for general web searches.</span></div>
        <input id="pref-web_brave_key" data-pk="web_brave_key" type="password" class="hkrec" style="width:220px" autocomplete="off" value="${esc(p.web_brave_key || "")}"></div>
      <div class="pref"><div class="pref-copy"><b>Web cache</b><span class="muted" style="flex:1">Cached pages and places used by web answers.</span></div>
        <button class="btn" type="button" id="webclear">Clear web cache</button><span role="status" id="webclearStatus"></span></div>
    </div>
    </details>
    <details class="pref-sub" id="prefs-memory"><summary>Capy’s memory</summary>
    <div class="prefs">
      ${tog("capy_memory", "Remember what I tell Capy", "Say “remember that…” or “forget…”. Saved memories are encrypted on this device.")}
      ${tog("capy_learn", "Let Capy note things from our chats", "Capy can save personal details you mention. Each note appears with Undo. Health, money and passwords are excluded.")}
      <div class="pref" style="display:block" id="membox"><span class="spinner"></span></div>
    </div>
    </details>
    <details class="pref-sub" id="prefs-briefings"><summary>Briefings &amp; notifications</summary>
    <div class="prefs">
      ${tog("briefing_auto", "Brief me the first time I open Capy each morning", "Weather, your teams, headlines on your topics, what you worked on yesterday and your reminders. Or just say “good morning” anytime")}
      <div class="pref"><div class="pref-copy"><label for="pref-briefing_time"><b>Briefing ready at</b></label><span class="muted" style="flex:1">A gentle toast at this time when you’re at your device. Leave blank to turn it off.</span></div>
        <input id="pref-briefing_time" data-pk="briefing_time" class="hkrec" style="width:120px" placeholder="07:30" value="${esc(p.briefing_time ?? "07:30")}"></div>
      ${mac ? tog("activity_images", "Image ready notifications", "Show a private macOS notification when an image job finishes.")
          + tog("activity_quiet_hours", "Quiet hours", "Mute image and followed-game notifications between 10 p.m. and 7 a.m. local time.")
        : tog("nudges", "Nudges", "A toast when your team's game is about to start or ends, and when rain is coming at home. Quiet during Do not disturb, presentations and full screen")}
    </div>
    <div class="prefs">
      ${tog("dnd", "Do not disturb", "Mute Capy Space notifications.")}
    </div>
    </details>
    </div></section>
    <section class="pref-group" id="prefs-voice" data-icon="mic" aria-labelledby="prefs-voice-title" hidden><h2 id="prefs-voice-title" tabindex="-1"><span class="section-glyph" aria-hidden="true">${icon("mic")}</span>Voice &amp; meetings</h2>
    <div class="pref-body">
    <h3>Voice</h3><div class="prefs">
      ${p.voice_pack_available !== false ? `<div class="pref"><div class="pref-copy"><label for="pref-voice_name"><b>Spoken answers voice</b></label><span class="muted" style="flex:1">On-device voice for spoken answers</span></div>
        <select id="pref-voice_name" data-pk="voice_name" class="hkrec" style="width:220px">${[["af_heart", "Heart (US, warm)"], ["af_bella", "Bella (US)"], ["af_nicole", "Nicole (US, soft)"], ["am_michael", "Michael (US)"], ["am_fenrir", "Fenrir (US, deep)"], ["bf_emma", "Emma (UK)"], ["bm_george", "George (UK)"]].map(([v, l]) => `<option value="${v}" ${(p.voice_name || "af_heart") === v ? "selected" : ""}>${l}</option>`).join("")}</select>
        <button class="btn" type="button" id="vtest">Test voice</button><span role="status" id="vtestStatus"></span></div>` : ""}
      ${tog("wake_word", "“Hey Capy” wake word", mac ? "Uses the Mac’s on-device speech recognizer while listening."
        : "Say “Hey Capy” (or “Hey Recall”) to start a voice conversation using the offline recognizer. Off in energy saver.")}
    </div>
    <h3>Meeting notes</h3><div class="prefs">
      ${windows || mac ? `
      <div class="pref"><div class="pref-copy"><label for="pref-meetings_detect"><b>When a call starts</b></label><span class="muted" style="flex:1">${mac ? "Zoom, Teams, FaceTime, Meet in a browser, Slack…" : "Teams, Zoom, Meet in a browser, Slack, Discord…"} start using the microphone</span></div>
        <select id="pref-meetings_detect" data-pk="meetings_detect" class="hkrec" style="width:250px">
          ${[["ask", "Ask: “Take meeting notes?”"], ["auto", "Start notes automatically"], ["off", "Do nothing"]].map(([v, l]) => `<option value="${v}" ${p.meetings_detect === v ? "selected" : ""}>${l}</option>`).join("")}
        </select></div>
      ${tog("meetings_detect_browsers", "Also ask for browser calls", `Google Meet, web Teams… in ${mac ? "Safari, Chrome or Firefox" : "Edge, Chrome or Firefox"}. Off by default because browsers also use the microphone for dictation`)}
      ${tog("meetings_autostop", "Stop when the call ends", "Notes started for a call stop by themselves once the app lets go of the microphone (manual recordings never stop by themselves)")}
      <div class="pref" style="align-items:flex-start"><label for="pref-meetings_detect_ignore"><b>Never ask for these apps<br><span class="muted" style="font-weight:400">one per line, e.g. Chrome, Discord</span></b></label>
        <textarea id="pref-meetings_detect_ignore" data-pk="meetings_detect_ignore" data-list="1" rows="3" class="hkrec" style="width:340px">${lines(p.meetings_detect_ignore)}</textarea></div>`
      : '<div class="pref">Start recording from Meeting notes. Choose the microphone, system audio, or both.</div>'}
    </div>
    </div></section>
    <section class="pref-group" id="prefs-features" data-icon="capyplugins" aria-labelledby="prefs-features-title" hidden><h2 id="prefs-features-title" tabindex="-1"><span class="section-glyph" aria-hidden="true">${icon("capyplugins")}</span>Features &amp; power</h2>
    <div class="pref-body">
    <div class="prefs">
      ${windows ? tog("clicktodo", "Click to Do", "Hotkey overlay to act on anything on screen") : ""}
      ${tog("livecaptions", "Live captions", "Caption and translate audio")}
      ${tog("fileindex", "File search indexing", "Index documents and images in your folders")}
      ${tog("clipboard_history", "Clipboard history", "Save copied text on this device. Capy skips excluded apps, private windows, and recognized secrets.")}
      ${tog("clipboard_auto_paste", "Paste when selecting in the Clipboard picker", "Paste into the app you opened the picker from. When off, Enter copies and Alt+Enter pastes.")}
      ${windows || mac ? tog("clipboard_images", "Save copied images", "Save copied images in Clipboard history. Images may contain private details.") : ""}
      ${windows ? tog("clipboard_media", "Save formatting and file lists", "Keep supported text formatting and the paths of copied files in Clipboard history.")
        : mac ? tog("clipboard_media", "Save text formatting", "Keep supported formatting for copied text in Clipboard history.") : ""}
      <div class="pref" style="align-items:flex-start"><label for="pref-files_roots"><b>Folders to index<br><span class="muted" style="font-weight:400">${mac ? "One full folder path per line. An empty list indexes no folders." : "One per line. Leave empty to use the default folders."}</span></b></label>
        <textarea id="pref-files_roots" data-pk="files_roots" data-list="1" rows="4" class="hkrec" style="width:340px" placeholder="${esc((p.files_roots_effective || []).join("\n"))}">${lines(p.files_roots)}</textarea></div>
    </div>
    <h3>Battery</h3><div class="prefs">
      ${tog("power_save", "Save battery", "On battery: file indexing and image descriptions wait for the charger, screen history checks half as often, and the search index catches up in small batches")}
      ${tog("power_pause_history_on_saver", "Pause screen history in energy saver", "Pause snapshots in Energy Saver or when the battery is low.")}
      <div class="pref"><label for="pref-power_low_percent"><b>Treat the battery as low at</b></label><span class="pref-measure"><input type="number" id="pref-power_low_percent" data-pk="power_low_percent" min="5" max="60" value="${p.power_low_percent ?? 20}" class="hkrec" style="width:80px"> %</span></div>
    </div>
    ${windows ? `<details class="pref-sub" id="prefs-power"><summary>Windows power modes</summary>
    <div class="prefs" id="pwrbox"><div class="pref"><span class="spinner"></span></div></div>
    </details>` : ""}
    </div></section>
    <section class="pref-group" id="prefs-advanced" data-icon="settings" aria-labelledby="prefs-advanced-title" hidden><h2 id="prefs-advanced-title" tabindex="-1"><span class="section-glyph" aria-hidden="true">${icon("settings")}</span>Advanced &amp; diagnostics</h2>
    <div class="pref-body">
    <details class="pref-sub" id="prefs-devicechecks"><summary>Device checks</summary>
      <div id="deviceChecks"><p class="muted">Device checks are unavailable.</p></div></details>
    <details class="pref-sub" id="prefs-health"><summary>Health</summary>
    <div class="prefs" id="prefsHealth"></div>
    </details>
    <details class="pref-sub" id="prefs-selfcheck"><summary>Self-check</summary>
    <div class="prefs" id="scbox"></div>
    </details>
    <details class="pref-sub"><summary>Local model tuning</summary><div class="prefs">
      <div class="pref"><label for="pref-llm_context_tokens"><b>Conversation context</b></label>
        <span class="pref-measure"><input id="pref-llm_context_tokens" data-pk="llm_context_tokens" type="number" min="4096" max="32768" value="${p.llm_context_tokens ?? 8192}" class="hkrec"> tokens</span></div>
      <div class="pref"><label for="pref-llm_threads"><b>CPU threads</b></label>
        <input id="pref-llm_threads" data-pk="llm_threads" type="number" min="0" max="128" value="${p.llm_threads ?? 0}" class="hkrec"></div>
      <p class="muted">Use 0 for automatic CPU threads. Changes take effect after the Capy service restarts.</p>
    </div></details>
    <details class="pref-sub" id="prefs-sim"><summary>Self-improvement (SIM)</summary>
    <div class="prefs">
      ${tog("sim_auto", "Improve answers by itself", "While plugged in and idle, Capy tests changes that could improve its answers.")}
      ${p.review_model_available !== false ? `<div class="pref"><label for="pref-sim_proposer"><b>Review method</b></label>
        <select id="pref-sim_proposer" data-pk="sim_proposer" class="hkrec" style="width:230px">${[["hybrid", "Draft and review"], ["gemma", "Chat model"], ["inkling", "Review model"]].map(([v, l]) => `<option value="${v}" ${(p.sim_proposer || "hybrid") === v ? "selected" : ""}>${l}</option>`).join("")}</select></div>` : ""}
      <div class="pref"><div class="pref-copy"><label for="pref-sim_mode"><b>Keeping fixes</b></label><span class="muted" style="flex:1">Automatic applies fixes that pass quality and privacy checks. Suggest only waits for your approval.</span></div>
        <select id="pref-sim_mode" data-pk="sim_mode" class="hkrec" style="width:230px">${[["auto", "Automatic"], ["suggest", "Suggest only (I approve)"]].map(([v, l]) => `<option value="${v}" ${(p.sim_mode || "suggest") === v ? "selected" : ""}>${l}</option>`).join("")}</select></div>
      <div class="pref" style="display:block" id="simbox"><span class="spinner"></span></div>
    </div>
    </details>
    </div></section>
    <section id="prefResults" aria-labelledby="prefResultTitle" hidden>
      <div class="pref-results-heading"><h2 id="prefResultTitle">Search results</h2><span role="status"></span></div>
      <div class="pref-matches"></div><p class="pref-empty" hidden>Try a different setting name.</p>
    </section>
    <div class="pref-actions" hidden><span id="pmsg2" role="status"></span>
      <button type="button" class="btn" id="prefDiscard">Discard edits</button>
      <button type="button" class="btn go" id="psave2">Apply preferences</button></div>`;
  const devicePanel = box.querySelector("#prefs-devicechecks");
  function mountDeviceChecks() {
    if (!devicePanel.open || !devicePanel.isConnected || !window.mountDeviceChecks) return;
    const host = devicePanel.querySelector("#deviceChecks");
    window.mountDeviceChecks(host, mac);
    if (document.activeElement === devicePanel.querySelector("summary")) {
      const heading = host.querySelector("h2, h3, h4");
      const start = [...host.querySelectorAll("button:enabled")].find(button => /^start\b/i.test(button.textContent.trim()));
      if (heading && !heading.hasAttribute("tabindex")) heading.tabIndex = -1;
      const target = heading || start;
      if (target) {
        target.focus({preventScroll:true});
        target.scrollIntoView({block:"nearest"});
      }
    }
    devicePanel.removeEventListener("toggle", mountDeviceChecks);
    window.removeEventListener("DOMContentLoaded", mountDeviceChecks);
  }
  devicePanel.addEventListener("toggle", mountDeviceChecks);
  if (document.readyState !== "complete") window.addEventListener("DOMContentLoaded", mountDeviceChecks, {once:true});
  const loaders = [
    ["prefs-backup", "bkbox", renderBackup], ["prefs-memory", "membox", renderMemory],
    ["prefs-power", "pwrbox", renderPower], ["prefs-health", "prefsHealth", renderPrefsHealth],
    ["prefs-selfcheck", "scbox", renderSelfcheck], ["prefs-sim", "simbox", renderSim]
  ];
  for (const [id, contentId, render] of loaders) {
    const panel = box.querySelector("#" + id);
    if (!panel) continue; // Some sections, such as Windows power modes, are platform-specific.
    let loaded = false;
    panel.addEventListener("toggle", async () => {
      if (!panel.open || !panel.isConnected || loaded) return;
      loaded = true;
      try { await render(); }
      catch {
        loaded = false;
        const content = panel.querySelector("#" + contentId);
        content.textContent = "Couldn’t load this section. Close and reopen it to retry.";
      }
    });
  }
  const revealPreference = wirePreferenceNavigation(box);
  const clearCache = box.querySelector("#webclear");
  clearCache.onclick = async () => {
    const status = box.querySelector("#webclearStatus");
    clearCache.disabled = true;
    status.textContent = "Clearing…";
    try { await api("/api/web/clear", {}); status.textContent = "Cache cleared."; }
    catch { status.textContent = "Couldn’t clear the cache. Try again."; }
    finally { clearCache.disabled = false; }
  };
  const testVoice = box.querySelector("#vtest");
  testVoice?.addEventListener("click", async () => {
    const status = box.querySelector("#vtestStatus");
    const voice = box.querySelector("#pref-voice_name").value;
    testVoice.disabled = true;
    status.textContent = "Preparing sample…";
    let url;
    try {
      const response = await fetch("/api/tts", {method:"POST", headers:{"Content-Type":"application/json", "X-MyRecall":"1"},
        body:JSON.stringify({text:"Hi! This is how I sound.", voice})});
      if (!response.ok) throw Error();
      const sample = await response.blob();
      if (!testVoice.checkVisibility()) return;
      url = URL.createObjectURL(sample);
      const audio = new Audio(url);
      audio.onended = audio.onerror = () => URL.revokeObjectURL(url);
      await audio.play();
      status.textContent = "";
    } catch {
      if (url) URL.revokeObjectURL(url);
      status.textContent = "Couldn’t play the sample. Try again.";
    } finally { testVoice.disabled = false; if (!testVoice.checkVisibility()) status.textContent = ""; }
  });
  wireAppRules(box, p);
  const actions = box.querySelector(".pref-actions");
  const message = box.querySelector("#pmsg2");
  const discard = box.querySelector("#prefDiscard");
  let saving = false;
  const helloDuration = $("#helloDuration"), minutes = $("#helloMinutes");
  helloDuration.addEventListener("change", () => { $("#helloTimed").hidden = helloDuration.value !== "timed"; });
  const save = box.querySelector("#psave2");
  const inputs = [...box.querySelectorAll("[data-pk]")];
  const values = () => Object.fromEntries([
    ["lock_minutes", helloDuration.value === "timed" ? (minutes.value === "" ? null : Number(minutes.value)) : 0],
    ...inputs.map(el => [el.dataset.pk, el.type === "checkbox" ? el.checked
      : el.dataset.list ? el.value.split("\n").map(s => s.trim()).filter(Boolean)
      : el.type === "number" ? Number(el.value) : el.value])
  ]);
  const applied = values();
  const changes = () => Object.fromEntries(Object.entries(values()).filter(([k, v]) =>
    JSON.stringify(v) !== JSON.stringify(applied[k])));
  for (const el of inputs) if (el.type === "number") el.required = true;
  function updateActions(feedback = "", state = "") {
    const edited = changes();
    const total = Object.keys(edited).length;
    actions.hidden = !saving && !total && !feedback;
    actions.dataset.state = saving ? "saving" : state || (total ? "dirty" : "clean");
    save.disabled = saving || !total;
    discard.hidden = !total;
    discard.disabled = saving;
    message.textContent = saving ? "Saving…" : feedback || (total ? `${total} unsaved ${total === 1 ? "change" : "changes"}` : "");
    for (const el of [...inputs, helloDuration]) {
      el.closest(".pref")?.classList.toggle("pref-edited", Object.hasOwn(edited, el.dataset.pk || "lock_minutes"));
    }
  }
  function markEdited(event) {
    if (event.target.matches("[data-pk], #helloDuration, #helloMinutes")) updateActions();
  }
  box.addEventListener("input", markEdited);
  box.addEventListener("change", markEdited);
  discard.onclick = () => {
    if (saving) return;
    for (const el of inputs) {
      const value = applied[el.dataset.pk];
      if (el.type === "checkbox") el.checked = value;
      else el.value = el.dataset.list ? value.join("\n") : value;
    }
    box.dispatchEvent(new Event("prefs-reset"));
    helloDuration.value = applied.lock_minutes > 0 ? "timed" : "session";
    minutes.value = applied.lock_minutes || minutes.defaultValue;
    minutes.required = helloDuration.value === "timed";
    $("#helloTimed").hidden = !minutes.required;
    box.closest("#preferences").querySelector("#prefSearch").focus();
    updateActions("Edits discarded.");
  };
  save.addEventListener("click", async () => {
    if (save.disabled) return;
    minutes.required = helloDuration.value === "timed";
    const invalid = minutes.required && !minutes.validity.valid ? minutes : inputs.find(el => !el.validity.valid);
    if (invalid) {
      updateActions("Check the highlighted setting before applying.", "error");
      revealPreference(invalid);
      invalid.reportValidity();
      return;
    }
    const body = changes();
    if (!Object.keys(body).length) { message.textContent = "Nothing changed."; return; }
    saving = true;
    updateActions();
    try {
      const r = await api("/api/prefs/all", body);
      if (!box.isConnected) return;
      // Reconcile only the submitted fields. A newer draft can arrive before the reply.
      const current = values();
      for (const el of inputs) {
        const k = el.dataset.pk;
        if (!Object.hasOwn(body, k)) continue;
        const saved = Object.hasOwn(r, k) ? r[k] : body[k];
        const value = el.dataset.list ? (saved || []) : el.type === "checkbox" ? !!saved : saved ?? "";
        applied[k] = value;
        if (JSON.stringify(current[k]) !== JSON.stringify(body[k])) continue;
        if (el.type === "checkbox") el.checked = value;
        else el.value = el.dataset.list ? value.join("\n") : value;
      }
      box.dispatchEvent(new Event("prefs-reset"));
      if (Object.hasOwn(body, "lock_minutes")) applied.lock_minutes = r.lock_minutes ?? body.lock_minutes;
      if (body.theme && r.theme) applyTheme(r.theme);
      const hasEdits = Object.keys(changes()).length > 0;
      saving = false;
      updateActions(hasEdits ? "Saved. Your newer edits still need to be applied."
        : r.changed.length ? "Preferences applied." : "Nothing changed.", hasEdits ? "dirty" : "saved");
      if (!hasEdits && r.changed.includes("hub_style") && r.hub_style === "active" && typeof OVERLAY !== "undefined" && OVERLAY) {
        window.chrome.webview.postMessage("hide");
      }
    } catch (error) {
      if (!box.isConnected) return;
      saving = false;
      const reason = /Windows Hello|unlock|locked/i.test(error.message) ? "Unlock Capy to apply preferences." : "Couldn’t save preferences.";
      updateActions(reason + " Your edits are ready to try again.", "error");
    }
  });
  $("#pdel").addEventListener("click", async () => {
    if ($("#pdelc").value !== "DELETE") return alert("Type DELETE in the box to confirm.");
    if (!confirm("Permanently delete ALL screen history? This cannot be undone.")) return;
    const r = await api("/api/history/delete_all", { confirm: "DELETE" });
    alert(`Deleted ${r.deleted} snapshots.`);
  });
}

async function renderPrefsHealth() {
  const el = $("#prefsHealth");
  if (!el) return;
  let h;
  try { h = await api("/api/health"); }
  catch {
    if (!el.isConnected) return;
    el.innerHTML = '<div class="pref"><span role="status">The local service is unavailable.</span><button class="btn" type="button">Try again</button></div>';
    el.querySelector("button").onclick = renderPrefsHealth;
    return;
  }
  if (!el.isConnected) return;
  el.innerHTML = `<div class="pref" style="display:block">
      ${Object.entries(h.components).map(([k, v]) => `<div class="row" style="justify-content:space-between"><span>${esc(k.replace(/_/g, " "))}</span>
        <span style="color:${/running|loaded|plugged in/.test(v) ? "var(--ok)" : /turned off|first use|battery/.test(v) ? "var(--muted)" : "var(--rec)"}">${esc(v)}${h.restarts[k] ? ` · restarted ${h.restarts[k]}×` : ""}</span></div>`).join("")}
      <div class="muted" style="margin-top:8px">Up ${Math.round(h.uptime / 60)} min · storage: ${Object.entries(h.storage_mb).map(([k, v]) => `${esc(k)} ${v >= 1000 ? (v / 1000).toFixed(1) + " GB" : v + " MB"}`).join(" · ")}</div>
      ${h.recent_problems.length ? `<details style="margin-top:8px"><summary class="muted">Recent warnings (${h.recent_problems.length})</summary><pre style="white-space:pre-wrap;font-size:12px">${esc(h.recent_problems.join("\n"))}</pre></details>` : ""}
      <div class="chat-detail-actions"><button class="btn" type="button" id="copyCapyDiagnostics">Copy diagnostics</button><span role="status"></span></div>
    </div>`;
  const copy = $("#copyCapyDiagnostics");
  copy.onclick = async () => {
    const snapshot = {
      platform:h.platform, python:h.python, modelBackend:h.chat_backend,
      screenCapture:h.screen_capture, deviceLock:h.device_lock, uptimeSeconds:h.uptime,
      components:h.components, storageMB:h.storage_mb
    };
    try {
      await navigator.clipboard.writeText(JSON.stringify(snapshot, null, 2));
      copy.nextElementSibling.textContent = "Diagnostics copied.";
    } catch {
      copy.nextElementSibling.textContent = "Couldn’t copy diagnostics.";
    }
  };
}

// ---------------------------------------------------------------- power modes (whole-PC limits; only Apply changes Windows)
const PWR_ORDER = ["windows", "performance", "balanced", "efficiency", "saver", "custom"];
const PWR_LABEL = { windows: "Windows default", performance: "Max performance", balanced: "Balanced", efficiency: "Battery efficiency", saver: "Max battery saver" };
const PWR_KNOBS = [
  ["cpu_max", "Max CPU", 20, 100, 5, (v) => `${v}%`],
  ["freq_cap", "CPU speed cap", 0, 3400, 100, (v) => (+v ? `${(v / 1000).toFixed(1)} GHz` : "no cap")],
  ["epp", "Leaning", 0, 100, 5, (v) => (v <= 20 ? "performance" : v >= 80 ? "efficiency" : v < 45 ? "a bit faster" : v > 60 ? "a bit thriftier" : "even")],
  ["boost", "Turbo boost", 0, 2, 1, (v) => ["off", "on", "aggressive"][v]],
  ["cores", "Active cores", 25, 100, 5, (v) => `${v}%`],
  ["saver_at", "Energy saver from", 0, 100, 5, (v) => (+v ? `${v}% battery` : "never")],
];
async function renderPower(keep, status) {
  const el = $("#pwrbox"); if (!el) return;
  let r;
  try { r = status || await api("/api/power"); } catch {
    el.innerHTML = '<div class="pref"><span role="status">Power modes couldn’t be loaded.</span><button type="button" class="btn">Try again</button></div>';
    el.querySelector("button").onclick = () => renderPower();
    return;
  }
  if (!el.isConnected) return;
  const sel = keep?.mode || r.mode, b = r.battery || {};
  const custom = keep?.custom || r.custom || {ac:{}, dc:{}};
  const hrs = (m) => (m >= 90 ? `${Math.floor(m / 60)} h ${m % 60} min` : `${m} min`);
  const live = [b.percent != null ? `🔋 ${b.percent}%` : "No battery", b.ac ? (b.charge_w ? `charging at ${b.charge_w} W` : "plugged in") : "on battery",
    b.draw_w ? `PC drawing <b>${b.draw_w} W</b>` : "", b.minutes_left ? `about ${hrs(b.minutes_left)} left` : "",
    b.full_wh ? `battery holds ${b.full_wh} Wh` : "",
    r.engine === "llamacpp" ? "Capy's model: on the CPU (plugged in: fastest)" : `Capy's model: on the NPU (${esc((r.npu_running || r.npu).replace(/_/g, " "))})`].filter(Boolean).join(" · ");
  const knob = (side, [k, label, lo, hi, step, fmt]) => {
    const v = custom[side][k] ?? 0, mx = k === "freq_cap" ? Math.max(hi, r.max_mhz || hi) : hi;
    return `<label class="power-knob"><span>${label}</span><b class="pkv" aria-hidden="true">${fmt(v)}</b>
      <input type="range" aria-label="${side === "ac" ? "Plugged in" : "On battery"} · ${label}" aria-valuetext="${fmt(v)}" min="${lo}" max="${mx}" step="${step}" value="${v}" data-side="${side}" data-k="${k}"></label>`;
  };
  const about = sel === "windows" ? "Capy leaves your Windows power plan and power mode alone." : sel === "custom"
    ? "Your own limits for plugged in and on battery." : r.presets[sel].about;
  el.innerHTML = `<div class="pref" style="display:block">
    <div class="muted" style="margin-bottom:10px">${live}${r.loop ? ` · <span style="color:var(--capy-orange)">${esc(r.loop)}</span>` : ""}</div>
    <span class="seg" id="pwseg">${PWR_ORDER.map((m) => `<button type="button" data-m="${m}" aria-pressed="${m === sel}" class="${m === sel ? "on" : ""}">${m === "windows" ? "Windows default" : m === "custom" ? "Custom" : esc(r.presets[m].label)}</button>`).join("")}</span>
    <div class="muted" style="margin:8px 0 4px">${esc(about)}${r.effective !== r.mode && r.mode === sel ? ` <b>Right now: ${esc(r.presets[r.effective]?.label || r.effective)} (battery is low).</b>` : ""}</div>
    ${sel === "custom" ? `<div class="power-limits">
      <div><b>Plugged in</b>${PWR_KNOBS.map((k) => knob("ac", k)).join("")}</div>
      <div><b>On battery</b>${PWR_KNOBS.map((k) => knob("dc", k)).join("")}</div></div>
      <div class="row" style="margin-top:8px"><label for="pwnpu">Capy's NPU</label><select id="pwnpu" class="hkrec" style="width:230px">${r.npu_modes.map((m) => `<option value="${m}" ${custom.npu === m ? "selected" : ""}>${m.replace(/_/g, " ")}${m === "burst" ? " (fastest)" : m === "low_power_saver" ? " (coolest)" : ""}</option>`).join("")}</select></div>` : ""}
    ${sel !== "windows" ? `<div class="row" style="margin-top:12px;gap:8px"><label for="pwbud">Battery power budget (W)</label>
        <input type="number" required id="pwbud" min="0" max="80" step="0.5" value="${keep?.budget_w ?? r.budget_w}" class="hkrec" style="width:80px"> W
        <span class="muted" style="flex:1">0 = off. On battery Capy watches the real power draw and lowers the CPU speed cap until the whole PC stays under this (about 5-8 W is light use on this laptop). On battery this laptop itself allows full power for only 2-4 minutes, then holds heavy work to about 10-11 W, so a budget above that only shapes short bursts. Plugged in, the fixed caps apply</span></div>
      <label class="row" style="margin-top:8px;gap:8px"><input type="checkbox" id="pwstep" ${(keep?.step_down ?? r.step_down) ? "checked" : ""}> Step down as the battery drains:
        Battery efficiency below <input type="number" required aria-label="Battery efficiency threshold, percent" id="pwlow" min="10" max="80" value="${keep?.step_low ?? r.step_low}" class="hkrec" style="width:64px">%,
        Max battery saver below <input type="number" required aria-label="Battery saver threshold, percent" id="pwcrit" min="5" max="60" value="${keep?.step_critical ?? r.step_critical}" class="hkrec" style="width:64px">%</label>` : ""}
    <div class="row" style="margin-top:12px"><button class="btn primary" id="pwapply">Apply</button>
      <span class="muted" role="status" id="pwmsg">${sel === r.mode ? (r.mode === "windows" ? "" : `Active${r.plan_is_capy ? " (Capy’s Windows power plan)" : " - but another power plan is selected in Windows now"}.`)
        : "Nothing changes until you press Apply. Windows default puts your own plan back."}</span></div></div>`;
  const state = () => ({
    mode: el.querySelector("#pwseg .on").dataset.m, custom: JSON.parse(JSON.stringify(custom)),
    budget_w: +(el.querySelector("#pwbud")?.value ?? r.budget_w), step_down: el.querySelector("#pwstep")?.checked ?? r.step_down,
    step_low: +(el.querySelector("#pwlow")?.value ?? r.step_low), step_critical: +(el.querySelector("#pwcrit")?.value ?? r.step_critical),
  });
  el.querySelectorAll("#pwseg button").forEach((x) => x.addEventListener("click", () => {
    const s = state(); s.mode = x.dataset.m;
    if (s.mode === "custom" && sel !== "custom" && r.presets[sel]) s.custom = { ac: { ...r.presets[sel].ac }, dc: { ...r.presets[sel].dc }, npu: r.presets[sel].npu };
    renderPower(s, r);
    el.querySelector("#pwseg .on").focus();
  }));
  el.querySelectorAll("input[type=range]").forEach((inp) => inp.addEventListener("input", () => {
    custom[inp.dataset.side][inp.dataset.k] = +inp.value;
    const f = PWR_KNOBS.find((k) => k[0] === inp.dataset.k)[5];
    inp.parentElement.querySelector(".pkv").textContent = f(+inp.value);
    inp.setAttribute("aria-valuetext", f(+inp.value));
  }));
  el.querySelector("#pwnpu")?.addEventListener("change", (e) => (custom.npu = e.target.value));
  const apply = el.querySelector("#pwapply");
  apply.addEventListener("click", async () => {
    if (apply.disabled) return;
    const invalid = [...el.querySelectorAll("input[type=number]")].find(input => !input.validity.valid || !input.value);
    if (invalid) { invalid.focus(); invalid.reportValidity(); return; }
    const s = state(), msg = el.querySelector("#pwmsg");
    const controls = [...el.querySelectorAll("button, input, select")];
    controls.forEach(control => control.disabled = true);
    msg.innerHTML = `<span class="spinner"></span>Applying…`;
    try {
      const res = await api("/api/power/apply", s);
      if (res.error) throw new Error(res.error);
      if (!msg.isConnected) return;
      await renderPower();
      const m2 = el.querySelector("#pwmsg");
      if (!m2 || !m2.isConnected) return;
      const prev = res.before.mode;
      m2.innerHTML = `Applied${s.mode === "windows" ? ": your own power plan is back" : ""}. <button type="button" class="btn" id="pwundo">Restore previous mode</button>`;
      const restore = m2.querySelector("#pwundo");
      restore.onclick = async () => {
        const buttons = [...el.querySelectorAll("button, input, select")];
        buttons.forEach(b => b.disabled = true);
        try {
          const result = await api("/api/power/apply", {mode: prev});
          if (result.error) throw Error();
          if (m2.isConnected) await renderPower();
        } catch {
          m2.firstChild.textContent = "Couldn’t restore the previous mode. ";
        } finally { buttons.forEach(b => b.disabled = false); }
      };
    } catch (e) { msg.textContent = "Couldn't change it: " + e.message; }
    finally { controls.forEach(control => control.disabled = false); }
  });
}

// ---------------------------------------------------------------- Explorer right-click: Find similar files
async function showSimilar(path) {
  setNav("files");
  main.innerHTML = `<div class="hub"><div class="empty"><span class="spinner"></span>Finding files like this one…</div></div>`;
  const r = await api(`/api/files/similar?path=${encodeURIComponent(path)}`);
  const docs = r.files.map((f) => `<div class="doc"><div class="icon ${f.kind}">${KIND[f.kind] || "FILE"}</div><div class="body">` +
    `<div class="name" data-open="${f.id}">${esc(f.name)}</div><div class="where">${esc(f.folder)}</div></div>` +
    `<div class="acts"><button class="btn" data-open="${f.id}">Open</button><button class="btn" data-reveal="${f.id}">Show in folder</button></div></div>`).join("");
  const imgs = r.images.map((f) => `<div class="card" data-open="${f.id}"><img loading="lazy" src="/api/files/thumb/${f.id}" alt=""><div class="meta"><div class="title">${esc(f.name)}</div></div></div>`).join("");
  main.innerHTML = `<div class="hub"><h1 style="font-size:24px;margin:10px 0 4px">Files like ${esc(r.name)}</h1>
    ${docs ? `<div class="docs" style="margin-top:16px">${docs}</div>` : ""}${imgs ? `<div class="grid" style="margin-top:16px">${imgs}</div>` : ""}
    ${!docs && !imgs ? `<div class="empty">Nothing similar found in your indexed folders.</div>` : ""}</div>`;
}

// ---------------------------------------------------------------- self-check + model updates
const ago = (t) => { const s = (Date.now() / 1000 - t); return s < 90 ? "just now" : s < 5400 ? `${Math.round(s / 60)} min ago` : s < 172800 ? `${Math.round(s / 3600)} h ago` : `${Math.round(s / 86400)} days ago`; };
async function renderSelfcheck() {
  const el = $("#scbox"); if (!el) return;
  const [r, prefs] = await Promise.all([api("/api/selfcheck"), api("/api/prefs/all")]);
  if (!el.isConnected) return;
  const L = r.last, M = r.models;
  const showModelCatalog = (prefs.platform || window.capyRuntimePlatform || "windows") === "windows";
  const dot = { ok: "var(--ok)", warn: "var(--warn)", fail: "var(--rec)" };
  el.innerHTML = `<div class="pref" style="display:block">
    <div class="row" style="justify-content:space-between"><span>${L ? `Last run ${ago(L.time)}: <b style="color:var(--ok)">${L.summary.ok} OK</b>${L.summary.warn ? ` · <b style="color:var(--warn)">${L.summary.warn} to look at</b>` : ""}${L.summary.fail ? ` · <b style="color:var(--rec)">${L.summary.fail} failed</b>` : ""}` : "Not run yet"}
      <span class="muted"> · runs weekly when plugged in and you're away</span></span>
      <button class="btn" id="scrun" ${r.running ? "disabled" : ""}>${r.running ? `<span class="spinner"></span>Checking…` : "Run now"}</button></div>
    ${L ? `<div style="margin-top:10px;display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:4px 18px">${L.results.map((x) =>
      `<div class="row" style="gap:8px;flex-wrap:nowrap"><span style="width:8px;height:8px;border-radius:50%;background:${dot[x.status]};flex:none"></span><span style="flex:none">${esc(x.name)}</span><span class="muted" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(x.detail)}">${esc(x.detail)}</span></div>`).join("")}</div>` : ""}
    ${showModelCatalog ? `<div style="margin-top:12px"><b>Newer models</b> <span class="muted">${M ? `checked ${ago(M.time)}` : "not checked yet"} · searches only, nothing is downloaded</span>
      ${M && M.suggestions && M.suggestions.length ? `<ul style="margin:6px 0 0;padding-left:18px">${M.suggestions.map((s) =>
        `<li>${esc(s.name)} <span class="muted">· ${esc(s.why)} · ${esc(s.source)}</span></li>`).join("")}</ul>`
        : `<div class="muted" style="margin-top:4px">${M ? "You're up to date." : ""}</div>`}</div>
    <label class="row" style="margin-top:8px;color:var(--muted)"><input type="checkbox" id="scmodels" ${prefs.model_updates !== false ? "checked" : ""}> Look for newer models during the weekly check</label>` : ""}</div>`;
  $("#scrun").addEventListener("click", async () => {
    await api("/api/selfcheck/run", {}); renderSelfcheck();
    const t = setInterval(async () => { const s = await api("/api/selfcheck"); if (!s.running) { clearInterval(t); renderSelfcheck(); } }, 2000);
  });
  $("#scmodels")?.addEventListener("change", (e) => api("/api/prefs/all", { model_updates: e.target.checked }));
}

// ---------------------------------------------------------------- encrypted backup & restore
async function renderBackup() {
  const el = $("#bkbox"); if (!el) return;
  const r = await api("/api/backup/status");
  if (!el.isConnected) return;
  const j = r.job || {};
  const busy = j.state === "running";
  const mb = (b) => b >= 1e9 ? (b / 1e9).toFixed(1) + " GB" : (b / 1e6).toFixed(1) + " MB";
  el.innerHTML = `<div class="pref" style="display:block">
    <div class="muted" style="margin-bottom:10px">Saves screen history, meeting notes and settings into one file, encrypted with a passphrase you choose (AES-256),
      You can restore it after reinstalling Capy Space or moving to a new device. Keep the passphrase safe: without it the backup can't be opened by anyone, including you.</div>
    <div class="row"><b style="min-width:120px">Save to</b><code style="flex:1;overflow:hidden;text-overflow:ellipsis">${esc(r.folder)}</code><button class="btn" id="bkfolder">Change…</button></div>
    <div class="row" style="margin-top:8px"><b style="min-width:120px">Passphrase</b>
      <input type="password" id="bkpw" class="hkrec" style="width:220px" placeholder="at least 8 characters" autocomplete="new-password">
      <input type="password" id="bkpw2" class="hkrec" style="width:220px" placeholder="type it again" autocomplete="new-password">
      <button class="btn go" id="bkgo" ${busy ? "disabled" : ""}>Back up now</button></div>
    <div id="bkmsg" class="muted" style="margin-top:8px">${busy ? `<span class="spinner"></span>${esc(j.kind === "restore" ? "Restoring" : "Backing up")}: ${esc(j.phase || "")} ${j.total ? `${j.done}/${j.total}` : ""}`
      : j.state === "done" ? (j.kind === "restore" ? `Restored: ${j.added} added, ${j.skipped} already here.` : `Saved ${esc(j.path?.split(/[\\/]/).pop() || "")} (${mb(j.size || 0)}).`)
      : j.state === "error" ? `<span style="color:var(--rec)">${esc(j.error)}</span>` : ""}</div>
    ${r.backups.length ? `<div style="margin-top:12px"><b>Backups in this folder</b>${r.backups.slice(0, 6).map((b) => `<div class="row" style="margin-top:6px">
      <span style="flex:1">${esc(new Date(b.created * 1000).toLocaleString())} · ${b.counts.snapshots ?? 0} snapshots, ${b.counts.meetings ?? 0} meetings · ${mb(b.size)}</span>
      <button class="btn" data-bkshow="${esc(b.path)}">Show</button><button class="btn" data-bkrestore="${esc(b.path)}">Restore…</button></div>`).join("")}</div>` : ""}
    <div class="row" style="margin-top:12px"><button class="btn" id="bkpick">Restore from another file…</button>
      <span class="muted">Existing history stays in place. The restore prompt lets you choose whether to replace current settings.</span></div></div>`;
  const poll = () => {
    const timer = setInterval(async () => {
      if (!el.isConnected) { clearInterval(timer); return; }
      const s = await api("/api/backup/status");
      if (!el.isConnected) { clearInterval(timer); return; }
      if (s.job.state !== "running") {
        clearInterval(timer);
        renderBackup();
        if ($("#prefs-selfcheck")?.open && !$("#prefs-advanced")?.hidden) renderSelfcheck();
      } else {
        el.querySelector("#bkmsg").innerHTML = `<span class="spinner"></span>${s.job.kind === "restore" ? "Restoring" : "Backing up"}: ${esc(s.job.phase || "")} ${s.job.total ? `${s.job.done}/${s.job.total}` : ""}`;
      }
    }, 800);
  };
  $("#bkfolder").addEventListener("click", async () => { const x = await api("/api/backup/browse", { mode: "folder" }); if (x.path) renderBackup(); });
  $("#bkgo").addEventListener("click", async () => {
    const pw = $("#bkpw").value, pw2 = $("#bkpw2").value;
    if (pw.length < 8) return ($("#bkmsg").textContent = "Use a passphrase of at least 8 characters.");
    if (pw !== pw2) return ($("#bkmsg").textContent = "The two passphrases don't match.");
    try { await api("/api/backup/create", { passphrase: pw }); $("#bkpw").value = $("#bkpw2").value = ""; poll(); }
    catch (e) { $("#bkmsg").textContent = e.message; }
  });
  const restore = async (path) => {
    const pw = prompt(`Passphrase for ${path.split(/[\\/]/).pop()}:`); if (!pw) return;
    const settings = confirm("Also restore the settings saved in this backup? (OK = yes, Cancel = keep this device’s settings)");
    try { await api("/api/backup/restore", { path, passphrase: pw, settings }); poll(); } catch (e) { $("#bkmsg").textContent = e.message; }
  };
  el.querySelectorAll("[data-bkrestore]").forEach((b) => b.addEventListener("click", () => restore(b.dataset.bkrestore)));
  el.querySelectorAll("[data-bkshow]").forEach((b) => b.addEventListener("click", () => api("/api/backup/reveal", { path: b.dataset.bkshow })));
  $("#bkpick").addEventListener("click", async () => { const x = await api("/api/backup/browse", { mode: "file" }); if (x.path) restore(x.path); });
  if (busy) poll();
}

// ---------------------------------------------------------------- Capy's memory (Preferences)
async function renderMemory() {
  const box = $("#membox"); if (!box) return;
  const r = await _fetch("/api/memory", { headers: { "X-MyRecall": "1" } }).catch(() => null);  // raw: no unlock prompt
  if (!box.isConnected) return;
  if (r && r.status === 423) {
    box.innerHTML = `<span class="muted">Capy's memory is locked with the rest of your personal data.</span>
      <button class="btn" type="button" id="memunlock" style="margin-left:8px">Unlock to view</button>`;
    $("#memunlock").addEventListener("click", async () => { await requireUnlock().catch(() => {}); renderMemory(); });
    return;
  }
  let s; try { s = await r.json(); } catch { box.innerHTML = `<span class="muted">Couldn't load the memory.</span>`; return; }
  const p = s.profile || {};
  if (!box.isConnected) return;
  const prof = [p.name && `Name: ${p.name}`, p.city && `Home: ${p.city}`, p.teams?.length && `Teams: ${p.teams.join(", ")}`].filter(Boolean);
  box.innerHTML = `${prof.length ? `<div class="memprof">${prof.map(esc).join(" · ")}</div>` : ""}
    <div class="memlist">${s.items.map((i) => `<div class="memrow"><span>${esc(i.text)}</span>
      <span class="muted">${i.source === "learned" ? "noted from a chat" : "you told me"} · ${new Date(i.updated * 1000).toLocaleDateString()}</span>
      <button class="btn" type="button" data-memdel="${esc(i.id)}" title="Forget this">✕</button></div>`).join("") ||
      `<div class="muted">Nothing yet. Try telling Capy “remember that I prefer metric units” or “my team is the Lakers”.</div>`}</div>
    <div class="row" style="gap:6px;margin-top:8px"><input id="memadd" class="hkrec" style="flex:1" placeholder="Add something for Capy to remember…">
      <button class="btn" type="button" id="memaddbtn">Remember</button>
      <button class="btn danger" type="button" id="memclear" ${s.items.length || prof.length ? "" : "disabled"}>Forget everything</button></div>`;
  box.querySelectorAll("[data-memdel]").forEach((b) => b.addEventListener("click", async () => { await api("/api/memory/delete", { id: b.dataset.memdel }); renderMemory(); }));
  $("#memaddbtn").addEventListener("click", async () => { const t = $("#memadd").value.trim(); if (t) { await api("/api/memory/add", { text: t }); renderMemory(); } });
  $("#memclear").addEventListener("click", async () => { if (confirm("Forget everything Capy remembers about you? This can't be undone.")) { await api("/api/memory/clear", {}); renderMemory(); } });
}

// ---------------------------------------------------------------- Self-Improvement Memory (Preferences)
async function renderSim() {
  const box = $("#simbox"); if (!box) return;
  let s;
  const r = await _fetch("/api/sim/status", { headers: { "X-MyRecall": "1" } }).catch(() => null);  // raw fetch: no unlock prompt just for opening Preferences
  if (!box.isConnected) return;
  if (r && r.status === 423) {
    box.innerHTML = `<span class="muted">The self-improvement record includes your questions, so it's locked.</span>
      <button class="btn" type="button" id="simunlock" style="margin-left:8px">Unlock to view</button>`;
    $("#simunlock").addEventListener("click", async () => { await requireUnlock().catch(() => {}); renderSim(); });
    return;
  }
  try { s = await r.json(); } catch (e) { box.innerHTML = `<span class="muted">Couldn't load: ${esc(String(e.message || e))}</span>`; return; }
  const last = s.rounds.filter((r) => r.round).slice(-1)[0];
  if (!box.isConnected) return;
  box.innerHTML = `<div class="row" style="justify-content:space-between;flex-wrap:wrap;gap:8px">
      <span>Harness <b>v${s.version}</b> · ${s.rounds.filter((r) => r.round).length} round(s)${last ? ` · last ${esc(last.date)}: evolve ${esc(last.base)}${last.heldout ? `, held-out ${esc(last.heldout)}` : ""}` : ""}
        · ${s.pending_reports} 👎 waiting · ${s.user_tests} test(s) made from your 👎 · ${esc(s.suite)}</span>
      <span class="row" style="gap:6px"><button class="btn go" type="button" id="simrun" ${s.running ? "disabled" : ""}>${s.running ? "Running…" : "Run a round now"}</button>
        <button class="btn" type="button" id="simrevert" ${s.version ? "" : "disabled"}>Undo last change</button></span></div>
    ${s.running ? `<div class="muted" style="margin-top:6px"><span class="spinner"></span>${esc(s.phase)}</div>` : ""}
    ${s.error ? `<div class="muted" style="margin-top:6px;color:var(--rec)">Last round failed: ${esc(s.error)}</div>` : ""}
    ${s.pending ? `<div class="simpend"><b>A fix is waiting for your approval</b> (round ${s.pending.round}, evolve ${esc(s.pending.base)} → ${esc(s.pending.entry.passed)}, held-out ${esc(s.pending.heldout || "")})
      <div>${esc(s.pending.entry.what)}</div><code>${esc(JSON.stringify(s.pending.entry.edits))}</code>
      <div class="row" style="gap:6px;margin-top:6px"><button class="btn go" type="button" id="simapprove">Approve</button><button class="btn" type="button" id="simreject">Reject</button></div></div>` : ""}
    ${s.reports?.length ? `<details style="margin-top:8px"><summary>Recent feedback</summary>
      ${s.reports.filter(x => x.source_id || x.id).map(x => `<div class="pref"><span>${esc((x.q || x.note || "Feedback").slice(0, 140))}</span>
        <button type="button" class="btn" data-drop-report="${esc(x.source_id || x.id)}">Remove from learning</button></div>`).join("")}
      <span class="muted" role="status" id="reportStatus"></span></details>` : ""}
    <details style="margin-top:8px" ${s.problems.length ? "open" : ""}><summary class="muted">Memory: ${s.problems.length} problem(s) diagnosed</summary>
      ${s.problems.map((p) => `<div class="simp"><b>${esc(p.id)}</b> ${esc(p.name)} <span class="muted">(opened round ${p.opened_round})</span>
        ${p.attempts.map((a) => `<div class="sima">round ${a.round} · ${esc(a.policy)} · ${esc(a.what)}<br>
          <span class="muted">predicted ${a.predicted.length}: fixed ${esc(a.fixed.join(", ") || "none")}${a.missed.length ? ` · missed ${esc(a.missed.join(", "))}` : ""} · evolve ${a.passed}/${a.total}</span></div>`).join("")}</div>`).join("") || `<div class="muted">Empty until the first round finds something to fix.</div>`}</details>
    <details style="margin-top:6px"><summary class="muted">Rounds</summary>${s.rounds.slice().reverse().map((r) => `<div class="sima">${esc(r.date)} · ${r.round ? `round ${r.round}: evolve ${esc(r.base || "")} → ` : ""}${esc(r.event || r.selected_what || "no candidate beat the current harness")}
      ${(r.candidates || []).length ? `<br><span class="muted">${r.candidates.map((c) => `${esc(c.sample || "")} ${esc(c.problem)} = ${esc(String(c.passed))}${c.screen ? ` (${esc(c.screen)})` : ""}${c.gates_ok === false ? " (broke a privacy gate)" : ""}`).join(" · ")}</span>` : ""}</div>`).join("") || `<div class="muted">None yet.</div>`}</details>`;
  box.querySelectorAll("[data-drop-report]").forEach(b => b.addEventListener("click", async () => {
    if (!confirm("Remove this answer and its feedback from Capy’s learning data?")) return;
    b.disabled = true;
    try {
      const r = await api("/api/sim/feedback/remove", {trace: b.dataset.dropReport});
      if (!r.ok) throw Error(r.error || "The feedback could not be removed.");
      hub.chat.filter(m => m.trace === b.dataset.dropReport).forEach(m => { m.trace = null; m.fb = null; });
      await renderSim();
    } catch (e) {
      $("#reportStatus").textContent = e.message || String(e);
      b.disabled = false;
    }
  }));
  $("#simapprove")?.addEventListener("click", async () => { await api("/api/sim/approve", {}); renderSim(); });
  $("#simreject")?.addEventListener("click", async () => { const note = prompt("Why not? (optional - SIM remembers this)"); if (note === null) return; await api("/api/sim/reject", { note }); renderSim(); });
  $("#simrun")?.addEventListener("click", async () => { await api("/api/sim/run", {}); setTimeout(renderSim, 800); });
  $("#simrevert")?.addEventListener("click", async () => { if (confirm("Undo the last harness change? (Its record stays in the memory.)")) { await api("/api/sim/revert", {}); renderSim(); } });
  if (s.running) setTimeout(() => { if (document.body.contains(box)) renderSim(); }, 3000);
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

// Per-app capture rules as rows (app, check interval, days kept). The hidden textarea stays the saved value.
function wireAppRules(box, p) {
  const store = box.querySelector("#pref-app-history");
  const list = box.querySelector(".app-rules-list");
  if (!store || !list) return;
  const options = box.querySelector("#app-rules-apps");
  let appsLoaded = false;
  const parse = text => text.split("\n").map(line => line.split("|").map(part => part.trim()))
    .filter(parts => parts.length === 3 && parts[0]);
  const row = ([app = "", seconds = "", days = ""] = []) => {
    const item = document.createElement("div");
    item.className = "app-rule";
    item.innerHTML = `<input class="hkrec" data-rule="app" list="app-rules-apps" maxlength="120" aria-label="App name" placeholder="App name">
      <label class="pref-measure">every <input class="hkrec" data-rule="seconds" type="number" min="1" max="60" aria-label="Seconds between checks"> s</label>
      <label class="pref-measure">keep <input class="hkrec" data-rule="days" type="number" min="1" max="3650" aria-label="Days to keep"> days</label>
      <button type="button" class="btn sm app-rule-remove" aria-label="Remove rule">Remove</button>`;
    const [name, every, keep] = item.querySelectorAll("input");
    name.value = app; every.value = seconds; keep.value = days;
    item.querySelector(".app-rule-remove").setAttribute("aria-label", "Remove rule" + (app ? " for " + app : ""));
    return item;
  };
  const render = () => {
    list.replaceChildren(...parse(store.value).map(row));
  };
  const sync = () => {
    const rows = [...list.querySelectorAll(".app-rule")].map(item => [...item.querySelectorAll("input")]);
    const incomplete = rows.some(([name, every, keep]) => (name.value.trim() || every.value || keep.value) &&
      !(name.value.trim() && every.value && keep.value && every.validity.valid && keep.validity.valid));
    store.setCustomValidity(incomplete ? "Finish or remove the incomplete app rule." : "");
    store.value = rows.filter(([name]) => name.value.trim())
      .map(([name, every, keep]) => `${name.value.replace(/[|\r\n]/g, " ").trim()} | ${every.value} | ${keep.value}`).join("\n");
    store.dispatchEvent(new Event("input", {bubbles:true}));
  };
  list.addEventListener("input", event => { if (event.target.matches("[data-rule]")) sync(); });
  list.addEventListener("click", event => {
    const remove = event.target.closest(".app-rule-remove");
    if (!remove) return;
    const item = remove.closest(".app-rule");
    const next = item.nextElementSibling || item.previousElementSibling;
    item.remove();
    sync();
    (next?.querySelector("input") || box.querySelector(".app-rule-add")).focus();
  });
  box.querySelector(".app-rule-add").addEventListener("click", async () => {
    const item = row(["", String(p.interval_seconds || 3), String(p.retention_days || 30)]);
    list.append(item);
    item.querySelector("input").focus();
    sync();
    if (appsLoaded) return;
    appsLoaded = true;
    try {
      const apps = await api("/api/history/apps");
      options.replaceChildren(...(Array.isArray(apps) ? apps : []).filter(a => typeof a === "string")
        .map(app => Object.assign(document.createElement("option"), {value:app})));
    } catch { appsLoaded = false; }
  });
  box.addEventListener("prefs-reset", () => { store.setCustomValidity(""); render(); });
  render();
}

