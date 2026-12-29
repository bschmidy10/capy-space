"use strict";
// Capy Space hub, part 3 of 5: the conversation: window context, chat details, rendering turns and answers.
// Loaded after hub-voice.js.

// ---------------------------------------------------------------- conversation + routing
// What a window holds, for the questions Capy suggests about it: the app decides, and a browser's title can say more
// ("Inbox - Gmail", "lease.pdf"). Windows reports program names (msedge.exe, WINWORD.EXE).
function windowKind(app, title) {
  const a = String(app || "").toLowerCase().replace(/\.exe$/, ""), t = String(title || "").toLowerCase();
  if (/\b(safari|chrome|chromium|msedge|edge|firefox|arc|brave|opera|vivaldi|orion|duckduckgo|zen)\b/.test(a)) {
    if (/\b(gmail|outlook|proton mail|slack|microsoft teams|messenger|discord|whatsapp|telegram)\b/.test(t)) return "message";
    if (/\.pdf\b|\bgoogle docs\b/.test(t)) return "document";
    if (/\bgoogle sheets\b/.test(t)) return "sheet";
    return "page";
  }
  if (/\b(mail|outlook|olk|messages|slack|teams|ms-teams|discord|whatsapp|telegram|signal|spark|thunderbird)\b/.test(a)) return "message";
  if (/\b(xcode|visual studio|devenv|code|cursor|terminal|windowsterminal|powershell|cmd|iterm2?|warp|ghostty|intellij|idea64|idea|pycharm(64)?|android studio|studio64|zed|sublime text)\b/.test(a)) return "code";
  if (/\b(excel|numbers)\b/.test(a) || /\.(xlsx?|csv|numbers)\b/.test(t)) return "sheet";
  if (/\b(preview|acrobat|acrord32|pages|word|winword|notion|obsidian|bear|notes|textedit|notepad|onenote)\b/.test(a) ||
      /\.(pdf|docx?|pages)\b/.test(t)) return "document";
  return "";
}

function openWindowContext() {
  if (!$("#hubq")?.openWindowContext) {
    hub.mode = "auto";
    hub.navFrom = null;
    showHome(null, true);
  }
  $("#hubq")?.openWindowContext?.();
}

