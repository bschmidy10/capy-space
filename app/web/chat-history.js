"use strict";
// Ask Capy's past chats: every regular chat is kept as it goes (app/chatarchive.py, encrypted with Capy's data key)
// and listed in a sidebar beside the conversation, where you can search, pin, rename, delete and reopen them.
// Temporary chat is never kept. Loaded after overlay-home.js, before the first Ask Capy page is drawn; uses hub.js / app.js / ui.js helpers.
//
// The sidebar docks to the left of the reading column when Ask Capy is wide enough (in the gutter beside it, or with
// the page moved over to make room), and opens as a drawer over the conversation when it isn't (the docked side
// panel, a small window). The Chats button in the chat toolbar opens it
// either way; while it's docked open, its own close button hides it and the Chats button steps aside.

const CHAT_HISTORY_PREF = "capy.chatHistory";   // "closed" hides the docked sidebar; it opens by default
const CHAT_HISTORY_WIDTH = 264;                 // the sidebar and its gap, in CSS pixels
const chatIds = new WeakMap();                  // a conversation (hub.chat or a branch) -> its kept chat's ID
const chatHistory = {saving:null, again:false, rows:[], loaded:false, locked:false, failed:false, load:0};

// Like api(), but a locked Capy answers 423 instead of asking to unlock: keeping a chat and listing chats happen on
// their own, so they never open the unlock sheet.
async function quietApi(path, body) {
  const options = body === undefined ? {headers:{"X-MyRecall":"1"}} : {method:"POST",
    headers:{"Content-Type":"application/json", "X-MyRecall":"1"}, body:JSON.stringify(body)};
  const r = await _fetch(path, {...options, cache:"no-store"});
  if (!r.ok) throw apiError(r.status, await r.text().catch(() => ""));
  return r.json();
}

const chatTitleFrom = messages =>
  (messages.find(m => m.role === "user")?.content || T("Chat")).replace(/\s+/g, " ").trim().slice(0, 80) || T("Chat");

function keptMessages(chat) {
  return chat.filter(m => (m.role === "user" || m.role === "assistant") && !m.pending && !m.error
    && typeof m.content === "string" && m.content.trim()).map(({role, content}) => ({role, content}));
}

// Keep the current chat after each finished answer. One save runs at a time; a later answer saves again after it.
function keepCurrentChat() {
  if (hub.temporary) return null;
  if (chatHistory.saving) { chatHistory.again = true; return chatHistory.saving; }
  const chat = hub.chat, messages = keptMessages(chat);
  if (!messages.some(m => m.role === "assistant")) return null;
  chatHistory.saving = (async () => {
    try {
      const row = await quietApi("/api/chat-archive", {action:"keep", id:chatIds.get(chat) ?? null,
        title:chatTitleFrom(messages), messages});
      if (typeof row?.id === "string") chatIds.set(chat, row.id);
      if (row?.id) refreshChatHistory();
    } catch { /* Locked or full: the chat stays on screen, and the next answer tries again. */ }
    finally {
      chatHistory.saving = null;
      if (chatHistory.again) { chatHistory.again = false; keepCurrentChat(); }
    }
  })();
  return chatHistory.saving;
}

const currentChatId = () => chatIds.get(hub.chat) ?? null;

function chatAge(ts) {
  const d = new Date(ts * 1000), now = new Date();
  if (d.toDateString() === now.toDateString()) return fmtTime(ts);
  const days = Math.round((new Date(now.toDateString()) - new Date(d.toDateString())) / 864e5);
  if (days === 1) return T("Yesterday");
  if (days < 7) return d.toLocaleDateString([], {weekday:"short"});
  return d.toLocaleDateString([], {month:"short", day:"numeric"});
}

