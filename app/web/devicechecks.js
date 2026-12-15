// Settings-only device checks. Rendering or focusing the controls opens no devices.
(() => {
  let disposePrevious;
  const descriptions = {
    starting: "Preparing the check…",
    recording: "Listening. Say “the sky is blue.”",
    recognizing: "Listening finished. Recognizing the phrase on this device…",
    verifying: "Complete the Windows Hello prompt.",
    quiet: "The input stayed very quiet for five seconds. Check the selected microphone and mute control, then try again.",
    no_words: "The microphone picked up sound. The local recognizer returned no words.",
    input_error: "The microphone could not deliver a full sample. Check the audio input and try again.",
    asr_error: "The microphone picked up sound, but local speech recognition could not finish.",
    passed: "Windows Hello verified your identity for this check.",
    cancelled: "Check cancelled.",
    expired: "This check has expired. Start a new check to try again.",
    timed_out: "The check timed out. You can try again.",
    unavailable: "Windows Hello is unavailable for this check.",
    failed: "Windows Hello could not verify your identity.",
    busy: "Another check or recording is in use. Try again when it finishes.",
    locked: "Capy is locked. Unlock it before starting a new check.",
    interrupted: "The check was interrupted. You can try again."
  };
  const levels = ["quiet", "low", "moderate", "strong"];
  const ongoing = new Set(["starting", "recording", "recognizing", "verifying"]);

  function request(action, body, options = {}) {
    // The shell's general fetch wrapper can replay a request after unlocking.
    // Override the page's no-referrer policy so the server gets a same-origin
    // Origin header on these POSTs. Send only the local origin as the referrer.
    return _fetch("/api/device-checks/" + action, {
      method: "POST", credentials: "same-origin", mode: "same-origin", redirect: "error", cache: "no-store",
      referrerPolicy: "origin",
      headers: {"Content-Type": "application/json", "X-MyRecall": "1"},
      body: JSON.stringify(body), ...options
    });
  }

  function newID() {
    if (crypto.randomUUID) return crypto.randomUUID();
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 15) | 64;
    bytes[8] = (bytes[8] & 63) | 128;
    const hex = Array.from(bytes, n => n.toString(16).padStart(2, "0")).join("");
    return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join("-");
  }

  window.mountDeviceChecks = (box, mac = false) => {
    disposePrevious?.();
    if (!box) return;
    box.innerHTML = `
      <h3 tabindex="0">Capy microphone check</h3>
      <p>${mac ? "" : "Focus the heading to check Narrator. "}To test the microphone, say “the sky is blue” during the five-second countdown.</p>
      <button type="button" class="btn" data-check="microphone">Test microphone</button>
      <p data-input hidden><span data-count role="timer"></span> · <span id="deviceLevelLabel">Input level</span>
        <meter aria-labelledby="deviceLevelLabel" min="0" max="3" value="0" aria-valuetext="Quiet"></meter> <span data-level></span></p>
      <h3>${mac ? "Touch ID or Mac password" : "Windows Hello"}</h3>
      <button type="button" class="btn" data-check="hello">Verify with ${mac ? "Touch ID or Mac password" : "Windows Hello"}</button>
      <p role="status" aria-live="polite" aria-atomic="true"></p>
      <button type="button" class="btn" data-unlock hidden>Unlock Capy</button>
      <button type="button" class="btn" data-cancel hidden>Cancel check</button>`;
    const buttons = [...box.querySelectorAll("[data-check]")];
    const cancel = box.querySelector("[data-cancel]");
    const unlock = box.querySelector("[data-unlock]");
    const status = box.querySelector("[role=status]");
    const input = box.querySelector("[data-input]");
    const meter = input.querySelector("meter");
    const count = input.querySelector("[data-count]");
    const levelLabel = input.querySelector("[data-level]");
    const events = new AbortController();
    const details = box.closest("details");
    let active, resetTimer;

    function visible() {
      return box.isConnected && !box.closest("[hidden], details:not([open])") && !document.querySelector(".lockov");
    }
    function present(message) {
      unlock.hidden = message !== descriptions.locked;
      if (mac) message = message.replace(/(?:the )?Windows Hello prompt/g, "the macOS prompt").replace(/Windows Hello/g, "Device authentication");
      if (status.textContent !== message) status.textContent = message;
    }
    function release(message, sendCancel, restoreFocus = false) {
      const old = active;
      active = null;
      clearTimeout(resetTimer);
      if (old) {
        clearTimeout(old.timer);
        old.controller.abort();
        if (sendCancel) request("cancel", {id: old.id}, {keepalive: true}).catch(() => {});
      }
      buttons.forEach(b => b.disabled = false);
      if (old && (restoreFocus || document.activeElement === cancel) && visible()) old.button.focus();
      cancel.hidden = input.hidden = true;
      count.textContent = levelLabel.textContent = "";
      meter.value = 0;
      present(message);
      if (message) resetTimer = setTimeout(() => present(""), 60000);
    }
    function syncVisibility() {
      if (!box.isConnected) dispose();
      else if (!visible()) release("", true);
    }
    function dispose() {
      release("", true);
      observer.disconnect();
      events.abort();
      if (disposePrevious === dispose) disposePrevious = null;
    }
    async function read(session, action) {
      const timeout = setTimeout(() => session.controller.abort(), 8000);
      try {
        const params = {id: session.id};
        if (action === "start") params.kind = session.button.dataset.check;
        const reply = await request(action, params, {signal: session.controller.signal});
        const data = await reply.json();
        if (active !== session) return;
        if (!visible()) return release("", true);
        if (!reply.ok) return release(descriptions[data.state] || descriptions.interrupted, true);
        if (data.kind !== session.button.dataset.check)
          return release(descriptions.interrupted, true);
        if (!ongoing.has(data.state)) {
          let message = descriptions[data.state] || descriptions.interrupted;
          if (data.state === "complete" && Number.isInteger(data.word_count)) {
            const words = data.word_count === 1 ? "1 word" : data.word_count + " words";
            message = (data.matched ? "Phrase matched. " : "Phrase did not match. ") + "Recognized " + words + ".";
          }
          return release(message, false);
        }
        present(descriptions[data.state]);
        input.hidden = data.state !== "recording";
        if (!input.hidden) {
          const i = Math.max(0, levels.indexOf(data.level));
          const label = levels[i][0].toUpperCase() + levels[i].slice(1);
          const seconds = Math.max(0, Math.min(5, Math.ceil(data.remaining_ms / 1000)));
          count.textContent = seconds + (seconds === 1 ? " second left" : " seconds left");
          meter.value = i;
          meter.setAttribute("aria-valuetext", label);
          levelLabel.textContent = label;
        }
        session.timer = setTimeout(() => read(session, "poll"), 250);
      } catch {
        if (active === session) release(descriptions.interrupted, true);
      } finally {
        clearTimeout(timeout);
      }
    }
    for (const button of buttons) button.addEventListener("click", () => {
      if (active || !visible()) return;
      clearTimeout(resetTimer);
      active = {id: newID(), button, controller: new AbortController()};
      buttons.forEach(b => b.disabled = true);
      cancel.hidden = false;
      cancel.focus();
      present(descriptions.starting);
      read(active, "start");
    }, {signal: events.signal});
    unlock.addEventListener("click", async () => {
      unlock.disabled = true;
      let unlocked = false;
      try {
        await requireUnlock();
        unlocked = true;
      } catch {
        // Closing the prompt leaves the check locked.
      } finally {
        unlock.disabled = false;
      }
      if (!visible()) return;
      release(unlocked ? "Capy is unlocked. Start a check when you’re ready." : descriptions.locked, false);
      (unlocked ? buttons[0] : unlock).focus();
    }, {signal: events.signal});
    cancel.addEventListener("click", () => release(descriptions.cancelled, true, true), {signal: events.signal});
    const observer = new MutationObserver(changes => {
      if ((active || status.textContent) && changes.some(change =>
        change.attributeName === "hidden" && change.oldValue === null &&
        change.target.id === "lockBtn" && change.target.hidden)) {
        release("", true);
      }
      if (!box.isConnected || ((active || status.textContent) && !visible())) syncVisibility();
    });
    observer.observe(document.body, {subtree: true, childList: true, attributes: true,
      attributeFilter: ["hidden", "open"], attributeOldValue: true});
    details?.addEventListener("toggle", syncVisibility, {signal: events.signal});
    document.addEventListener("click", e => {
      if (e.target.closest?.("#lockBtn")) release("", true);
    }, {capture: true, signal: events.signal});
    window.addEventListener("pagehide", dispose, {once: true, signal: events.signal});
    disposePrevious = dispose;
  };

})();