function mountWindowContext(composer, revision) {
  const home = composer.closest(".conversation-home");
  const chip = $("#windowContextChip"), label = $("#windowContextLabel"), actions = $("#windowContextActions");
  const review = $("#windowContextReview"), status = $("#windowContextStatus");
  const retry = $("#chooseWindowContext"), confirm = $("#confirmWindowContext"), cancel = $("#clearWindowContext");
  const permission = $("#windowContextPermission"), consent = $("#windowContextConsent");
  const pick = $("#hubscr"), pickLabel = pick.querySelector("span");
  const events = new AbortController(), signal = events.signal;
  const bridge = window.chrome?.webview;
  let candidate = null, selected = null, generation = 0, checking = false;
  // The window behind Capy, shown in the chip before you add anything: a question about the screen ("summarize this
  // page") goes with it unless you remove it. Only its name is read here, never its pixels.
  let suggested = null, dismissed = false, suggesting = 0;
  const note = chip.querySelector(".window-context-label span"), remove = chip.querySelector("button");

  function showSelection() {
    const auto = !selected && !!suggested && !dismissed && !hub.temporary && !hub.image;
    chip.hidden = !selected && !auto;
    actions.hidden = !selected;
    chip.classList.toggle("auto", auto);
    chip.dataset.state = selected ? "selected" : auto ? "suggested" : "";
    const shown = selected || (auto ? suggested : null);
    label.textContent = shown ? `${shown.app} · ${shown.title}` : "";
    note.textContent = selected ? T("Included for the next message") : T("Goes with questions about this window");
    remove.textContent = selected ? T("Remove") : "✕";
    remove.setAttribute("aria-label", selected ? T("Remove window context") : T("Don’t use this window"));
    remove.title = selected ? "" : T("Don’t use this window");
    window.dispatchEvent(new CustomEvent("capy-window-suggestion", {detail: shown ? {app:shown.app, title:shown.title} : null}));
    pickLabel.textContent = pick.title = selected ? T("Change window") : T("Add current window");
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
  function forget() {
    ++suggesting;
    suggested = null;
    home.querySelector("#firstRun")?.remove();
    clear();
  }
  // Locked or unprotected: the window's name goes, but someone new still needs the card (the model's download progress,
  // or the way to unlock).
  function withhold() {
    forget();
    if (!composer.isConnected || !capyOnScreen() || hub.temporary || window.capyPrivate) return;
    const result = chatUnlocked === false ? {locked:true, reason:T("Unlock Capy to choose a window.")} : null;
    if (typeof mountFirstRun === "function") mountFirstRun(home, revision, result, suggest);
  }
  async function suggest() {
    const request = ++suggesting;
    if (!capyOnScreen() || signal.aborted || hub.temporary || window.capyPrivate) return;
    let result = null;
    try {  // _fetch: a locked Capy suggests nothing rather than asking to unlock
      const r = await _fetch("/api/context/window", {cache:"no-store", headers:{"X-MyRecall":"1"}});
      result = r.ok ? await r.json() : null;
    } catch { /* no suggestion */ }
    if (request !== suggesting || signal.aborted || !composer.isConnected || !capyOnScreen() || hub.temporary || window.capyPrivate) return;
    if (chatUnlocked === false && result?.source) return;
    // One preview supplies both the chip and the welcome card. Never retain the old single-use source.
    home.querySelector("#firstRun")?.remove();
    if (typeof mountFirstRun === "function") mountFirstRun(home, revision, result, suggest);
    suggested = result?.source && result.app ? {app:String(result.app), title:String(result.title || "")} : null;
    showSelection();
  }
  async function choose() {
    if (checking || document.hidden || signal.aborted) return;
    candidate = null;
    confirm.hidden = consent.hidden = retry.hidden = permission.hidden = true;
    if (hub.temporary || hub.image) {
      status.textContent = hub.temporary ? T("End Temporary chat to use a window.") : T("Remove your image attachment to use a window.");
      if (!review.open) showShellDialog(review);
      return;
    }
    const request = ++generation;
    checking = true;
    status.textContent = T("Checking the current window…");
    if (!review.open) showShellDialog(review);
    const current = () => request === generation && !signal.aborted && review.open;
    try {
      let result = await api("/api/context/window");
      if (!current()) return;
      if (result.locked) {
        await requireUnlock();
        if (current()) result = await api("/api/context/window");
      }
      if (!current()) return;
      candidate = result.source ? result : null;
      status.textContent = candidate ? `${candidate.app} · ${candidate.title}` : result.reason || T("Capy couldn’t identify a window.");
      permission.hidden = !(result.permission === "screen" && bridge?.platform === "macos");
    } catch {
      if (current()) status.textContent = T("Window context is unavailable. Try again.");
    } finally {
      if (current()) {
        checking = false;
        confirm.hidden = consent.hidden = !candidate;
        retry.hidden = !!candidate;
        if (review.contains(document.activeElement)) (candidate ? confirm : retry).focus({preventScroll:true});
      }
    }
  }
  const handoff = event => {
    if (event.data?.type === "hide") forget();
  };
  window.addEventListener("capy-overlay-shown", () => { dismissed = false; suggest(); }, {signal});
  const observer = new MutationObserver(() => {
    if (composer.isConnected) return;
    closeReview();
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
  remove.onclick = () => {
    if (selected) clear(); else { dismissed = true; showSelection(); }
    composer.focus({preventScroll:true});
  };
  actions.onclick = event => {
    const action = event.target.closest("[data-context-question]");
    if (!action || !selected) return;
    if (composer.value.trim()) {
      $("#attachmentStatus").textContent = T("Send or clear your draft before starting another question.");
      return;
    }
    hub.draft = composer.value = action.dataset.contextQuestion;
    syncSendButton();
    composer.focus({preventScroll:true});
  };
  document.addEventListener("visibilitychange", () => {
    // WKWebView can deliver "show" before the page becomes visible. Retry the passive
    // suggestion here, never the explicit Add current window dialog.
    if (document.hidden) forget();
    else { dismissed = false; suggest(); }
  }, {signal});
  window.addEventListener("capy-shield-protection", event => {
    if (!event.detail?.healthy || chatUnlocked === false) return withhold();
    forget();
    suggest();
  }, {signal});
  window.addEventListener("capy-window-context-restored", suggest, {signal});
  window.addEventListener("capy-window-context-revoked", withhold, {signal});
  bridge?.addEventListener("message", handoff);
  suggest();
  return {signal, choose, clear, forget, suggest, refresh: showSelection, active: () => review.open || !!selected,
    awaitingConfirmation: () => review.open, selected: () => selected?.source || null,
    label: () => (selected || (chip.dataset.state === "suggested" ? suggested : null)),
    hint: () => chip.dataset.state === "suggested" ? {...suggested} : null};
}

const chatDetailsState = new WeakMap();
const conversationNames = new WeakMap();  // a conversation (hub.chat or a branch) -> its stable branch name
let branchSerial = 0;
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
    // Answer details opens from the ⋯ menu, which has closed by now: return focus to that menu's button.
    $("#chatMore").focus({preventScroll:true});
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
  dock.title = T("Keep answer details beside the conversation on wide displays");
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
    catch { status.textContent = T("Couldn’t open this source."); }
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
    if (action === "follow" && !answer.pending && !hub.temporary) return capyWork.follow(answer.content);
    if (action === "remind" && !answer.pending) {
      if (row.querySelector(".answer-reminder").hidden) openAnswerReminder(answer, row);
      else closeAnswerReminder(row);
    } else if (action === "remind-cancel") {
      closeAnswerReminder(row);
    } else if (action === "draft" && answer.content && !answer.pending) {
      const q = $("#hubq");
      if (!q || hub.chat.some(message => message.pending)) return;
      if (q.value.trim()) {
        report(T("Send or clear your current draft first."));
        q.focus({preventScroll:true});
        return;
      }
      const latest = answer === hub.chat.findLast(message => message.role === "assistant");
      const excerpt = answer.content.replace(/\u2063/g, "").replace(/\s+/g, " ").trim().slice(0, 600);
      hub.draft = q.value = latest ? T("Draft a reply I can send, based on your answer.")
        : T("Draft a reply I can send, based on this: {answer}", {answer: excerpt});
      q.form?.requestSubmit();
    } else if (action === "open" && !answer.pending) {
      try {
        const message = await openAnswerTarget(answer);
        if (message && row.isConnected) report(message);
      } catch (error) { if (row.isConnected) report(error.message || T("Couldn’t open this source.")); }
    } else if (action === "sources") {
      picker.value = String(hub.chat.indexOf(answer));
      updateChatDetails();
      open();
      $("#chatDetailsTitle").focus({preventScroll:true});
    } else if (action === "copy" && answer.content?.trim()) {
      let message = T("Answer text copied.");
      try { await navigator.clipboard.writeText(answer.content.replace(/\u2063/g, "").trim()); }
      catch { message = T("Couldn’t copy the answer text."); }
      if (row.isConnected) report(message);
    } else if (action === "regenerate" && answer.generation && !answer.generation.windowSource && !answer.pending && answer === hub.chat.at(-1)) {
      $("#hubq").focus({preventScroll:true});
      restartChatAnswer(answer);
    } else if (action === "branch" && answer.content && !hub.temporary && !hub.chat.some(message => message.pending)) {
      if (hub.branches.length >= 6) {
        report(T("Save or start a new conversation before making another branch."));
        return;
      }
      if (!hub.branches.length) branchSerial = 0;
      if (!conversationNames.has(hub.chat)) conversationNames.set(hub.chat, T("Original conversation"));
      hub.branches.push(hub.chat);
      hub.chat = hub.chat.slice(0, hub.chat.indexOf(answer) + 1).map(message => ({...message, liveTimer:null}));
      conversationNames.set(hub.chat, T("Branch {number}", {number: ++branchSerial}));
      picker.value = "latest";
      renderConv();
      hub.chat.forEach(watchLive);  // the copy's live scores keep refreshing too
      $("#hubq").focus({preventScroll:true});
      announcement.textContent = T("Branch started. Use the conversation selector to return to the original.");
    } else if (action === "copy-markdown" && answer.content && !answer.pending) {
      let message = "Question, answer and sources copied as Markdown.";
      try { await navigator.clipboard.writeText(chatAnswerMarkdown(answer).markdown); }
      catch { message = T("Couldn’t copy the answer."); }
      if (row.isConnected) report(message);
    } else if (action === "notes" && answer.content && !answer.pending) {
      report(T("Sending to Apple Notes…"));
      let message = T("Added to Apple Notes, in the Capy Space folder.");
      try { await api("/api/export/notes", chatAnswerMarkdown(answer)); }
      catch (error) { message = error.message || T("Couldn’t reach Apple Notes. Try again."); }
      if (row.isConnected) report(message);
    } else if (action === "export" && answer.content && !answer.pending && !hub.temporary) {
      exportChatAnswer(answer);
      report(T("Markdown export requested."));
    } else if (action === "pin") {
      answer.pinned = !answer.pinned;
      state.turnCount = -1;
      if (answer.pinned) picker.value = String(hub.chat.indexOf(answer));
      updateChatDetails();
      syncAnswerActions(answer, row);
      report(answer.pinned ? T("Answer pinned.") : T("Answer unpinned."));
    }
  });
  const observer = new ResizeObserver(layout);
  observer.observe(home);
  state.layout = layout;
  return {dispose: () => observer.disconnect()};
}

