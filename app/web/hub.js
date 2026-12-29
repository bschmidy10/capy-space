"use strict";
// Capy Space hub: one home for every local AI feature, opened by the Copilot key.
// Part 1 of 5: shared state, attachments, the home view and asking about an image. The rest follows in load order:
// hub-voice.js, hub-conversation.js, hub-web.js, hub-routing.js (index.html loads all five, in that order).
const hub = { mode: "auto", chat: [], branches: [], temporary: false, prefs: null };
const HOTKEY_LABEL = (k) => !k ? "" : k === "copilot" ? T("Copilot key") : k.split("+").map((p) => p.length === 1 ? p.toUpperCase() : p[0].toUpperCase() + p.slice(1)).join("+");

// Windows and Mac can search, change and open device settings; Linux can't yet.
const settingsHere = () => !window.capyRuntimePlatform || ["windows", "macos"].includes(window.capyRuntimePlatform);
// Answer modes that are also pages take the page's name (ui.js capyDestinationName); "settings" is the device's.
const MODES = [["auto", T("Auto")], ["chat", T("Chat")], ["files", capyDestinationName("files")], ["recall", capyDestinationName("timeline")],
  ["settings", ""]];
const PLACEHOLDER = {
  files: T("Find a file or ask about its contents…"),
  recall: T("Ask about something you saw or saved…"),
  settings: T("What would you like to change?"),
};
const DEFAULT_PLACEHOLDER = T("Type a question…");
const MODE_ICON = {auto:"spark", chat:"chat", files:"files", recall:"timeline", settings:"settings"};
const modeLabel = mode => { const [id, label] = MODES.find(([v]) => v === mode) || MODES[0]; return label || capyDestinationName(id); };
// The composer's source note shows until the first question is sent; after that it lives in the Auto menu.
const FOOTNOTE_SEEN = "capy.composerFootnoteSeen";
const SEND_ARROW = '<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M4 12h15m-6-6 6 6-6 6"/></svg>';
const SEND_LABEL = () => TH("Send") + SEND_ARROW;
const BUSY_NOTE = () => T("Capy is still answering. Wait for the reply or press Stop.");

// Replies are Markdown: markdown.js escapes the text first, then adds a fixed set of tags.
const mdLite = s => CapyMarkdown.render(s);

let clearLocalComposer = null;
window.clearCapyAttachment = () => clearLocalComposer?.(T("Attachment cleared for privacy."));

window.useInCapy = item => {
  if (!item || !["clip", "file", "moment", "selection", "page"].includes(item.kind) || document.hidden || document.querySelector(".lockov")) return false;
  if (item.kind === "file") {
    if (typeof item.id !== "string" || !/^[1-9][0-9]{0,18}\.[0-9a-f]{64}$/.test(item.id)) return false;
  } else if (item.kind === "selection") {
    if (window.chrome?.webview?.platform !== "macos" || typeof item.id !== "string" || !/^[0-9a-f]{32}$/.test(item.id)) return false;
  } else if (item.kind === "page") {  // from the browser extension (browserpages.py), through the hub inbox
    if (typeof item.id !== "string" || !/^[0-9a-f]{32}$/.test(item.id)) return false;
  } else if (!Number.isSafeInteger(item.id) || item.id <= 0) return false;
  const attachment = {kind:item.kind, id:item.id};
  if (item.kind === "moment") {
    if (!Number.isFinite(item.captured_at) || item.captured_at < 0 || item.captured_at >= 1e14) return false;
    attachment.captured_at = item.captured_at;
  }
  const label = typeof item.label === "string" ? item.label.trim().slice(0, 140) : "";
  hub.navFrom = null;
  const preview = ["selection", "page"].includes(item.kind) && typeof item.preview === "string" ? item.preview.slice(0, 600) : "";
  const url = item.kind === "page" && typeof item.url === "string" && /^https?:\/\//.test(item.url) ? item.url.slice(0, 500) : "";
  const question = item.kind === "page" && typeof item.question === "string" ? item.question.trim().slice(0, 1800) : "";
  showHome({attachment, label, preview, url, question, selected:item.selection === true});
  return true;
};

