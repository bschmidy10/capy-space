"use strict";

// Text snippets (Tools > Snippets): type a trigger such as ;sig anywhere and Capy types the rest.
// The list lives on the server (app/snippets.py); the keyboard watchers only ever see the triggers.

async function snippetApi(path, body) {
  const options = body === undefined ? {} : {method:"POST", headers:{"Content-Type":"application/json", "X-MyRecall":"1"},
    body:JSON.stringify(body)};
  const response = await fetch(path, options);
  let reply = {};
  try { reply = await response.json(); } catch { /* an empty or non-JSON reply */ }
  if (!response.ok) throw new Error(reply.error || T("Capy couldn’t reach Snippets."));
  return reply;
}

const snippetTokens = [
  ["{date}", T("Date")], ["{time}", T("Time")], ["{clipboard}", T("Clipboard")], ["{cursor}", T("Cursor")],
  ["{multiline:Notes}", "Multiline"], ["{pickdate:Due}", "Date picker"], ["{optional:Extra}Include this{end}", "Optional section"],
  ["{field:Name}", T("Fill-in")], ["{choice:Pick=one|two}", T("Pick list")],
];

async function showSnippets(initialQuery = "") {
  setNav("snippets");
  const revision = navRevision;
  main.innerHTML = String.raw`<div class="hub capytools" id="snippetsView">
    <style>
      #snippetsView .snip-grid {display:grid;grid-template-columns:minmax(14rem,20rem) 1fr;gap:14px;align-items:start}
      @media (max-width:760px) {#snippetsView .snip-grid {grid-template-columns:1fr}}
      #snippetsView .snip-list {list-style:none;margin:8px 0 0;padding:0;max-height:60vh;overflow:auto}
      #snippetsView .snip-list button {display:flex;width:100%;gap:8px;justify-content:space-between;text-align:left;
        padding:7px 9px;border:0;border-radius:8px;background:none;color:inherit;cursor:pointer}
      #snippetsView .snip-list button[aria-current="true"] {background:var(--space-rim)}
      #snippetsView .snip-list code {opacity:.85;white-space:nowrap}
      #snippetsView .snip-list .off {opacity:.5}
      #snippetsView label.snip-row {display:flex;flex-direction:column;gap:4px;margin:0 0 10px}
      #snippetsView input[type=text], #snippetsView textarea, #snippetsView select {box-sizing:border-box;width:100%}
      #snippetsView textarea {min-height:9rem;font:inherit;resize:vertical}
      #snippetsView .snip-tokens {display:flex;flex-wrap:wrap;gap:6px;margin:-4px 0 10px}
      #snippetsView .snip-preview {white-space:pre-wrap;overflow-wrap:anywhere;padding:8px;border:1px dashed var(--space-rim);
        border-radius:8px;min-height:2.5em}
      #snippetsView .snip-status {min-height:1.4em}
      #snippetsView :is(button,input,select,textarea):focus-visible {outline:2px solid var(--accent);outline-offset:2px}
    </style>
    <h1>${TH("Snippets")}</h1>
    <p class="muted">${TH("Type a trigger like ;sig in any app and Capy types the rest. Snippets never run in password fields.")}</p>
    <section class="mrec glass-surface" aria-label="${TH("Snippets switch")}">
      <label><input type="checkbox" id="snipEnabled"> ${TH("Expand snippets as I type")}</label>
      <p class="muted" id="snipPermission" hidden></p>
    </section>
    <div class="snip-grid">
      <section class="mrec glass-surface" aria-label="${TH("Your snippets")}">
        <div class="row"><input type="search" id="snipSearch" class="hkrec glass-inset" aria-label="${TH("Search snippets")}"
          placeholder="${TH("Search snippets")}" autocomplete="off"><button type="button" class="btn" id="snipNew">${TH("New")}</button></div>
        <details id="libraryPanel">
          <summary>Import and sync</summary>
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
        </details>
        <select id="snipScope" aria-label="Filter by group" class="hkrec glass-inset"></select>
        <ul class="snip-list" id="snipList" aria-label="${TH("Snippets")}"></ul>
      </section>
      <section class="mrec glass-surface" aria-labelledby="snipEditorTitle">
        <h2 id="snipEditorTitle">${TH("Snippet")}</h2>
        <form id="snipForm">
          <label class="snip-row">${TH("Trigger")}<input type="text" id="snipTrigger" class="hkrec glass-inset" maxlength="32"
            placeholder=";sig" autocomplete="off" spellcheck="false" required></label>
          <label class="snip-row">${TH("Name")}<input type="text" id="snipName" class="hkrec glass-inset" maxlength="80"></label>
          <details id="snipRules">
            <summary>Group and expansion rules</summary>
            <label class="snip-row">Group<input id="groupName" class="hkrec glass-inset" list="groupOptions" maxlength="48" placeholder="Choose a group or enter a new name"></label>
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
          </details>
          <label class="snip-row">${TH("Type")}<select id="snipKind" class="hkrec glass-inset">
            <option value="text">${TH("Text")}</option>
            <option value="ai">${TH("AI: rewrite the text I copied")}</option></select></label>
          <label class="snip-row"><span id="snipBodyLabel">${TH("Text to type")}</span><textarea id="snipBody" class="glass-inset" required></textarea></label>
          <div class="snip-tokens" role="group" aria-label="${TH("Insert a placeholder")}"></div>
          <details><summary>Advanced options</summary>
            <p class="muted">Include another snippet with <code>{include:;sig}</code>. Try <code>{choice:Plan=Basic|Plus}{if:Plan=Plus} with support{end}</code>. Use <code>{date+2b}</code> for two business days.</p>
            <p class="muted">On Mac, type <code>;;</code> to look up a snippet. Form actions include <code>{tab}</code>, <code>{return}</code> and <code>{delay:500}</code>. Use <code>{script:javascript}</code>, <code>{script:applescript}</code> or <code>{script:shell}</code> to choose a local file at insertion.</p>
            <label><input id="snipRich" type="checkbox"> Formatted Mac paste</label>
            <div id="snipFormat" hidden><p class="muted">Use **bold** or [label](https://example.org). Attach a small PNG logo for a signature.</p>
              <input type="file" id="snipLogo" accept="image/png" aria-label="Signature logo">
              <button class="btn" type="button" id="snipRemoveLogo">Remove logo</button></div>
          </details>
          <label><input type="checkbox" id="snipOn" checked> ${TH("On")}</label>
          <h3>${TH("Preview")}</h3>
          <div class="snip-preview" id="snipPreview" aria-live="polite"></div>
          <p class="snip-status" role="status" id="snipStatus"></p>
          <div class="row"><button class="btn primary" type="submit">${TH("Save")}</button>
            <button class="btn" type="button" id="snipDelete">${TH("Delete")}</button></div>
        </form>
        <p class="muted" id="snipUsage"></p>
        <details><summary>Usage on this device</summary>
          <p class="muted">Lifetime totals for current snippets, including expansions prepared but canceled before insertion.</p>
          <table style="width:100%;text-align:left"><thead><tr><th>Group</th><th>Prepared</th><th>Est. characters saved</th></tr></thead>
          <tbody id="localTotals"></tbody></table>
        </details>
        <details><summary>Recent versions</summary>
          <p class="muted">The latest 40 edits and deletions stay on this device. Select a version to review, then save to restore it.</p>
          <select id="snipHistory" aria-label="Version to review"></select>
        </details>
        <details><summary>${TH("Placeholders")}</summary><p class="muted">Use {multiline:Notes} for a longer response. {pickdate:Due} starts at today and inserts YYYY-MM-DD. Wrap text in {optional:Extra} and {end} for a checkbox. Use {optional:Extra=yes} to check it by default. Each form supports up to 12 distinct fields.</p><p class="muted">${TH("{date} or {date:YYYY-MM-DD}, {date+3d} for three days from now (d, w, m, y). {time} or {time:HH:mm}. {clipboard} for what you copied. {cursor} for where the caret ends up. {field:Name} or {field:Name=default} asks before typing, and {choice:When=today|tomorrow} gives a pick list. An AI snippet rewrites the text you copied with the local model: copy, then type its trigger.")}</p></details>
      </section>
    </div>
  </div>`;
  const view = main.querySelector("#snippetsView");
  const $s = selector => view.querySelector(selector);
  let revoked = false;
  const alive = () => !revoked && view.isConnected && navRevision === revision;
  const form = $s("#snipForm"), list = $s("#snipList"), status = $s("#snipStatus");
  const trigger = $s("#snipTrigger"), name = $s("#snipName"), kind = $s("#snipKind"), body = $s("#snipBody");
  const on = $s("#snipOn"), search = $s("#snipSearch"), enabled = $s("#snipEnabled"), preview = $s("#snipPreview");
  search.value = initialQuery;
  let previewVersion=0;
  let items = [], current = null, previewTimer = 0, usage = {}, logo = "", versions = [];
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
  history.onchange = () => {
    const old = versions[history.selectedIndex-1];
    if (!old) return;
    const live = items.find(item => item.id === old.id);
    edit({...old, id:live?.id});
    say("Review this version. Save to restore.");
  };

  for (const [token, label] of snippetTokens) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "btn";
    button.textContent = label;
    button.title = token;
    button.addEventListener("click", () => {
      const start = body.selectionStart ?? body.value.length, end = body.selectionEnd ?? start;
      body.setRangeText(token, start, end, "end");
      body.focus();
      schedulePreview();
    });
    $s(".snip-tokens").append(button);
  }

  function say(text) { status.textContent = text || ""; }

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
  trigger.addEventListener("input", showRules);
  scope.onchange = () => renderList();
  function renderList() {
    const q = search.value.trim().toLowerCase();
    const shown = items.filter(s => (!scope.value || s.group?.name === scope.value) &&
      (!q || `${s.group?.name||""} ${s.group?.prefix||""}${s.trigger} ${s.name} ${s.body}`.toLowerCase().includes(q)));
    list.replaceChildren(...shown.map(s => {
      const li = document.createElement("li"), button = document.createElement("button");
      button.type = "button";
      button.setAttribute("aria-current", String(current?.id === s.id));
      button.className = s.enabled && s.group?.enabled !== false ? "" : "off";
      const label = document.createElement("span"), code = document.createElement("code");
      label.textContent = s.name;
      code.textContent = (s.group?.prefix || "") + s.trigger + (s.group?.delimiters ? "…" : "");
      if (s.group) button.title = s.group.name;
      button.append(label, code);
      button.addEventListener("click", () => edit(s));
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

  function edit(snippet) {
    current = snippet;
    trigger.value = snippet?.trigger || "";
    name.value = snippet?.name || "";
    const rule = snippet ? snippet.group : groupFor(scope.value);
    groupName.value = rule?.name || "";
    applyGroup(rule);
    $s("#snipRules").open = !!rule;
    kind.value = snippet?.kind || "text";
    body.value = snippet?.body || "";
    history.selectedIndex = 0;
    rich.checked = !!snippet?.formatted;
    image.value = "";
    logo = snippet?.logo || "";
    const [count, keys] = usage[snippet?.id] || [0,0];
    $s("#snipUsage").textContent = count+" expansions prepared · "+keys+" characters saved (estimated)";
    on.checked = snippet ? snippet.enabled : true;
    $s("#snipDelete").hidden = !snippet;
    syncKind();
    renderList();
    say("");
    schedulePreview();
  }

  function syncKind() {
    updateFormat();
    $s("#snipBodyLabel").textContent = kind.value === "ai" ? T("Instruction for the local model") : T("Text to type");
  }

  function schedulePreview() {
    const version=++previewVersion;
    clearTimeout(previewTimer);
    previewTimer = setTimeout(async () => {
      if (!body.value.trim()) { preview.textContent = ""; return; }
      try {
        const reply = await snippetApi("/api/snippets/preview", {body:body.value});
        if (!alive() || version!==previewVersion) return;
        const asks = reply.fields.length ? T("Asks for: {names}", {names: reply.fields.map(f => f.name).join(", ")}) + "\n\n" : "";
        preview.textContent = kind.value === "ai"
          ? T("The local model gets this instruction with the text you copied:") + "\n" + reply.text
          : asks + reply.text + (reply.cursor_back ? "\n\n" + T("The caret ends {count} characters before the end.", {count: reply.cursor_back}) : "");
        if (reply.steps) preview.textContent = asks + reply.steps.map(step =>
          step.text + (step.action === "finish" ? "" : " [" + step.action + " " + (step.arg ?? "") + "] ")).join("");
        preview.classList.remove("error");
      } catch (error) {
        if (alive() && version===previewVersion) preview.textContent = error.message;
      }
    }, 180);
  }

  async function load() {
    try {
      const reply = await snippetApi("/api/snippets");
      if (!alive()) return;
      items = reply.snippets;
      const groups = [...new Set(items.map(s=>s.group?.name).filter(Boolean))].sort();
      const selected = scope.value;
      scope.replaceChildren(new Option("All groups", ""), ...groups.map(n=>new Option(n,n)));
      scope.value = groups.includes(selected) ? selected : "";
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
      enabled.checked = reply.enabled;
      if (reply.toolbox_on === false) say(T("Snippets is switched off in Settings › Toolbox."));
      edit(current && items.find(s => s.id === current.id) || items[0] || null);
    } catch (error) {
      if (alive()) say(error.message);
    }
  }

  form.addEventListener("submit", async event => {
    event.preventDefault();
    say(T("Saving…"));
    try {
      const snippet = {trigger:trigger.value.trim(), name:name.value.trim(), kind:kind.value, body:body.value, enabled:on.checked};
      if (rich.checked && !rich.disabled) { snippet.formatted=true; if (logo) snippet.logo=logo; }
      snippet.group = readGroup();
      if (current?.id) snippet.id = current.id;
      const reply = await snippetApi("/api/snippets/save", {snippet});
      if (!alive()) return;
      current = reply.snippet;
      await load();
      say(reply.snippet.group ? "Saved in " + reply.snippet.group.name + "." : T("Saved. Type {trigger} in any app.", {trigger: reply.snippet.trigger}));
    } catch (error) {
      if (alive()) say(error.message);
    }
  });
  $s("#snipDelete").addEventListener("click", async () => {
    if (!current?.id) return;
    try {
      await snippetApi("/api/snippets/delete", {id:current.id});
      current = null;
      await load();
      say(T("Deleted."));
    } catch (error) {
      say(error.message);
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
    clearTimeout(previewTimer);
    items = []; current = null; versions = []; logo = ""; usage = {};
    const open = document.createElement("button");
    open.type="button"; open.className="btn"; open.textContent=T("Open Snippets");
    open.onclick=()=>showSnippets();
    view.replaceChildren(open);
  }
  window.addEventListener("capy-window-context-revoked",revokeSnippets,{once:true});
  const cleanup = new MutationObserver(()=>{
    if (view.isConnected) return;
    clearTimeout(previewTimer);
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
    if (!pending) return;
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
  $s("#snipNew").addEventListener("click", () => { edit(null); trigger.focus(); });
  enabled.addEventListener("change", async () => {
    try {
      const reply = await snippetApi("/api/snippets/enabled", {enabled:enabled.checked});
      enabled.checked = reply.enabled;
      if (reply.toolbox_on === false) say(T("Snippets is switched off in Settings › Toolbox."));
    } catch (error) {
      enabled.checked = !enabled.checked;
      say(error.message);
    }
  });
  search.addEventListener("input", renderList);
  body.addEventListener("input", schedulePreview);
  kind.addEventListener("change", () => { syncKind(); schedulePreview(); });
  if (document.documentElement.dataset.platform === "mac" || /Mac/.test(navigator.platform)) {
    const note = $s("#snipPermission");
    note.hidden = false;
    note.textContent = T("On a Mac, snippets need Input Monitoring and Accessibility for Capy Space (System Settings › Privacy & Security).");
  }
  await load();
}