function chatAnswerMarkdown(answer) {
  const prior = hub.chat[hub.chat.indexOf(answer) - 1];
  const web = (answer.web?.sources || []).filter(source => /^https?:\/\/[^\s<>]+$/i.test(source.url));
  const local = (answer.evidence || []).map(source => `${source.label || source.type}${source.page ? ` · page ${source.page}` : ""}`);
  const refs = web.map(source => `${source.title || source.site || T("Web source")} <${source.url}>`).concat(local);
  const markdown = [`## You\n\n${prior?.content || ""}`, `## Capy\n\n${answer.content}`,
    ...(refs.length ? ["### Sources\n\n" + refs.map(ref => "- " + ref.replace(/[\r\n]/g, " ")).join("\n")] : [])].join("\n\n");
  return {markdown, title: (prior?.content || T("Capy answer")).replace(/\s+/g, " ").trim().slice(0, 80)};
}

function exportChatAnswer(answer) {
  const {markdown} = chatAnswerMarkdown(answer);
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
    if (!recent.open || !recent.offsetParent || queueRequest) return;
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
  const timer = schedulePoll(poll, 5000);  // paused while Capy is hidden
  recent.ontoggle = () => { if (recent.open) { renderRecent(); poll(); } };
  return () => timer.stop();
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
      const question = hub.chat[i - 1]?.content?.trim().replace(/\s+/g, " ") || T("Image question");
      if (search && !question.toLowerCase().includes(search) && String(i) !== selected) continue;
      const label = question.length > 64 ? question.slice(0, 64) + "…" : question;
      const choice = `<option value="${i}">${Math.ceil(i / 2)}. ${esc(label)}</option>`;
      (hub.chat[i].pinned ? pinned : options).push(choice);
    }
    picker.innerHTML = '<option value="latest">Latest answer</option>' +
      (pinned.length ? `<optgroup label="${TH("Pinned answers")}">${pinned.join("")}</optgroup>` : "") + options.join("");
    picker.value = hub.chat[Number(selected)]?.role === "assistant" ? selected : "latest";
    state.turnCount = hub.chat.length;
  }
  const answer = inspectedAnswer(picker);
  if (state.answer !== answer) {
    $("#chatDetailsSourceStatus").textContent = "";
    state.answer = answer;
  }
  const provider = $("#chatDetailsAnswer");
  const via = [answer?.via, answer?.workLabel].filter(Boolean).join(" · ") || (answer?.pending ? T("Answer in progress…") : "");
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
  const copy = action("copy");
  copy.hidden = !!message.pending || !message.content?.trim();
  action("export").disabled = !message.content || message.pending || hub.temporary;
  action("copy-markdown").disabled = !message.content || message.pending;
  action("notes").disabled = !message.content || message.pending;
  action("regenerate").hidden = !message.generation || !!message.generation.windowSource ||
    message.pending || message !== hub.chat.at(-1);
  const pin = action("pin");
  const pinLabel = message.pinned ? T("Unpin answer") : T("Pin answer");
  if (pin.textContent !== pinLabel) pin.textContent = pinLabel;
  syncNextSteps(message, row);
}

