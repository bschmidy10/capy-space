// Settings: shortcuts, the Mac shortcut editor, preferences, power modes, backups and memory.
// Loaded before hub.js, which opens Settings directly for ?view=prefs. Uses hub.js helpers (api, esc, icon, $) only when called.
// ---------------------------------------------------------------- shortcuts / preferences
async function showPrefs() {
  setNav("prefs");
  const revision = navRevision;
  const nativeMac = window.chrome?.webview?.platform === "macos";
  const appBuild = window.chrome?.webview?.appBuild;
  const versionLabel = [appBuild?.version && `Version ${appBuild.version}`, appBuild?.build && `Build ${appBuild.build}`].filter(Boolean).join(" · ");
  main.innerHTML = `<section id="preferences" class="hub" aria-labelledby="prefsTitle">
    <div class="prefs-heading">
      <h1 id="prefsTitle">${TH("Settings")}</h1>
      <div class="prefs-heading-actions">
      ${nativeMac ? `<div class="prefs-update"><button type="button" class="btn" id="prefUpdates">${TH("Check for Updates…")}</button>
      ${versionLabel ? `<span class="prefs-build" id="prefAppVersion">${esc(versionLabel)}</span>` : ""}</div>` : ""}
      <button type="button" id="prefShield">
        <span class="shield-core" aria-hidden="true">${icon("capyshield")}</span>
        <span class="shield-copy"><b>${TH("Capy Shield")}</b><small id="prefShieldState">${TH("Checking protection…")}</small></span>
        <span aria-hidden="true">›</span>
      </button>
      </div>
    </div>
    <div class="pref-searchbar">${icon("search")}<input type="search" id="prefSearch" disabled aria-label="${TH("Search settings")}"
      placeholder="${TH("Search settings")}" autocomplete="off" spellcheck="false">
      <button type="button" class="btn" id="prefClearSearch" aria-label="${TH("Clear settings search")}" hidden>${TH("Clear")}</button></div>
    <div class="settings-layout">
      <aside class="pref-directory" hidden aria-label="${TH("Settings directory")}">
        <nav id="prefSections" aria-label="${TH("Settings sections")}"></nav>
        <label class="pref-mobile-section">${TH("Section")}<select id="prefSectionSelect"><option value="" disabled hidden>${TH("Search results")}</option></select></label>
      </aside>
      <div id="prefGroups"><span class="muted" role="status">${TH("Loading preferences…")}</span></div>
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
    $("#prefGroups").innerHTML = `<p role="status">${TH("Preferences couldn’t be loaded.")}</p><button class="btn" id="prefsRetry">${TH("Try again")}</button>`;
    $("#prefsRetry").onclick = showPrefs;
    return;
  }
  if (revision !== navRevision) return;
  if (!p) {
    const mac = nativeMac ? await api("/api/hub/prefs").catch(() => null) : null;
    if (revision !== navRevision) return;
    const check = `<div class="prefs"><div class="pref"><span>${TH("Test the main shortcut, double-tap Command and hold to talk.")}</span>
      <button type="button" class="btn" id="prefShortcutKey">${TH("Check shortcuts…")}</button></div></div>`;
    const shortcuts = !nativeMac ? "" : mac?.platform === "macos" ? macShortcutEditor(mac) + check + windowSnapSection(true, mac)
      : `<h3>${TH("Keyboard shortcuts")}</h3>${check}`;
    renderMorePrefs(settings, shortcuts);
    $("#prefShortcutKey")?.addEventListener("click", () => window.chrome.webview.postMessage("check-shortcuts"));
    if (mac?.platform === "macos") { wireMacShortcuts(mac, revision); wireWindowSnap(true, revision); }
    return;
  }
  const rows = [["hub_hotkey", T("Open Capy Space (this window)"), true], ["clicktodo_hotkey", T("Click to Do"), false],
    ["captions_hotkey", T("Live captions"), false], ["files_hotkey", "Files", false], ["clipboard_hotkey", T("Clipboard picker"), false], ["minibar_hotkey", T("Launcher and Ask Capy (mini bar)"), false],
    ["screenshot_hotkey", "Screenshot", false], ["scrollshot_hotkey", T("Scrolling screenshot"), false]];
  const shortcuts = `<h3>${TH("Keyboard shortcuts")}</h3>
    <p class="muted" id="shortcutHelp">${TH("Focus a box, press your shortcut, then save. Delete turns off the Clipboard and Screenshot shortcuts.")}</p>
    ${(p.failed || []).length ? `<p class="pref-warning" role="status">Unavailable shortcuts: ${esc(p.failed.map(HOTKEY_LABEL).join(", "))}</p>` : ""}
    <div class="prefs">${rows.map(([k, label, copilot]) => `<div class="pref"><b>${label}</b>
      ${copilot ? `<label><input type="radio" name="hubkey" value="copilot" ${p[k] === "copilot" ? "checked" : ""}> ${TH("Copilot key")}</label>
        <label><input type="radio" name="hubkey" value="custom" ${p[k] !== "copilot" ? "checked" : ""}> Custom:</label>` : ""}
      <input class="hkrec" ${copilot ? 'id="prefShortcutKey"' : ""} data-key="${k}" readonly aria-label="${esc(label)} shortcut" aria-describedby="shortcutHelp"
        value="${esc(p[k] === "copilot" ? "" : HOTKEY_LABEL(p[k]))}" placeholder="${TH("Press keys…")}"></div>`).join("")}</div>
    <div class="row"><button class="btn go" id="psave">${TH("Save shortcuts")}</button><span id="pmsg" class="muted" role="status"></span></div>
    ${windowSnapSection(false, p)}`;
  renderMorePrefs(settings, shortcuts);
  wireWindowSnap(false, revision);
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
    if (!shortcutSaving) shortcutStatus.textContent = needsKey ? T("Press a custom shortcut first.")
      : dirty ? T("Unsaved shortcut changes.") : "";
  };
  main.querySelectorAll("input[name=hubkey]").forEach(radio => radio.onchange = shortcutEdited);
  for (const input of shortcutInputs) {
    const value = p[input.dataset.key];
    if (value && value !== "copilot") input.dataset.combo = value;
    if (OFFABLE_HOTKEYS.includes(input.dataset.key)) input.title = T("Press a shortcut, or Delete to turn it off.");
  }
  shortcutEdited();
  shortcutInputs.forEach((inp) => {
    inp.addEventListener("keydown", (e) => {
      if (["Tab", "Escape", "Control", "Alt", "Shift", "Meta"].includes(e.key)) return;
      if (OFFABLE_HOTKEYS.includes(inp.dataset.key) && ["Delete", "Backspace"].includes(e.key)) {
        e.preventDefault();
        inp.dataset.combo = "off"; inp.value = "Off";
        shortcutEdited(); return;
      }
      e.preventDefault();
      const key = e.key === " " ? "space" : /^(?:[a-z0-9]|F\d{1,2})$/i.test(e.key) ? e.key.toLowerCase() : null;
      if (!key || !(e.ctrlKey || e.altKey)) { $("#pmsg").textContent = T("Use Ctrl or Alt plus a letter, number, F-key or Space."); return; }
      const combo = [e.ctrlKey && "ctrl", e.altKey && "alt", e.shiftKey && "shift", key].filter(Boolean).join("+");
      inp.dataset.combo = combo; inp.value = HOTKEY_LABEL(combo);
      if (inp.dataset.key === "hub_hotkey") main.querySelector('input[name=hubkey][value=custom]').checked = true;
      shortcutEdited();
    });
  });
  saveShortcuts.addEventListener("click", async () => {
    if (saveShortcuts.disabled) return;
    const body = shortcutChanges();
    shortcutStatus.textContent = T("Saving shortcuts…");
    shortcutSaving = saveShortcuts.disabled = true;
    let r;
    try { r = await api("/api/hub/prefs", body); }
    catch {
      if (revision === navRevision) $("#pmsg").textContent = T("Couldn’t save shortcuts. Try again.");
      return;
    } finally { shortcutSaving = false; saveShortcuts.disabled = false; }
    if (revision !== navRevision) return;
    for (const key of Object.keys(body)) p[key] = r[key] ?? body[key];
    shortcutEdited();
    const newer = !saveShortcuts.disabled;
    const bad = (r.failed || []).map(HOTKEY_LABEL);
    $("#pmsg").innerHTML = (bad.length ? `<b style="color:var(--warn)">⚠ ${esc(bad.join(", "))} ${bad.length > 1 ? "are" : "is"} already used by another app - pick a different shortcut.</b><br>` : "") +
      (newer ? "Saved. Newer shortcuts still need saving." : T("Shortcuts saved."));
  });
}

// ---------------------------------------------------------------- Mac shortcut editor
// The Mac app registers its own global shortcuts from config.json. Settings records new keys, the server saves them,
// and the app registers them again at once and reports any that another app already holds.
// Windows shortcuts that Delete turns off (the others always open something).
const OFFABLE_HOTKEYS = ["clipboard_hotkey", "screenshot_hotkey", "scrollshot_hotkey"];
const MAC_SHORTCUTS = [["mac_hotkey", T("Open Capy Space")], ["mac_minibar_hotkey", T("Launcher and Ask Capy (mini bar)")],
  ["mac_clipboard_hotkey", T("Clipboard picker")], ["mac_captions_hotkey", T("Live captions")], ["mac_clicktodo_hotkey", T("Click to Do")],
  ["mac_screenshot_hotkey", "Screenshot"], ["mac_scrollshot_hotkey", T("Scrolling screenshot")]];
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
  return `<h3 id="macShortcutsTitle">${TH("Keyboard shortcuts")}</h3>
    <p class="muted" id="macShortcutHelp">${TH("Click a shortcut and press the new keys. Delete turns it off.")}</p>
    <div class="prefs shortcut-editor" role="group" aria-labelledby="macShortcutsTitle">
    ${MAC_SHORTCUTS.map(([key, label]) => `<div class="pref"><b id="label-${key}">${label}</b>
      <span class="shortcut-field"><input class="hkrec shortcut-recorder" data-mac-key="${key}" readonly
        aria-labelledby="label-${key}" aria-describedby="macShortcutHelp" value="${esc(macShortcutLabel(prefs[key]))}">
      <button type="button" class="btn sm shortcut-reset" data-reset="${key}" aria-label="Restore the default ${esc(label)} shortcut"
        ${prefs[key] === prefs.defaults?.[key] ? "hidden" : ""}>${TH("Default")}</button></span></div>`).join("")}</div>
    <div class="row"><button type="button" class="btn go" id="macShortcutSave" disabled>${TH("Save shortcuts")}</button>
      <span id="macShortcutStatus" class="muted" role="status"></span></div>`;
}
function wireMacShortcuts(prefs, revision) {
  const inputs = [...main.querySelectorAll("[data-mac-key]")], save = $("#macShortcutSave"), status = $("#macShortcutStatus");
  const draft = Object.fromEntries(MAC_SHORTCUTS.map(([key]) => [key, prefs[key]]));
  let saving = false;
  const label = key => MAC_SHORTCUTS.find(([k]) => k === key)[1];
  const changes = () => Object.fromEntries(Object.entries(draft).filter(([key, value]) => value !== prefs[key]));
  const refresh = () => {
    const used = Object.entries(draft).filter(([, value]) => value && value !== "off");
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
      : dirty ? T("Unsaved shortcut changes.") : "";
  };
  for (const input of inputs) {
    const key = input.dataset.macKey;
    input.addEventListener("keydown", e => {
      if (["Tab", "Escape"].includes(e.key) || ["Control", "Alt", "Shift", "Meta"].includes(e.key)) return;
      e.preventDefault();
      if (["Delete", "Backspace"].includes(e.key) && !e.metaKey && !e.ctrlKey && !e.altKey) {
        if (key === "mac_hotkey") { status.textContent = T("Capy always needs a shortcut to open it."); return; }
        draft[key] = "off"; refresh(); return;
      }
      const combo = macComboFromEvent(e);
      if (!combo) { status.textContent = T("Use ⌘, ⌃ or ⌥ with a letter, number, F-key or Space."); return; }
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
    status.textContent = T("Saving shortcuts…");
    let result;
    try { result = await api("/api/hub/prefs", body); }
    catch { result = {error: T("Couldn’t save shortcuts. Try again.")}; }
    if (revision !== navRevision) return;
    if (result.error) {
      saving = false; refresh(); status.textContent = result.error; return;
    }
    for (const [key] of MAC_SHORTCUTS) if (key in result) prefs[key] = result[key];
    // Toolbox shortcuts are reported in Settings › Toolbox, so this list names only the core shortcuts.
    const failed = (await applied([])).filter(key => MAC_SHORTCUTS.some(([k]) => k === key));
    if (revision !== navRevision) return;
    saving = false;
    refresh();
    status.textContent = failed.length
      ? `Another app already uses the keys for ${failed.map(key => MAC_SHORTCUTS.find(([k]) => k === key)?.[1] || key).join(" and ")}. Pick different keys.`
      : T("Shortcuts saved.");
  });
  refresh();
}

// ---------------------------------------------------------------- Window snapping and saved layouts
// The Mac app snaps windows and keeps layouts itself (WindowSnapper.swift), so on the Mac the list comes over the
// bridge ("window-layouts…" messages). On Windows, Snap is built in and the server keeps layouts (windowlayouts.py).
// Both store their switches through /api/windows/layouts; the snap shortcuts live in Settings › Toolbox.
function windowSnapSection(mac, prefs) {
  const opt = (key, label, desc) => `<label class="pref pref-switch"><span class="pref-copy"><b id="label-${key}">${label}</b>
    <span id="help-${key}" class="muted">${desc}</span></span>
    <input type="checkbox" data-snap-opt="${key}" aria-labelledby="label-${key}" aria-describedby="help-${key}"
      ${prefs?.[key] === false ? "" : "checked"}></label>`;
  return `<h3 id="winSnapTitle">${mac ? T("Window snapping") : T("Window layouts")}</h3>
    <p class="muted" id="winSnapHelp">${mac
      ? T("Press ⌃⌥ with an arrow to snap the front window to half the screen. ⌃⌥U, I, J and K snap corners, ⌃⌥D, F and G snap thirds, ⌃⌥Return fills the screen, and ⌃⌥Delete puts it back. Change the keys in Toolbox.")
      : T("Windows Snap arranges your windows (Windows key with an arrow, or drag to an edge). Capy remembers where they were for each set of monitors.")}</p>
    <div class="prefs" role="group" aria-labelledby="winSnapTitle" aria-describedby="winSnapHelp">
      ${mac ? opt("mac_window_drag_snap", T("Snap by dragging to a screen edge"), T("Drag a window by its title bar to an edge for a half, a corner for a quarter, the top to fill the screen.")) : ""}
      ${opt("window_layouts_autorestore", T("Put windows back when displays change"), T("When you plug in a set of displays with a saved layout, its windows go back where they were."))}
    </div>
    ${mac ? `<h3 id="winSwitchTitle">${TH("Window switcher")}</h3>
    <p class="muted" id="winSwitchHelp">${TH("Hold ⌥ and press Tab to see every window, then let go to switch. While it’s open, ⌥⇧← and ⌥⇧→ snap the chosen window to a half and ⌥S puts it beside the window you started from. Change the keys or turn it off in Toolbox.")}</p>
    <div class="prefs" role="group" aria-labelledby="winSwitchTitle" aria-describedby="winSwitchHelp">
      ${opt("mac_switcher_previews", T("Show window previews"), T("Each window’s picture instead of its app icon. Needs Screen Recording for Capy Space."))}
      ${opt("mac_switcher_offscreen", T("Include minimized and hidden windows"), T("They come after the windows on screen."))}
    </div>` : ""}
    <details class="pref-sub" id="snapLayoutsBox"><summary>${TH("Saved window layouts")}</summary>
      <div class="prefs"><div class="pref"><span class="pref-copy"><b>${TH("This set of displays")}</b><span class="muted" id="snapDisplays">${TH("One layout per set of displays.")}</span></span>
        <button type="button" class="btn" id="snapSaveLayout">${TH("Save layout for these displays")}</button></div></div>
      <ul class="prefs snap-layouts" id="snapLayouts" aria-label="${TH("Saved window layouts")}"><li class="muted">${TH("Loading…")}</li></ul>
    </details>
    <p id="snapStatus" class="muted" role="status"></p>`;
}
function wireWindowSnap(mac, revision) {
  const list = $("#snapLayouts"), status = $("#snapStatus"), saveBtn = $("#snapSaveLayout");
  if (!list) return;
  const bridge = window.chrome?.webview;
  const render = r => {
    if (revision !== navRevision || !r) return;
    for (const input of main.querySelectorAll("[data-snap-opt]")) {
      if (typeof r[input.dataset.snapOpt] === "boolean") input.checked = r[input.dataset.snapOpt];
    }
    if (Array.isArray(r.displays) && r.displays.length) $("#snapDisplays").textContent = `Connected now: ${r.displays.join(", ")}.`;
    const layouts = Array.isArray(r.layouts) ? r.layouts : [];
    list.innerHTML = layouts.length ? layouts.map(l => `<li class="pref"><span class="pref-copy"><b>${esc(l.name)}${l.current ? " (connected now)" : ""}</b>
        <span class="muted">${esc(l.summary)}${l.saved ? ` · saved ${esc(new Date(l.saved).toLocaleString())}` : ""}</span></span>
        <span class="row"><button type="button" class="btn sm" data-layout-restore="${esc(l.id)}" aria-label="Restore ${esc(l.name)}">${TH("Restore")}</button>
        <button type="button" class="btn sm" data-layout-delete="${esc(l.id)}" aria-label="Remove ${esc(l.name)}">${TH("Remove")}</button></span></li>`).join("")
      : `<li class="muted">${TH("No saved layouts yet. Arrange your windows, then save.")}</li>`;
    if (mac && r.accessibility === false) status.textContent = T("Allow Accessibility for Capy Space in System Settings so it can move windows.");
    else if (r.message) status.textContent = r.message;
    else if (r.error) status.textContent = r.error;
  };
  // Mac: ask the app, and keep listening (a layout saved from the menu bar updates the list).
  let ask, load;
  if (mac && bridge?.addEventListener) {
    let merged = {};
    const listen = e => {
      if (!document.body.contains(list)) { bridge.removeEventListener("message", listen); return; }
      if (e.data?.type === "window-layouts") { merged = {...merged, ...e.data, message: e.data.message}; render(merged); }
    };
    bridge.addEventListener("message", listen);
    ask = (command, busy) => { status.textContent = busy || ""; bridge.postMessage(command); };
    load = () => ask("window-layouts");
  } else {
    const send = async (body, busy) => {
      status.textContent = busy || "";
      try { render(await api("/api/windows/layouts", body)); }
      catch { status.textContent = T("Couldn’t reach Capy. Try again."); }
    };
    ask = (command, busy) => {
      const [, action, id] = command.split(":");
      send({action, id}, busy);
    };
    load = () => api("/api/windows/layouts").then(render).catch(() => { status.textContent = T("Window layouts couldn’t be loaded."); });
  }
  // The list loads when it's opened, so Settings itself opens without asking the app or the server for it.
  const box = $("#snapLayoutsBox");
  box.addEventListener("toggle", () => { if (box.open && !box.dataset.loaded) { box.dataset.loaded = "1"; load(); } });
  saveBtn.addEventListener("click", () => ask("window-layouts:save", T("Saving where your windows are…")));
  list.addEventListener("click", e => {
    const restore = e.target.closest("[data-layout-restore]"), remove = e.target.closest("[data-layout-delete]");
    if (restore) ask(`window-layouts:restore:${restore.dataset.layoutRestore}`, T("Moving windows…"));
    if (remove) ask(`window-layouts:delete:${remove.dataset.layoutDelete}`);
  });
  for (const input of main.querySelectorAll("[data-snap-opt]")) {
    input.addEventListener("change", async () => {
      input.disabled = true;
      try {
        const r = await api("/api/windows/layouts", {action: "options", [input.dataset.snapOpt]: input.checked});
        if (revision !== navRevision) return;
        input.checked = r[input.dataset.snapOpt] !== false;
        status.textContent = "Saved.";
        if (mac) bridge?.postMessage("reload-shortcuts");  // the app reads the new switches from config.json
      } catch { input.checked = !input.checked; status.textContent = T("Couldn’t save. Try again."); }
      finally { input.disabled = false; }
    });
  }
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
    interval_seconds:"screen capture frequency", retention_days:"history retention duration", history_max_gb:"storage disk space size limit cap", history_compact_days:"compact compress storage disk space",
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
      const control = row.querySelector("[data-pk], [data-key], #helloDuration, #webclear, #clearScreenRange, #clearClipScope");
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
  index(T("Capy Shield"), workspace.querySelector("#prefShield"), null, "protection privacy");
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
  const nativeMac = window.chrome?.webview?.platform === "macos";
  box.innerHTML = `
    <section class="pref-group" id="prefs-privacy" data-icon="lock" aria-labelledby="prefs-privacy-title" hidden><h2 id="prefs-privacy-title" tabindex="-1"><span class="section-glyph" aria-hidden="true">${icon("lock")}</span>${TH("Privacy & recording")}</h2>
    <div class="pref-body">
    <details class="pref-sub" id="prefs-dashboard"><summary>${TH("Privacy dashboard")}</summary>
    <div class="prefs" id="privacyDash"><span class="muted" role="status">${TH("Loading…")}</span></div>
    </details>
    ${nativeMac ? `<div class="prefs"><div class="pref"><div class="pref-copy"><b>${TH("Permissions checkup")}</b><span class="muted">${TH("See which Mac permissions Capy has, what each one is for, and open the right System Settings pane.")}</span></div>
      <button type="button" class="btn" id="prefPermissions">${TH("Check permissions…")}</button></div></div>` : ""}
    <h3>${TH("Device lock")}</h3><div class="prefs">
      ${tog("lock_with_hello", mac ? T("Lock with Touch ID or Mac password") : T("Lock with Windows Hello"),
        mac ? T("Authenticate once to view protected history and files. Capy pauses access while your Mac is locked.")
          : T("Ask for your face, fingerprint or PIN before showing screen history, meeting notes or answers from your files"))}
      <div class="pref"><label for="helloDuration"><b>${TH("Stay unlocked")}</b></label>
        <select id="helloDuration" class="hkrec">
          <option value="session" ${p.lock_minutes > 0 ? "" : "selected"}>${mac ? T("Until Capy quits or you sign out") : T("Until Windows locks or restarts")}</option>
          <option value="timed" ${p.lock_minutes > 0 ? "selected" : ""}>${TH("For a set time")}</option>
        </select>
        <label id="helloTimed" ${p.lock_minutes > 0 ? "" : "hidden"}><input type="number" id="helloMinutes" min="1" max="240"
          value="${p.lock_minutes > 0 ? p.lock_minutes : 15}" aria-label="${TH("Unlock duration in minutes")}" class="hkrec" style="width:80px"> minutes</label></div>
    </div>
    <h3>${TH("Screen history")}</h3><div class="prefs">
      <div class="pref"><label for="pref-retention_days"><b>${TH("Keep screen history for")}</b></label><span class="pref-measure"><input type="number" id="pref-retention_days" data-pk="retention_days" min="1" max="3650" value="${p.retention_days}" class="hkrec" style="width:80px"> days</span></div>
      <div class="pref app-rules-pref"><div class="pref-copy"><b id="app-rules-title">${TH("Keep some apps for a different time")}</b><span class="muted">${TH("For example Slack for 7 days and Safari for 90. A website like slack.com works in any browser. You can also check an app more or less often.")}</span></div>
        <textarea id="pref-app-history" data-pk="app_history_rules" data-list="1" hidden aria-hidden="true" tabindex="-1">${lines(p.app_history_rules)}</textarea>
        <div class="app-rules" role="group" aria-labelledby="app-rules-title"><div class="app-rules-list"></div>
          <datalist id="app-rules-apps"></datalist>
          <button type="button" class="btn sm app-rule-add">${TH("Add app or website")}</button></div></div>
      <div class="pref"><label for="pref-history_max_gb"><span class="pref-copy"><b>${TH("Limit screen history to")}</b><span class="muted">${TH("The oldest snapshots are removed first. 0 means no limit.")}</span></span></label><span class="pref-measure"><input type="number" id="pref-history_max_gb" data-pk="history_max_gb" min="0" max="10000" value="${p.history_max_gb ?? 20}" class="hkrec" style="width:80px"> GB</span></div>
      <div class="pref"><label for="pref-history_compact_days"><span class="pref-copy"><b>${TH("Shrink snapshots older than")}</b><span class="muted">${TH("Saves them smaller while plugged in. Text and search stay the same. 0 turns this off.")}</span></span></label><span class="pref-measure"><input type="number" id="pref-history_compact_days" data-pk="history_compact_days" min="0" max="3650" value="${p.history_compact_days ?? 7}" class="hkrec" style="width:80px"> days</span></div>
      ${tog("exclude_private", T("Skip private browsing"), mac ? T("Skip private windows and browser windows whose privacy mode Capy can’t verify.") : T("Skip InPrivate, Incognito, and private browsing windows."))}
      ${tog("redact_secrets", T("Blank out secrets"), "Cover card numbers, IBANs, ID numbers, API keys and passwords in snapshots before they're saved")}
    </div>
    <div class="prefs">
      ${tog("screen_aware", T("Allow window context"), T("Include a verified window in a local answer. Recording exclusions apply."))}
    </div>
    <details class="pref-sub" id="prefs-capture-advanced"><summary>${TH("Advanced capture")}</summary>
    <div class="prefs">
      <div class="pref"><label for="pref-interval_seconds"><b>${TH("Check the screen every")}</b></label><span class="pref-measure"><input type="number" id="pref-interval_seconds" data-pk="interval_seconds" min="1" max="60" value="${p.interval_seconds}" class="hkrec" style="width:80px"> seconds</span></div>
      <div class="pref"><label for="pref-idle_pause_seconds"><b>${TH("Pause after no activity for")}</b></label><span class="pref-measure"><input type="number" id="pref-idle_pause_seconds" data-pk="idle_pause_seconds" min="30" max="7200" value="${p.idle_pause_seconds}" class="hkrec" style="width:90px"> seconds</span></div>
    </div>
    </details>
    <details class="pref-sub" id="prefs-exclusions"><summary>${TH("Recording exclusions")}</summary>
    <div class="prefs"><div class="pref" style="align-items:flex-start"><label for="pref-exclude_processes"><b>${TH("Never record these apps")}<br><span class="muted" style="font-weight:400">${TH("One app name per line")}</span></b></label>
        <textarea id="pref-exclude_processes" data-pk="exclude_processes" data-list="1" rows="5" class="hkrec" style="width:340px">${lines(p.exclude_processes)}</textarea></div>
      <div class="pref" style="align-items:flex-start"><label for="pref-exclude_title_keywords"><b>${TH("Never record windows whose title contains")}<br><span class="muted" style="font-weight:400">one per line, e.g. your bank's name</span></b></label>
        <textarea id="pref-exclude_title_keywords" data-pk="exclude_title_keywords" data-list="1" rows="5" class="hkrec" style="width:340px">${lines(p.exclude_title_keywords)}</textarea></div>
      <div class="pref" style="align-items:flex-start"><label for="pref-exclude_sites"><b>${TH("Never record these websites")}<br><span class="muted" style="font-weight:400">one per line, e.g. mybank.com (includes its subdomains)</span></b></label>
        <textarea id="pref-exclude_sites" data-pk="exclude_sites" data-list="1" rows="4" class="hkrec" style="width:340px" placeholder="mybank.com&#10;mail.google.com">${lines(p.exclude_sites)}</textarea></div></div>
    </details>
    <details class="pref-sub" id="prefs-backup"><summary>${TH("Backup & restore")}</summary>
    <div class="prefs" id="bkbox"></div>
    </details>
    <section class="pref-clear" id="prefs-delete" aria-labelledby="prefs-delete-title"><h3 id="prefs-delete-title">${TH("Clear history")}</h3>
    <div class="prefs">
      <div class="pref"><div class="pref-copy"><label for="clearScreenRange"><b>${TH("Clear screen history")}</b></label><span class="muted">${TH("Permanently deletes snapshots and their text, including any in Recently deleted. Your files, creations and settings stay.")}</span></div>
        <select id="clearScreenRange" class="hkrec" style="width:170px">${[["15", T("Last 15 minutes")], ["60", T("Last hour")], ["1440", T("Last 24 hours")], ["all", T("All screen history")]].map(([v, l]) => `<option value="${v}">${esc(l)}</option>`).join("")}</select>
        <button type="button" class="btn danger" id="clearScreen">${TH("Clear…")}</button></div>
      <div class="pref"><div class="pref-copy"><label for="clearClipScope"><b>${TH("Clear clipboard history")}</b></label><span class="muted">${TH("Permanently deletes saved clips, including any in Recently deleted. What you copy next is still saved while Clipboard history is on.")}</span></div>
        <select id="clearClipScope" class="hkrec" style="width:170px">${[["unpinned", T("Unpinned clips")], ["all", T("All clips, including pins")]].map(([v, l]) => `<option value="${v}">${esc(l)}</option>`).join("")}</select>
        <button type="button" class="btn danger" id="clearClips">${TH("Clear…")}</button></div>
      <p class="muted" id="clearHistoryStatus" role="status"></p>
    </div>
    <dialog id="clearHistoryDialog" class="report-dialog" aria-labelledby="clearHistoryTitle" aria-describedby="clearHistoryWarning"><h2 id="clearHistoryTitle"></h2><p id="clearHistoryWarning"></p>
      <label id="clearHistoryTyped" hidden>${TH("Type DELETE to confirm")} <input class="hkrec" autocomplete="off" spellcheck="false"></label>
      <div class="row"><button type="button" class="btn" id="clearHistoryCancel" autofocus>${TH("Cancel")}</button><button type="button" class="btn danger" id="clearHistoryGo"></button></div></dialog>
    </section>
    </div></section>
    <section class="pref-group" id="prefs-toolbox" data-icon="tools" aria-labelledby="prefs-toolbox-title" hidden><h2 id="prefs-toolbox-title" tabindex="-1"><span class="section-glyph" aria-hidden="true">${icon("tools")}</span>${TH("Toolbox")}</h2>
    <div class="pref-body" id="toolboxBox"><span class="muted" role="status">${TH("Loading tools…")}</span></div></section>
    <section class="pref-group" id="prefs-appearance" data-icon="screen" aria-labelledby="prefs-appearance-title" hidden><h2 id="prefs-appearance-title" tabindex="-1"><span class="section-glyph" aria-hidden="true">${icon("screen")}</span>${TH("Appearance & shortcuts")}</h2>
    <div class="pref-body">
    <div class="prefs">
      <div class="pref"><div class="pref-copy"><label for="pref-theme"><b>${TH("Theme")}</b></label><span class="muted" style="flex:1">${TH("Automatic follows your system appearance")}</span></div>
        <select id="pref-theme" data-pk="theme" class="hkrec" style="width:200px">${[["auto", "Automatic"], ["dark", "Dark"], ["light", "Light"]].map(([v, l]) => `<option value="${v}" ${(p.theme || "auto") === v ? "selected" : ""}>${l}</option>`).join("")}</select></div>
      <div class="pref"><div class="pref-copy"><label for="pref-density"><b>${TH("Density")}</b></label><span class="muted" style="flex:1">${TH("Compact fits more rows on screen")}</span></div>
        <select id="pref-density" data-pk="density" class="hkrec" style="width:200px">${[["comfortable", T("Comfortable")], ["compact", T("Compact")]].map(([v, l]) => `<option value="${v}" ${(p.density || "comfortable") === v ? "selected" : ""}>${esc(l)}</option>`).join("")}</select></div>
      <div class="pref"><div class="pref-copy"><label for="pref-text_size"><b>${TH("Answer text size")}</b></label><span class="muted" style="flex:1">${TH("How big Capy’s answers read")}</span></div>
        <select id="pref-text_size" data-pk="text_size" class="hkrec" style="width:200px">${[["standard", T("Standard")], ["large", T("Large")], ["larger", T("Extra large")]].map(([v, l]) => `<option value="${v}" ${(p.text_size || "standard") === v ? "selected" : ""}>${esc(l)}</option>`).join("")}</select></div>
      <div class="pref"><div class="pref-copy"><label for="pref-hub_style"><b>${TH("Window mode")}</b></label><span class="muted" style="flex:1">${windows ? T("Hold your Capy shortcut to switch Active Overlay on or off.") : (p.hub_styles || []).includes("active") ? "Full-screen glass, a resizable window, or Active Overlay, a small Capy that follows your pointer and answers about the window under it." : T("Choose a full-screen overlay or a resizable window.")}</span></div>
        <select id="pref-hub_style" data-pk="hub_style" data-applied="${esc(p.hub_style || "overlay")}" class="hkrec" style="width:200px">${[["overlay", "Full-screen glass"], ["active", T("Active Overlay")], ["window", "Window"]].filter(([v]) => !p.hub_styles || p.hub_styles.includes(v)).map(([v, l]) => `<option value="${v}" ${(p.hub_style || "overlay") === v ? "selected" : ""}>${l}</option>`).join("")}</select></div>
    </div>
    <div class="prefs"><div class="pref"><div class="pref-copy"><b>${TH("Shortcuts inside Capy")}</b><span class="muted" style="flex:1">${TH("Number keys with {key} open pages, J and K move through lists, and ? lists them all.", {key:/Mac/.test(navigator.platform) ? "⌘" : "Ctrl"})}</span></div>
      <button type="button" class="btn" id="prefShowKeys">${TH("Show all…")}</button></div></div>
    ${shortcuts}
    </div></section>
    <section class="pref-group" id="prefs-answers" data-icon="brain" aria-labelledby="prefs-answers-title" hidden><h2 id="prefs-answers-title" tabindex="-1"><span class="section-glyph" aria-hidden="true">${icon("brain")}</span>${TH("Answers & memory")}</h2>
    <div class="pref-body">
    <div class="prefs">
      <div class="pref"><div class="pref-copy"><label for="pref-capy_personality"><b>${TH("Capy’s personality")}</b></label>
        <span id="capyPersonalityHint" class="muted" aria-live="polite"></span></div>
        <select id="pref-capy_personality" data-pk="capy_personality" aria-describedby="capyPersonalityHint" class="hkrec" style="width:200px">
          ${[["partner", TH("Partner")], ["companion", TH("Companion")], ["operator", TH("Operator")]].map(([v, label]) =>
            `<option value="${v}" ${p.capy_personality === v ? "selected" : ""}>${label}</option>`).join("")}
        </select></div>
    </div>
    <details class="pref-sub" id="prefs-web"><summary>${TH("Web answers")}</summary>
    <div class="prefs">
      ${tog("web_auto", T("Go online for live questions"), T("When Shield permits, Capy sends your question or lookup terms to a web service."))}
      ${tog("shield_web", T("Allow public searches with Shield on"), T("Capy may send public questions or terms to approved search and data providers. Leave private details out. Attachments and temporary chats stay local. The globe beside Add current window controls this permission."))}
      <div class="pref"><div class="pref-copy"><label for="pref-web_home_city"><b>${TH("Home city")}</b></label><span class="muted" style="flex:1">${TH("For weather when you don't name a place")}</span></div>
        <input id="pref-web_home_city" data-pk="web_home_city" class="hkrec" style="width:220px" placeholder="e.g. Chicago, IL" value="${esc(p.web_home_city || "")}"></div>
      <div class="pref"><div class="pref-copy"><label for="pref-web_units"><b>${TH("Units")}</b></label><span class="muted" style="flex:1">${TH("Weather temperature and wind")}</span></div>
        <select id="pref-web_units" data-pk="web_units" class="hkrec" style="width:200px">${[["us", "°F, mph"], ["metric", "°C, km/h"]].map(([v, l]) => `<option value="${v}" ${(p.web_units || "us") === v ? "selected" : ""}>${l}</option>`).join("")}</select></div>
      <div class="pref" style="align-items:flex-start"><label for="pref-web_teams"><b>${TH("Teams you follow")}<br><span class="muted" style="font-weight:400">one per line, e.g. Lakers; kept fresh so answers are instant</span></b></label>
        <textarea id="pref-web_teams" data-pk="web_teams" data-list="1" rows="3" class="hkrec" style="width:340px">${lines(p.web_teams)}</textarea></div>
      <div class="pref" style="align-items:flex-start"><label for="pref-web_topics"><b>${TH("News topics you follow")}<br><span class="muted" style="font-weight:400">one per line, e.g. NASA, AI chips</span></b></label>
        <textarea id="pref-web_topics" data-pk="web_topics" data-list="1" rows="3" class="hkrec" style="width:340px">${lines(p.web_topics)}</textarea></div>
      <div class="pref"><div class="pref-copy"><label for="pref-web_brave_key"><b>${TH("Brave Search API key")}</b></label><span class="muted" style="flex:1">${TH("Optional key for general web searches.")}</span></div>
        <input id="pref-web_brave_key" data-pk="web_brave_key" type="password" class="hkrec" style="width:220px" autocomplete="off" value="${esc(p.web_brave_key || "")}"></div>
      <div class="pref"><div class="pref-copy"><b>${TH("Web cache")}</b><span class="muted" style="flex:1">${TH("Cached pages and places used by web answers.")}</span></div>
        <button class="btn" type="button" id="webclear">${TH("Clear web cache")}</button><span role="status" id="webclearStatus"></span></div>
    </div>
    </details>
    <details class="pref-sub" id="prefs-memory"><summary>${TH("Capy’s memory")}</summary>
    <div class="prefs">
      ${tog("capy_memory", T("Remember what I tell Capy"), T("Say “remember that…” or “forget…”. Saved memories are encrypted on this device."))}
      ${tog("capy_learn", T("Let Capy note things from our chats"), T("Capy can save personal details you mention. Each note appears with Undo. Health, money and passwords are excluded."))}
      <div class="pref" style="display:block" id="membox"><span class="spinner"></span></div>
    </div>
    </details>
    <details class="pref-sub" id="prefs-browser"><summary>${TH("Browser extension")}</summary>
    <div class="prefs"><div class="pref" style="display:block" id="browserbox"><span class="spinner"></span></div></div>
    </details>
    <details class="pref-sub" id="prefs-briefings"><summary>${TH("Briefings & notifications")}</summary>
    <div class="prefs">
      ${tog("briefing_auto", T("Brief me the first time I open Capy each morning"), "Weather, your teams, headlines on your topics, what you worked on yesterday, your reminders and promises. Or just say “good morning” anytime")}
      <div class="pref"><div class="pref-copy"><label for="pref-briefing_time"><b>${TH("Briefing ready at")}</b></label><span class="muted" style="flex:1">${TH("A gentle notification at this time when you’re at your device. Leave blank to turn it off.")}</span></div>
        <input id="pref-briefing_time" data-pk="briefing_time" class="hkrec" style="width:120px" placeholder="07:30" value="${esc(p.briefing_time ?? "07:30")}"></div>
      ${tog("recap_evening", T("End-of-day recap"), T("A notification when your Day in review is ready: what you worked on, meetings, promises and where the time went. Only on days you’re at your device"))}
      <div class="pref"><div class="pref-copy"><label for="pref-recap_time"><b>${TH("Recap ready at")}</b></label><span class="muted" style="flex:1">${TH("When the end-of-day recap arrives, in 24-hour time.")}</span></div>
        <input id="pref-recap_time" data-pk="recap_time" class="hkrec" style="width:120px" placeholder="18:00" value="${esc(p.recap_time ?? "18:00")}"></div>
      ${mac ? tog("activity_quiet_hours", T("Quiet hours"), T("Mute Capy’s notifications between 10 p.m. and 7 a.m. local time."))
        : tog("nudges", "Nudges", "A toast when your team's game is about to start or ends, and when rain is coming at home. Quiet during Do not disturb, presentations and full screen")}
      ${tog("promises", T("Keep track of my promises"), `When you say “I’ll send the deck Friday”, Capy offers to add it to ${mac ? "Reminders" : T("To Do")} and lists it in your briefing. Ask “what did I promise?” anytime. Nothing is added until you press Add`)}
      ${tog("promises_meetings", "…from meetings", T("Your own lines and the action items assigned to you in meeting notes"))}
      ${tog("promises_screen", "…from mail and chat on screen", T("Lines like “I’ll get back to you tomorrow” that Capy reads in mail and chat windows saved to your history. Capy can’t always tell who wrote them, so it only offers"))}
      ${tog("promises_notify", "…and tell me when one turns up", T("At most one notification every 20 minutes"))}
    </div>
    <div class="prefs">
      ${tog("dnd", T("Do not disturb"), T("Mute Capy Space notifications."))}
    </div>
    </details>
    </div></section>
    <section class="pref-group" id="prefs-voice" data-icon="mic" aria-labelledby="prefs-voice-title" hidden><h2 id="prefs-voice-title" tabindex="-1"><span class="section-glyph" aria-hidden="true">${icon("mic")}</span>${TH("Voice & meetings")}</h2>
    <div class="pref-body">
    <h3>${TH("Voice")}</h3><div class="prefs">
      ${p.voice_pack_available !== false ? `<div class="pref"><div class="pref-copy"><label for="pref-voice_name"><b>${TH("Spoken answers voice")}</b></label><span class="muted" style="flex:1">${TH("On-device voice for spoken answers")}</span></div>
        <select id="pref-voice_name" data-pk="voice_name" class="hkrec" style="width:220px">${[["af_heart", T("Heart (US, warm)")], ["af_bella", T("Bella (US)")], ["af_nicole", T("Nicole (US, soft)")], ["am_michael", T("Michael (US)")], ["am_fenrir", T("Fenrir (US, deep)")], ["bf_emma", T("Emma (UK)")], ["bm_george", T("George (UK)")]].map(([v, l]) => `<option value="${v}" ${(p.voice_name || "af_heart") === v ? "selected" : ""}>${l}</option>`).join("")}</select>
        <button class="btn" type="button" id="vtest">${TH("Test voice")}</button><span role="status" id="vtestStatus"></span></div>`
        : mac ? `<p class="muted">${TH("Spoken answers use the Mac’s system voice. For a natural on-device voice, download it from Media setup in the Capy Space menu (about 354 MB).")}</p>` : ""}
      ${tog("wake_word", "“Hey Capy” wake word", mac ? T("Uses the Mac’s on-device speech recognizer while listening.")
        : T("Say “Hey Capy” (or “Hey Recall”) to start a voice conversation using the offline recognizer. Off in energy saver."))}
    </div>
    <h3>${TH("Meeting notes")}</h3><div class="prefs">
      ${windows || mac ? `
      <div class="pref"><div class="pref-copy"><label for="pref-meetings_detect"><b>${TH("When a call starts")}</b></label><span class="muted" style="flex:1">${mac ? "Zoom, Teams, FaceTime, Meet in a browser, Slack…" : "Teams, Zoom, Meet in a browser, Slack, Discord…"} start using the microphone</span></div>
        <select id="pref-meetings_detect" data-pk="meetings_detect" class="hkrec" style="width:250px">
          ${[["ask", "Ask: “Take meeting notes?”"], ["auto", T("Start notes automatically")], ["off", T("Do nothing")]].map(([v, l]) => `<option value="${v}" ${p.meetings_detect === v ? "selected" : ""}>${l}</option>`).join("")}
        </select></div>
      ${tog("meetings_detect_browsers", T("Also ask for browser calls"), `Google Meet, web Teams… in ${mac ? "Safari, Chrome or Firefox" : "Edge, Chrome or Firefox"}. Off by default because browsers also use the microphone for dictation`)}
      ${tog("meetings_autostop", T("Stop when the call ends"), T("Notes started for a call stop by themselves once the app lets go of the microphone (manual recordings never stop by themselves)"))}
      <div class="pref" style="align-items:flex-start"><label for="pref-meetings_detect_ignore"><b>${TH("Never ask for these apps")}<br><span class="muted" style="font-weight:400">one per line, e.g. Chrome, Discord</span></b></label>
        <textarea id="pref-meetings_detect_ignore" data-pk="meetings_detect_ignore" data-list="1" rows="3" class="hkrec" style="width:340px">${lines(p.meetings_detect_ignore)}</textarea></div>`
      : '<div class="pref">Start recording from Meeting notes. Choose the microphone, system audio, or both.</div>'}
      ${windows || mac ? tog("meetings_calendar", T("Use my calendar"), mac ? T("Names notes after the Calendar event on at the time and lists who was invited. macOS asks for Calendar access the first time. Read on this Mac only")
        : T("Names notes after the Outlook meeting on at the time and lists who was invited, when classic Outlook is open. Read on this PC only")) : ""}
      ${tog("meetings_speakers", T("Tell speakers apart"), T("Labels each voice in the transcript (Speaker 1, Speaker 2…) and names them when the meeting makes it clear. Voice prints stay in memory during the meeting and are never saved"))}
    </div>
    </div></section>
    <section class="pref-group" id="prefs-features" data-icon="capyplugins" aria-labelledby="prefs-features-title" hidden><h2 id="prefs-features-title" tabindex="-1"><span class="section-glyph" aria-hidden="true">${icon("capyplugins")}</span>${TH("Features & power")}</h2>
    <div class="pref-body">
    <div class="prefs">
      ${windows ? tog("clicktodo", T("Click to Do"), T("Hotkey overlay to act on anything on screen")) : ""}
      ${tog("livecaptions", T("Live captions"), T("Caption and translate audio"))}
      ${tog("fileindex", T("File search indexing"), T("Index documents and images in your folders"))}
      ${tog("screenshot_search", T("Screenshot search"), `Read the words in your screenshots on this device, so asking for “the screenshot with…” finds them. Recognized secrets are left out.${mac ? " macOS asks once to let Capy read the Desktop." : ""}`)}
      ${tog("clipboard_history", T("Clipboard history"), T("Save copied text on this device. Capy skips excluded apps, private windows, and recognized secrets."))}
      ${tog("clipboard_auto_paste", T("Paste when selecting in the Clipboard picker"), T("Paste into the app you opened the picker from. When off, Enter copies and Alt+Enter pastes."))}
      ${mac ? tog("clipboard_preview", T("Show clipboard previews"), T("Show a longer preview when hovering over a saved item.")) +
        '<label class="pref">'+TH("Clipboard check interval (ms)")+'<input id="pref-clipboard_poll_ms" type="number" class="hkrec" data-pk="clipboard_poll_ms" min="100" max="2000" value="'+esc(String(p.clipboard_poll_ms ?? 500))+'"></label>'+
        '<label class="pref">'+TH("Ignore additional pasteboard types, one per line")+'<textarea data-pk="clipboard_skip_types" id="pref-clipboard_skip_types" data-list="1" rows="3" placeholder="com.example.private">'+esc((p.clipboard_skip_types || []).join("\n"))+'</textarea></label>' : ""}
      ${windows || mac ? tog("clipboard_images", T("Save copied images"), T("Save copied images in Clipboard history. Images may contain private details.")) : ""}
      ${windows || mac ? tog("clipboard_media", T("Save formatting and file lists"), T("Keep supported text formatting and the paths of copied files in Clipboard history.")) : ""}
      ${windows || mac ? tog("screenshots", "Screenshots", `Capture an area or window (${mac ? "⌃⌥S" : "Ctrl+Alt+S"}) or a scrolling page (${mac ? "⌃⌥R" : "Ctrl+Alt+R"}), then mark it up, copy its text or pin it on top. Capy's own windows are left out.`) : ""}
      ${windows || mac ? tog("screenshot_save", T("Save screenshots as files"), T("Also save each screenshot as a PNG in the folder below.")) : ""}
      ${windows || mac ? tog("screenshot_history", T("List screenshots in Clipboard history"), T("Keep each screenshot in Clipboard history, even when saving copied images is off.")) : ""}
      ${windows || mac ? `<div class="pref"><label for="pref-screenshot_folder"><b>${TH("Screenshots folder")}<br><span class="muted" style="font-weight:400">${TH("Empty uses Pictures › Capy Screenshots.")}</span></b></label>
        <input id="pref-screenshot_folder" data-pk="screenshot_folder" class="hkrec" style="width:340px" value="${esc(p.screenshot_folder || "")}" placeholder="Pictures/Capy Screenshots"></div>` : ""}
      <div class="pref" style="align-items:flex-start"><label for="pref-files_roots"><b>${TH("Folders to index")}<br><span class="muted" style="font-weight:400">${mac ? T("One full folder path per line. An empty list indexes no folders.") : T("One per line. Leave empty to use the default folders.")}</span></b></label>
        <textarea id="pref-files_roots" data-pk="files_roots" data-list="1" rows="4" class="hkrec" style="width:340px" placeholder="${esc((p.files_roots_effective || []).join("\n"))}">${lines(p.files_roots)}</textarea></div>
    </div>
    <h3>${TH("Battery")}</h3><div class="prefs">
      ${tog("power_save", T("Save battery"), T("On battery: file indexing and image descriptions wait for the charger, screen history checks half as often, and the search index catches up in small batches"))}
      ${tog("power_pause_history_on_saver", T("Pause screen history in energy saver"), T("Pause snapshots in Energy Saver or when the battery is low."))}
      <div class="pref"><label for="pref-power_low_percent"><b>${TH("Treat the battery as low at")}</b></label><span class="pref-measure"><input type="number" id="pref-power_low_percent" data-pk="power_low_percent" min="5" max="60" value="${p.power_low_percent ?? 20}" class="hkrec" style="width:80px"> %</span></div>
      ${mac ? `<div class="pref"><label for="pref-low_power"><b>${TH("Low-power mode")}<br><span class="muted" style="font-weight:400">${TH("Pauses screen history, indexing and photo descriptions, and answers with the smaller model if it's installed. Automatic turns it on with macOS Low Power Mode or a low battery.")}</span></b></label>
        <select id="pref-low_power" data-pk="low_power" class="hkrec" style="width:200px">${[["auto", "Automatic"], ["on", "On"], ["off", "Off"]].map(([v, l]) => `<option value="${v}" ${(p.low_power || "auto") === v ? "selected" : ""}>${l}</option>`).join("")}</select></div>` : ""}
    </div>
    <details class="pref-sub" id="prefs-keepawake"><summary>${TH("Keep awake")}</summary>
    <div class="prefs" id="kabox"><div class="pref"><span class="spinner"></span></div></div>
    </details>
    ${windows ? `<details class="pref-sub" id="prefs-power"><summary>${TH("Windows power modes")}</summary>
    <div class="prefs" id="pwrbox"><div class="pref"><span class="spinner"></span></div></div>
    </details>` : ""}
    </div></section>
    <section class="pref-group" id="prefs-advanced" data-icon="settings" aria-labelledby="prefs-advanced-title" hidden><h2 id="prefs-advanced-title" tabindex="-1"><span class="section-glyph" aria-hidden="true">${icon("settings")}</span>${TH("Advanced & diagnostics")}</h2>
    <div class="pref-body">
    ${nativeMac ? `<details class="pref-sub" id="prefs-support"><summary>${TH("Help & removal")}</summary><div class="prefs">
      <div class="pref"><div class="pref-copy"><b>${TH("Report a problem")}</b><span class="muted">${TH("Saves Capy’s logs and basic Mac details in one zip on your Desktop, with keys, tokens, passwords and email addresses removed. Nothing is sent; you choose where it goes.")}</span></div>
        <button type="button" class="btn" id="prefReportProblem">${TH("Report a problem…")}</button></div>
      <div class="pref"><div class="pref-copy"><b>${TH("Beta updates")}</b><span class="muted">${TH("Get test builds before everyone else. Choose it from the Capy Space menu under Help.")}</span></div></div>
      <div class="pref"><div class="pref-copy"><b>${TH("Remove Capy Space from this Mac")}</b><span class="muted">${TH("Deletes your history, notes, models and settings, the data key in Keychain and the login item, then lists the permissions to turn off.")}</span></div>
        <button type="button" class="btn danger" id="prefRemoveCapy">${TH("Remove Capy Space…")}</button></div>
    </div></details>` : ""}
    <details class="pref-sub" id="prefs-devicechecks"><summary>${TH("Device checks")}</summary>
      <div id="deviceChecks"><p class="muted">${TH("Device checks are unavailable.")}</p></div></details>
    <details class="pref-sub" id="prefs-health"><summary>${TH("Health")}</summary>
    <div class="prefs" id="prefsHealth"></div>
    </details>
    <details class="pref-sub" id="prefs-selfcheck"><summary>${TH("Self-check")}</summary>
    <div class="prefs" id="scbox"></div>
    </details>
    <details class="pref-sub"><summary>${TH("Local model tuning")}</summary><div class="prefs">
      <div class="pref"><div class="pref-copy"><b>${TH("Writing style")}</b><span id="styleSummary" class="muted">${esc(window.capyWork?.describe(p.writing_style) || "")}</span></div>
        <button class="btn sm" type="button" id="editWriting">${TH("Customize writing")}</button></div>
      ${tog("llm_adaptive", T("Automatic deep think"), T("For complex requests, use the installed deep model when plugged in with enough memory. Short replies use your usual model. No downloads."))}
      ${p.smart_model_installed ? tog("llm_smart", T("Use the smarter chat model"), `${esc(p.smart_model_name || T("The smarter model"))} gives better answers than the standard model and uses more memory while loaded. It switches on the next question.`)
        + (p.smart_model_upgrade ? `<p class="muted">${esc(p.smart_model_upgrade)} answers better than Gemma 4 12B and writes faster. Download it from Media setup in the Capy Space menu.</p>` : "")
        : p.smart_model_supported ? `<p class="muted">This Mac has enough memory for a smarter chat model, ${esc(p.smart_model_name || "")}. Download it from Media setup in the Capy Space menu.</p>` : ""}
      ${p.deep_model_supported && !p.review_model_available ? `<p class="muted">${TH("This Mac has enough memory for deep think, Inkling 2 Mini (about 18.7 GB), which reasons through hard questions when you say “think hard”. Download it from Media setup in the Capy Space menu.")}</p>` : ""}
      <div class="pref"><label for="pref-llm_context_tokens"><b>${TH("Conversation context")}</b></label>
        <span class="pref-measure"><input id="pref-llm_context_tokens" data-pk="llm_context_tokens" type="number" min="4096" max="32768" value="${p.llm_context_tokens ?? 8192}" class="hkrec"> tokens</span></div>
      <div class="pref"><label for="pref-llm_threads"><b>${TH("CPU threads")}</b></label>
        <input id="pref-llm_threads" data-pk="llm_threads" type="number" min="0" max="128" value="${p.llm_threads ?? 0}" class="hkrec"></div>
      <p class="muted">${TH("Use 0 for automatic CPU threads. Changes take effect after the Capy service restarts.")}</p>
    </div></details>
    <details class="pref-sub" id="prefs-sim"><summary>Self-improvement (SIM)</summary>
    <div class="prefs">
      ${tog("sim_auto", T("Improve answers by itself"), T("While plugged in and idle, Capy tests changes that could improve its answers."))}
      ${p.review_model_available !== false ? `<div class="pref"><label for="pref-sim_proposer"><b>${TH("Review method")}</b></label>
        <select id="pref-sim_proposer" data-pk="sim_proposer" class="hkrec" style="width:230px">${[["hybrid", T("Draft and review")], ["gemma", T("Chat model")], ["inkling", T("Review model")]].map(([v, l]) => `<option value="${v}" ${(p.sim_proposer || "hybrid") === v ? "selected" : ""}>${l}</option>`).join("")}</select></div>` : ""}
      <div class="pref"><div class="pref-copy"><label for="pref-sim_mode"><b>${TH("Keeping fixes")}</b></label><span class="muted" style="flex:1">${TH("Automatic applies fixes that pass quality and privacy checks. Suggest only waits for your approval.")}</span></div>
        <select id="pref-sim_mode" data-pk="sim_mode" class="hkrec" style="width:230px">${[["auto", "Automatic"], ["suggest", T("Suggest only (I approve)")]].map(([v, l]) => `<option value="${v}" ${(p.sim_mode || "suggest") === v ? "selected" : ""}>${l}</option>`).join("")}</select></div>
      <div class="pref" style="display:block" id="simbox"><span class="spinner"></span></div>
    </div>
    </details>
    </div></section>
    <section id="prefResults" aria-labelledby="prefResultTitle" hidden>
      <div class="pref-results-heading"><h2 id="prefResultTitle">${TH("Search results")}</h2><span role="status"></span></div>
      <div class="pref-matches"></div><p class="pref-empty" hidden>${TH("Try a different setting name.")}</p>
    </section>
    <div class="pref-actions" hidden><span id="pmsg2" role="status"></span>
      <button type="button" class="btn" id="prefDiscard">${TH("Discard edits")}</button>
      <button type="button" class="btn go" id="psave2">${TH("Apply preferences")}</button></div>`;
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
  const writingButton = box.querySelector("#editWriting");
  if (window.capyWork) writingButton.onclick = () => capyWork.writing(p);
  else writingButton.closest(".pref").hidden = true;
  const loaders = [
    ["prefs-backup", "bkbox", renderBackup], ["prefs-memory", "membox", renderMemory], ["prefs-browser", "browserbox", renderBrowserExtension],
    ["prefs-power", "pwrbox", renderPower], ["prefs-keepawake", "kabox", () => renderKeepAwake()], ["prefs-health", "prefsHealth", renderPrefsHealth],
    ["prefs-selfcheck", "scbox", renderSelfcheck], ["prefs-sim", "simbox", renderSim],
    ["prefs-dashboard", "privacyDash", renderPrivacyDashboard]
  ];
  box.querySelector("#prefPermissions")?.addEventListener("click", () => window.chrome.webview.postMessage("permissions-checkup"));
  box.querySelector("#prefReportProblem")?.addEventListener("click", () => window.chrome.webview.postMessage("report-problem"));
  box.querySelector("#prefRemoveCapy")?.addEventListener("click", () => window.chrome.webview.postMessage("remove-capy"));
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
        content.textContent = T("Couldn’t load this section. Close and reopen it to retry.");
      }
    });
  }
  // Settings › Toolbox loads the first time its section is shown.
  const toolboxGroup = box.querySelector("#prefs-toolbox");
  if (toolboxGroup && typeof renderToolbox === "function") {
    const revision = navRevision;
    const load = () => { if (toolboxGroup.hidden) return; watch.disconnect(); renderToolbox(box.querySelector("#toolboxBox"), revision); };
    const watch = new MutationObserver(load);
    watch.observe(toolboxGroup, {attributes:true, attributeFilter:["hidden"]});
  }
  const revealPreference = wirePreferenceNavigation(box);
  const clearCache = box.querySelector("#webclear");
  clearCache.onclick = async () => {
    const status = box.querySelector("#webclearStatus");
    clearCache.disabled = true;
    status.textContent = "Clearing…";
    try { await api("/api/web/clear", {}); status.textContent = T("Cache cleared."); }
    catch { status.textContent = T("Couldn’t clear the cache. Try again."); }
    finally { clearCache.disabled = false; }
  };
  const testVoice = box.querySelector("#vtest");
  testVoice?.addEventListener("click", async () => {
    const status = box.querySelector("#vtestStatus");
    const voice = box.querySelector("#pref-voice_name").value;
    testVoice.disabled = true;
    status.textContent = T("Preparing sample…");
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
      status.textContent = T("Couldn’t play the sample. Try again.");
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
    const hint = box.querySelector("#capyPersonalityHint");
    const description = {
      partner: T("Calm and direct. Recommends a next step and challenges weak assumptions."),
      companion: T("Friendly and conversational, with a little dry humor when it fits."),
      operator: T("Brief and to the point. Leads with the result and flags anything blocking progress.")
    }[box.querySelector("#pref-capy_personality").value];
    if (hint.textContent !== description) hint.textContent = description;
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
  updateActions();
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
    updateActions(T("Edits discarded."));
  };
  save.addEventListener("click", async () => {
    if (save.disabled) return;
    minutes.required = helloDuration.value === "timed";
    const invalid = minutes.required && !minutes.validity.valid ? minutes : inputs.find(el => !el.validity.valid);
    if (invalid) {
      updateActions(T("Check the highlighted setting before applying."), "error");
      revealPreference(invalid);
      invalid.reportValidity();
      return;
    }
    const body = changes();
    if (!Object.keys(body).length) { message.textContent = T("Nothing changed."); return; }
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
      if (body.density || body.text_size) applyReading({density:r.density ?? body.density, text_size:r.text_size ?? body.text_size});
      const hasEdits = Object.keys(changes()).length > 0;
      saving = false;
      updateActions(hasEdits ? "Saved. Your newer edits still need to be applied."
        : r.changed.length ? T("Preferences applied.") : T("Nothing changed."), hasEdits ? "dirty" : "saved");
      if (!hasEdits && r.changed.includes("hub_style") && r.hub_style === "active" && typeof OVERLAY !== "undefined" && OVERLAY) {
        window.chrome.webview.postMessage("hide");
      }
    } catch (error) {
      if (!box.isConnected) return;
      saving = false;
      const reason = /Windows Hello|unlock|locked/i.test(error.message) ? T("Unlock Capy to apply preferences.") : T("Couldn’t save preferences.");
      updateActions(reason + " Your edits are ready to try again.", "error");
    }
  });
  $("#prefShowKeys")?.addEventListener("click", () => window.showKeyboardShortcuts?.());
  wireClearHistory();
}

// ---------------------------------------------------------------- clear screen and clipboard history
// Both are erasure requests: permanent, and they also empty the matching items from Recently deleted.
function clearHistoryPlan(kind, choice) {
  if (kind === "screen" && choice === "all") return {
    title: T("Delete all screen history?"), go: T("Delete all screen history"), typed: true,
    warning: T("Every snapshot and its text will be permanently deleted, including any in Recently deleted. This can’t be undone."),
    path: "/api/history/delete_all", body: {confirm: "DELETE"}};
  if (kind === "screen") return {
    title: {15: T("Clear the last 15 minutes of screen history?"), 60: T("Clear the last hour of screen history?"),
      1440: T("Clear the last 24 hours of screen history?")}[choice], go: T("Clear screen history"), typed: false,
    warning: T("Snapshots from that time will be permanently deleted, including any in Recently deleted. This can’t be undone."),
    path: "/api/delete", body: {minutes: +choice}};
  if (choice === "all") return {
    title: T("Delete all clips, including pins?"), go: T("Delete all clips"), typed: true,
    warning: T("Every saved clip and pin will be permanently deleted, including any in Recently deleted. This can’t be undone."),
    path: "/api/clips/clear", body: {confirm: "DELETE"}};
  return {
    title: T("Clear unpinned clips?"), go: T("Clear unpinned"), typed: false,
    warning: T("All unpinned clips will be permanently deleted, including any in Recently deleted. Pinned clips stay."),
    path: "/api/clips/clear", body: {confirm: "DELETE", keep_pinned: true}};
}
function clearHistoryResult(kind, deleted) {
  const n = Number(deleted) || 0;
  return kind === "screen" ? Tn(n, "Deleted {count} snapshot.", "Deleted {count} snapshots.")
    : Tn(n, "Deleted {count} clip.", "Deleted {count} clips.");
}
function wireClearHistory() {
  const dialog = $("#clearHistoryDialog"), status = $("#clearHistoryStatus");
  if (!dialog) return;
  const typed = $("#clearHistoryTyped"), input = typed.querySelector("input"), go = $("#clearHistoryGo");
  let pending = null, busy = false;
  const open = (kind, choice, opener) => {
    if (busy) return;
    pending = {kind, choice, opener, plan: clearHistoryPlan(kind, choice)};
    $("#clearHistoryTitle").textContent = pending.plan.title;
    $("#clearHistoryWarning").textContent = pending.plan.warning;
    go.textContent = pending.plan.go;
    typed.hidden = !pending.plan.typed;
    input.value = "";
    go.disabled = pending.plan.typed;
    status.textContent = "";
    if (!dialog.open) showShellDialog(dialog);
  };
  input.addEventListener("input", () => { go.disabled = input.value !== "DELETE"; });
  $("#clearHistoryCancel").addEventListener("click", () => dialog.close());
  // showModal restores the opener synchronously. A queued close event can land
  // after the user has already focused a different history button.
  dialog.addEventListener("close", () => {
    if (!dialog.open && !busy && document.activeElement === document.body) pending?.opener?.focus();
  });
  $("#clearScreen").addEventListener("click", e => open("screen", $("#clearScreenRange").value, e.currentTarget));
  $("#clearClips").addEventListener("click", e => open("clips", $("#clearClipScope").value, e.currentTarget));
  go.addEventListener("click", async () => {
    const job = pending;
    if (!dialog.open || !job || busy || (job.plan.typed && input.value !== "DELETE")) return;
    pending = null;
    busy = true;
    dialog.close();
    status.textContent = job.kind === "screen" ? T("Clearing screen history…") : T("Clearing clipboard history…");
    try {
      let r;
      try { r = await api(job.plan.path, job.plan.body); }
      catch (error) {
        if (error.status !== 423) throw error;
        await requireUnlock();
        r = await api(job.plan.path, job.plan.body);
      }
      if (r.error) throw Error(r.error);
      status.textContent = clearHistoryResult(job.kind, r.deleted);
      if (job.kind === "screen") { if (typeof refreshStatus === "function") refreshStatus().catch(() => {}); }
    } catch (error) {
      status.textContent = error?.message && error.status !== 423 ? error.message
        : T("Unlock Capy to clear history. Nothing was deleted.");
    } finally {
      busy = false;
      job.opener?.isConnected && job.opener.focus();
    }
  });
}

// Opens Settings at Clear history with the confirmation for `kind` ("screen" or "clips") and `choice` ready.
async function showClearHistory(kind = "screen", choice = "all") {
  await showPrefs();
  const prefs = main.querySelector("#preferences");
  if (!prefs?.isConnected) return;
  prefs.querySelector('[data-section="prefs-privacy"]')?.click();
  const select = prefs.querySelector(kind === "clips" ? "#clearClipScope" : "#clearScreenRange");
  const button = prefs.querySelector(kind === "clips" ? "#clearClips" : "#clearScreen");
  if (!select || !button) return;
  select.value = choice;
  button.scrollIntoView({block: "center"});
  button.click();
}
window.showClearHistory = showClearHistory;

// ---------------------------------------------------------------- privacy dashboard
function formatBytes(n) {
  if (!(n > 0)) return "0 KB";
  const units = ["KB", "MB", "GB", "TB"];
  let value = n / 1024, unit = 0;
  while (value >= 1000 && unit < units.length - 1) { value /= 1024; unit++; }
  return `${value >= 100 || unit === 0 ? Math.round(value) : value.toFixed(1)} ${units[unit]}`;
}

function privacyTime(seconds) {
  const when = new Date(seconds * 1000);
  const today = new Date().toDateString() === when.toDateString();
  return today ? when.toLocaleTimeString([], {hour:"numeric", minute:"2-digit"})
    : when.toLocaleString([], {month:"short", day:"numeric", hour:"numeric", minute:"2-digit"});
}

async function renderPrivacyDashboard() {
  const el = $("#privacyDash");
  if (!el) return;
  const d = await api("/api/privacy/summary");
  if (!el.isConnected) return;
  const chips = (items, empty) => items.length
    ? `<div class="privacy-chips">${items.map(item => `<span class="privacy-chip">${esc(item)}</span>`).join("")}</div>`
    : `<span class="muted">${empty}</span>`;
  const onOff = on => `<span class="privacy-state ${on ? "on" : "off"}">${on ? "On" : "Off"}</span>`;
  const ex = d.excluded, net = d.network;
  const parts = d.storage.parts.filter(part => part.bytes > 0).sort((a, b) => b.bytes - a.bytes);
  const largest = parts.length ? parts[0].bytes : 1;
  const requests = net.requests || [];
  const ai = d.ai_apps || {enabled: false, requests: []}, aiRows = ai.requests || [];
  el.innerHTML = `<div class="privacy-dashboard">
    <h3>${TH("What Capy records now")}</h3>
    <ul class="privacy-list">${d.recording.map(row => `<li><span class="pref-copy"><b>${esc(row.label)}</b><span class="muted">${esc(row.detail)}</span></span>${onOff(row.on)}</li>`).join("")}</ul>
    <h3>${TH("Never recorded")}</h3>
    <ul class="privacy-list">
      <li><span class="pref-copy"><b>${TH("Private browsing windows")}</b><span class="muted">${TH("Skipped before anything is saved.")}</span></span>${onOff(ex.private_windows)}</li>
      <li><span class="pref-copy"><b>${TH("Secrets in snapshots")}</b><span class="muted">${TH("Card numbers, IBANs, ID numbers, keys and passwords are covered before saving.")}</span></span>${onOff(ex.redact_secrets)}</li>
      <li><span class="pref-copy"><b>${TH("Apps")}</b>${chips(ex.apps, T("No apps excluded."))}</span></li>
      <li><span class="pref-copy"><b>${TH("Window titles containing")}</b>${chips(ex.titles, T("No title words excluded."))}</span></li>
      <li><span class="pref-copy"><b>${TH("Websites")}</b>${chips(ex.sites, T("No websites excluded."))}</span></li>
    </ul>
    <div class="row"><button type="button" class="btn sm" id="privacyEditExclusions">${TH("Edit exclusions")}</button></div>
    <h3>${TH("Disk use")}</h3>
    <p class="muted">${formatBytes(d.storage.total)} in all, in <span class="privacy-path">${esc(d.storage.folder)}</span>.</p>
    <ul class="privacy-list privacy-disk">${parts.map(part => `<li><span class="privacy-disk-label">${esc(part.label)}</span>
      <span class="privacy-bar" aria-hidden="true"><span style="width:${Math.max(2, Math.round(part.bytes / largest * 100))}%"></span></span>
      <span class="privacy-disk-size">${formatBytes(part.bytes)}</span></li>`).join("") || `<li class="muted">${TH("Nothing saved yet.")}</li>`}</ul>
    <h3>${TH("Web requests Shield allowed")}</h3>
    <p class="muted">${net.shield ? T("Capy Shield is on: only the fixed requests listed below can leave this computer.") : T("Capy Shield is off: web answers and other features may go online.")}
      Since ${esc(privacyTime(net.since))}, these are every connection beyond this computer made by Capy’s service. Host names only; what was sent isn’t kept.
      Model downloads you start from Media setup aren’t included.</p>
    ${requests.length ? `<table class="privacy-requests"><thead><tr><th scope="col">${TH("Host")}</th><th scope="col">${TH("Why it was allowed")}</th><th scope="col">${TH("Times")}</th><th scope="col">${TH("Last")}</th></tr></thead>
      <tbody>${requests.map(r => `<tr><td>${esc(r.host)}${r.port && r.port !== 443 ? `:${r.port}` : ""}</td><td>${esc(r.reason)}</td><td>${r.count}</td><td>${esc(privacyTime(r.last))}</td></tr>`).join("")}</tbody></table>
      ${requests.length >= net.limit ? `<p class="muted">Showing the latest ${net.limit}.</p>` : ""}`
      : `<p class="privacy-empty">No web requests since ${esc(privacyTime(net.since))}.</p>`}
    <h3>${TH("AI apps that asked to search your memory")}</h3>
    <p class="muted">${ai.enabled ? "AI app access is on. Each request waits for your Allow or Deny in Capy Shield." : "AI app access is off. Other AI apps can’t search Capy."}
      The latest 50 requests are listed. Search text is shown only in Capy Shield.</p>
    ${aiRows.length ? `<table class="privacy-requests"><thead><tr><th scope="col">${TH("App")}</th><th scope="col">${TH("Searched")}</th><th scope="col">${TH("Your answer")}</th><th scope="col">${TH("Results")}</th><th scope="col">${TH("When")}</th></tr></thead>
      <tbody>${aiRows.map(r => `<tr><td>${esc(r.client)}</td><td>${esc(r.what)}</td><td>${esc(aiAccessDecision(r.decision))}</td><td>${r.decision === "allowed" ? r.results : "–"}</td><td>${esc(privacyTime(r.ts))}</td></tr>`).join("")}</tbody></table>`
      : `<p class="privacy-empty">${TH("No AI app has asked yet.")}</p>`}
    <div class="row"><button type="button" class="btn sm" id="privacyRefresh">${TH("Refresh")}</button></div>
  </div>`;
  $("#privacyRefresh").onclick = () => renderPrivacyDashboard().catch(() => {
    if (el.isConnected) el.textContent = T("Couldn’t load the privacy dashboard. Close and reopen it to retry.");
  });
  $("#privacyEditExclusions").onclick = () => {
    const panel = $("#prefs-exclusions");
    if (!panel) return;
    panel.open = true;
    panel.scrollIntoView({block:"start", behavior:"smooth"});
    panel.querySelector("textarea")?.focus({preventScroll:true});
  };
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
      ${h.first_word?.answers ? `<div class="muted" id="firstWordSpeed">${TH("First word: {median} s typical, {slowest} s slowest. {under} of {answers} recent answers started within {target} s.", {median:h.first_word.median_s, slowest:h.first_word.slowest_s, under:h.first_word.under_target, answers:h.first_word.answers, target:h.first_word.target_s})}</div>` : ""}
      ${h.recent_problems.length ? `<details style="margin-top:8px"><summary class="muted">Recent warnings (${h.recent_problems.length})</summary><pre style="white-space:pre-wrap;font-size:12px">${esc(h.recent_problems.join("\n"))}</pre></details>` : ""}
      <div class="chat-detail-actions"><button class="btn" type="button" id="copyCapyDiagnostics">${TH("Copy diagnostics")}</button><span role="status"></span></div>
    </div>`;
  if (window.capyWork) {
    el.insertAdjacentHTML("afterbegin",capyWork.resources(h));
    el.querySelector("[data-refresh-health]").onclick = renderPrefsHealth;
  }
  const copy = $("#copyCapyDiagnostics");
  copy.onclick = async () => {
    const snapshot = {
      platform:h.platform, python:h.python, modelBackend:h.chat_backend,
      screenCapture:h.screen_capture, deviceLock:h.device_lock, uptimeSeconds:h.uptime,
      components:h.components, storageMB:h.storage_mb
    };
    try {
      await navigator.clipboard.writeText(JSON.stringify(snapshot, null, 2));
      copy.nextElementSibling.textContent = T("Diagnostics copied.");
    } catch {
      copy.nextElementSibling.textContent = T("Couldn’t copy diagnostics.");
    }
  };
}

