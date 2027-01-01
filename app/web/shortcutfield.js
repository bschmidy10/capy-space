"use strict";
// A field that records a keyboard shortcut. Keys save at once, so it listens only after a click, Return or Space,
// and only until it has one shortcut. Focus alone never records: ⌘F pressed after that is still ⌘F.
// `record(event)` returns true once it has taken the keys; `say(text)` shows a line in the page's status.
function wireShortcutField(input, say, record) {
  const stop = () => delete input.dataset.recording;
  const start = () => { input.dataset.recording = "1"; say(T("Press the new keys. Esc stops.")); };
  input.addEventListener("click", start);
  input.addEventListener("blur", stop);
  input.addEventListener("keydown", event => {
    if (["Tab", "Control", "Alt", "Shift", "Meta"].includes(event.key)) return;
    const plain = !event.ctrlKey && !event.altKey && !event.metaKey;
    if (!input.dataset.recording) {
      if (!plain || event.repeat || !["Enter", " "].includes(event.key)) return;
      event.preventDefault();
      start();
      return;
    }
    event.preventDefault();
    if (event.key === "Escape") { event.stopPropagation(); stop(); say(""); return; }
    if (event.repeat) return;
    if (record(event)) stop();
  });
}