// ---------------------------------------------------------------- next steps under a finished answer
// Add reminder, Draft reply, Open in app and Save to Notes (DESIGN.md). Each shows only where it works on this
// computer, and nothing leaves Capy until the button is pressed (a reminder's text is confirmed first).
let nextStepTargets = null, nextStepRequest = null;
function loadNextStepTargets() {
  if (nextStepTargets || nextStepRequest || typeof exportTargets !== "function") return;
  nextStepRequest = exportTargets().then(targets => {
    nextStepTargets = targets || {};
    if (hub.chat.some(message => message.role === "assistant")) renderConv();
  }, () => { nextStepRequest = null; });
}

// What "Open" opens: the first local source that can open in its own app, else the first web source.
function answerOpenTarget(message) {
  const targets = nextStepTargets || {};
  for (const source of message.evidence || []) {
    if (source.type === "file" && Number.isInteger(source.id)) {
      return {source, label: T("Open {name}", {name: sourceTitle(source)})};
    }
    if (source.type === "screen" && targets.open_app && source.app && Number.isInteger(source.id)) {
      return {source, label: T("Open {name}", {name: source.app})};
    }
    if (source.type === "meeting") return {source, label: T("Open meeting")};
  }
  const web = (message.web?.sources || []).find(source => /^https?:\/\//i.test(source.url || ""));
  if (web) return {url: web.url, label: T("Open {name}", {name: (web.site || T("Web source")).replace(/^www\./, "")})};
  return null;
}

function syncNextSteps(message, row) {
  const next = row.querySelector(".answer-next");
  if (!next) return;
  loadNextStepTargets();
  const targets = nextStepTargets || {};
  const ready = !message.pending && !message.error && !!message.content?.trim() && !message.briefing && !message.alert;
  next.hidden = !ready;
  const step = name => next.querySelector(`[data-answer-action="${name}"]`);
  step("remind").hidden = !targets.reminders || hub.temporary;
  step("notes").hidden = !targets.apple_notes || hub.temporary;
  const open = step("open"), target = ready ? answerOpenTarget(message) : null;
  open.hidden = !target;
  const label = target?.label.length > 48 ? target.label.slice(0, 47) + "…" : target?.label || "";
  if (open.lastElementChild.textContent !== label) open.lastElementChild.textContent = label;
  if (target?.label) open.title = target.label;
  if (!ready) row.querySelector(".answer-reminder").hidden = true;
}

// The reminder Capy suggests: the answer's first sentence, without citations or Markdown. The person edits it.
function suggestedReminder(answer) {
  const plain = String(answer.content || "").replace(/\u2063/g, "").replace(/```[\s\S]*?```/g, " ")
    .replace(/\s*\[(\d{1,2}(?:\s*,\s*\d{1,2})*)\]/g, "").replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/[*_`#>|]/g, "").replace(/\s+/g, " ").trim();
  const sentence = (plain.match(/^.+?[.!?](?=\s|$)/) || [plain])[0].trim();
  return sentence.length > 120 ? sentence.slice(0, 119).trimEnd() + "…" : sentence;
}

function openAnswerReminder(answer, row) {
  const form = row.querySelector(".answer-reminder"), input = form.querySelector("input");
  const target = nextStepTargets?.reminders || T("Reminders");
  form.querySelector("label").textContent = T("Remind me to");
  form.querySelector("[type=submit]").textContent = T("Add to {app}", {app: target});
  if (form.hidden) input.value = suggestedReminder(answer);
  form.hidden = false;
  row.querySelector('[data-answer-action="remind"]').setAttribute("aria-expanded", "true");
  input.focus({preventScroll:true});
  input.select();
}

function closeAnswerReminder(row) {
  row.querySelector(".answer-reminder").hidden = true;
  const button = row.querySelector('[data-answer-action="remind"]');
  button.setAttribute("aria-expanded", "false");
  button.focus({preventScroll:true});
}

async function addAnswerReminder(row) {
  const answer = hub.chat[Number(row.dataset.turn)];
  const form = row.querySelector(".answer-reminder"), input = form.querySelector("input");
  const task = input.value.replace(/\s+/g, " ").trim();
  if (!answer || !task || form.dataset.busy) return;
  const question = hub.chat[hub.chat.indexOf(answer) - 1]?.content || "";
  const feedback = row.querySelector(".answer-tools output");
  form.dataset.busy = "1";
  form.querySelector("[type=submit]").disabled = true;
  let message;
  try {
    message = (await api("/api/answers/reminder", {task, notes: question ? T("You asked Capy: {question}", {question}) : ""})).message;
    closeAnswerReminder(row);
  } catch (error) { message = error.message || T("Couldn’t add the reminder."); }
  finally {
    delete form.dataset.busy;
    form.querySelector("[type=submit]").disabled = false;
  }
  if (row.isConnected) feedback.textContent = message || T("Reminder added.");
}

async function openAnswerTarget(answer) {
  const target = answerOpenTarget(answer);
  if (!target) return null;
  if (target.url) {
    const r = await _fetch("/api/open-source-link", {method:"POST",
      headers:{"X-MyRecall":"1","Content-Type":"application/json"}, body:JSON.stringify({url:target.url})});
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || T("The source could not be opened."));
    return null;
  }
  const source = target.source;
  if (source.type === "file") {
    await api("/api/files/open", {id:source.id, page:source.page || 0});
    return T("Opened {name}.", {name: sourceTitle(source)});
  }
  if (source.type === "screen") {
    await api("/api/answers/open-app", {id:source.id});
    return T("Opened {name}.", {name: source.app});
  }
  await openSourceMoment(source);
  return null;
}

function renderReply(message, entry) {
  const content = aiBody(message);
  syncAnswerActions(message, entry.row);
  if (content === entry.content) return;
  const bubble = entry.row.querySelector(".msg.ai");
  // The reply's first words fade in once, where "Preparing a reply…" stood; the rest streams in steadily.
  const writing = content.includes('class="capythink"');
  if (entry.writing && !writing && matchMedia("(prefers-reduced-motion: no-preference)").matches) {
    bubble.classList.add("reply-enter");
    const settle = event => {
      if (event.target !== bubble) return;
      bubble.classList.remove("reply-enter");
      bubble.removeEventListener("animationend", settle);
    };
    bubble.addEventListener("animationend", settle);
  }
  entry.writing = writing;
  bubble.innerHTML = content;
  entry.content = content;
  if (message.settingCards) wireSettingCards(bubble);
}

function appendChatTurn(question, answer) {
  hub.chat.push(question, answer);
  renderConv(null, question);
}

function renderConv(changed = null, newQuestion = null) {
  window.setCapyMood?.("thinking", hub.chat.some(message => message.pending));
  const c = $("#conv"); if (!c) return;
  if (newQuestion) c.querySelector(".new-question")?.classList.remove("new-question");
  const home = c.closest(".home-hub");
  const inChat = hub.chat.length > 0;
  if (home.classList.contains("in-chat") !== inChat) {
    home.classList.toggle("in-chat", inChat);
    chatDetailsState.get($("#chatDetails"))?.layout();
  }
  syncSendButton();
  const branches = $("#chatBranches");
  if (branches) {
    branches.hidden = hub.temporary || !hub.branches.length;
    branches.disabled = hub.chat.some(message => message.pending);
    // Each conversation keeps its own name ("Original conversation", "Branch 1"...) however often you switch.
    const name = chat => conversationNames.get(chat) || T("Conversation");
    const labels = [T("Current: {name}", {name: name(hub.chat)}), ...hub.branches.map(name)];
    if ([...branches.options].map(o => o.text).join("\n") !== labels.join("\n")) {
      branches.replaceChildren(new Option(labels[0], ""), ...hub.branches.map((chat, i) => new Option(labels[i + 1], i)));
    }
    branches.value = "";
  }
  if (typeof redrawChatHistory === "function" && !changed) redrawChatHistory();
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
        ? (m.image ? `<img class="msgimg" src="${esc(m.image)}" alt="${TH("Attached image")}">` : "") + esc(m.content)
        : `<div class="msg ai" id="m${i}" role="group" aria-label="Answer ${Math.ceil(i / 2)} from Capy" tabindex="-1"></div>
          <div class="answer-next" role="group" aria-label="${TH("Next steps for answer {n}", {n: Math.ceil(i / 2)})}" hidden>
            <button type="button" class="answer-step" data-answer-action="remind" aria-expanded="false" hidden>${icon("bell")}${TH("Add reminder")}</button>
            <button type="button" class="answer-step" data-answer-action="draft">${icon("compose")}${TH("Draft reply")}</button>
            <button type="button" class="answer-step" data-answer-action="open" hidden>${icon("popout")}<span></span></button>
            <button type="button" class="answer-step" data-answer-action="notes" hidden>${icon("note")}${TH("Save to Notes")}</button>
          </div>
          <form class="answer-reminder" hidden>
            <label for="answerReminder${i}"></label>
            <input id="answerReminder${i}" maxlength="200" autocomplete="off" required>
            <button type="submit" class="btn sm primary"></button>
            <button type="button" class="btn sm" data-answer-action="remind-cancel">${TH("Cancel")}</button>
          </form>
          <div class="answer-tools">
            <button type="button" class="btn sm answer-sources" data-answer-action="sources" hidden></button>
            <output id="answerActionStatus${i}"></output>
            <button type="button" class="btn sm answer-copy" data-answer-action="copy" aria-label="${TH("Copy answer {n}", {n: Math.ceil(i / 2)})}" title="${TH("Copy answer text")}" hidden>${icon("copy")}${TH("Copy")}</button>
            <button type="button" class="btn sm" popovertarget="answerActions${i}" aria-label="Actions for answer ${Math.ceil(i / 2)}" title="${TH("Answer actions")}">${icon("more")}</button>
            <div class="answer-options answer-action-menu" id="answerActions${i}" popover="auto" role="group" aria-label="${TH("Answer actions")}">
              <button type="button" data-answer-action="sources">${TH("Inspect answer")}</button>
              <button type="button" data-answer-action="follow" ${hub.temporary ? "hidden" : ""}>${TH("Track follow-up")}</button>
              <button type="button" data-answer-action="branch">${TH("Branch here")}</button>
              <button type="button" data-answer-action="copy-markdown">${TH("Copy as Markdown")}</button>
              <button type="button" data-answer-action="export">${TH("Export Markdown")}</button>
              <button type="button" data-answer-action="regenerate" hidden>${TH("Regenerate")}</button>
              <button type="button" data-answer-action="pin">${TH("Pin answer")}</button>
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
        const answer = hub.chat[Number(row.dataset.turn)];
        menu.querySelector('[data-answer-action="branch"]').disabled =
          !answer?.content || hub.temporary || hub.chat.some(item => item.pending);
      });
      row.querySelector(".answer-reminder")?.addEventListener("submit", event => {
        event.preventDefault();
        addAnswerReminder(row);
      });
    }
    entry.row.dataset.turn = i;
    visible.add(entry.row);
    if (entry.row.parentElement !== c) c.appendChild(entry.row);
    if (m.role === "assistant") renderReply(m, entry);
    else syncContextTag(entry.row, m);
  });
  for (const row of Array.from(c.children || [])) if (!visible.has(row)) row.remove();
  updateChatDetails();
}

