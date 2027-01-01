"use strict";

// Text snippets (Tools > Snippets): type a trigger such as ;sig anywhere and Capy types the rest.
// The list lives on the server (app/snippets.py); the keyboard watchers only ever see the triggers.
// The page is one sentence, "When I type … replace it with …". Everything rarer sits in More options, and the
// library jobs (import, sync, older versions, usage) in one closed panel under the editor.

async function snippetApi(path, body) {
  const options = body === undefined ? {} : {method:"POST", headers:{"Content-Type":"application/json", "X-MyRecall":"1"},
    body:JSON.stringify(body)};
  const response = await fetch(path, options);
  let reply = {};
  try { reply = await response.json(); } catch { /* an empty or non-JSON reply */ }
  if (!response.ok) throw new Error(reply.error || T("Capy couldn’t reach Snippets."));
  return reply;
}

// What the Insert buttons add, and the part of it that's selected afterwards so typing names it.
const snippetTokens = [
  [T("Fill-in"), "{field:Name}", "Name"], [T("Pick list"), "{choice:Pick=one|two}", "one|two"],
  [T("Today’s date"), "{date}"], [T("Copied text"), "{clipboard}"],
];
const snippetMoreTokens = [
  [T("Time"), "{time}"], [T("Where the cursor ends up"), "{cursor}"], [T("Date in a week"), "{date+1w}"],
  [T("Longer answer"), "{multiline:Notes}", "Notes"], [T("Date to pick"), "{pickdate:Due}", "Due"],
  [T("Optional part"), "{optional:Extra}Include this{end}", "Include this"], [T("Another snippet"), "{include:;sig}", ";sig"],
];

// Every string whose last character sets a snippet off (the group's prefix, then its Space or punctuation).
function snippetKeys(snippet) {
  const stem = (snippet.group?.prefix || "") + snippet.trigger;
  return snippet.group?.delimiters ? [...snippet.group.delimiters].map(char => stem + char) : [stem];
}

// True when typing `long` would set off `short` before `long` is finished. Mirrors TriggerMatcher in app/snippets.py.
function snippetInterrupts(short, long) {
  const wordy = char => /[\p{L}\p{N}_]/u.test(char || "");
  for (let end = short.length; end < long.length; end++) {
    if (!long.slice(0, end).endsWith(short)) continue;
    if (!(wordy(short[0]) && wordy(long[end - short.length - 1]))) return true;
  }
  return false;
}

function snippetClash(mine, others) {
  const keys = snippetKeys(mine);
  for (const other of others) {
    const theirs = snippetKeys(other);
    if (other.trigger === mine.trigger || keys.some(key => theirs.includes(key))) return {kind:"same", other};
    if (keys.some(key => theirs.some(t => snippetInterrupts(t, key)))) return {kind:"blocked", other};
    if (keys.some(key => theirs.some(t => snippetInterrupts(key, t)))) return {kind:"blocks", other};
  }
  return null;
}

// A short trigger worth remembering, from the snippet's name or else its text: "Home address" gives ;home.
function suggestTrigger(name, text, others, group) {
  const plain = text.replace(/\{[^{}]*\}/g, " ").trim();
  let words = [];
  if (!name.trim()) {
    if (/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(plain)) words = ["email"];
    else if (/^(https?:\/\/|www\.)\S+$/i.test(plain)) words = ["link"];
    else if (/^\+?[\d\s().-]{7,20}$/.test(plain)) words = ["phone"];
  }
  if (!words.length) {
    const skip = new Set(["a", "an", "the", "my", "our", "your", "to", "for", "of", "and", "hi", "hello", "hey", "dear", "i", "we", "you"]);
    const all = (name.trim() || plain).normalize("NFC").toLowerCase().match(/[\p{L}\p{N}]+/gu) || [];
    words = all.filter(word => !skip.has(word));
    if (!words.length) words = all;
  }
  if (!words.length) return "";
  const short = [...words[0]].slice(0, 6).join(""), initials = words.slice(0, 4).map(word => [...word][0]).join("");
  const tries = [short, words.length > 1 ? initials : "", words.length > 1 ? short + [...words[1]][0] : ""];
  for (let n = 2; n < 40; n++) tries.push(n + short);  // the number leads: ;home would fire inside ;home2
  return tries.filter(Boolean).map(word => ";" + word).find(trigger => trigger.length > 1 && !snippetClash({trigger, group}, others)) || "";
}