// ---------------------------------------------------------------- power modes (whole-PC limits; only Apply changes Windows)
const PWR_ORDER = ["windows", "performance", "balanced", "efficiency", "saver", "custom"];
const PWR_LABEL = { windows: T("Windows default"), performance: T("Max performance"), balanced: "Balanced", efficiency: T("Battery efficiency"), saver: T("Max battery saver") };
const PWR_KNOBS = [
  ["cpu_max", "Max CPU", 20, 100, 5, (v) => `${v}%`],
  ["freq_cap", "CPU speed cap", 0, 3400, 100, (v) => (+v ? `${(v / 1000).toFixed(1)} GHz` : "no cap")],
  ["epp", "Leaning", 0, 100, 5, (v) => (v <= 20 ? "performance" : v >= 80 ? "efficiency" : v < 45 ? "a bit faster" : v > 60 ? "a bit thriftier" : "even")],
  ["boost", T("Turbo boost"), 0, 2, 1, (v) => ["off", "on", "aggressive"][v]],
  ["cores", T("Active cores"), 25, 100, 5, (v) => `${v}%`],
  ["saver_at", T("Energy saver from"), 0, 100, 5, (v) => (+v ? `${v}% battery` : "never")],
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
  const live = [b.percent != null ? `🔋 ${b.percent}%` : T("No battery"), b.ac ? (b.charge_w ? `charging at ${b.charge_w} W` : "plugged in") : "on battery",
    b.draw_w ? `PC drawing <b>${b.draw_w} W</b>` : "", b.minutes_left ? `about ${hrs(b.minutes_left)} left` : "",
    b.full_wh ? `battery holds ${b.full_wh} Wh` : "",
    r.engine === "llamacpp" ? T("Capy's model: on the CPU (plugged in: fastest)") : `Capy's model: on the NPU (${esc((r.npu_running || r.npu).replace(/_/g, " "))})`].filter(Boolean).join(" · ");
  const knob = (side, [k, label, lo, hi, step, fmt]) => {
    const v = custom[side][k] ?? 0, mx = k === "freq_cap" ? Math.max(hi, r.max_mhz || hi) : hi;
    return `<label class="power-knob"><span>${label}</span><b class="pkv" aria-hidden="true">${fmt(v)}</b>
      <input type="range" aria-label="${side === "ac" ? T("Plugged in") : T("On battery")} · ${label}" aria-valuetext="${fmt(v)}" min="${lo}" max="${mx}" step="${step}" value="${v}" data-side="${side}" data-k="${k}"></label>`;
  };
  const about = sel === "windows" ? T("Capy leaves your Windows power plan and power mode alone.") : sel === "custom"
    ? T("Your own limits for plugged in and on battery.") : r.presets[sel].about;
  el.innerHTML = `<div class="pref" style="display:block">
    <div class="muted" style="margin-bottom:10px">${live}${r.loop ? ` · <span style="color:var(--capy-orange)">${esc(r.loop)}</span>` : ""}</div>
    <span class="seg" id="pwseg">${PWR_ORDER.map((m) => `<button type="button" data-m="${m}" aria-pressed="${m === sel}" class="${m === sel ? "on" : ""}">${m === "windows" ? T("Windows default") : m === "custom" ? "Custom" : esc(r.presets[m].label)}</button>`).join("")}</span>
    <div class="muted" style="margin:8px 0 4px">${esc(about)}${r.effective !== r.mode && r.mode === sel ? ` <b>Right now: ${esc(r.presets[r.effective]?.label || r.effective)} (battery is low).</b>` : ""}</div>
    ${sel === "custom" ? `<div class="power-limits">
      <div><b>${TH("Plugged in")}</b>${PWR_KNOBS.map((k) => knob("ac", k)).join("")}</div>
      <div><b>${TH("On battery")}</b>${PWR_KNOBS.map((k) => knob("dc", k)).join("")}</div></div>
      <div class="row" style="margin-top:8px"><label for="pwnpu">Capy's NPU</label><select id="pwnpu" class="hkrec" style="width:230px">${r.npu_modes.map((m) => `<option value="${m}" ${custom.npu === m ? "selected" : ""}>${m.replace(/_/g, " ")}${m === "burst" ? " (fastest)" : m === "low_power_saver" ? " (coolest)" : ""}</option>`).join("")}</select></div>` : ""}
    ${sel !== "windows" ? `<div class="row" style="margin-top:12px;gap:8px"><label for="pwbud">Battery power budget (W)</label>
        <input type="number" required id="pwbud" min="0" max="80" step="0.5" value="${keep?.budget_w ?? r.budget_w}" class="hkrec" style="width:80px"> W
        <span class="muted" style="flex:1">0 = off. On battery Capy watches the real power draw and lowers the CPU speed cap until the whole PC stays under this (about 5-8 W is light use on this laptop). On battery this laptop itself allows full power for only 2-4 minutes, then holds heavy work to about 10-11 W, so a budget above that only shapes short bursts. Plugged in, the fixed caps apply</span></div>
      <label class="row" style="margin-top:8px;gap:8px"><input type="checkbox" id="pwstep" ${(keep?.step_down ?? r.step_down) ? "checked" : ""}> Step down as the battery drains:
        Battery efficiency below <input type="number" required aria-label="${TH("Battery efficiency threshold, percent")}" id="pwlow" min="10" max="80" value="${keep?.step_low ?? r.step_low}" class="hkrec" style="width:64px">%,
        Max battery saver below <input type="number" required aria-label="${TH("Battery saver threshold, percent")}" id="pwcrit" min="5" max="60" value="${keep?.step_critical ?? r.step_critical}" class="hkrec" style="width:64px">%</label>` : ""}
    <div class="row" style="margin-top:12px"><button class="btn primary" id="pwapply">${TH("Apply")}</button>
      <span class="muted" role="status" id="pwmsg">${sel === r.mode ? (r.mode === "windows" ? "" : `Active${r.plan_is_capy ? " (Capy’s Windows power plan)" : " - but another power plan is selected in Windows now"}.`)
        : T("Nothing changes until you press Apply. Windows default puts your own plan back.")}</span></div></div>`;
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
      m2.innerHTML = `Applied${s.mode === "windows" ? ": your own power plan is back" : ""}. <button type="button" class="btn" id="pwundo">${TH("Restore previous mode")}</button>`;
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
  main.innerHTML = `<div class="hub"><div class="empty"><span class="spinner"></span>${TH("Finding files like this one…")}</div></div>`;
  const r = await api(`/api/files/similar?path=${encodeURIComponent(path)}`);
  const docs = r.files.map((f) => `<div class="doc"><div class="icon ${f.kind}">${KIND[f.kind] || "FILE"}</div><div class="body">` +
    `<div class="name" data-open="${f.id}">${esc(f.name)}</div><div class="where">${esc(f.folder)}</div></div>` +
    `<div class="acts"><button class="btn" data-open="${f.id}">${TH("Open")}</button><button class="btn" data-reveal="${f.id}">${TH("Show in folder")}</button></div></div>`).join("");
  const imgs = r.images.map((f) => `<div class="card" data-open="${f.id}"><img loading="lazy" src="/api/files/thumb/${f.id}" alt=""><div class="meta"><div class="title">${esc(f.name)}</div></div></div>`).join("");
  main.innerHTML = `<div class="hub"><h1 style="font-size:24px;margin:10px 0 4px">Files like ${esc(r.name)}</h1>
    ${docs ? `<div class="docs" style="margin-top:16px">${docs}</div>` : ""}${imgs ? `<div class="grid" style="margin-top:16px">${imgs}</div>` : ""}
    ${!docs && !imgs ? `<div class="empty">${TH("Nothing similar found in your indexed folders.")}</div>` : ""}</div>`;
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
    <div class="row" style="justify-content:space-between"><span>${L ? `Last run ${ago(L.time)}: <b style="color:var(--ok)">${L.summary.ok} OK</b>${L.summary.warn ? ` · <b style="color:var(--warn)">${L.summary.warn} to look at</b>` : ""}${L.summary.fail ? ` · <b style="color:var(--rec)">${L.summary.fail} failed</b>` : ""}` : T("Not run yet")}
      <span class="muted"> · runs weekly when plugged in and you're away</span></span>
      <button class="btn" id="scrun" ${r.running ? "disabled" : ""}>${r.running ? `<span class="spinner"></span>Checking…` : T("Run now")}</button></div>
    ${L ? `<div style="margin-top:10px;display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:4px 18px">${L.results.map((x) =>
      `<div class="row" style="gap:8px;flex-wrap:nowrap"><span style="width:8px;height:8px;border-radius:50%;background:${dot[x.status]};flex:none"></span><span style="flex:none">${esc(x.name)}</span><span class="muted" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(x.detail)}">${esc(x.detail)}</span></div>`).join("")}</div>` : ""}
    ${showModelCatalog ? `<div style="margin-top:12px"><b>${TH("Newer models")}</b> <span class="muted">${M ? `checked ${ago(M.time)}` : "not checked yet"} · searches only, nothing is downloaded</span>
      ${M && M.suggestions && M.suggestions.length ? `<ul style="margin:6px 0 0;padding-left:18px">${M.suggestions.map((s) =>
        `<li>${esc(s.name)} <span class="muted">· ${esc(s.why)} · ${esc(s.source)}</span></li>`).join("")}</ul>`
        : `<div class="muted" style="margin-top:4px">${M ? T("You're up to date.") : ""}</div>`}</div>
    <label class="row" style="margin-top:8px;color:var(--muted)"><input type="checkbox" id="scmodels" ${prefs.model_updates !== false ? "checked" : ""}> ${TH("Look for newer models during the weekly check")}</label>` : ""}</div>`;
  $("#scrun").addEventListener("click", async (e) => {
    const button = e.currentTarget;
    if (button.disabled) return;
    button.disabled = true;
    try { await api("/api/selfcheck/run", {}); }
    catch (error) { button.disabled = false; return showActionError(button, error, T("Couldn’t start the check. Try again.")); }
    watchSelfcheck();
    renderSelfcheck();
  });
  $("#scmodels")?.addEventListener("change", (e) => api("/api/prefs/all", { model_updates: e.target.checked })
    .catch(error => { e.target.checked = !e.target.checked; showActionError(e.target.closest("label"), error, T("Couldn’t save that. Try again.")); }));
  if (r.running) watchSelfcheck();
}