// A question that went with a window says which one, above its text.
function syncContextTag(row, m) {
  let tag = row.querySelector(":scope > .msg-context");
  if (!m.contextLabel) { tag?.remove(); return; }
  if (!tag) {
    tag = document.createElement("span");
    tag.className = "msg-context";
    row.prepend(tag);
  }
  const text = T("With {window}", {window: m.contextLabel});
  if (tag.textContent !== text) tag.innerHTML = icon("screen") + `<span>${esc(text)}</span>`;
}

// The end of a turn that didn't finish: stopped by the user, or failed partway with a way to retry.
function turnEnding(m) {
  if (m.error) return `<p class="reply-note" role="status">${esc(m.error)}</p>` +
    `<button type="button" class="btn" data-reuse-turn="${hub.chat.indexOf(m)}">${TH("Edit and retry")}</button>`;
  return m.stopped ? `<p class="reply-note">${TH("Reply stopped.")}</p>` : "";
}

function aiBody(m) {
  const body = m.html || (m.web ? citeLinks(mdLite(m.content || ""), m.web.sources) : mdLite(m.content || ""));
  const text = body + turnEnding(m);
  const fb = m.trace && !m.html ? `<span class="fb">${m.fb
    ? `<span role="status">${TH("Feedback saved")}</span><button type="button" data-fb="remove" data-tr="${esc(m.trace)}" title="${TH("Remove this feedback from Capy’s learning history")}">${TH("Remove feedback")}</button>`
    : `<button type="button" data-fb="good" data-tr="${esc(m.trace)}">${TH("Helpful")}</button><button type="button" data-fb="bad" data-tr="${esc(m.trace)}">${TH("Not helpful")}</button>`}${m.fbError ? `<span role="status">${esc(m.fbError)}</span>` : ""}</span>` : "";
  const mem = (m.mem || []).map((x) => `<div class="memchip ${x.undone ? "undone" : ""}">${x.undone ? "Forgotten" : x.learned ? T("Saved to memory") : "Remembered"}: ${esc(x.text)}
    ${x.undone ? "" : `<button type="button" data-memundo="${esc(x.id)}">${TH("Undo")}</button>`}</div>`).join("");
  if (m.briefing) return briefingCard(m.briefing, text) + mem + (m.via || fb ? `<div class="via">${esc(m.via || "")}${fb}</div>` : "");
  if (m.promises) return text + promiseCard(m.promises.items, m.promises.target, "") + mem;
  if (m.alert) return text + alertCard(m.alert) + mem;
  const see = m.screen ? `<div class="seechip">${m.screen.thumb ? `<img src="${m.screen.thumb}" alt="">` : ""}<span>${TH("Window source")}
    <b>${esc((m.screen.title || "").slice(0, 70))}</b><i>${esc((m.screen.app || "").replace(/\.exe$/i, ""))}</i></span></div>` : "";
  const cards = m.pending ? "" : sourceCards(m.evidence);
  return see + (m.web ? webCards(m.web.cards) : "") + text + cards + (m.web ? webSources(m.web.sources) : "") + mem +
    (m.via || fb ? `<div class="via">${esc(m.via || "")}${fb}</div>` : "");
}