// A new snippet you left without saving, only in this window's memory. Locking Capy clears it.
let snippetDraft = null;
window.addEventListener("capy-window-context-revoked", () => { snippetDraft = null; });
async function showSnippets(initialQuery = "", draft = null) {
  setNav("snippets");
  const revision = navRevision;
  main.innerHTML = String.raw`<div class="hub capytools" id="snippetsView">
    <style>
      #snippetsView .snip-top {display:flex;flex-wrap:wrap;gap:8px 16px;align-items:center;justify-content:space-between;margin-bottom:18px}
      #snippetsView .snip-top h1 {margin:0}
      #snippetsView .snip-top p {margin:4px 0 0}
      #snippetsView .snip-grid {display:grid;grid-template-columns:minmax(15rem,21rem) minmax(0,1fr);gap:14px;align-items:start}
      #snippetsView .snip-grid > section, #snippetsView #libraryPanel {margin:0;padding:14px}
      #snippetsView .snip-find {display:flex;gap:8px}
      #snippetsView .snip-find input {flex:1;min-width:0}
      #snippetsView #snipScope {margin-top:8px}
      #snippetsView .snip-list {list-style:none;margin:10px 0 0;padding:0;max-height:62vh;overflow:auto}
      #snippetsView .snip-list button {display:grid;grid-template-columns:minmax(0,1fr) auto;gap:2px 10px;align-items:center;width:100%;
        text-align:left;padding:8px 10px;border:0;border-radius:var(--control-radius);background:none;color:inherit;font:inherit;cursor:pointer}
      #snippetsView .snip-list button:hover {background:var(--hover)}
      #snippetsView .snip-list button[aria-current="true"] {background:var(--selected)}
      #snippetsView .snip-list strong {font-weight:580;overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
      #snippetsView .snip-list small {grid-column:1/-1;color:var(--muted);overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
      #snippetsView .snip-list code, #snippetsView .snip-key {font:500 12px/1.5 var(--mono);padding:1px 6px;border:1px solid var(--line);
        border-radius:5px;background:var(--panel2);white-space:nowrap}
      #snippetsView label.snip-row {display:flex;flex-direction:column;gap:5px;margin:0 0 12px}
      #snippetsView .snip-pair {display:grid;grid-template-columns:minmax(8rem,12rem) minmax(0,1fr);gap:12px}
      #snippetsView .snip-pair label.snip-row {margin-bottom:4px}
      #snippetsView #snipTrigger {font:600 15px var(--mono)}
      #snippetsView #snipHint {margin:0 0 12px;min-height:1.4em;font-size:12.5px}
      #snippetsView #snipHint.warn {color:var(--text);font-weight:560}
      #snippetsView input:is([type=text],:not([type])), #snippetsView textarea, #snippetsView select {box-sizing:border-box;width:100%;min-width:0}
      #snippetsView .snip-with {display:flex;flex-wrap:wrap;gap:6px 8px;align-items:center;margin-bottom:6px}
      #snippetsView .snip-with select {width:auto;max-width:100%}
      #snippetsView textarea {min-height:8.5rem;font:inherit;line-height:1.5;resize:vertical}
      #snippetsView .snip-tokens {display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin:8px 0 14px}
      #snippetsView .snip-tokens select {width:7rem}
      #snippetsView .snip-preview {white-space:pre-wrap;overflow-wrap:anywhere;padding:12px;border-radius:var(--field-radius);
        background:var(--panel2);min-height:3em;max-height:14rem;overflow:auto;line-height:1.5}
      #snippetsView .snip-preview mark {background:var(--workspace-accent-bg);color:var(--accent);border-radius:4px;padding:0 4px}
      #snippetsView #snipMore {margin:14px 0}
      #snippetsView #snipMore > div, #snippetsView #snipRules > div {margin-top:12px}
      #snippetsView .snip-foot {display:flex;flex-wrap:wrap;gap:8px 12px;align-items:center}
      #snippetsView .snip-status {margin:0;flex:1 1 12rem}
      #snippetsView #libraryPanel {margin-top:14px}
      #snippetsView :is(button,input,select,textarea,summary):focus-visible {outline:2px solid var(--accent);outline-offset:2px}
      @media (max-width:820px) {#snippetsView .snip-grid {grid-template-columns:minmax(0,1fr)} #snippetsView .snip-list {max-height:34vh}}
      @media (max-width:480px) {#snippetsView .snip-pair {grid-template-columns:minmax(0,1fr);gap:0}}
    </style>
    <div class="snip-top">
      <div><h1>${TH("Snippets")}</h1>
        <p class="muted">${TH("Type a few letters in any app and Capy types the rest.")}</p></div>
      <label><input type="checkbox" class="switch" id="snipEnabled"> ${TH("Expand snippets as I type")}</label>
    </div>
    <div class="snip-grid">
      <section class="mrec glass-surface" aria-label="${TH("Your snippets")}">
        <div class="snip-find"><input type="search" id="snipSearch" class="hkrec glass-inset" aria-label="${TH("Search snippets")}"
          placeholder="${TH("Search snippets")}" autocomplete="off"><button type="button" class="btn primary" id="snipNew">${TH("New")}</button></div>
        <select id="snipScope" aria-label="${TH("Filter by group")}" class="hkrec glass-inset" hidden></select>
        <ul class="snip-list" id="snipList" aria-label="${TH("Snippets")}"></ul>
      </section>
      <section class="mrec glass-surface" aria-label="${TH("Snippet")}">
        <form id="snipForm">
          <div class="snip-pair">
            <label class="snip-row">${TH("When I type")}<input type="text" id="snipTrigger" class="hkrec glass-inset" maxlength="32"
              placeholder=";home" autocomplete="off" autocapitalize="off" spellcheck="false" aria-describedby="snipHint" required></label>
            <label class="snip-row">${TH("Name (optional)")}<input type="text" id="snipName" class="hkrec glass-inset" maxlength="80"
              placeholder="${TH("Home address")}" autocomplete="off"></label>
          </div>
          <p class="muted" id="snipHint" aria-live="polite"></p>
          <div class="snip-with"><label for="snipKind">${TH("Replace it with")}</label><select id="snipKind" class="hkrec glass-inset">
            <option value="text">${TH("this text")}</option>
            <option value="ai">${TH("an AI rewrite of what I copied")}</option></select></div>
          <textarea id="snipBody" class="glass-inset" required></textarea>
          <div class="snip-tokens" role="group" aria-label="${TH("Insert a placeholder")}"><span class="muted">${TH("Insert")}</span>
            <select id="snipMoreTokens" class="hkrec" aria-label="${TH("Insert something else")}"><option value="">${TH("More…")}</option></select></div>
          <h2>${TH("What you’ll get")}</h2>
          <div class="snip-preview" id="snipPreview" aria-live="polite"></div>
          <details id="snipMore">
            <summary>${TH("More options")}</summary>
            <div>
              <p><label><input type="checkbox" class="switch" id="snipOn" checked> ${TH("This snippet is on")}</label></p>
              <p><label><input id="snipRich" type="checkbox"> ${TH("Bold, links and a logo (Mac)")}</label></p>
              <div id="snipFormat" hidden><p class="muted">Use **bold** or [label](https://example.org). Attach a small PNG logo for a signature.</p>
                <input type="file" id="snipLogo" accept="image/png" aria-label="Signature logo">
                <button class="btn" type="button" id="snipRemoveLogo">Remove logo</button></div>
              <details id="snipRules">
                <summary>${TH("Group: choose apps, a prefix or wait for Space")}</summary>
                <div><label class="snip-row">Group<input id="groupName" class="hkrec glass-inset" list="groupOptions" maxlength="48" placeholder="Choose a group or enter a new name"></label>
                <datalist id="groupOptions"></datalist>
            <div id="groupRules" hidden>
              <p class="muted">Saving these rules updates every snippet in this group. Clear the group name to remove just this snippet.</p>
              <label class="snip-row">Prefix<input id="groupPrefix" class="hkrec glass-inset" maxlength="8" placeholder="Optional, e.g. /"></label>
              <label class="snip-row">Where to expand<select id="groupMode" class="hkrec glass-inset">
                <option value="all">All apps</option><option value="only">Only in these apps</option><option value="except">Except in these apps</option>
              </select></label>
              <label class="snip-row" id="groupAppRow">App names, bundle IDs or executables, separated by commas<input id="groupApps" class="hkrec glass-inset" placeholder="Mail, Notes, OUTLOOK.EXE"></label>
              <label class="snip-row">Wait for punctuation<input id="groupStops" class="hkrec glass-inset" maxlength="19" placeholder="Optional, e.g. .,!"></label>
              <div><label><input type="checkbox" id="groupSpace"> Wait for Space or the punctuation above</label></div>
              <div><label><input type="checkbox" id="groupKeep"> Keep the space or punctuation</label></div>
              <div><label><input type="checkbox" id="groupEnabled"> Enable group</label></div>
              <p id="groupExample" class="muted"></p>
            </div>
                </div>
              </details>
              <details><summary>${TH("Everything you can put in a snippet")}</summary><p class="muted">${TH("{date} or {date:YYYY-MM-DD}, {date+3d} for three days from now (d, w, m, y). {time} or {time:HH:mm}. {clipboard} for what you copied. {cursor} for where the caret ends up. {field:Name} or {field:Name=default} asks before typing, and {choice:When=today|tomorrow} gives a pick list. An AI snippet rewrites the text you copied with the local model: copy, then type its trigger.")}</p><p class="muted">Use {multiline:Notes} for a longer response. {pickdate:Due} starts at today and inserts YYYY-MM-DD. Wrap text in {optional:Extra} and {end} for a checkbox. Use {optional:Extra=yes} to check it by default. Each form supports up to 12 distinct fields.</p>
                <p class="muted">Include another snippet with <code>{include:;sig}</code>. Try <code>{choice:Plan=Basic|Plus}{if:Plan=Plus} with support{end}</code>. Use <code>{date+2b}</code> for two business days.</p>
                <p class="muted">On Mac, form actions include <code>{tab}</code>, <code>{return}</code> and <code>{delay:500}</code>. Use <code>{script:javascript}</code>, <code>{script:applescript}</code> or <code>{script:shell}</code> to choose a local file at insertion.</p></details>
              <p class="muted" id="snipUsage"></p>
            </div>
          </details>
          <div class="snip-foot"><button class="btn primary" type="submit">${TH("Save")}</button>
            <button class="btn" type="button" id="snipDelete">${TH("Delete")}</button>
            <p class="snip-status" role="status" id="snipStatus"></p></div>
        </form>
      </section>
    </div>
    <details id="libraryPanel" class="mrec glass-surface">
      <summary>${TH("Import, sync and older versions")}</summary>
          <h3>Recent versions</h3>
          <p class="muted">The latest 40 edits and deletions stay on this device. Select a version to review, then save to restore it.</p>
          <select id="snipHistory" class="hkrec" aria-label="Version to review"></select>
          <h3>Import a copy</h3>
          <label class="snip-row">Source<select id="transferSource" class="hkrec"><option>TextExpander</option><option>Maccy</option></select></label>
          <div id="csvPanel"><label>Snippet CSV <input id="transferCSV" type="file" accept=".csv,text/csv"></label>
            <p class="muted">Up to 200 KB. Existing triggers are skipped. New entries start disabled. Review macros before enabling.</p></div>
          <div hidden id="maccyPanel">
            <label class="snip-row">Path to a closed copy of Storage.sqlite<input id="transferDB" type="text" class="hkrec" placeholder="~/Desktop/Storage.sqlite"></label>
            <label><input type="checkbox" id="transferImages"> Include saved images if allowed</label>
            <p class="muted">Imports up to 1,000 text clips and pins. App exclusions and secret filtering apply. Inspect images first.</p>
          </div>
          <button class="btn" type="button" id="reviewTransfer">Preview import</button>
          <button hidden class="btn" type="button" id="applyTransfer">Confirm import</button>
          <p role="status" id="transferNote"></p>
          <h3>Encrypted snippet library</h3>
          <p class="muted">Use a shared local folder on your devices. Share only the selected templates. Give readers read-only access in your folder provider. Anyone with the passphrase and file can read its contents.</p>
          <label class="snip-row">Local folder<input type="text" id="libraryFolder" class="hkrec" placeholder="Full folder path"></label>
          <label class="snip-row">This device<select class="hkrec" id="libraryMode"><option value="receive">Reader · Receive only</option><option value="publish">Publisher · Publish selected</option><option value="both">Contributor · Sync both ways</option></select></label>
          <div id="libraryGroups" hidden>
            <p class="muted">Selected groups include future members. Use individual checkboxes below to share only specific snippets.</p>
            <div id="libraryGroupList"></div>
          </div>
          <div id="librarySelection" style="max-height:12rem;overflow:auto"></div>
          <label class="snip-row">Library passphrase<input id="libraryPhrase" class="hkrec" type="password" autocomplete="off" placeholder="At least 12 characters"></label>
          <label><input type="checkbox" id="libraryAuto"> Sync every five minutes while unlocked</label>
          <p class="muted">Connect saves the passphrase protected on this device. Incoming changes are disabled for review. Disconnect forgets the passphrase and keeps both libraries. Deletions stay local.</p>
          <div class="snip-tokens">
            <button class="btn" id="libraryConnect" type="button">Connect and sync</button>
            <button class="btn" id="libraryNow" type="button" hidden>Sync now</button>
            <button class="btn" id="libraryOff" type="button" hidden>Disconnect</button>
          </div>
          <p role="status" id="libraryNote"></p>
          <section id="teamTotals" hidden>
            <h3>Team usage</h3>
            <p class="muted">Refresh reads the encrypted team report. Share replaces this device’s totals for matching library snippets with lifetime expansions prepared and estimated characters saved. A random device ID identifies your entry. Anyone with the file and passphrase can read device totals. Remove your entry before disconnecting if you want it cleared.</p>
            <div class="snip-tokens">
              <button type="button" class="btn" id="loadTotals">Refresh</button>
              <button type="button" class="btn" id="shareTotals" hidden>Share my totals</button>
              <button type="button" class="btn" id="removeTotals" hidden>Remove my totals</button>
            </div>
            <p role="status" id="teamNote"></p>
          </section>
          <h3>Usage on this device</h3>
          <p class="muted">Lifetime totals for current snippets, including expansions prepared but canceled before insertion.</p>
          <table style="width:100%;text-align:left"><thead><tr><th>Group</th><th>Prepared</th><th>Est. characters saved</th></tr></thead>
          <tbody id="localTotals"></tbody></table>
    </details>
    <p class="muted" id="snipMac" hidden></p>
    <p class="muted">${TH("Snippets never run in password fields.")}</p>
  </div>`;
  const view = main.querySelector("#snippetsView");
  const $s = selector => view.querySelector(selector);
  let revoked = false;
  const alive = () => !revoked && view.isConnected && navRevision === revision;
  const form = $s("#snipForm"), list = $s("#snipList"), status = $s("#snipStatus"), hint = $s("#snipHint");
  const trigger = $s("#snipTrigger"), name = $s("#snipName"), kind = $s("#snipKind"), body = $s("#snipBody");
  const on = $s("#snipOn"), search = $s("#snipSearch"), enabled = $s("#snipEnabled"), preview = $s("#snipPreview");
  search.value = initialQuery;
  let previewVersion=0;
  let items = [], current = null, previewTimer = 0, usage = {}, logo = "", versions = [];
  let baseline = "", suggesting = false;  // the form as last saved, and whether Capy is still filling in the trigger
  const rich = $s("#snipRich"), image = $s("#snipLogo"), history = $s("#snipHistory");
  function updateFormat() {
    rich.disabled = kind.value === "ai";
    $s("#snipFormat").hidden = !rich.checked || rich.disabled;
    $s("#snipRemoveLogo").hidden = !logo;
  }
  rich.onchange = updateFormat;
  image.onchange = () => {
    const file = image.files[0];
    if (!file) return;
    if (file.size > 66000 || file.type !== "image/png") { image.value=""; say("Use a PNG up to 66 KB."); return; }
    const reader = new FileReader();
    reader.onload = () => {
      if (image.files[0] !== file) return;
      logo = String(reader.result).split(",")[1];
      updateFormat();
    };
    reader.readAsDataURL(file);
  };
  $s("#snipRemoveLogo").onclick = () => { image.value=""; logo=""; updateFormat(); };
  history.onchange = async () => {
    const old = versions[history.selectedIndex-1];
    if (!old || !await keepEdits()) return;
    const live = items.find(item => item.id === old.id);
    edit({...old, id:live?.id});
    baseline = "";  // a restored version counts as an edit until it's saved
    say(T("Review this version. Save to restore."));
    form.scrollIntoView({block:"nearest"});
  };

  function insertToken(token, select) {
    const start = body.selectionStart ?? body.value.length, end = body.selectionEnd ?? start;
    body.setRangeText(token, start, end, "end");
    body.focus();
    if (select) {
      const at = start + token.indexOf(select);
      body.setSelectionRange(at, at + select.length);
    }
    body.dispatchEvent(new Event("input", {bubbles:true}));
  }
  const moreTokens = $s("#snipMoreTokens");
  for (const [label, token, select] of snippetTokens) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "btn sm";
    button.textContent = label;
    button.title = token;
    button.addEventListener("click", () => insertToken(token, select));
    moreTokens.before(button);
  }
  snippetMoreTokens.forEach(([label], i) => moreTokens.add(new Option(label, String(i))));
  moreTokens.onchange = () => {
    const [, token, select] = snippetMoreTokens[Number(moreTokens.value)];
    moreTokens.value = "";
    insertToken(token, select);
  };

  // The tool's own switch in Settings › Toolbox can be off too. Nothing expands then, so this page's switch says off,
  // and turning it on turns on both.
  async function turnOnTool() {
    const result = await api("/api/toolbox", {tools:{snippets:{on:true}}});
    if (result.error) throw Error(result.error);
    window.chrome?.webview?.postMessage?.("reload-shortcuts");
  }
  function say(text, action, run) {
    status.textContent = text || "";
    if (!action) return;
    const button = document.createElement("button");
    button.type = "button";
    button.className = "btn sm";
    button.textContent = action;
    button.addEventListener("click", run);
    status.append(" ", button);
  }

  const scope = $s("#snipScope"), groupName = $s("#groupName"), prefix = $s("#groupPrefix");
  const expandMode = $s("#groupMode"), apps = $s("#groupApps"), stops = $s("#groupStops");
  const space = $s("#groupSpace"), keep = $s("#groupKeep"), active = $s("#groupEnabled");
  function readGroup() {
    if (!groupName.value.trim()) return undefined;
    return {name:groupName.value.trim(), prefix:prefix.value, mode:expandMode.value,
      apps:apps.value.split(",").map(s=>s.trim()).filter(Boolean),
      delimiters:(space.checked ? " " : "") + stops.value.replaceAll(" ", ""),
      keep:keep.checked, enabled:active.checked};
  }
  function showRules() {
    const rule = readGroup();
    $s("#groupRules").hidden = !rule;
    $s("#groupAppRow").style.display = expandMode.value === "all" ? "none" : "";
    keep.disabled = !rule?.delimiters;
    $s("#groupExample").textContent = !rule ? "" : !rule.enabled ? "Expansion paused for this group." :
      "Type " + rule.prefix + (trigger.value.trim() || "trigger") +
      (rule.delimiters ? " then " + [...rule.delimiters].map(c=>c===" "?"Space":c).join(" or ") : "");
    showHint();
  }
  function groupFor(text) {
    return items.find(s => s.group?.name.toLowerCase() === text.trim().toLowerCase())?.group;
  }
  function applyGroup(rule) {
    prefix.value = rule?.prefix || "";
    expandMode.value = rule?.mode || "all";
    apps.value = (rule?.apps || []).join(", ");
    stops.value = (rule?.delimiters || "").replaceAll(" ", "");
    space.checked = !!rule?.delimiters?.includes(" ");
    keep.checked = rule?.keep !== false;
    active.checked = rule?.enabled !== false;
    showRules();
  }
  groupName.oninput = () => {
    const rule = groupFor(groupName.value);
    if (rule || !groupName.value.trim()) applyGroup(rule);
    else showRules();
  };
  $s("#snipRules").addEventListener("input", showRules);
  trigger.addEventListener("input", () => { suggesting = !trigger.value; showRules(); });
  scope.onchange = () => renderList();

  // The rest of the list a trigger has to get along with (one that's off can't get in the way).
  const others = () => items.filter(s => s.id !== current?.id && s.enabled && s.group?.enabled !== false);
  function suggest() {
    if (!suggesting) return;
    trigger.value = suggestTrigger(name.value, body.value, others(), readGroup());
    showRules();
  }
  function showHint() {
    const typed = trigger.value.trim(), key = (prefix.value || "") + typed;
    let text = "", warn = true;
    const clash = typed.length > 1 ? snippetClash({trigger:typed, group:readGroup()}, others()) : null;
    if (typed && (typed.length < 2 || /[\s{}]/.test(typed))) text = T("Use at least two characters, with no spaces or braces.");
    else if (clash) {
      const vars = {mine:typed, other:clash.other.trigger, name:clash.other.name};
      text = clash.kind === "same" ? T("{other} is already used by “{name}”.", vars)
        : clash.kind === "blocked" ? T("{other} (“{name}”) goes off before you finish typing {mine}. Try something different.", vars)
        : T("This would go off before you finish typing {other} (“{name}”). Try something different.", vars);
    } else if (/^\p{L}+$/u.test(key)) text = T("Pick letters you never type as a word, or start with ; to be safe.");
    else {
      warn = false;
      text = !typed ? T("Start typing the text below and Capy suggests one.") : suggesting ? T("Capy suggested this. Change it to anything you like.") : "";
    }
    if (hint.textContent !== text) hint.textContent = text;
    hint.classList.toggle("warn", warn);
  }

  // A body on one line for the list, with placeholders as [Name] or [date] rather than their full syntax.
  const oneLine = text => text.replace(/(?<!\{)\{(?:field|choice|multiline|pickdate|optional):([^{}=]+)[^{}]*\}/g, "[$1]")
    .replace(/\{end\}/g, "").replace(/(?<!\{)\{([a-z]+)[^{}]*\}/g, "[$1]").replace(/\{\{/g, "{").replace(/\}\}/g, "}").replace(/\s+/g, " ").trim();
  function renderList() {
    const q = search.value.trim().toLowerCase();
    const shown = items.filter(s => (!scope.value || s.group?.name === scope.value) &&
      (!q || `${s.group?.name||""} ${s.group?.prefix||""}${s.trigger} ${s.name} ${s.body}`.toLowerCase().includes(q)));
    list.replaceChildren(...shown.map(s => {
      const li = document.createElement("li"), button = document.createElement("button");
      const live = s.enabled && s.group?.enabled !== false, named = s.name && s.name !== s.trigger;
      button.type = "button";
      button.setAttribute("aria-current", String(current?.id === s.id));
      const label = document.createElement("strong"), code = document.createElement("code"), sample = document.createElement("small");
      label.textContent = named ? s.name : oneLine(s.body || "").slice(0, 80);
      code.textContent = (s.group?.prefix || "") + s.trigger + (s.group?.delimiters ? "…" : "");
      sample.textContent = (live ? "" : T("Off") + (named ? " · " : "")) + (named ? oneLine(s.body || "").slice(0, 120) : "");
      if (s.group) button.title = s.group.name;
      button.append(label, code);
      if (sample.textContent) button.append(sample);
      button.addEventListener("click", () => leave(s));
      li.append(button);
      return li;
    }));
    if (!shown.length) {
      const li = document.createElement("li");
      li.className = "muted";
      li.textContent = items.length ? T("No matching snippets.") : T("No snippets yet.");
      list.append(li);
    }
  }

  function read() {
    const snippet = {trigger:trigger.value.trim(), name:name.value.trim(), kind:kind.value, body:body.value, enabled:on.checked};
    if (rich.checked && !rich.disabled) { snippet.formatted=true; if (logo) snippet.logo=logo; }
    snippet.group = readGroup();
    if (current?.id) snippet.id = current.id;
    return snippet;
  }
  const unsaved = () => !!body.value.trim() && JSON.stringify(read()) !== baseline;

  async function save() {
    say(T("Saving…"));
    const reply = await snippetApi("/api/snippets/save", {snippet:read()});
    if (!alive()) return null;
    if (!current?.id) snippetDraft = null;
    current = reply.snippet;
    await load();
    return reply.snippet;
  }
  // Opening another snippet saves the edit you were making. False when it couldn't be saved: you stay on it. A new
  // one you haven't saved yet would start expanding half-typed, so it waits behind New instead.
  async function keepEdits() {
    if (!unsaved()) return true;
    if (!current?.id) { snippetDraft = read(); return true; }
    try { return !!await save(); }
    catch (error) { if (alive()) say(error.message); return false; }
  }
  let leaving = false;
  async function leave(next) {
    if (leaving) return;
    leaving = true;
    try {
      const waiting = unsaved() && !current?.id, kept = unsaved() ? trigger.value.trim() : "";
      if (!await keepEdits() || !alive()) return;
      const found = next && items.find(s => s.id === next.id);
      const resumed = found ? edit(found) : newSnippet();
      if (found && waiting) say(T("Your new snippet isn’t saved yet. Press New to go back to it."));
      else if (kept && !waiting && !resumed) say(T("Saved {trigger}.", {trigger:kept}));
      if (!next) body.focus();
      else [...list.querySelectorAll("button")].find(b => b.getAttribute("aria-current") === "true")?.focus({preventScroll:true});
    } finally { leaving = false; }
  }

  function newSnippet() {
    const draft = snippetDraft;
    snippetDraft = null;  // it's in the form again, and kept from there
    edit(draft);
    if (!draft) return false;
    current = null;
    baseline = "";
    say(T("This is the one you hadn’t saved."), T("Start over"), () => { edit(null); body.focus(); });
    return true;
  }
  function edit(snippet) {
    current = snippet;
    suggesting = !snippet;
    trigger.value = snippet?.trigger || "";
    name.value = snippet && snippet.name !== snippet.trigger ? snippet.name || "" : "";
    const rule = snippet ? snippet.group : groupFor(scope.value);
    groupName.value = rule?.name || "";
    kind.value = snippet?.kind || "text";
    body.value = snippet?.body || "";
    history.selectedIndex = 0;
    rich.checked = !!snippet?.formatted;
    image.value = "";
    logo = snippet?.logo || "";
    applyGroup(rule);
    $s("#snipRules").open = !!rule;
    const [count, keys] = usage[snippet?.id] || [0,0];
    $s("#snipUsage").textContent = count ? T("Used {count} times on this device, about {keys} characters saved.",
      {count:count.toLocaleString(), keys:keys.toLocaleString()}) : "";
    on.checked = snippet ? snippet.enabled !== false : true;
    $s("#snipDelete").hidden = !snippet?.id;
    syncKind();
    renderList();
    say("");
    baseline = JSON.stringify(read());
    schedulePreview();
  }

  function syncKind() {
    updateFormat();
    const ai = kind.value === "ai";
    body.setAttribute("aria-label", ai ? T("Instruction for the local model") : T("Text to type"));
    body.placeholder = ai ? T("Say what to do with it, like “Make this friendlier”.") : T("1 Main Street, Springfield");
  }

  // Blanks show as their names in the preview, so it reads like the finished text.
  function showPreview(text) {
    preview.replaceChildren(...text.split(/(⟦[^⟧]*⟧)/).filter(Boolean).map(part => {
      if (!part.startsWith("⟦")) return part;
      const blank = document.createElement("mark");
      blank.textContent = part.slice(1, -1);
      return blank;
    }));
  }
  function schedulePreview() {
    const version=++previewVersion;
    clearTimeout(previewTimer);
    previewTimer = setTimeout(async () => {
      if (!body.value.trim()) { preview.textContent = ""; return; }
      try {
        const values = Object.fromEntries([...body.value.matchAll(/\{(?:field|multiline):([^{}=|:\n]{1,40})\}/g)]
          .map(([, blank]) => [blank.trim(), "⟦" + blank.trim() + "⟧"]));
        const reply = await snippetApi("/api/snippets/preview", {body:body.value, values});
        if (!alive() || version!==previewVersion) return;
        const text = reply.steps ? reply.steps.map(step =>
          step.text + (step.action === "finish" ? "" : " [" + step.action + " " + (step.arg ?? "") + "] ")).join("") : reply.text || "";
        showPreview((kind.value === "ai" ? T("Copy some text, then type the trigger. The AI on this computer gets your text with:") + "\n" : "")
          + text.replaceAll("(clipboard text)", "⟦" + T("copied text") + "⟧"));
      } catch (error) {
        if (alive() && version===previewVersion) preview.textContent = error.message;
      }
    }, 180);
  }

  let opened = false;
  async function load(start = null) {
    try {
      const reply = await snippetApi("/api/snippets");
      if (!alive()) return;
      items = reply.snippets;
      const groups = [...new Set(items.map(s=>s.group?.name).filter(Boolean))].sort();
      const selected = scope.value;
      scope.replaceChildren(new Option(T("All groups"), ""), ...groups.map(n=>new Option(n,n)));
      scope.value = groups.includes(selected) ? selected : "";
      scope.hidden = !groups.length;
      $s("#groupOptions").replaceChildren(...groups.map(n=>new Option(n,n)));
      usage = reply.usage || {};
      const rows = new Map();
      for (const item of items) {
        const k = item.group?.name || null, [a,b] = rows.get(k) || [0,0], [x,y] = usage[item.id] || [0,0];
        rows.set(k,[a+x,b+y]);
      }
      $s("#localTotals").replaceChildren(...[...rows].map(([k,[a,b]])=>{
        const tr=document.createElement("tr");
        for (const value of [k || "(Ungrouped)",a.toLocaleString(),b.toLocaleString()]) {
          const td=document.createElement("td"); td.textContent=value; tr.append(td);
        }
        return tr;
      }));
      versions = reply.versions || [];
      history.replaceChildren(new Option("Select a version…"));
      for (const v of versions) history.add(new Option(v.trigger+" · "+v.name+" · "+v.saved.replace("T"," ")));
      enabled.checked = reply.enabled && reply.toolbox_on !== false;
      if (reply.app_control) {
        $s("#snipMac").textContent = T("Can’t remember one? Type ;; in any app to search your snippets. If nothing happens when you type, allow Capy Space under Input Monitoring and {permission} in System Settings › Privacy & Security.",
          {permission:reply.app_control});
        $s("#snipMac").hidden = false;
      }
      if (start) {
        edit(null);
        body.value = start.body;
        suggest();
        schedulePreview();
        trigger.focus();
        trigger.select();
      } else if (snippetDraft && !opened) newSnippet();
      else edit(current && items.find(s => s.id === current.id) || items[0] || null);
      opened = true;
    } catch (error) {
      if (alive()) say(error.message);
    }
  }

  form.addEventListener("submit", async event => {
    event.preventDefault();
    try {
      const saved = await save();
      const typed = {trigger: saved ? (saved.group?.prefix || "") + saved.trigger : ""};
      if (saved) say(enabled.checked ? T("Saved. Type {trigger} in any app.", typed)
        : T("Saved. Turn on “Expand snippets as I type” to use {trigger}.", typed));
    } catch (error) {
      if (alive()) say(error.message);
    }
  });
  $s("#snipDelete").addEventListener("click", async () => {
    if (!current?.id) return;
    const gone = current;
    try {
      await snippetApi("/api/snippets/delete", {id:gone.id});
      if (!alive()) return;
      current = null;
      await load();
      say(T("Deleted {trigger}.", {trigger:gone.trigger}), T("Undo"), async () => {
        try {
          if (!await keepEdits()) return;
          const reply = await snippetApi("/api/snippets/save", {snippet:{...gone, id:undefined}});
          if (!alive()) return;
          current = reply.snippet;
          await load();
          say(T("Restored."));
        } catch (error) { if (alive()) say(error.message); }
      });
    } catch (error) {
      if (alive()) say(error.message);
    }
  });
  const source=$s("#transferSource"), review=$s("#reviewTransfer"), apply=$s("#applyTransfer");
  const transferNote=$s("#transferNote"), libraryNote=$s("#libraryNote");
  let pending=null, importRevision=0;
  function clearPrivateFields() {
    pending=null;
    ++importRevision;
    phrase.value="";
    $s("#transferCSV").value="";
    $s("#transferDB").value="";
    apply.hidden=true;
    transferNote.textContent="";
  }
  function revokeSnippets() {
    if (revoked || !view.isConnected) return;
    clearPrivateFields();
    revoked = true;
    snippetDraft = null;
    clearTimeout(previewTimer);
    items = []; current = null; baseline = ""; versions = []; logo = ""; usage = {};
    const open = document.createElement("button");
    open.type="button"; open.className="btn"; open.textContent=T("Open Snippets");
    open.onclick=()=>showSnippets();
    view.replaceChildren(open);
  }
  window.addEventListener("capy-window-context-revoked",revokeSnippets,{once:true});
  const cleanup = new MutationObserver(()=>{
    if (view.isConnected) return;
    clearTimeout(previewTimer);
    if (!revoked && unsaved()) {
      if (current?.id) snippetApi("/api/snippets/save", {snippet:read()}).catch(() => {});
      else snippetDraft = read();
    }
    cleanup.disconnect();
    window.removeEventListener("capy-window-context-revoked",revokeSnippets);
  });
  cleanup.observe(main,{childList:true});
  function clearTransfer() {
    ++importRevision;
    apply.hidden=true;
    pending=null;
    transferNote.textContent="";
    $s("#csvPanel").hidden=source.value!=="TextExpander";
    $s("#maccyPanel").hidden=source.value!=="Maccy";
  }
  for (const key of ["transferSource","transferCSV","transferDB","transferImages"]) $s("#"+key).oninput=clearTransfer;
  review.onclick=async()=>{
    clearTransfer();
    review.disabled=true;
    const check=importRevision;
    try {
      const data={source:source.value};
      if (source.value==="Maccy") {
        data.path=$s("#transferDB").value;
        data.images=$s("#transferImages").checked;
      } else {
        const file=$s("#transferCSV").files[0];
        if (!file || file.size>200000) throw Error("Choose a CSV up to 200 KB.");
        data.csv=await file.text();
      }
      if (!alive() || check!==importRevision) return;
      const result=await snippetApi("/api/snippets/import",data);
      if (!alive() || check!==importRevision) return;
      pending={...data,confirm:result.review};
      transferNote.textContent=result.count+" eligible · "+result.skipped+" skipped. Duplicates will be skipped.";
      apply.hidden=!result.count;
    } catch(e) { transferNote.textContent=e.message; }
    finally { review.disabled=false; }
  };
  apply.onclick=async()=>{
    if (!pending || !await keepEdits() || !pending) return;
    const data=pending;
    clearTransfer();
    review.disabled=true;
    try {
      const result=await snippetApi("/api/snippets/import",data);
      transferNote.textContent=result.added+" added · "+result.skipped+" skipped.";
      if (alive()) await load();
    } catch(e) { transferNote.textContent=e.message; }
    finally {review.disabled=false;}
  };
  const mode=$s("#libraryMode"), selection=$s("#librarySelection"), phrase=$s("#libraryPhrase");
  const groupList=$s("#libraryGroupList"), teamNote=$s("#teamNote");
  let mayReport=false;
  mode.onchange=()=>{selection.hidden=$s("#libraryGroups").hidden=mode.value==="receive";};
  const reportButtons=["loadTotals","shareTotals","removeTotals"].map(id=>$s("#"+id));
  async function report(action) {
    reportButtons.forEach(b=>b.disabled=true);
    try {
      const r=await snippetApi("/api/snippets/library",{action});
      if (!alive()) return;
      teamNote.textContent=r.devices+" devices · "+r.expansions+" expansions prepared · "+r.characters+" est. characters saved";
      $s("#removeTotals").hidden=!r.shared || !mayReport;
    } catch(e) {teamNote.textContent=e.message;}
    finally {reportButtons.forEach(b=>b.disabled=false);}
  }
  reportButtons.forEach((b,i)=>{b.onclick=()=>report(["totals","share-totals","remove-totals"][i]);});
  async function library(action) {
    if (action!=="status" && !await keepEdits()) return;  // the list reloads: keep what's being typed
    const buttons=["libraryConnect","libraryNow","libraryOff"].map(k=>$s("#"+k));
    buttons.forEach(b=>b.disabled=true);
    try {
      const data={action};
      if (action==="connect") Object.assign(data,{folder:$s("#libraryFolder").value,mode:mode.value,phrase:phrase.value,
        groups:[...groupList.querySelectorAll("input:checked")].map(b=>b.value),
        auto:$s("#libraryAuto").checked,selected:[...selection.querySelectorAll("input:checked")].map(b=>b.value)});
      phrase.value="";
      if (action!=="status") {
        await snippetApi("/api/snippets/library",data);
        if (!alive()) return;
        await load();
      }
      const info=await snippetApi("/api/snippets/library",{action:"status"});
      if (!alive()) return;
      const counts=info.counts;
      libraryNote.textContent=counts ? counts.received+" received · "+counts.published+" published · "+counts.conflicts+" conflicts. Conflicting copies are unchanged." : "Disconnected.";
      buttons[1].hidden=buttons[2].hidden=!info.connected;
      mode.value=info.mode||"receive";
      $s("#libraryFolder").value=info.folder||"";
      $s("#libraryAuto").checked=!!info.auto;
      teamNote.textContent="";
      mayReport=info.connected && info.mode!=="receive";
      $s("#teamTotals").hidden=!info.connected;
      $s("#shareTotals").hidden=!mayReport;
      $s("#removeTotals").hidden=true;
      groupList.replaceChildren();
      for (const group of new Set(items.map(s=>s.group?.name).filter(Boolean))) {
        const label=document.createElement("label"), check=document.createElement("input");
        check.type="checkbox";check.value=group;check.checked=info.groups?.includes(group)||false;
        label.style.display="block";label.append(check," Group · "+group);groupList.append(label);
      }
      selection.replaceChildren();
      for(const row of items) {
        const label=document.createElement("label"), check=document.createElement("input");
        check.type="checkbox";check.value=row.id;check.checked=info.selected?.includes(row.id)||false;
        label.style.display="block";label.append(check," "+row.name+" ("+row.trigger+")");selection.append(label);
      }
      mode.onchange();
    } catch(e) {libraryNote.textContent=e.message;}
    finally {buttons.forEach(b=>b.disabled=false);}
  }
  $s("#libraryPanel").ontoggle=()=>{
    if ($s("#libraryPanel").open) library("status");
    else { clearPrivateFields(); }
  };
  $s("#libraryConnect").onclick=()=>library("connect");
  $s("#libraryNow").onclick=()=>library("sync");
  $s("#libraryOff").onclick=()=>library("disconnect");
  $s("#snipNew").addEventListener("click", () => leave(null));
  enabled.addEventListener("change", async () => {
    try {
      const reply = await snippetApi("/api/snippets/enabled", {enabled:enabled.checked});
      if (reply.enabled && reply.toolbox_on === false) await turnOnTool();
      enabled.checked = reply.enabled;
    } catch (error) {
      enabled.checked = !enabled.checked;
      say(error.message);
    }
  });
  search.addEventListener("input", renderList);
  body.addEventListener("input", () => { suggest(); schedulePreview(); });
  name.addEventListener("input", suggest);
  kind.addEventListener("change", () => { syncKind(); schedulePreview(); });
  form.addEventListener("keydown", event => {
    if ((event.metaKey || event.ctrlKey) && !event.altKey && (event.key === "Enter" || event.key.toLowerCase() === "s")) {
      event.preventDefault();
      form.requestSubmit();
    }
  });
  await load(draft);
}