// One poll at a time while a self-check runs, however often Run now is pressed; it ends with the check or the page.
let selfcheckWatch = null;
function watchSelfcheck() {
  if (selfcheckWatch) return;
  selfcheckWatch = schedulePoll(async () => {
    if (!$("#scbox")?.isConnected) { selfcheckWatch = null; return false; }
    const s = await api("/api/selfcheck");
    if (s.running) return;
    selfcheckWatch = null;
    renderSelfcheck();
    return false;
  }, 2000);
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
    <div class="muted" style="margin-bottom:10px">Saves screen history, meeting notes, settings, chats, projects, promises, snippets and recipes in one encrypted file. Capy verifies it after writing.
      Restore fills missing libraries and chats. Existing libraries stay in place. Project links to files and clips are device-specific and omitted on restore.
      The workspace limit is 64 MB or 5 MB compressed.
      You can restore it after reinstalling Capy Space or moving to a new device. Keep the passphrase safe: without it the backup can't be opened by anyone, including you.</div>
    <div class="row"><b style="min-width:120px">${TH("Save to")}</b><code style="flex:1;overflow:hidden;text-overflow:ellipsis">${esc(r.folder)}</code><button class="btn" id="bkfolder">${TH("Change…")}</button></div>
    <div class="row" style="margin-top:8px"><b style="min-width:120px">${TH("Passphrase")}</b>
      <input type="password" id="bkpw" class="hkrec" style="width:220px" placeholder="at least 8 characters" autocomplete="new-password">
      <input type="password" id="bkpw2" class="hkrec" style="width:220px" placeholder="type it again" autocomplete="new-password">
      <button class="btn go" id="bkgo" ${busy ? "disabled" : ""}>${TH("Back up now")}</button></div>
    <div class="row"><button type="button" class="btn sm" id="bkDaily">${r.daily?TH("Stop daily backups"):TH("Enable daily backups")}</button>
      <span class="muted">${TH("Runs when Capy is open and unlocked. The passphrase is encrypted on this device. Each backup uses more disk space. Older backups stay until you remove them.")}</span></div>
    <div id="bkmsg" class="muted" style="margin-top:8px">${busy ? `<span class="spinner"></span>${esc(j.kind === "restore" ? "Restoring" : T("Backing up"))}: ${esc(j.phase || "")} ${j.total ? `${j.done}/${j.total}` : ""}`
      : j.state === "done" ? (j.kind === "restore" ? `Restored: ${j.added} added, ${j.skipped} already here.` : `Saved and verified ${esc(j.path?.split(/[\\/]/).pop() || "")} (${mb(j.size || 0)}).`)
      : j.state === "error" ? `<span style="color:var(--rec)">${esc(j.error)}</span>` : ""}</div>
    ${r.backups.length ? `<div style="margin-top:12px"><b>${TH("Backups in this folder")}</b>${r.backups.slice(0, 6).map((b) => `<div class="row" style="margin-top:6px">
      <span style="flex:1">${esc(new Date(b.created * 1000).toLocaleString())} · ${b.counts.snapshots ?? 0} snapshots, ${b.counts.meetings ?? 0} meetings · ${mb(b.size)}</span>
      <button class="btn" data-bkshow="${esc(b.path)}">${TH("Show")}</button><button class="btn" data-bkrestore="${esc(b.path)}">${TH("Restore…")}</button></div>`).join("")}</div>` : ""}
    <div class="row" style="margin-top:12px"><button class="btn" id="bkpick">${TH("Restore from another file…")}</button>
      <span class="muted">${TH("Existing history stays in place. The restore prompt lets you choose whether to replace current settings.")}</span></div></div>`;
  const poll = () => {
    schedulePoll(async () => {
      if (!el.isConnected) return false;
      const s = await api("/api/backup/status");
      if (!el.isConnected) return false;
      if (s.job.state !== "running") {
        renderBackup();
        if ($("#prefs-selfcheck")?.open && !$("#prefs-advanced")?.hidden) renderSelfcheck();
        return false;
      }
      el.querySelector("#bkmsg").innerHTML = `<span class="spinner"></span>${s.job.kind === "restore" ? "Restoring" : T("Backing up")}: ${esc(s.job.phase || "")} ${s.job.total ? `${s.job.done}/${s.job.total}` : ""}`;
    }, 800);
  };
  const backupFailed = error => { if ($("#bkmsg")) $("#bkmsg").textContent = error.message; };
  $("#bkDaily").onclick=async()=>{
    const pw=$("#bkpw").value;
    if (!r.daily && (pw.length<8 || pw!==$("#bkpw2").value)) {
      $("#bkmsg").textContent=T("Enter the same passphrase twice, with at least eight characters.");
      return;
    }
    try {
      await api("/api/backup/schedule",{enabled:!r.daily,passphrase:r.daily?"":pw});
      $("#bkpw").value=$("#bkpw2").value="";
      renderBackup();
    } catch(e) { backupFailed(e); }
  };
  $("#bkfolder").addEventListener("click", async () => {
    if (r.daily) { $("#bkmsg").textContent=T("Stop daily backups before changing the destination."); return; }
    try { const x = await api("/api/backup/browse", { mode: "folder" }); if (x.path) renderBackup(); } catch (error) { backupFailed(error); }
  });
  $("#bkgo").addEventListener("click", async () => {
    const pw = $("#bkpw").value, pw2 = $("#bkpw2").value;
    if (pw.length < 8) return ($("#bkmsg").textContent = T("Use a passphrase of at least 8 characters."));
    if (pw !== pw2) return ($("#bkmsg").textContent = "The two passphrases don't match.");
    try { await api("/api/backup/create", { passphrase: pw }); $("#bkpw").value = $("#bkpw2").value = ""; poll(); }
    catch (e) { $("#bkmsg").textContent = e.message; }
  });
  const restore = async (path) => {
    const pw = prompt(`Passphrase for ${path.split(/[\\/]/).pop()}:`); if (!pw) return;
    const settings = confirm(T("Also restore the settings saved in this backup? (OK = yes, Cancel = keep this device’s settings)"));
    try { await api("/api/backup/restore", { path, passphrase: pw, settings }); poll(); } catch (e) { $("#bkmsg").textContent = e.message; }
  };
  el.querySelectorAll("[data-bkrestore]").forEach((b) => b.addEventListener("click", () => restore(b.dataset.bkrestore)));
  el.querySelectorAll("[data-bkshow]").forEach((b) => b.addEventListener("click", () => api("/api/backup/reveal", { path: b.dataset.bkshow }).catch(backupFailed)));
  $("#bkpick").addEventListener("click", async () => {
    try { const x = await api("/api/backup/browse", { mode: "file" }); if (x.path) restore(x.path); } catch (error) { backupFailed(error); }
  });
  if (busy) poll();
}

// ---------------------------------------------------------------- Capy's memory (Preferences)
async function renderMemory() {
  const box = $("#membox"); if (!box) return;
  const r = await _fetch("/api/memory", { headers: { "X-MyRecall": "1" } }).catch(() => null);  // raw: no unlock prompt
  if (!box.isConnected) return;
  if (r && r.status === 423) {
    box.innerHTML = `<span class="muted">${TH("Capy's memory is locked with the rest of your personal data.")}</span>
      <button class="btn" type="button" id="memunlock" style="margin-left:8px">${TH("Unlock to view")}</button>`;
    $("#memunlock").addEventListener("click", async () => { await requireUnlock().catch(() => {}); renderMemory(); });
    return;
  }
  let s; try { s = await r.json(); } catch { box.innerHTML = `<span class="muted">${TH("Couldn't load the memory.")}</span>`; return; }
  const p = s.profile || {};
  if (!box.isConnected) return;
  const prof = [p.name && `Name: ${p.name}`, p.city && `Home: ${p.city}`, p.teams?.length && `Teams: ${p.teams.join(", ")}`].filter(Boolean);
  box.innerHTML = `${prof.length ? `<div class="memprof">${prof.map(esc).join(" · ")}</div>` : ""}
    <div class="memlist">${s.items.map((i) => `<div class="memrow"><span>${esc(i.text)}</span>
      <span class="muted">${i.source === "learned" ? "noted from a chat" : "you told me"} · ${new Date(i.updated * 1000).toLocaleDateString()}</span>
      <button class="btn" type="button" data-memdel="${esc(i.id)}" title="${TH("Forget this")}">✕</button></div>`).join("") ||
      `<div class="muted">${TH("Nothing yet. Try telling Capy “remember that I prefer metric units” or “my team is the Lakers”.")}</div>`}</div>
    <div class="row" style="gap:6px;margin-top:8px"><input id="memadd" class="hkrec" style="flex:1" placeholder="${TH("Add something for Capy to remember…")}">
      <button class="btn" type="button" id="memaddbtn">${TH("Remember")}</button>
      <button class="btn danger" type="button" id="memclear" ${s.items.length || prof.length ? "" : "disabled"}>${TH("Forget everything")}</button></div>
    <div class="muted" role="status" id="memstatus"></div>`;
  // Every change re-reads the list; a refused one (locked, server error) says why instead of doing nothing.
  const change = async (button, path, body, fallback) => {
    if (button.disabled) return;
    button.disabled = true;
    try { await api(path, body); await renderMemory(); }
    catch (error) { button.disabled = false; reportError(error, $("#memstatus"), fallback); }
  };
  box.querySelectorAll("[data-memdel]").forEach((b) => b.addEventListener("click", () =>
    change(b, "/api/memory/delete", { id: b.dataset.memdel }, T("Couldn’t forget that. Try again."))));
  $("#memaddbtn").addEventListener("click", (e) => {
    const t = $("#memadd").value.trim();
    if (t) change(e.currentTarget, "/api/memory/add", { text: t }, T("Couldn’t remember that. Try again."));
  });
  $("#memclear").addEventListener("click", (e) => {
    if (confirm("Forget everything Capy remembers about you? This can't be undone."))
      change(e.currentTarget, "/api/memory/clear", {}, T("Couldn’t clear the memory. Try again."));
  });
}

// ---------------------------------------------------------------- Browser extension (browserpages.py)
// The Safari and Chrome extension sends the page you're reading when you press "Ask about this page". It proves itself
// with a key made here; only the key's digest is saved, so the key shows once. A new key replaces the old one.
async function renderBrowserExtension(shown = null) {
  const box = $("#browserbox"); if (!box) return;
  let s = shown;
  if (!s) {
    const r = await _fetch("/api/browser-extension/status", {method:"POST", headers:{"Content-Type":"application/json", "X-MyRecall":"1"}, body:"{}"}).catch(() => null);
    if (!box.isConnected) return;
    if (r?.status === 423) {
      box.innerHTML = `<span class="muted">${TH("Unlock Capy to connect the browser extension.")}</span>
        <button class="btn" type="button" id="browserunlock" style="margin-left:8px">${TH("Unlock")}</button>`;
      $("#browserunlock").addEventListener("click", async () => { await requireUnlock().catch(() => {}); renderBrowserExtension(); });
      return;
    }
    try { s = await r.json(); } catch { box.innerHTML = `<span class="muted">${TH("Couldn’t load the browser extension settings.")}</span>`; return; }
  }
  if (!box.isConnected) return;
  box.innerHTML = `<p>${TH("Ask about the page you’re reading in Safari or Chrome. The extension sends the page’s text and address, not a screenshot, and only when you press “Ask about this page”. Pages stay in memory for 10 minutes and are never saved.")}</p>
    <p class="muted" role="status" id="browserstate">${s.enabled ? TH("A browser is connected.") : TH("No browser is connected.")}</p>
    ${s.key ? `<div class="pref" style="display:block"><label for="browserkey"><b>${TH("Connection key")}</b></label>
      <p class="muted">${TH("Paste this into the extension’s settings in each browser. It shows only now. Anyone with it can send pages to Capy, so keep it private.")}</p>
      <div class="row" style="gap:6px"><input id="browserkey" class="hkrec" style="flex:1;font-family:ui-monospace,monospace" readonly value="${esc(s.key)}">
      <button class="btn" type="button" id="browsercopy">${TH("Copy")}</button></div>
      <p class="muted">${TH("Port")}: ${esc(String(s.port))}</p></div>` : ""}
    <div class="row" style="gap:6px;margin-top:8px">
      <button class="btn${s.enabled ? "" : " primary"}" type="button" id="browserconnect">${s.enabled ? TH("Make a new key") : TH("Connect a browser")}</button>
      ${s.enabled ? `<button class="btn" type="button" id="browseroff">${TH("Disconnect")}</button>` : ""}</div>
    <p class="muted">${TH("To install the extension, follow the README in the browser-extension folder of the Capy Space source.")}</p>
    <p class="muted" role="status" id="browsernote"></p>`;
  const run = async (button, action) => {
    if (button.disabled) return;
    button.disabled = true;
    try { await renderBrowserExtension(await api("/api/browser-extension/" + action, {})); }
    catch (error) { button.disabled = false; reportError(error, $("#browsernote"), T("Couldn’t change the browser extension. Try again.")); }
  };
  $("#browserconnect").addEventListener("click", (e) => {
    if (s.enabled && !confirm(T("Make a new key? Browsers connected with the current key stop working until you paste the new one.")))
      return;
    run(e.currentTarget, "connect");
  });
  $("#browseroff")?.addEventListener("click", (e) => run(e.currentTarget, "off"));
  $("#browsercopy")?.addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(s.key); $("#browsernote").textContent = T("Copied."); }
    catch { $("#browserkey").select(); }
  });
}

// ---------------------------------------------------------------- Self-Improvement Memory (Preferences)
async function renderSim() {
  const box = $("#simbox"); if (!box) return;
  let s;
  const r = await _fetch("/api/sim/status", { headers: { "X-MyRecall": "1" } }).catch(() => null);  // raw fetch: no unlock prompt just for opening Preferences
  if (!box.isConnected) return;
  if (r && r.status === 423) {
    box.innerHTML = `<span class="muted">${TH("The self-improvement record includes your questions, so it's locked.")}</span>
      <button class="btn" type="button" id="simunlock" style="margin-left:8px">${TH("Unlock to view")}</button>`;
    $("#simunlock").addEventListener("click", async () => { await requireUnlock().catch(() => {}); renderSim(); });
    return;
  }
  try { s = await r.json(); } catch (e) { box.innerHTML = `<span class="muted">Couldn't load: ${esc(String(e.message || e))}</span>`; return; }
  const last = s.rounds.filter((r) => r.round).slice(-1)[0];
  if (!box.isConnected) return;
  box.innerHTML = `<div class="row" style="justify-content:space-between;flex-wrap:wrap;gap:8px">
      <span>${TH("Harness")} <b>v${s.version}</b> · ${s.rounds.filter((r) => r.round).length} round(s)${last ? ` · last ${esc(last.date)}: evolve ${esc(last.base)}${last.heldout ? `, held-out ${esc(last.heldout)}` : ""}` : ""}
        · ${s.pending_reports} 👎 waiting · ${s.user_tests} test(s) made from your 👎 · ${esc(s.suite)}</span>
      <span class="row" style="gap:6px"><button class="btn go" type="button" id="simrun" ${s.running ? "disabled" : ""}>${s.running ? "Running…" : T("Run a round now")}</button>
        <button class="btn" type="button" id="simrevert" ${s.version ? "" : "disabled"}>${TH("Undo last change")}</button></span></div>
    ${s.running ? `<div class="muted" style="margin-top:6px"><span class="spinner"></span>${esc(s.phase)}</div>` : ""}
    ${s.error ? `<div class="muted" style="margin-top:6px;color:var(--rec)">Last round failed: ${esc(s.error)}</div>` : ""}
    ${s.pending ? `<div class="simpend"><b>${TH("A fix is waiting for your approval")}</b> (round ${s.pending.round}, evolve ${esc(s.pending.base)} → ${esc(s.pending.entry.passed)}, held-out ${esc(s.pending.heldout || "")})
      <div>${esc(s.pending.entry.what)}</div><code>${esc(JSON.stringify(s.pending.entry.edits))}</code>
      <div class="row" style="gap:6px;margin-top:6px"><button class="btn go" type="button" id="simapprove">${TH("Approve")}</button><button class="btn" type="button" id="simreject">${TH("Reject")}</button></div></div>` : ""}
    ${s.reports?.length ? `<details style="margin-top:8px"><summary>${TH("Recent feedback")}</summary>
      ${s.reports.filter(x => x.source_id || x.id).map(x => `<div class="pref"><span>${esc((x.q || x.note || "Feedback").slice(0, 140))}</span>
        <button type="button" class="btn" data-drop-report="${esc(x.source_id || x.id)}">${TH("Remove from learning")}</button></div>`).join("")}
      <span class="muted" role="status" id="reportStatus"></span></details>` : ""}
    <details style="margin-top:8px" ${s.problems.length ? "open" : ""}><summary class="muted">Memory: ${s.problems.length} problem(s) diagnosed</summary>
      ${s.problems.map((p) => `<div class="simp"><b>${esc(p.id)}</b> ${esc(p.name)} <span class="muted">(opened round ${p.opened_round})</span>
        ${p.attempts.map((a) => `<div class="sima">round ${a.round} · ${esc(a.policy)} · ${esc(a.what)}<br>
          <span class="muted">predicted ${a.predicted.length}: fixed ${esc(a.fixed.join(", ") || "none")}${a.missed.length ? ` · missed ${esc(a.missed.join(", "))}` : ""} · evolve ${a.passed}/${a.total}</span></div>`).join("")}</div>`).join("") || `<div class="muted">${TH("Empty until the first round finds something to fix.")}</div>`}</details>
    <details style="margin-top:6px"><summary class="muted">${TH("Rounds")}</summary>${s.rounds.slice().reverse().map((r) => `<div class="sima">${esc(r.date)} · ${r.round ? `round ${r.round}: evolve ${esc(r.base || "")} → ` : ""}${esc(r.event || r.selected_what || "no candidate beat the current harness")}
      ${(r.candidates || []).length ? `<br><span class="muted">${r.candidates.map((c) => `${esc(c.sample || "")} ${esc(c.problem)} = ${esc(String(c.passed))}${c.screen ? ` (${esc(c.screen)})` : ""}${c.gates_ok === false ? " (broke a privacy gate)" : ""}`).join(" · ")}</span>` : ""}</div>`).join("") || `<div class="muted">${TH("None yet.")}</div>`}</details>`;
  box.querySelectorAll("[data-drop-report]").forEach(b => b.addEventListener("click", async () => {
    if (!confirm(T("Remove this answer and its feedback from Capy’s learning data?"))) return;
    b.disabled = true;
    try {
      const r = await api("/api/sim/feedback/remove", {trace: b.dataset.dropReport});
      if (!r.ok) throw Error(r.error || T("The feedback could not be removed."));
      hub.chat.filter(m => m.trace === b.dataset.dropReport).forEach(m => { m.trace = null; m.fb = null; });
      await renderSim();
    } catch (e) {
      $("#reportStatus").textContent = e.message || String(e);
      b.disabled = false;
    }
  }));
  const simAction = async (button, path, body, after = renderSim) => {
    button.disabled = true;
    try { await api(path, body); after(); }
    catch (error) { button.disabled = false; showActionError(button, error, T("That didn’t work. Try again.")); }
  };
  $("#simapprove")?.addEventListener("click", (e) => simAction(e.currentTarget, "/api/sim/approve", {}));
  $("#simreject")?.addEventListener("click", (e) => { const note = prompt(T("Why not? (optional - SIM remembers this)")); if (note === null) return; simAction(e.currentTarget, "/api/sim/reject", { note }); });
  $("#simrun")?.addEventListener("click", (e) => simAction(e.currentTarget, "/api/sim/run", {}, () => setTimeout(renderSim, 800)));
  $("#simrevert")?.addEventListener("click", (e) => { if (confirm(T("Undo the last harness change? (Its record stays in the memory.)"))) simAction(e.currentTarget, "/api/sim/revert", {}); });
  if (s.running) setTimeout(() => { if (document.body.contains(box)) renderSim(); }, 3000);
}