// ---------------------------------------------------------------- source cards: what an answer drew on
// One card per cited source: the screenshot itself, the file and page, the meeting and the moment in it, or the
// copied text. A click opens that exact moment (openLifeSource in features.js), after checking Capy is unlocked.
const SOURCE_CARD_KIND = {screen: T("On screen"), file: T("File"), meeting: T("Meeting"), clip: T("Copied")};
const SOURCE_CARD_ICON = {screen: "timeline", file: "files", meeting: "meetings", clip: "clipboard"};
const SOURCE_FILE_BADGE = {pdf: "PDF", word: "DOC", slides: "PPT", sheet: "XLS", text: "TXT"};

function sourceTitle(source) {
  const label = String(source.label || "").replace(/, page \d+$/, "");
  if (source.type === "screen") return label.split(" · ").slice(1).join(" · ") || source.app || label;
  return label || SOURCE_CARD_KIND[source.type] || T("Source");
}

function sourceClock(seconds) {
  const total = Math.max(0, Math.floor(Number(seconds) || 0));
  const h = Math.floor(total / 3600), m = Math.floor(total / 60) % 60, sec = String(total % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${sec}` : `${m}:${sec}`;
}

function sourceCardTime(ts, withTime = true) {
  const when = new Date(Number(ts) * 1000);
  return Number.isFinite(when.getTime()) && ts ? when.toLocaleString([], withTime
    ? {month: "short", day: "numeric", hour: "numeric", minute: "2-digit"} : {month: "short", day: "numeric"}) : "";
}

function sourceCardThumb(source) {
  const id = Number(source.id);
  if (source.type === "screen" && Number.isInteger(id)) {
    return `<img loading="lazy" alt="" src="/img/${id}_t?captured_at=${encodeURIComponent(source.ts)}">`;
  }
  if (source.type === "file" && source.kind === "image" && Number.isInteger(id)) {
    return `<img loading="lazy" alt="" src="/api/files/thumb/${id}">`;
  }
  if (source.type === "file") {
    const ext = (String(source.label || "").replace(/, page \d+$/, "").match(/\.([a-z0-9]{1,4})$/i)?.[1] || "").toUpperCase();
    const badge = SOURCE_FILE_BADGE[source.kind] || ext || T("FILE");
    return `<span class="source-badge" data-kind="${esc(source.kind || "other")}">${esc(badge)}</span>` +
      (source.page ? `<span class="source-stamp">${TH("p. {page}", {page: source.page})}</span>` : "");
  }
  if (source.type === "meeting" && source.offset != null) {
    return `${icon("meetings")}<span class="source-stamp">${esc(sourceClock(source.offset))}</span>`;
  }
  return icon(SOURCE_CARD_ICON[source.type] || "files");
}

function sourceCardMeta(source) {
  const time = sourceCardTime(source.ts);
  if (source.type === "screen") return [source.app || SOURCE_CARD_KIND.screen, time];
  if (source.type === "file") return [source.page ? T("Page {page}", {page: source.page}) : SOURCE_CARD_KIND.file,
    sourceCardTime(source.ts, false)];
  if (source.type === "meeting") return [source.offset != null ? T("{clock} in", {clock: sourceClock(source.offset)})
    : SOURCE_CARD_KIND.meeting, time];
  return [SOURCE_CARD_KIND[source.type] || "", time];
}

function sourceCards(evidence) {
  const shown = (evidence || []).filter(source => SOURCE_CARD_KIND[source?.type]).slice(0, 6);
  if (!shown.length) return "";
  return `<ul class="source-cards" aria-label="${TH("Sources")}">${shown.map((source, i) => {
    const title = sourceTitle(source), meta = sourceCardMeta(source).filter(Boolean).join(" · ");
    const action = {screen: T("open this moment"), file: T("open this passage"), meeting: T("open the meeting here"),
      clip: T("open in Clipboard")}[source.type];
    return `<li><button type="button" class="source-card" data-source-card="${(evidence || []).indexOf(source)}"
      data-type="${esc(source.type)}" aria-label="${esc(`${SOURCE_CARD_KIND[source.type]}: ${title}${meta ? ", " + meta : ""}. ${action}`)}">
      <span class="source-thumb">${sourceCardThumb(source)}</span>
      <span class="source-text"><span class="source-name">${esc(title)}</span><span class="source-meta">${esc(meta)}</span></span>
      <span class="source-n" aria-hidden="true">${esc(source.n ?? i + 1)}</span></button></li>`;
  }).join("")}</ul>`;
}

async function openSourceMoment(source) {
  if (typeof openLifeSource !== "function") return;
  const lock = await api("/api/lock/status").catch(() => null);
  if (lock?.locked !== false) {
    if (typeof requireUnlock === "function") requireUnlock();
    return;
  }
  await openLifeSource(source);
}

document.addEventListener("click", async event => {
  const card = event.target.closest("[data-source-card]");
  const bubble = card?.closest(".msg.ai");
  const source = bubble && hub.chat[Number(bubble.id.slice(1))]?.evidence?.[Number(card.dataset.sourceCard)];
  if (!source) return;
  try { await openSourceMoment(source); }
  catch {
    const status = bubble.closest(".airow")?.querySelector(".answer-tools output");
    if (status) status.textContent = T("Couldn’t open this source.");
  }
});
// A screenshot that history has since deleted keeps its card, with the kind's icon in place of the picture.
document.addEventListener("error", event => {
  const image = event.target;
  if (!(image instanceof HTMLImageElement) || !image.parentElement?.classList.contains("source-thumb")) return;
  const card = image.closest(".source-card");
  image.parentElement.innerHTML = icon(SOURCE_CARD_ICON[card?.dataset.type] || "files");
  card?.classList.add("source-missing");
}, true);

function briefingCard(b, intro) {  // ☀️ the morning briefing: Capy's opener, then your day at a glance
  const y = b.yesterday;
  return `<div class="brief"><div class="briefhead">${capy(38, "still")}<div><b>${esc(b.hello)}</b><span>${esc(b.date)}</span></div></div>
    <div class="briefintro">${intro}</div>
    ${webCards(b.cards)}
    ${y && y.apps && y.apps.length ? `<div class="wcard"><div class="wh">${esc(y.label)}</div>
      <div class="briefrow">${y.apps.map(([a, m]) => `<span class="pill2">${esc(a)} · ${m >= 60 ? (m / 60).toFixed(1) + " h" : m + " min"}</span>`).join("")}</div>
      ${y.last ? `<div class="muted" style="margin-top:6px">Last thing open: ${esc(y.last)}</div>` : ""}
      ${y.meetings && y.meetings.length ? `<div class="muted">Meetings: ${y.meetings.map(esc).join(", ")}</div>` : ""}</div>` : ""}
    ${b.reminders && b.reminders.length ? `<div class="wcard"><div class="wh">${TH("Reminders")}</div>${b.reminders.map((r) => `<div class="remrow ${r.done ? "done" : ""}">
      <span>${esc(r.text.replace(/^Reminder:\s*/, ""))}</span>${r.done ? "" : `<button type="button" class="btn" data-remdone="${esc(r.id)}">${TH("Done")}</button>`}</div>`).join("")}</div>` : ""}
    ${b.promises && b.promises.length ? promiseCard(b.promises, b.promise_target, T("Promises you made")) : ""}
    ${b.locked ? `<div class="muted">${TH("Unlock Capy Space to add what you worked on yesterday, your reminders and your promises.")}</div>` : ""}
    ${b.setup && b.setup.length ? `<div class="muted">Set your ${b.setup.map(esc).join(", ")} in Settings → Web answers.</div>` : ""}</div>`;
}

// Promises ("I'll send the deck Friday", app/promises.py): offered from meetings and mail or chat windows. Nothing
// reaches Reminders or To Do until Add is pressed.
function promiseCard(items, target, title) {
  if (!items || !items.length) return "";
  const where = (p) => p.source?.kind === "meeting" ? `From “${p.source.label}”` : p.source?.label ? `Seen in ${p.source.label}` : "";
  const rows = items.map((p) => {
    const closed = p.status === "done" || p.status === "dismissed";
    const meta = [p.due_label, where(p)].filter(Boolean).map(esc).join(" · ");
    const state = p.status === "done" ? "Done" : p.status === "dismissed" ? "Removed" : p.status === "added" ? `In ${esc(p.added_to || target)}` : "";
    const buttons = closed ? "" : `${p.status === "new" && target ? `<button type="button" class="btn" data-promise="add" data-pid="${esc(p.id)}">Add to ${esc(target)}</button>` : ""}
      <button type="button" class="btn" data-promise="done" data-pid="${esc(p.id)}">${TH("Done")}</button>
      ${p.status === "new" ? `<button type="button" class="btn" data-promise="dismiss" data-pid="${esc(p.id)}" title="${TH("Not a promise of yours")}">${TH("Not mine")}</button>` : ""}`;
    return `<div class="remrow promiserow ${closed ? "done" : ""} ${p.overdue && !closed ? "overdue" : ""}" title="${esc(p.quote || "")}">
      <span><b>${esc(p.task)}</b>${meta ? `<br><span class="muted">${meta}</span>` : ""}${state ? ` <span class="pill2">${state}</span>` : ""}
      ${p.error ? `<br><span class="muted" role="alert">${esc(p.error)}</span>` : ""}</span>
      <span class="promisebtns">${buttons}</span></div>`;
  }).join("");
  return `<div class="wcard">${title ? `<div class="wh">${esc(title)}</div>` : ""}${rows}</div>`;
}

document.addEventListener("click", async (e) => {  // a promise: Add to Reminders / To Do, Done, Not mine
  const b = e.target.closest("[data-promise]");
  if (!b || b.disabled) return;
  const act = b.dataset.promise, id = b.dataset.pid;
  b.disabled = true;
  let r = null;
  try { r = await api(`/api/promises/${encodeURIComponent(id)}/${act}`, {}); } catch (err) { r = { error: err.message }; }
  const each = (f) => hub.chat.forEach((m) => [...(m.briefing?.promises || []), ...(m.promises?.items || [])].forEach((p) => { if (p.id === id) f(p); }));
  each((p) => {
    p.error = r && r.error ? r.error : "";
    if (r && !r.error) {
      if (act === "add") Object.assign(p, { status: "added", added_to: r.to || "" });
      else p.status = act === "done" ? "done" : "dismissed";
      if (r.message && act === "add") p.error = r.copied ? r.message : "";
    }
  });
  renderConv();
});

document.addEventListener("click", async (e) => {  // a reminder in the briefing: done -> forgotten
  const b = e.target.closest("[data-remdone]");
  if (!b || b.disabled) return;
  b.disabled = true;
  try { await api("/api/memory/delete", { id: b.dataset.remdone }); }
  catch (error) { b.disabled = false; return showActionError(b, error, T("Couldn’t mark the reminder done. Try again.")); }
  hub.chat.forEach((m) => (m.briefing?.reminders || []).forEach((r) => { if (r.id === b.dataset.remdone) r.done = true; }));
  renderConv();
});

document.addEventListener("click", async (e) => {  // undo a memory right from the chat
  const b = e.target.closest("[data-memundo]");
  if (!b || b.disabled) return;
  b.disabled = true;
  try { await api("/api/memory/delete", { id: b.dataset.memundo }); }
  catch (error) { b.disabled = false; return showActionError(b, error, T("Couldn’t undo. Try again.")); }
  hub.chat.forEach((m) => (m.mem || []).forEach((x) => { if (x.id === b.dataset.memundo) x.undone = true; }));
  renderConv();
});

document.addEventListener("click", async (e) => {  // 👍 / 👎 on an answer -> SIM's evidence
  const b = e.target.closest("[data-fb]");
  if (!b) return;
  const m = hub.chat.find((x) => x.trace === b.dataset.tr);
  if (!m) return;
  const remove = b.dataset.fb === "remove";
  if (remove && !confirm(T("Remove this answer and its feedback from Capy’s learning data?"))) return;
  const good = b.dataset.fb === "good";
  const note = remove || good ? "" : prompt(T("What was wrong with this answer? (optional)"));
  if (note === null) return;
  b.disabled = true;
  try {
    const r = remove ? await api("/api/sim/feedback/remove", {trace: m.trace})
                     : await api("/api/sim/feedback", {trace: m.trace, good, note});
    if (!r.ok) throw Error(r.error || T("The feedback change could not be saved."));
    m.fbError = "";
    if (remove) { m.trace = null; m.fb = null; }
    else m.fb = good ? "good" : "bad";
  } catch (e) {
    m.fbError = e.message || String(e);
  } finally { b.disabled = false; }
  renderConv(m);
});

document.addEventListener("click", async event => {  // Copy on a code block in a reply
  const button = event.target.closest("[data-copy-code]");
  const code = button?.closest(".md-code")?.querySelector("pre code");
  if (!code) return;
  let copied = true;
  try { await navigator.clipboard.writeText(code.textContent); }
  catch { copied = false; }
  button.textContent = copied ? T("Copied") : T("Couldn’t copy");
  const announce = $("#chatAnnouncement");
  if (announce) announce.textContent = copied ? T("Code copied.") : T("Couldn’t copy the code.");
  clearTimeout(button.resetLabel);
  button.resetLabel = setTimeout(() => { button.textContent = T("Copy"); }, 2000);
});