function mountLocalComposer(item, revision, q, status) {
  const form = q.form, reply = $("#localItemReply"), chip = $("#localItemChip");
  const send = form.querySelector('[type="submit"]');
  const type = {clip:T("Clipboard clip"), file:"File", moment:T("History moment"), selection:"Selection", page:T("Web page")}[item.attachment.kind];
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
    if (item.attachment.kind === "page") api("/api/attachments/discard-page", {id:item.attachment.id}).catch(() => {});
    item = null;
    q.value = ""; chip.replaceChildren(); reply.replaceChildren(); reply.remove();
    $("#localSelectionPreview")?.remove();
    document.querySelector(".local-page-url")?.remove();
    $("#draftSourcePolicy")?.remove();
    if (form.contains(status)) form.after(status);  // the status sits in the form: keep it, and its message, on screen
    form.reset(); form.remove();
    status.textContent = message;
    if (message && status.isConnected && revision === navRevision) {
      const home = document.createElement("button");
      home.className = "btn"; home.textContent = T("Back to Ask Capy");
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
  document.addEventListener("visibilitychange", () => { if (document.hidden) clear(T("Attachment cleared.")); }, {signal});
  window.addEventListener("pagehide", () => clear(T("Attachment cleared.")), {signal});
  window.addEventListener("capy-shield-protection", () => clear(T("Attachment cleared after a privacy change.")), {signal});
  bridge?.addEventListener("message", handoff);

  chip.querySelector("button").onclick = () => {
    if (!current()) return;
    clear();
    showHome(null, true);
  };
  q.placeholder = item.attachment.kind === "page" ? T("Ask about this page…")
    : "Ask about this " + ({clip:"clip", file:"file", moment:"moment", selection:"selection"})[item.attachment.kind] + "…";
  let ready = false, asking = false;
  send.disabled = q.disabled = true;
  status.textContent = T("Checking access…");
  (async () => {
    try {
      const allowed = await unlocked();
      if (!current()) return;
      if (!allowed) return clear(T("Unlock Capy and choose the item again."));
      ready = true;
      chip.querySelector("[data-item-label]").textContent = item.label ? type + " · " + item.label : type;
      send.disabled = q.disabled = false;
      status.textContent = "";
      q.focus();
      if (item.question) {  // typed in the extension's popup: ask it now
        q.value = item.question;
        form.requestSubmit();
      }
    } catch { if (current()) clear(T("Couldn’t verify access. Choose the item again.")); }
  })();

  form.addEventListener("submit", async event => {
    event.preventDefault();
    const question = q.value.trim();
    if (!current() || !ready || asking || !question) return;
    if ([...question].length > 1800) {
      status.textContent = T("Shorten your question to 1,800 characters and try again.");
      q.focus();
      return;
    }
    if (document.activeElement === send) q.focus();
    asking = send.disabled = q.readOnly = true;
    status.textContent = T("Reading the selected item…");
    let result;
    try {
      const response = await _fetch("/api/attachments/ask", {...options, method:"POST",
        headers:{"Content-Type":"application/json", "X-MyRecall":"1"},
        body:JSON.stringify({question, attachment:item.attachment})});
      if (!current()) return;
      if ([401,403,423].includes(response.status)) return clear(T("Access changed. Unlock Capy and choose the item again."));
      if ([404,409,410].includes(response.status)) return clear(T("This item is no longer available. Choose it again."));
      if ([413,415,422].includes(response.status)) return clear(T("Capy couldn’t read this item. Choose another item."));
      if (response.ok) result = await response.json();
    } catch { /* A temporary failure leaves the draft available if access still holds. */ }
    if (!current()) return;
    let allowed = false;
    try { allowed = await unlocked(); } catch { /* Unknown access clears the private view. */ }
    if (!current()) return;
    if (!allowed) return clear(T("Couldn’t verify access. Choose the item again."));
    asking = send.disabled = q.readOnly = false;
    if (typeof result?.answer !== "string" || !result.answer.trim()) {
      status.textContent = T("Couldn’t answer from this item. Your question is ready to retry.");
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
  const homeTitle = mode => ({files:T("Ask your files"),recall:T("Ask about your history"),settings:T("Change a device setting")}[mode] || T("Ask Capy"));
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
      .local-page-url {margin:-4px 0 8px;overflow-wrap:anywhere}
      #localSelectionPreview blockquote {max-height:8rem;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;margin:8px 0}
    </style>
    ${localItem ? `<h1 class="chat-title">${{selection:T("Ask about this selection"), page:T("Ask about this page")}[localItem.attachment.kind] || T("Ask about a saved item")}</h1>
      ${localItem.url ? `<p class="muted local-page-url">${esc(localItem.url)}</p>` : ""}
      ${localItem.preview ? `<details id="localSelectionPreview"><summary>${localItem.attachment.kind === "page" && !localItem.selected ? TH("Page text preview") : TH("Selected text preview")}</summary><blockquote>${esc(localItem.preview)}</blockquote></details>` : ""}
      <div id="localItemReply" role="log" aria-label="${TH("Questions and answers about this item")}" aria-relevant="additions"></div>` : `
      <div class="chat-thread">
        <div class="chat-header"><h1 class="chat-title">${homeTitle(hub.mode)}</h1>
        <p class="home-lede">${TH("Ask about your screen, your files or anything you saw earlier.")}</p>
        <div class="chat-toolbar">
          <select class="hkrec" id="chatBranches" aria-label="${TH("Switch conversation branch")}" hidden></select>
          <button class="btn sm chat-tool" id="chatHistoryToggle" type="button" aria-controls="chatHistory" aria-expanded="false" title="${TH("Show or hide your past chats")}">${icon("chats")}<span class="chat-tool-label">${TH("Chats")}</span></button>
          <button class="btn sm chat-tool" id="chatNew" type="button" aria-label="${TH("New chat")}" title="${TH("New chat")}">${icon("compose")}<span class="chat-tool-label">${TH("New chat")}</span></button>
          <button class="btn sm chat-tool ib" id="chatMore" type="button" popovertarget="chatMoreMenu" aria-label="${TH("More chat options")}" title="${TH("Temporary chat and answer details")}">${icon("more")}</button>
          <div class="answer-options chat-more-menu" id="chatMoreMenu" popover="auto" role="group" aria-label="${TH("Chat options")}">
            <button type="button" id="chatTemporary" aria-pressed="${hub.temporary}" title="${TH("Chat without saving, web lookups or learning")}">${icon("incognito")}${TH("Temporary chat")}</button>
            <button type="button" id="chatDetailsToggle" class="chat-details-toggle" aria-controls="chatDetails" aria-expanded="false" title="${TH("Model, window and sources for each answer")}">${icon("details")}${TH("Answer details")}</button>
          </div>
        </div></div>
        <div id="chatTranscript" class="chat-transcript" role="region" aria-label="Conversation" tabindex="0"><div id="conv"></div></div>
        <button type="button" class="btn chat-latest" id="chatLatest" hidden>↓ Jump to latest</button>
      </div>`}
    <div class="chat-composer"><form class="ask" id="hubform">
      ${localItem ? "" : `<div class="composer-drop-hint" aria-hidden="true">${icon("attach")}Drop an image here</div>`}
      ${localItem ? '<div id="localItemChip"><span id="localItemLabel" data-item-label>Local attachment</span><button class="btn sm" type="button" aria-label="Remove attachment">Remove</button></div>' : ""}
      ${localItem ? "" : `<div id="hubimg" class="composer-attachment" hidden></div>
      <div id="windowContextChip" hidden>${icon("screen", "window-context-icon")}
        <div class="window-context-label"><b id="windowContextLabel"></b><span>${TH("Included for the next message")}</span></div>
        <button type="button" class="btn sm" aria-label="${TH("Remove window context")}">${TH("Remove")}</button>
      </div>
      <div id="windowContextActions" class="chat-detail-actions" hidden>
        <button type="button" class="btn sm" data-context-question="${TH("Summarize this window.")}">${TH("Summarize")}</button>
        <button type="button" class="btn sm" data-context-question="${TH("What are the main points I should know from this window?")}">${TH("Find key points")}</button>
        <button type="button" class="btn sm" data-context-kind="pdf" data-context-question="${TH("Find one short, relevant quote from this document.")}">${TH("Find a quote")}</button>
        <button type="button" class="btn sm" data-context-kind="message" data-context-question="${TH("Draft a reply based on this window.")}">${TH("Draft a reply")}</button>
      </div>`}
      <textarea id="hubq" aria-label="${TH("Ask Capy")}" aria-describedby="${localItem ? "localItemLabel draftSourcePolicy" : "draftSourcePolicy"}" rows="2" placeholder="${esc(PLACEHOLDER[hub.mode] || DEFAULT_PLACEHOLDER)}"></textarea>
      <div class="askbar">
        ${localItem ? "" : `<div class="composer-source-controls">
          <button type="button" class="btn composer-mode" id="compactMode" popovertarget="answerOptions" data-mode="${hub.mode}">${icon(MODE_ICON[hub.mode] || "chat")}<span data-mode-label>${esc(modeLabel(hub.mode))}</span><span class="sr-only">${TH("answer options")}</span>${icon("chevron", "composer-mode-chevron")}</button>
          <div class="answer-options" id="answerOptions" popover="auto" role="group" aria-label="${TH("Answer options")}">
            <p class="answer-options-heading" id="answerModeHeading">${TH("Answer with")}</p>
            <div class="answer-modes" role="group" aria-labelledby="answerModeHeading">${modes.map(([v, label]) =>
              `<button type="button" data-answer-mode="${v}" aria-pressed="${hub.mode === v}">${icon(MODE_ICON[v] || "chat")}${esc(label || capyDestinationName(v))}</button>`).join("")}</div>
            <hr>
            <button type="button" id="hubweb" class="${hub.web ? "on" : ""}" aria-pressed="${!!hub.web}" title="${TH("Request web sources when Shield permits")}">${icon("search")} ${TH("Request sources for every answer")}</button>
            <button type="button" id="hubdeep" aria-pressed="${!!hub.deep}" ${window.capyReviewModelAvailable === false ? "hidden" : ""}>${icon("brain")} Deep think</button>
            <button type="button" id="hubspk" aria-pressed="${!!hub.speak}">${icon("speaker")} Read aloud</button>
            <button type="button" id="hubtalk">${icon("talk")} ${esc(capyDestinationName("talk"))}</button>
            <p class="answer-options-policy" id="answerSourcePolicy"></p>
          </div>
        </div>`}
        <div class="row">${localItem ? "" : `
        <button class="btn ib composer-context" type="button" id="hubPublicWeb" disabled aria-label="${TH("Public web search")}" aria-pressed="false" aria-describedby="webModeHint">${icon("globe")}</button>
        <button class="btn ib composer-context" type="button" id="hubscr" aria-haspopup="dialog" aria-controls="windowContextReview" title="${TH("Add current window")}">${icon("screen")}<span class="sr-only">${TH("Add current window")}</span></button>
        <button class="btn ib" type="button" id="hubatt" aria-label="${TH("Attach an image")}" title="${TH("Attach an image (or paste one into the box)")}">${icon("attach")}</button>
        <input type="file" id="hubfile" accept="image/*" hidden>
        <button class="btn ib" type="button" id="hubmic" aria-label="${TH("Dictate a message")}" title="${TH("Dictate a message")}">${icon("mic")}</button>`}
        <button class="btn go" type="submit" id="hubsend">${SEND_LABEL()}</button></div></div>
      <div id="attachmentStatus" class="muted" role="status"></div>
      <p class="draft-source-policy" id="draftSourcePolicy"${localItem || !localStorage.getItem(FOOTNOTE_SEEN) ? "" : " hidden"}>${localItem ? "On-device answer from the attached item" : T("Checking answer sources…")}</p>
    </form>
    ${localItem || document.body.classList.contains("overlay") ? "" : `<nav class="home-shortcuts" aria-label="${TH("Quick access")}">
      ${["files", "meetings", "clipboard"].map(id => `<button type="button" data-home-destination="${id}">${icon(id)}${esc(capyDestinationName(id))}</button>`).join("")}
    </nav>`}</div>
    ${localItem ? "" : `<span id="webModeHint" class="sr-only"></span>
      <dialog id="webConsent" aria-labelledby="webConsentTitle" aria-describedby="webConsentDetails">
        <h2 id="webConsentTitle">${TH("Allow public web searches?")}</h2>
        <p id="webConsentDetails">${TH("Shield stays on. For live questions and searches, Capy can send your question or search terms to approved search and data providers. Leave private details out of your question. Attached windows, images and temporary chats stay local.")}</p>
        <div class="row">
          <button type="button" class="btn" id="webCancel" autofocus>${TH("Cancel")}</button>
          <button type="button" class="btn go" id="webAllow">${TH("Allow searches")}</button>
        </div>
      </dialog>
      <dialog id="windowContextReview" aria-labelledby="windowContextTitle">
        <h2 id="windowContextTitle">${TH("Add current window")}</h2>
        <p id="windowContextStatus" role="status">${TH("Choose which window to include in your next question.")}</p>
        <p id="windowContextConsent" class="muted" hidden>${TH("Use this window for your next message?")}</p>
        <div class="chat-detail-actions">
          <button type="button" class="btn sm go" id="confirmWindowContext" hidden>${TH("Use window")}</button>
          <button type="button" class="btn sm" id="chooseWindowContext" hidden>${TH("Try again")}</button>
          <button type="button" class="btn sm" id="windowContextPermission" hidden>${TH("Open Mac privacy settings")}</button>
          <button type="button" class="btn sm" id="clearWindowContext" autofocus>${TH("Cancel")}</button>
        </div>
    </dialog>
    <dialog id="chatDetails" aria-labelledby="chatDetailsTitle">
      <div class="chat-details-heading"><h2 id="chatDetailsTitle" tabindex="-1">${TH("Answer details")}</h2>
        <div class="chat-detail-actions">
          <button type="button" class="btn sm" id="chatDetailsDock" aria-pressed="false">${TH("Dock")}</button>
          <button type="button" class="btn sm" id="chatDetailsClose" aria-label="${TH("Close answer details")}">×</button>
        </div></div>
      <section><label for="chatDetailsTurn"><b>${TH("Answer to inspect")}</b></label>
        <input type="search" id="chatDetailsSearch" class="hkrec" aria-label="${TH("Search conversation questions")}" placeholder="${TH("Search questions…")}">
        <select id="chatDetailsTurn" class="hkrec"><option value="latest">${TH("Latest answer")}</option></select>
        <p class="muted" id="chatDetailsAnswer"></p>
        <button type="button" class="btn sm" id="chatDetailsJump">${TH("Jump to answer")}</button>
        <p class="muted" id="chatDetailsSourceStatus" role="status"></p></section>
      <section><h3>${TH("Sources")}</h3>
        <p id="chatDetailsWindow" hidden></p>
        <p class="muted" id="chatDetailsNoSources">${TH("No linked sources for this answer.")}</p>
        <ul id="chatDetailSources" class="chat-detail-sources" hidden></ul></section>
    </dialog>`}
    ${localItem ? "" : `<details id="homeRecent" class="home-recent home-start"><summary>${TH("Recent activity")}</summary><div id="recentbox"></div>
      <section id="chatImageQueue" hidden><h3>${TH("Image jobs")}</h3><ul class="chat-detail-sources"></ul></section>
    </details>`}<p id="chatAnnouncement" class="sr-only" role="status" aria-atomic="true"></p></div>`;
  const q = $("#hubq");
  q.value = draft ?? (localItem ? "" : hub.draft || "");
  let attachmentVersion = 0, attaching = false;
  const attachmentStatus = $("#attachmentStatus");
  q.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); q.form?.requestSubmit(); } });
  if (localItem) return mountLocalComposer(localItem, revision, q, attachmentStatus);
  hub.draft = q.value;
  const windowContext = mountWindowContext(q, revision);
  // A volatile copy only while a normal empty chat is visible. Never use Web Storage for draft text.
  if (window.chrome?.webview?.platform === "macos") {
    const sendDraft = () => window.chrome.webview.postMessage("draft:" + (
      window.capyPrivate === false && window.capyUnlocked && !hub.temporary && !hub.chat.length &&
      !hub.image && !localItem && q.isConnected && !document.hidden ? q.value : ""));
    const clearDraft = () => window.chrome.webview.postMessage("draft:");
    q.addEventListener("input", sendDraft, {signal:windowContext.signal});
    q.form.addEventListener("submit", clearDraft, {capture:true, signal:windowContext.signal});
    windowContext.signal.addEventListener("abort", clearDraft, {once:true});
    $("#chatTemporary").addEventListener("click", clearDraft, {signal:windowContext.signal});
    window.addEventListener("capy-private-start", clearDraft, {signal:windowContext.signal});
  }
  updateDraftSourcePolicy();
  for (const shortcut of main.querySelectorAll("[data-home-destination]")) {
    shortcut.onclick = () => openShellDestination(shortcut.dataset.homeDestination);
  }
  q.addEventListener("input", () => { hub.draft = q.value; syncSendButton(); });
  q.addEventListener("focus", syncSendButton);  // text can arrive without an input event (a capy: link, dictation)
  const recent = document.getElementById("homeRecent");
  const disposeImageQueue = mountRecentImageJobs(recent);
  const details = mountChatDetails();
  const followConversation = watchConversationScroll(() => { details.dispose(); disposeImageQueue(); });
  q.openWindowContext = windowContext.choose;
  q.refreshWindowContext = windowContext.refresh;
  $("#hubscr").hidden = hub.temporary || !!hub.image;
  renderConv();
  const home = main.querySelector(".conversation-home");
  window.addEventListener("capy-overlay-shown", () => {
    if (recent.open) renderRecent();
    if (typeof refreshChatHistory === "function") refreshChatHistory();
  }, {signal:windowContext.signal});
  if (typeof mountChatHistory === "function") mountChatHistory(home, revision, windowContext.signal);
  if (typeof mountOverlayDashboard === "function") mountOverlayDashboard(home, revision, windowContext.signal);
  q.focus();
  // The ⋯ menu closes once one of its commands runs, so focus moves to what the command opened.
  $("#chatMoreMenu").addEventListener("click", event => {
    if (event.target.closest("button") && event.target.closest("#chatMoreMenu")) $("#chatMoreMenu").hidePopover();
  });
  $("#chatNew").onclick = () => {
    if (hub.branches.length && !confirm(T("Start a new chat and close the current branches?"))) return;
    hub.branches.forEach(branch => branch.forEach(stopLive));
    hub.branches = [];
    discardChatFrom(0);
    q.focus({preventScroll:true});
  };
  window.addEventListener("capy-private-start", () => {
    if (q.isConnected) windowContext.forget();
  }, {signal:windowContext.signal});
  $("#chatTemporary").onclick = () => {
    if (hub.chat.length && !hub.temporary) {
      attachmentStatus.textContent = T("Start a new chat before turning on Temporary chat.");
      return;
    }
    if (hub.temporary) { discardChatFrom(0); setImage(null); hub.draft = q.value = ""; }
    hub.temporary = !hub.temporary;
    $(".ov-dash")?.loadFavorites?.(chatUnlocked === true);
    windowContext.forget();
    if (!hub.temporary) windowContext.suggest();
    $("#chatTemporary").setAttribute("aria-pressed", String(hub.temporary));
    $("#hubscr").hidden = hub.temporary || !!hub.image;
    updateDraftSourcePolicy();
    attachmentStatus.textContent = hub.temporary ? T("Temporary chat uses the local model without saved chats, web lookups, or learning.") : T("Temporary chat ended.");
    renderConv();
    if (typeof redrawChatHistory === "function") redrawChatHistory();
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
  // Send turns into Stop while a reply is on its way. Enter never stops a reply and never sends a second question.
  $("#hubsend").addEventListener("click", event => {
    if ($("#hubsend").dataset.state !== "stop") return;
    event.preventDefault();
    stopReply();
  });
  $("#hubform").addEventListener("submit", (e) => {
    e.preventDefault(); const t = q.value.trim();
    if (revision !== navRevision || !q.isConnected) return;
    if (hub.chat.some(message => message.pending)) {
      attachmentStatus.textContent = BUSY_NOTE();
      return;
    }
    if (attaching || (!t && !hub.image)) return;
    if (windowContext.awaitingConfirmation()) return;
    if (!hub.temporary && !window.capySettingUp) localStorage.setItem(FOOTNOTE_SEEN, "1");  // first-run.js: no model yet
    $("#firstRun")?.remove();
    $("#draftSourcePolicy").hidden = true;
    attachmentVersion++;
    attachmentStatus.textContent = "";
    const image = hub.image;
    const source = image ? null : windowContext.selected();
    const shown = image ? null : windowContext.label();
    const context = {hint: image || source ? null : windowContext.hint(),
      label: shown ? `${shown.app} · ${shown.title}` : ""};
    windowContext.clear();
    if (image) setImage(null);
    hub.draft = q.value = "";
    handle(t, hub.mode, false, image, source, context);
    if (q.isConnected) {
      followConversation();
      q.focus({preventScroll: true});
    }
  });
  $("#hubatt").addEventListener("click", () => $("#hubfile").click());
  async function attach(load, pending, failure, name = "") {
    const version = ++attachmentVersion;
    const current = () => version === attachmentVersion && revision === navRevision && q.isConnected;
    const send = $("#hubsend");
    attaching = send.disabled = true;
    windowContext.clear();
    setImage(null);
    attachmentStatus.textContent = pending;
    try {
      const image = await load();
      if (!current()) return;
      if (image === null) { attachmentStatus.textContent = T("Attachment cancelled."); return; }
      if (!/^data:image\/(?:png|jpeg|webp);base64,/i.test(image || "")) throw Error();
      setImage(image, name);
      attachmentStatus.textContent = T("Image attached.");
    } catch {
      if (current()) attachmentStatus.textContent = failure;
    } finally {
      if (current()) {
        attaching = send.disabled = false;
        syncSendButton();
      }
    }
  }
  // Attached images show as a thumbnail chip in the composer: no extra confirmation step.
  const attachFile = file => attach(() => shrinkImage(file), T("Reading image…"), T("Couldn’t read or attach that image."),
    file.name || T("Pasted image"));
  $("#hubfile").addEventListener("change", e => {
    const file = e.target.files[0];
    e.target.value = "";
    if (file) attachFile(file);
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
    if (file.type.startsWith("image/")) attachFile(file);
    else attachmentStatus.textContent = T("Use Files to ask about documents. This attachment accepts images.");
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
      attachmentStatus.textContent = T("Send or clear your current draft before reusing this question.");
      q.focus();
      return;
    }
    hub.draft = q.value = msg.retry.question;
    if (msg.retry.image) setImage(msg.retry.image);
    selectMode(msg.retry.mode, !msg.retry.window);
    // A window question asks about the window again. Its source can be used only once, so Capy checks the
    // current window and you confirm it, as when you first added it.
    if (msg.retry.window) {
      attachmentStatus.textContent = T("Confirm the window to ask about it again.");
      q.openWindowContext();
    }
  });
  const selectMode = (value, focusComposer = true) => {
    hub.mode = value;
    const picker = $("#compactMode");
    picker.dataset.mode = value;
    picker.querySelector("[data-mode-label]").textContent = modeLabel(value);
    picker.firstElementChild.outerHTML = icon(MODE_ICON[value] || "chat");
    for (const choice of $("#answerOptions").querySelectorAll("[data-answer-mode]")) {
      choice.setAttribute("aria-pressed", String(choice.dataset.answerMode === value));
    }
    $(".chat-title").textContent = homeTitle(value);
    q.placeholder = PLACEHOLDER[value] || DEFAULT_PLACEHOLDER;
    $("#answerOptions").hidePopover();
    updateDraftSourcePolicy();
    syncSendButton();
    if (focusComposer) q.focus();
  };
  $("#answerOptions").addEventListener("click", event => {
    const choice = event.target.closest("[data-answer-mode]");
    if (choice) selectMode(choice.dataset.answerMode);
  });
  $("#hubmic").addEventListener("click", micToggle);
  const globe = $("#hubPublicWeb"), consent = $("#webConsent");
  const saveWeb = async (shield, enable) => {
    const key = shield === "on" ? "shield_web" : "web_auto";
    globe.setAttribute("aria-busy", "true");
    updateDraftSourcePolicy();
    try {
      if (enable && shield === "on" && !window.capyUnlocked) {
        try { await requireUnlock(); } catch { return; }
      }
      if (!q.isConnected || $("#shieldIndicator")?.dataset.state !== shield) return;
      const result = await api("/api/prefs/all", {[key]: enable});
      if (result[key] !== enable) throw new Error(T("Could not change web access."));
      if (hub.prefs) hub.prefs[key] = enable;
      if (!enable) hub.web = false;
    } catch (error) {
      if (q.isConnected) reportError(error, attachmentStatus);
    } finally {
      globe.removeAttribute("aria-busy");
      updateDraftSourcePolicy();
      if (q.isConnected) q.focus();
    }
  };
  globe.addEventListener("click", () => {
    const shield = $("#shieldIndicator")?.dataset.state;
    const enable = globe.getAttribute("aria-pressed") !== "true";
    if (enable && shield === "on") showShellDialog(consent);
    else saveWeb(shield, enable);
  });
  $("#webCancel").onclick = () => { consent.close(); q.focus(); };
  $("#webAllow").onclick = () => { consent.close(); saveWeb("on", true); };
  $("#hubdeep").addEventListener("click", () => { hub.deep = !hub.deep; $("#hubdeep").setAttribute("aria-pressed", String(hub.deep)); });
  $("#hubweb").addEventListener("click", () => { hub.web = !hub.web; $("#hubweb").classList.toggle("on", hub.web); $("#hubweb").setAttribute("aria-pressed", String(hub.web)); updateDraftSourcePolicy(); $("#answerOptions").hidePopover(); q.focus(); });
  $("#hubtalk").addEventListener("click", () => showTalk());
  $("#hubspk").addEventListener("click", () => { hub.speak = !hub.speak; localStorage.mrSpeak = hub.speak ? "1" : ""; $("#hubspk").setAttribute("aria-pressed", String(hub.speak)); if (!hub.speak) speechSynthesis.cancel(); });
  const prefs = await preferences;
  if (!prefs || revision !== navRevision || !q.isConnected) return;
  hub.prefs = prefs;
  updateDraftSourcePolicy();
  const today = new Date().toDateString();
  // Not for someone new: the welcome card, with the model's download, comes first.
  if (!skipBriefing && (typeof firstRunDone !== "function" || firstRunDone()) && hr >= 4 && hr < 12 && prefs.briefing_auto !== false && localStorage.mrBriefed !== today) {
    setTimeout(() => {
      if (revision !== navRevision || !q.isConnected || hub.temporary || hub.chat.length || q.value.trim() || hub.image || windowContext.active()) return;
      localStorage.mrBriefed = today;
      handle("Good morning", "auto");  // the server recognizes this English phrase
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
  box.innerHTML = `<span class="muted" role="status">${TH("Loading recent activity…")}</span>`;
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
  const status = await api("/api/status").catch(() => { incomplete = true; return null; });
  if (!current()) return;
  const row = (attr, id, art, name, where) => `<button type="button" class="doc" data-${attr}="${esc(id)}">${art}<span class="body"><span class="name">${esc(name)}</span><span class="where">${esc(where)}</span></span></button>`;
  const cards = [];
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
    (locked ? `<p class="muted">${TH("Unlock Capy to see recent meetings and copies.")}</p>` : "") +
    (incomplete ? `<p role="status">${TH("Some recent activity couldn’t be loaded.")}</p><button type="button" class="btn" data-recent-retry>${TH("Try again")}</button>`
      : !cards.length && !locked ? `<span role="status">${TH("No recent activity.")}</span>` : "");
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
  const globe = $("#hubPublicWeb"), force = $("#hubweb");
  const local = hub.temporary || !!hub.image || $("#windowContextChip")?.dataset.state === "selected" ||
    !["auto", "chat"].includes(hub.mode);
  const ready = !!hub.prefs && (shield === "on" || shield === "off");
  const allowed = ready && (shield === "on" ? hub.prefs.shield_web === true : hub.prefs.web_auto !== false);
  if (globe) {
    globe.disabled = !ready || local || globe.hasAttribute("aria-busy");
    globe.setAttribute("aria-pressed", String(allowed && !local));
    globe.title = local ? T("Web search unavailable for local answers") :
      !ready ? T("Checking web access…") :
      shield === "off" ? (allowed ? T("Automatic web answers on") : T("Automatic web answers off")) :
      !allowed ? T("Public web search off · Turn on with Shield") :
      hub.prefs.web_auto === false ? T("Public web search on · Ask explicitly to search") :
      T("Public web search on · Turn off");
    $("#webModeHint").textContent = globe.title;
    force.disabled = globe.disabled || (shield === "on" && !allowed);
    if (ready && !allowed && shield === "on") hub.web = false;
    force.setAttribute("aria-pressed", String(!!hub.web));
    force.classList.toggle("on", !!hub.web);
  }
  let label = "On-device model";
  if (hub.temporary) label += ". Temporary chat";
  else if ($("#windowContextChip")?.dataset.state === "selected") label += ". Selected window included";
  else if ($("#windowContextChip")?.dataset.state === "suggested") label += ". Questions about the screen use the window shown";
  else if (shield === "unknown") label += ". Web access unverified";
  else if (local) label += ". Local sources only";
  else if (shield === "on" && !allowed) label += ". Shield restricts web lookups";
  else if (shield === "on") label += ". Shield on · Public search allowed";
  else if (hub.web) label += ". Web sources requested";
  else label += allowed ? ". Public lookups may use the web" : ". Automatic web answers off";
  status.textContent = label;
  const menu = $("#answerSourcePolicy");
  if (menu) menu.textContent = label;
}
window.addEventListener("capy-shield-protection", updateDraftSourcePolicy);
window.addEventListener("capy-web-preferences", event => {
  if (!hub.prefs || $("#hubPublicWeb")?.hasAttribute("aria-busy")) return;
  const {shield_web, web_auto} = event.detail;
  if (shield_web === hub.prefs.shield_web && web_auto === hub.prefs.web_auto) return;
  Object.assign(hub.prefs, {shield_web, web_auto});
  updateDraftSourcePolicy();
});

// One button sends and stops. While a reply is on its way it reads Stop and ends that reply; with nothing to send it
// stays focusable but reads as unavailable.
function syncSendButton() {
  window.setCapyMood?.("thinking", hub.chat.some(message => message.pending));
  const send = $("#hubsend"), q = $("#hubq");
  if (!send || !q || $("#localItemChip")) return;
  const busy = hub.chat.some(message => message.pending);
  const stoppable = hub.chat.some(message => message.pending && message.request && !message.request.signal.aborted);
  const state = stoppable ? "stop" : busy ? "busy" : q.value.trim() || hub.image ? "ready" : "empty";
  if (send.dataset.state === state) return;
  send.dataset.state = state;
  const note = $("#attachmentStatus");
  if (!busy && note?.textContent === BUSY_NOTE()) note.textContent = "";
  send.type = state === "stop" ? "button" : "submit";
  if (state === "stop") {
    send.innerHTML = icon("stop") + TH("Stop");
    send.setAttribute("aria-label", T("Stop reply"));
    send.title = T("Stop reply");
  } else {
    send.innerHTML = SEND_LABEL();
    send.removeAttribute("aria-label");
    send.title = state === "busy" ? T("Capy is still answering") : state === "empty" ? T("Type a question to send") : "";
  }
  if (state === "ready" || state === "stop") send.removeAttribute("aria-disabled");
  else send.setAttribute("aria-disabled", "true");
}

// Stop the reply on its way. The turn keeps what already arrived (text, web cards, citations and sources) and a note
// that it stopped. The stopped turn replaces the running one, so a late result can't paint over it.
function stopReply() {
  const message = hub.chat.findLast(item => item.pending && item.request && !item.request.signal.aborted);
  if (!message) return false;
  const index = hub.chat.indexOf(message);
  message.request.abort();
  clearInterval(message.liveTimer);
  const stopped = {...message, pending:false, request:null, liveTimer:null, stopped:true,
    content:String(message.content || "").replace(/\u2063/g, ""), html:settledHtml(message.html)};
  stopped.spoken = stopped.content;
  hub.chat[index] = stopped;
  const entry = conversationRows.get(message);
  if (entry) conversationRows.set(stopped, entry);
  renderConv(stopped);
  if (typeof watchLive === "function") watchLive(stopped);
  if ($("#chatAnnouncement")) $("#chatAnnouncement").textContent = T("Reply stopped.");
  $("#hubq")?.focus({preventScroll:true});
  return true;
}

// A turn's placeholder ("Preparing a reply…", a spinner) isn't part of the answer once it has stopped or failed.
function settledHtml(html) {
  if (!html) return null;
  return /class="(?:spinner|capythink)"/.test(html) ? null : html;
}

function setImage(dataUrl, name = "") {
  hub.image = dataUrl;
  const slot = $("#hubimg"); if (!slot) return;
  slot.hidden = !dataUrl;
  slot.innerHTML = dataUrl ? `<img alt="${TH("Attached image")}"><span class="composer-attachment-name"></span>
    <button type="button" class="btn ib" aria-label="${TH("Remove image")}" title="${TH("Remove image")}">✕</button>` : "";
  if (typeof dataUrl === "string" && /^data:image\/(?:png|jpeg|webp);base64,/i.test(dataUrl)) {
    slot.querySelector("img").src = dataUrl;
    slot.querySelector(".composer-attachment-name").textContent = name || T("Image");
  }
  slot.querySelector("button")?.addEventListener("click", () => {
    setImage(null);
    $("#attachmentStatus").textContent = T("Image removed.");
    $("#hubatt").focus();
  });
  if ($("#hubscr")) $("#hubscr").hidden = hub.temporary || !!dataUrl;
  $("#hubq")?.refreshWindowContext?.();
  updateDraftSourcePolicy();
  syncSendButton();
}

// A failed turn keeps what already arrived, then says what went wrong with a way to retry.
function failedReply(msg, error, question, mode, image = null) {
  const message = error.message || T("The request failed.");
  msg.spoken = message;
  msg.retry = {question, mode, image, window: !!msg.generation?.windowSource};
  msg.error = message;
  msg.content = String(msg.content || "").replace(/\u2063/g, "");
  msg.html = settledHtml(msg.html);
  renderConv();
}

function discardChatFrom(index) {
  if (index === 0 && typeof chatIds !== "undefined") chatIds.delete(hub.chat);  // what follows is a new chat
  for (const message of hub.chat.splice(index)) {
    message.request?.abort();
    stopLive(message);
  }
  renderConv();
}

let chatUnlocked;
window.syncCapyChatAccess = (unlocked, force = false) => {
  const revoke = force || (chatUnlocked !== false && !unlocked);
  const restored = chatUnlocked === false && unlocked;
  chatUnlocked = unlocked;
  $(".ov-dash")?.syncAccess?.(unlocked);
  if (restored) {
    window.dispatchEvent(new Event("capy-window-context-restored"));
    if (typeof refreshChatHistory === "function") refreshChatHistory();
  }
  if (!revoke) return;
  window.dispatchEvent(new Event("capy-window-context-revoked"));
  $("#capySourcePassage")?.close();
  window.clearCapyWorkspaceFilters?.();
  hub.branches.forEach(branch => branch.forEach(stopLive));
  hub.branches = [];
  if (hub.image) setImage(null);
  const first = hub.chat.findIndex(message => message.privateContext || message.pending);
  if (typeof hideChatHistory === "function") hideChatHistory();
  if (first < 0) { renderConv(); return; }
  ++_voice.gen;
  _voice.audio?.pause();
  window.speechSynthesis?.cancel();
  // Drop follow-ups too, since Capy may have used the private reply as model context.
  discardChatFrom(hub.chat[first].role === "assistant" ? Math.max(0, first - 1) : first);
};

async function handleVision(q, image) {
  const msg = { role: "assistant", content: "", html: `<span class="spinner"></span>Reading the image…`, via: "Vision",
    privateContext: true, pending: true, request: new AbortController(),
    generation: {question:q, image, deep:!!hub.deep, web:!!hub.web} };
  appendChatTurn({ role: "user", content: q, image }, msg);
  await finishAnswer(msg, () => doChat(msg), q, "chat", image, hub.speak);
}

// The Mac app's menu-bar icon badges a reply that finishes while Ask Capy is closed: tell it when one starts and ends.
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
      if ($("#chatAnnouncement")) $("#chatAnnouncement").textContent = stopped ? T("Reply stopped.") : T("Capy’s reply is ready.");
      if (!stopped && readAloud) speak(msg.spoken || msg.content);
    }
    if (hub.chat.includes(msg) && typeof keepCurrentChat === "function") keepCurrentChat();
    const reply = String(msg.spoken || msg.content || "").slice(0, 400);
    islandPost(!stopped && !msg.retry && reply.trim() && hub.chat.includes(msg) ? "answer-done:" + reply : "answer-end");
  }
}