// Per-app and per-website rules as rows (name, days kept, optional check interval).
// The hidden textarea stays the saved value, "Name | seconds | days", with blank seconds for the usual interval.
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
    item.innerHTML = `<input class="hkrec" data-rule="app" list="app-rules-apps" maxlength="120" aria-label="${TH("App name")}" placeholder="${TH("App or website")}">
      <label class="pref-measure">keep <input class="hkrec" data-rule="days" type="number" min="1" max="3650" aria-label="${TH("Days to keep")}"> days</label>
      <label class="pref-measure">check every <input class="hkrec" data-rule="seconds" type="number" min="1" max="60" aria-label="${TH("Seconds between checks")}"
        placeholder="${Number(p.interval_seconds) || 3}" title="${TH("Leave blank to use the usual interval")}"> s</label>
      <button type="button" class="btn sm app-rule-remove" aria-label="${TH("Remove rule")}">${TH("Remove")}</button>`;
    const name = item.querySelector('[data-rule="app"]'), every = item.querySelector('[data-rule="seconds"]'),
      keep = item.querySelector('[data-rule="days"]');
    name.value = app; every.value = seconds; keep.value = days;
    item.querySelector(".app-rule-remove").setAttribute("aria-label", T("Remove rule") + (app ? " for " + app : ""));
    return item;
  };
  const render = () => {
    list.replaceChildren(...parse(store.value).map(row));
  };
  const sync = () => {
    const rows = [...list.querySelectorAll(".app-rule")].map(item => ["app", "seconds", "days"]
      .map(key => item.querySelector(`[data-rule="${key}"]`)));
    // The check interval is optional; a row needs a name and a number of days.
    const incomplete = rows.some(([name, every, keep]) => (name.value.trim() || every.value || keep.value) &&
      !(name.value.trim() && keep.value && every.validity.valid && keep.validity.valid));
    store.setCustomValidity(incomplete ? T("Finish or remove the incomplete app rule.") : "");
    store.value = rows.filter(([name]) => name.value.trim())
      .map(([name, every, keep]) => `${name.value.replace(/[|\r\n]/g, " ").trim()} |${every.value ? ` ${every.value} ` : " "}| ${keep.value}`).join("\n");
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
    const item = row(["", "", String(p.retention_days || 30)]);
    list.append(item);
    item.querySelector("input").focus();
    sync();
    if (appsLoaded) return;
    appsLoaded = true;
    try {
      // Recent apps first, then recent websites, so either can be picked as a rule.
      const [apps, sites] = await Promise.all([api("/api/history/apps"), api("/api/history/sites").catch(() => [])]);
      const names = [...(Array.isArray(apps) ? apps : []), ...(Array.isArray(sites) ? sites : [])]
        .filter(a => typeof a === "string");
      options.replaceChildren(...[...new Set(names)]
        .map(app => Object.assign(document.createElement("option"), {value:app})));
    } catch { appsLoaded = false; }
  });
  box.addEventListener("prefs-reset", () => { store.setCustomValidity(""); render(); });
  render();
}
