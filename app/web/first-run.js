// ---------------------------------------------------------------- the first five minutes
// Someone who has never asked Capy anything sees Ask Capy open with a card about the window they just left: its name,
// and three first questions that fit it ("Summarize this page" in a browser, "Draft a reply" in Mail…). Picking one
// asks about that window straight away, so the first thing Capy does is useful on their own screen. When no window is
// available it says why, with the fix (Screen Recording, unlock, turn window context on), and offers general questions.
// The card goes away for good after the first question, by any route, or "Not now".
// Until Capy's chat model is on this device (the Mac app downloads it after it opens) the card shows how far the
// download is and offers questions Capy answers without the model. Those don't use the card up: it changes to the
// window's questions once the model is ready.
const FIRST_RUN_KEY = "capy.firstRunDone";

function firstRunDone() {
  try { return localStorage.getItem(FIRST_RUN_KEY) === "1" || !!localStorage.getItem(FOOTNOTE_SEEN); } catch { return true; }
}
function finishFirstRun() {
  try { localStorage.setItem(FIRST_RUN_KEY, "1"); } catch { /* private mode: shown again next time */ }
  document.getElementById("firstRun")?.remove();
}

// Three first questions for the kind of window, by app name and title.
function firstRunQuestions(app, title) {
  const s = `${app || ""} ${title || ""}`.toLowerCase();
  if (/\b(mail|outlook|messages|slack|teams|gmail|discord|whatsapp|telegram|signal)\b/.test(s))
    return [T("Summarize this conversation"), T("What is being asked of me here?"), T("Draft a reply to this")];
  if (/\.pdf\b|\b(preview|acrobat|pages|word|docs|notion|obsidian|bear|notes)\b/.test(s))
    return [T("Summarize this document"), T("List the action items in this document"), T("Explain the hardest part simply")];
  if (/\b(xcode|visual studio|code|cursor|terminal|iterm|intellij|pycharm|android studio|warp)\b/.test(s))
    return [T("Explain what this code does"), T("Find a likely bug here"), T("What does this error mean?")];
  if (/\b(excel|numbers|sheets)\b/.test(s))
    return [T("Summarize this spreadsheet"), T("What stands out in this table?"), T("Explain these numbers simply")];
  if (/\b(safari|chrome|edge|firefox|arc|brave|opera|vivaldi)\b/.test(s))
    return [T("Summarize this page"), T("What are the key points here?"), T("What should I do next on this page?")];
  return [T("What’s on my screen?"), T("Summarize this window"), T("What should I do next here?")];
}
// Nothing here needs screen history or indexed files, which are still empty for someone new.
const FIRST_RUN_GENERAL = () => [T("Draft a short note moving a meeting to tomorrow"), T("What can you do?"), T("Remember that I prefer short answers")];
// Answered by capyguide.py, without the chat model.
const FIRST_RUN_NO_MODEL = () => [T("What can you do?"), T("What’s a 20% tip on $64?"), T("How many days until New Year’s Day?")];
const FIRST_RUN_POLL_MS = 3000;

async function firstRunSetup() {
  try {  // _fetch: no unlock sheet, and an unreachable service just shows the usual card
    const r = await _fetch("/api/setup", {cache:"no-store", headers:{"X-MyRecall":"1"}});
    const setup = r.ok ? await r.json() : null;
    return ["downloading", "missing"].includes(setup?.state) ? setup : null;
  } catch { return null; }
}