function mountChatHistory(home, revision, signal) {
  if (!home || home.querySelector("#chatHistory")) return;
  const aside = document.createElement("aside");
  aside.id = "chatHistory";
  aside.className = "chat-history";
  aside.setAttribute("aria-labelledby", "chatHistoryTitle");
  aside.innerHTML = `<div class="chat-history-head"><h2 id="chatHistoryTitle">${TH("Chats")}</h2>
      <button type="button" class="btn ib sm" data-history-new aria-label="${TH("New chat")}" title="${TH("New chat")}">${icon("compose")}</button>
      <button type="button" class="btn ib sm chat-history-close" data-history-close aria-label="${TH("Close chats")}" title="${TH("Close chats")}">✕</button></div>
    <label class="chat-history-search">${icon("search")}<span class="sr-only">${TH("Search chats")}</span>
      <input type="search" maxlength="200" placeholder="${TH("Search chats")}" autocomplete="off"></label>
    <p class="chat-history-status" role="status"></p>
    <nav class="chat-history-lists" aria-label="${TH("Past chats")}"></nav>`;
  home.prepend(aside);
  const toggle = home.querySelector("#chatHistoryToggle");
  const lists = aside.querySelector(".chat-history-lists"), status = aside.querySelector(".chat-history-status");
  const search = aside.querySelector('input[type="search"]');
  const alive = () => aside.isConnected && navRevision === revision;
  let docked = false, drawerOpen = false;

  // ---- docked or drawer
  const open = () => docked ? localStorage.getItem(CHAT_HISTORY_PREF) !== "closed" : drawerOpen;
  function layout() {
    if (!alive()) { observer.disconnect(); return; }
    const rem = Number.parseFloat(getComputedStyle(document.documentElement).fontSize);
    const reading = Number.parseFloat(getComputedStyle(home).getPropertyValue("--reading-width")) * rem || 704;
    const side = document.body.classList.contains("mac-side-panel");
    // Docked answer details take the space on the right, so the chats open as a drawer while they're docked.
    // It fits beside the reading column when the gutter is wide enough; otherwise the page moves over for it.
    const details = $("#chatDetails"), inspecting = !!details?.open && !details.matches(":modal");
    const gutter = !side && home.clientWidth >= reading + 2 * CHAT_HISTORY_WIDTH;
    const wide = gutter || (!side && !inspecting && home.clientWidth >= reading + CHAT_HISTORY_WIDTH + 32);
    if (wide !== docked) { docked = wide; drawerOpen = false; }
    home.classList.toggle("history-docked", docked && open() && !gutter);
    home.classList.toggle("history-gutter", docked && open() && gutter);
    home.classList.toggle("history-drawer", !docked && open());
    aside.hidden = !open();
    if (toggle) toggle.hidden = docked && open();
    toggle?.setAttribute("aria-expanded", String(open()));
    aside.inert = !open();
  }
  const observer = new ResizeObserver(() => requestAnimationFrame(layout));
  observer.observe(home);
  const inspector = $("#chatDetails");
  const inspectorObserver = new MutationObserver(() => alive() && layout());
  if (inspector) inspectorObserver.observe(inspector, {attributes:true, attributeFilter:["open"]});
  function setOpen(value, focus = true) {
    if (docked) localStorage.setItem(CHAT_HISTORY_PREF, value ? "open" : "closed");
    else drawerOpen = value;
    layout();
    if (value && focus) (search.value || !lists.querySelector("[data-chat-open]") ? search : lists.querySelector('[aria-current="page"]') || lists.querySelector("[data-chat-open]")).focus({preventScroll:true});
    else if (!value && focus && aside.contains(document.activeElement)) toggle?.focus({preventScroll:true});
    if (!value && aside.contains(document.activeElement)) $("#hubq")?.focus({preventScroll:true});
  }
  toggle?.addEventListener("click", () => setOpen(!open()));
  aside.querySelector("[data-history-close]").onclick = () => setOpen(false);
  aside.addEventListener("keydown", event => {
    if (event.key === "Escape" && !docked && drawerOpen && !event.target.closest("input[data-rename]")) {
      event.stopPropagation();
      setOpen(false);
    }
  });
  document.addEventListener("pointerdown", event => {
    if (!alive() || docked || !drawerOpen || aside.contains(event.target) || toggle?.contains(event.target)) return;
    setOpen(false, false);
  }, {capture:true, signal});
  layout();

  // ---- the list
  function draw() {
    if (!alive()) return;
    const query = search.value.trim();
    if (chatHistory.locked) status.textContent = T("Unlock Capy to see your past chats.");
    else if (hub.temporary) status.textContent = T("Temporary chats aren’t kept here.");
    else if (chatHistory.failed) status.textContent = T("Couldn’t load your chats.");
    else if (!chatHistory.loaded) status.textContent = T("Loading chats…");
    else if (!chatHistory.rows.length) status.textContent = query ? T("No chats match “{query}”.", {query}) : T("Your chats show up here after Capy answers.");
    else status.textContent = "";
    const unlock = chatHistory.locked ? `<button type="button" class="btn sm" data-history-unlock>${TH("Unlock")}</button>` : "";
    const current = currentChatId();
    const row = chat => `<li class="chat-history-row${chat.pinned ? " pinned" : ""}" data-chat-id="${esc(chat.id)}">
        <button type="button" class="chat-history-open" data-chat-open="${esc(chat.id)}"${chat.id === current ? ' aria-current="page"' : ""}
          title="${esc(chat.title)}"><span class="chat-history-title">${chat.pinned ? `<span class="chat-history-pin" aria-label="${TH("Pinned")}">${icon("pin")}</span>` : ""}<span>${esc(chat.title)}</span></span>
          <span class="chat-history-time">${esc(chatAge(chat.saved_at))}</span></button>
        <button type="button" class="btn ib sm chat-history-more" popovertarget="chatHistoryMenu-${esc(chat.id)}"
          aria-label="${esc(T("More options for {title}", {title:chat.title}))}" title="${TH("Pin, rename or delete")}">${icon("more")}</button>
        <div class="answer-options chat-history-menu" id="chatHistoryMenu-${esc(chat.id)}" popover="auto" role="group" aria-label="${TH("Chat options")}">
          <button type="button" data-chat-action="pin" data-id="${esc(chat.id)}">${icon("pin")}${chat.pinned ? TH("Unpin") : TH("Pin")}</button>
          <button type="button" data-chat-action="rename" data-id="${esc(chat.id)}">${icon("rename")}${TH("Rename")}</button>
          <button type="button" data-chat-action="copy" data-id="${esc(chat.id)}">${icon("copy")}${TH("Copy transcript")}</button>
          <button type="button" data-chat-action="delete" data-id="${esc(chat.id)}">${icon("trash")}${TH("Delete")}</button>
        </div></li>`;
    const pinned = chatHistory.rows.filter(c => c.pinned), recent = chatHistory.rows.filter(c => !c.pinned);
    const group = (id, label, rows) => rows.length ? `<h3 id="${id}">${label}</h3><ul aria-labelledby="${id}">${rows.map(row).join("")}</ul>` : "";
    const focused = document.activeElement?.closest?.("[data-chat-id]")?.dataset.chatId;
    lists.innerHTML = unlock + (hub.temporary || chatHistory.locked ? "" :
      group("chatHistoryPinned", TH("Pinned"), pinned) + group("chatHistoryRecent", query ? TH("Matches") : TH("Recent"), recent));
    if (focused) lists.querySelector(`[data-chat-open="${CSS.escape(focused)}"]`)?.focus({preventScroll:true});
  }
  async function load() {
    if (!alive()) return;
    if (chatUnlocked === false) return hideChatHistory();
    const version = ++chatHistory.load, query = search.value.trim();
    try {
      const rows = await quietApi("/api/chat-archive" + (query ? "?q=" + encodeURIComponent(query) : ""));
      if (!alive() || version !== chatHistory.load) return;
      chatHistory.rows = Array.isArray(rows) ? rows : [];
      chatHistory.locked = chatHistory.failed = false;
    } catch (error) {
      if (!alive() || version !== chatHistory.load) return;
      chatHistory.rows = [];
      chatHistory.locked = error?.status === 423;
      chatHistory.failed = !chatHistory.locked;
    }
    chatHistory.loaded = true;
    draw();
    window.dispatchEvent(new Event("capy-pins-changed"));
  }
  aside.openSaved = openChat;
  aside.reload = load;
  aside.redraw = draw;
  let typing = 0;
  signal.addEventListener("abort", () => {
    observer.disconnect();
    inspectorObserver.disconnect();
    clearTimeout(typing);
  }, {once:true});
  search.addEventListener("input", () => { clearTimeout(typing); typing = setTimeout(load, 200); });
  load();

  // ---- open, pin, rename, copy, delete
  async function openChat(id) {
    if (id === currentChatId()) { if (!docked) setOpen(false); $("#hubq")?.focus({preventScroll:true}); return; }
    if (hub.chat.some(m => m.pending)) { status.textContent = BUSY_NOTE(); return; }
    if (hub.branches.length && !confirm(T("Open this chat and close the current branches?"))) return;
    try {
      const grant = new AbortController();
      const revoke = () => grant.abort();
      window.addEventListener("capy-window-context-revoked", revoke, {once:true});
      const chat = await api("/api/chat-archive?id=" + encodeURIComponent(id))
        .finally(()=>window.removeEventListener("capy-window-context-revoked", revoke));
      if (grant.signal.aborted || !alive() || hub.chat.some(m => m.pending)) return;
      if (hub.temporary) $("#chatTemporary")?.click();
      hub.branches = [];
      discardChatFrom(0);
      hub.chat.push(...chat.messages.map(m => ({...m, question: m.role === "user" ? m.content : undefined, privateContext:true})));
      chatIds.set(hub.chat, id);
      renderConv();
      draw();
      if (!docked) setOpen(false, false);
      $("#chatAnnouncement").textContent = T("Opened “{title}”.", {title:chat.title});
      $("#hubq")?.focus({preventScroll:true});
    } catch (error) {
      if (alive()) status.textContent = error?.status === 404 ? T("That chat is no longer available.") : T("Couldn’t open that chat.");
      if (error?.status === 404) load();
    }
  }
  function rename(id) {
    const item = lists.querySelector(`[data-chat-id="${CSS.escape(id)}"]`), chat = chatHistory.rows.find(c => c.id === id);
    if (!item || !chat) return;
    const form = document.createElement("form");
    form.className = "chat-history-rename";
    form.innerHTML = `<input data-rename maxlength="100" required aria-label="${TH("Chat title")}">`;
    const input = form.firstElementChild;
    input.value = chat.title;
    item.replaceChildren(form);
    input.focus();
    input.select();
    let done = false;
    const finish = async save => {
      if (done) return;
      done = true;
      const title = input.value.trim();
      if (save && title && title !== chat.title) {
        try {
          await api("/api/chat-archive", {action:"rename", id, title});
          status.textContent = T("Chat renamed.");
        } catch { status.textContent = T("Couldn’t rename that chat."); }
      }
      await load();
      lists.querySelector(`[data-chat-open="${CSS.escape(id)}"]`)?.focus({preventScroll:true});
    };
    form.addEventListener("submit", event => { event.preventDefault(); finish(true); });
    input.addEventListener("keydown", event => {
      if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); finish(false); }
    });
    input.addEventListener("blur", () => finish(true));
  }
  lists.addEventListener("click", async event => {
    if (event.target.closest("[data-history-unlock]")) {
      try { await requireUnlock(); } catch { return; }
      return load();
    }
    const opener = event.target.closest("[data-chat-open]");
    if (opener) return openChat(opener.dataset.chatOpen);
    const button = event.target.closest("[data-chat-action]");
    if (!button) return;
    const {chatAction: action, id} = button.dataset;
    button.closest("[popover]")?.hidePopover();
    const chat = chatHistory.rows.find(c => c.id === id);
    if (!chat) return;
    try {
      if (action === "rename") return rename(id);
      if (action === "pin") {
        await api("/api/chat-archive", {action:"pin", id, pinned:!chat.pinned});
        status.textContent = chat.pinned ? T("Chat unpinned.") : T("Chat pinned.");
      } else if (action === "copy") {
        const saved = await api("/api/chat-archive?id=" + encodeURIComponent(id));
        await navigator.clipboard.writeText(saved.messages.map(m => (m.role === "user" ? T("You") : "Capy") + ": " + m.content).join("\n\n"));
        status.textContent = T("Transcript copied.");
        return;
      } else if (action === "delete") {
        if (!confirm(T("Delete this saved conversation? You can restore it from Recently deleted for 7 days."))) return;
        await api("/api/chat-archive", {action:"delete", id});
        if (currentChatId() === id) chatIds.delete(hub.chat);
        status.textContent = T("Saved chat moved to Recently deleted.");
      }
      await load();
      lists.querySelector(`[data-chat-open="${CSS.escape(id)}"]`)?.focus({preventScroll:true});
      if (action === "delete") (lists.querySelector("[data-chat-open]") || search).focus({preventScroll:true});
    } catch (error) {
      status.textContent = error?.status === 423 ? T("Unlock Capy to change your chats.") : T("Couldn’t change that chat.");
    }
  });
  aside.querySelector("[data-history-new]").onclick = () => {
    $("#chatNew")?.click();
    if (!docked) setOpen(false, false);
  };
}

function hideChatHistory() {
  ++chatHistory.load;
  chatHistory.rows = [];
  chatHistory.locked = true;
  redrawChatHistory();
}
function refreshChatHistory() { $("#chatHistory")?.reload?.(); }
function redrawChatHistory() { $("#chatHistory")?.redraw?.(); }
