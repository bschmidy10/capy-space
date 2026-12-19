"use strict";
// Keyboard-first navigation. Loaded after ui.js, whose shell (sidebar, setNav, showShellDialog, commandOnMac) it uses.
//   ⌘1–⌘5 (Ctrl+1–5 on Windows) open the main pages, ⌘, opens Settings.
//   J and K move through the rows of the page you're on (snapshots, clips, files, meetings, snippets, tools, answers).
//   ? (or ⌘/) shows every shortcut.
// The sidebar's tooltips name each page's shortcut, so the icon-only rail teaches them too.
(() => {
  const mac = typeof commandOnMac !== "undefined" ? commandOnMac : /Mac/.test(navigator.platform);
  const mod = mac ? "⌘" : "Ctrl+";
  const shift = mac ? "⇧" : "Shift+";
  // [page, key]. The order is the sidebar's: Ask Capy, the library, then the tool directory.
  const PAGES = [["home", "1"], ["timeline", "2"], ["files", "3"], ["clipboard", "4"], ["tools", "5"], ["prefs", ","]];
  const LIST_ITEMS = [
    '.card[role="button"]', ".cl-row [data-select]", "button.mitem", ".mitem[tabindex]",
    "#snipList li > button", ".tools-entry", "#conv .msg.ai",
  ].map(selector => "#main " + selector).join(",");

  const pageButton = id => document.querySelector(`#appNav [data-nav="${id}"]`);
  const pageName = id => (pageButton(id)?.querySelector(".lbl")?.textContent || "").trim();
  const keyLabel = key => mod + key;
  const ariaKeys = key => (mac ? "Meta+" : "Control+") + key;
  const blocked = () => !!document.querySelector("dialog:modal, .lockov, .tour, .viewer.open");
  const editing = target => !!target?.closest?.('input, textarea, select, [contenteditable=""], [contenteditable="true"]');
  const primary = event => (mac ? event.metaKey && !event.ctrlKey : event.ctrlKey && !event.metaKey) && !event.altKey;

  // Tooltips and accessible shortcuts for the sidebar pages.
  function labelSidebar() {
    for (const [id, key] of PAGES) {
      const button = pageButton(id), name = pageName(id);
      if (!button || !name) continue;
      button.title = `${name} (${keyLabel(key)})`;
      button.setAttribute("aria-keyshortcuts", ariaKeys(key === "," ? "Comma" : key));
    }
  }
  labelSidebar();

  function openPage(id) {
    const button = pageButton(id);
    if (!button) return false;
    button.click();  // a keyboard click (detail 0): the shell moves focus to the page as it does for Enter
    return true;
  }

  // ---------------------------------------------------------------- J / K through the page's rows
  function rows() {
    return [...document.querySelectorAll(LIST_ITEMS)].filter(el => el.checkVisibility() && !el.closest("[hidden], [inert]"));
  }
  function moveThroughList(step) {
    const items = rows();
    if (!items.length) return false;
    const active = document.activeElement;
    let index = items.findIndex(item => item === active || item.contains(active));
    index = index < 0 ? (step > 0 ? 0 : items.length - 1) : Math.min(items.length - 1, Math.max(0, index + step));
    const next = items[index];
    document.querySelector("#main [data-kbd-current]")?.removeAttribute("data-kbd-current");
    next.setAttribute("data-kbd-current", "");
    if (!next.matches("button, [tabindex]")) next.tabIndex = -1;
    next.focus({preventScroll:true, focusVisible:true});
    next.scrollIntoView({block:"nearest", behavior:matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth"});
    return true;
  }

  // ---------------------------------------------------------------- the shortcuts sheet
  let sheet = null, returnFocus = null;
  function row(label, ...keys) {
    return `<dt>${esc(label)}</dt><dd>${keys.map(k => `<kbd>${esc(k)}</kbd>`).join("")}</dd>`;
  }
  function esc(text) {
    return String(text).replace(/[&<>"']/g, c => ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"})[c]);
  }
  function buildSheet() {
    const dialog = document.createElement("dialog");
    dialog.id = "shortcutHelp";
    dialog.setAttribute("aria-labelledby", "shortcutHelpTitle");
    const pages = PAGES.map(([id, key]) => pageName(id) ? row(pageName(id), keyLabel(key)) : "").join("");
    const back = mac ? ["⌘[", "⌘]"] : ["Alt+←", "Alt+→"];
    dialog.innerHTML = `<div class="shortcut-head"><h2 id="shortcutHelpTitle">${TH("Keyboard shortcuts")}</h2>
        <button type="button" class="btn" id="closeShortcutHelp" aria-label="${TH("Close keyboard shortcuts")}">×</button></div>
      <h3>${TH("Pages")}</h3><dl>${pages}</dl>
      ${mac ? "" : `<p class="shortcut-note">${TH("On the Clipboard page, Ctrl with a number copies that clip instead.")}</p>`}
      <h3>${TH("Moving around")}</h3><dl>
        ${row(T("Next item in a list"), "J")}${row(T("Previous item in a list"), "K")}
        ${row(T("Open the selected item"), mac ? "↩" : "Enter")}
        ${row(T("Previous or next page"), ...back)}
        ${row(T("Go to a page or tool"), mac ? "⇧⌘K" : "Ctrl+Shift+K")}
        ${row(T("Search this page or your history"), keyLabel("K"))}
      </dl>
      <h3>${TH("Ask Capy")}</h3><dl>
        ${row(T("Send your question"), mac ? "↩" : "Enter")}${row(T("New line"), shift + (mac ? "↩" : "Enter"))}
        ${row(T("Close the overlay"), "Esc")}
      </dl>
      <h3>${TH("This list")}</h3><dl>${row(T("Show keyboard shortcuts"), "?", keyLabel("/"))}</dl>
      <p class="shortcut-note">${TH("J, K and ? work whenever you're not typing in a box.")}</p>`;
    dialog.querySelector("#closeShortcutHelp").addEventListener("click", () => dialog.close());
    dialog.addEventListener("click", event => {
      if (event.target !== dialog) return;
      const box = dialog.getBoundingClientRect();
      if (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom) dialog.close();
    });
    dialog.addEventListener("close", () => {
      if (returnFocus?.isConnected && returnFocus.checkVisibility()) returnFocus.focus({preventScroll:true});
      returnFocus = null;
    });
    document.body.append(dialog);
    return dialog;
  }
  function showShortcuts() {
    if (sheet?.open) return;
    if (sheet) sheet.remove();  // rebuilt each time: page names follow the language and platform in use now
    sheet = buildSheet();
    returnFocus = document.activeElement;
    if (typeof showShellDialog === "function") showShellDialog(sheet); else sheet.showModal();
    sheet.querySelector("#closeShortcutHelp").focus();
  }
  window.showKeyboardShortcuts = showShortcuts;

  window.addEventListener("keydown", event => {
    if (event.defaultPrevented || event.isComposing || event.keyCode === 229 || (event.repeat && !/^[jk]$/i.test(event.key))) return;
    // ⌘/ (Ctrl+/) shows the sheet even while typing; ⌘1–⌘5 and ⌘, open a page even from the composer.
    if (primary(event) && !event.shiftKey) {
      if (blocked()) return;
      if (event.key === "/") { event.preventDefault(); showShortcuts(); return; }
      const digit = /^(?:Digit|Numpad)([1-5])$/.exec(event.code)?.[1];
      const page = PAGES.find(([, key]) => key === (digit || event.key));
      if (page && openPage(page[0])) event.preventDefault();
      return;
    }
    if (event.metaKey || event.ctrlKey || event.altKey || editing(event.target) || blocked()) return;
    if (event.key === "?") { event.preventDefault(); showShortcuts(); return; }
    if (event.shiftKey) return;
    const key = event.key.toLowerCase();
    if ((key === "j" || key === "k") && moveThroughList(key === "j" ? 1 : -1)) event.preventDefault();
  });
})();