function mountFirstRun(home, revision, result, retry) {
  if (!home || firstRunDone() || hub.temporary || hub.chat.length || document.getElementById("firstRun")) return;
  const card = document.createElement("section");
  card.id = "firstRun";
  card.className = "first-run";
  card.setAttribute("aria-labelledby", "firstRunTitle");
  card.innerHTML = `<style>
      #main > .conversation-home > .first-run { grid-column: 2; }
      .first-run { margin: 14px auto 4px; width: 100%; max-width: 640px; box-sizing: border-box; padding: 16px 18px; border: 1px solid var(--line);
        border-radius: 14px; background: var(--panel); }
      .first-run h2 { font-size: 16px; margin: 0 0 4px; }
      .first-run p { margin: 0 0 10px; }
      .first-run-asks { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 10px; }
      .first-run-asks button { border-radius: 999px; }
      .first-run progress { display: block; width: 100%; height: 6px; margin: 0 0 12px; accent-color: var(--accent); }
      .first-run .row { justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; }
      .first-run-note { font-size: 12px; }
    </style>
    <h2 id="firstRunTitle">${TH("Try Capy on what you’re looking at")}</h2>
    <p class="first-run-window muted" role="status">${TH("Checking the window you were using…")}</p>
    <progress max="100" aria-label="${TH("Model download")}" hidden></progress>
    <div class="first-run-asks" role="group" aria-label="${TH("Suggested first questions")}"></div>
    <div class="row"><span class="first-run-note muted">${TH("Answers come from Capy’s model on this device.")}</span>
      <span><button type="button" class="btn sm" data-first-run="fix" hidden></button>
      <button type="button" class="btn sm" data-first-run="tour">${TH("Take the tour")}</button>
      <button type="button" class="btn sm" data-first-run="skip">${TH("Not now")}</button></span></div>`;
  // In the reading column, after Recent activity, so nothing Ask Capy already shows moves.
  const form = home.querySelector("#hubform"), anchor = home.querySelector("#homeRecent") || form;
  if (anchor) anchor.after(card); else home.prepend(card);
  const status = card.querySelector(".first-run-window"), asks = card.querySelector(".first-run-asks");
  const fix = card.querySelector('[data-first-run="fix"]');
  const alive = () => card.isConnected && navRevision === revision && !hub.temporary;
  const busy = () => hub.chat.some(message => message.pending);
  const previewed = Date.now();

  let settingUp = false;
  const offer = (questions, source) => {
    asks.innerHTML = questions.map(q => `<button type="button" class="btn sm" data-first-question>${esc(q)}</button>`).join("");
    asks.onclick = async event => {
      const button = event.target.closest("[data-first-question]");
      if (!button || !alive() || busy()) return;
      const question = button.textContent;
      if (settingUp) {  // keep the card for the first real answer
        card.remove();
        handle(question, "chat");
        document.getElementById("hubq")?.focus({preventScroll:true});
        return;
      }
      // A window source expires after 75 seconds. Renew an older preview only for the
      // same visible window. If it changed, show the new choices without sending.
      let choice = source;
      if (source && Date.now() - previewed >= 60000) {
        let fresh;
        try { fresh = await api("/api/context/window"); } catch { /* refresh the card below */ }
        if (!alive() || busy()) return;
        if (!fresh?.source || fresh.app !== result.app || fresh.title !== result.title) return retry();
        choice = fresh.source;
      }
      finishFirstRun();
      try { localStorage.setItem(FOOTNOTE_SEEN, "1"); } catch { /* the footnote shows again */ }
      if (choice) {
        handle(question, hub.mode, false, null, choice);  // picking the question is the choice to use that window
      } else {
        handle(question, hub.mode);
      }
      document.getElementById("hubq")?.focus({preventScroll:true});
    };
  };
  const fallback = (reason, action) => {
    status.textContent = reason || T("Capy couldn’t identify a window.");
    fix.hidden = !action;
    if (action) { fix.textContent = action.label; fix.onclick = action.run; }
    offer(FIRST_RUN_GENERAL(), null);
  };
  const title = card.querySelector("#firstRunTitle"), bar = card.querySelector("progress");
  const note = card.querySelector(".first-run-note"), skip = card.querySelector('[data-first-run="skip"]');
  function showSetup(setup) {
    const bridge = window.chrome?.webview, downloading = setup.state === "downloading";
    const percent = Number.isFinite(setup.percent) ? setup.percent : null;
    title.textContent = downloading ? T("Capy is getting ready") : T("Capy needs its chat model");
    // The percentage stays out of the live region, so a screen reader doesn't read every step.
    const line = !downloading ? T("Most answers need it. It runs on this device, so your questions stay here.")
      : T("The chat model is downloading. You can keep working, and Capy will be ready when it’s done.");
    if (status.textContent !== line) status.textContent = line;
    bar.hidden = !downloading;
    if (percent === null) bar.removeAttribute("value"); else bar.value = percent;
    note.textContent = !downloading ? T("These work without it.")
      : percent === null ? T("These work already.")
      : setup.part === "chat" ? T("Chat model: {percent}%. These work already.", {percent})
      : T("Current file: {percent}%. These work already.", {percent});
    fix.hidden = downloading || bridge?.platform !== "macos";
    if (!fix.hidden) { fix.textContent = T("Download…"); fix.onclick = () => bridge.postMessage("download-models"); }
    skip.hidden = true;
    if (!settingUp) offer(FIRST_RUN_NO_MODEL(), null);
    settingUp = true;
  }
  async function watchSetup() {
    if (!card.isConnected) return;
    if (!document.hidden) {
      const setup = await firstRunSetup();
      if (!alive()) return;
      window.capySettingUp = !!setup;
      if (!setup) return settingUp ? retry() : showWindow();  // ready: a fresh card with the current window
      showSetup(setup);
    }
    setTimeout(watchSetup, FIRST_RUN_POLL_MS);
  }
  function showWindow() {
    if (!result) return fallback(T("Window context is unavailable right now."));
    if (result.source) {
      fix.hidden = true;
      status.textContent = T("You were just in {app} · {title}", {app:result.app, title:result.title});
      return offer(firstRunQuestions(result.app, result.title), result.source);
    }
    const bridge = window.chrome?.webview;
    if (result.permission === "screen" && bridge?.platform === "macos")
      return fallback(result.reason, {label:T("Open Mac privacy settings"), run:() => bridge.postMessage("open-privacy")});
    if (result.locked)
      return fallback(result.reason, {label:T("Unlock"), run:async () => { try { await requireUnlock(); } catch { return; } if (alive()) retry(); }});
    if (/Privacy settings/.test(result.reason || ""))
      return fallback(result.reason, {label:T("Open Settings"), run:() => openShellDestination("prefs")});
    fallback(result.reason);
  }
  skip.onclick = () => {
    finishFirstRun();
    document.getElementById("hubq")?.focus({preventScroll:true});
  };
  card.querySelector('[data-first-run="tour"]').onclick = () => { if (!settingUp) finishFirstRun(); startTour(0); };
  watchSetup();
}
