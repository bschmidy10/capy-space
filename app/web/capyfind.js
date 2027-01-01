"use strict";

async function showCapyFind(initialQuery = "") {
  setNav("files");
  const folderExample = window.capyRuntimePlatform === "macos" ? "/Users/you/Documents/Projects" : "C:\\Projects";
  main.innerHTML = String.raw`<div class="hub capytools" id="capyFindView">
    <style>
      #capyFindView #findSearch {display:flex;gap:8px;align-items:center;flex-wrap:wrap}
      #findSearch > select {flex:0 1 auto;width:auto;min-width:0}
      #findQuery {flex:1 1 18rem;min-width:0;cursor:text}
      #findRoots {width:100%;cursor:text}
      #findPicker {margin-top:12px;padding:12px;border:1px solid var(--space-rim);border-radius:10px}
      #findFolders {width:100%;margin-bottom:8px}
      #findAsk [type="text"] {box-sizing:border-box;width:100%;min-width:0;margin:6px 0}
      #findAsk fieldset {min-width:0;margin:8px 0;padding:6px;border:1px solid var(--space-rim)}
      #findChoices {max-height:10rem;overflow:auto}
      #findChoices label {display:block;padding:3px;overflow-wrap:anywhere}
      #findAnswer {white-space:pre-wrap;overflow-wrap:anywhere}
      #capyFindView :is(select,.mitem):focus-visible {outline:2px solid var(--accent);outline-offset:2px}
      #findMenu {width:min(19rem,92vw)}
      #findMenu details {padding:4px 8px}
      #findMenu select {width:100%;margin:8px 0}
      #findMenu p {margin:4px 0 0;color:var(--muted)}
      .find-note {display:flex;flex-wrap:wrap;align-items:center;gap:4px 12px;margin:10px 2px;min-height:20px}
      .find-note p {margin:0;color:var(--muted);font-size:12.5px}
      #capyFindView :is(#findError,#findAskStatus,#findAnswer):empty {display:none}
      #findResults {display:flex;flex-direction:column;gap:0;margin:4px 0}
      #findResults .mitem {display:grid;grid-template-columns:40px minmax(0,1fr) auto;align-items:center;gap:12px;cursor:default;
        padding:7px 10px;border:0;border-radius:10px;background:transparent;box-shadow:none;position:relative}
      #findResults .mitem:is(:hover,:focus-within) {background:color-mix(in srgb,var(--text) 6%,var(--panel))}
      .find-type {display:grid;place-items:center;width:40px;height:38px;border-radius:7px;background:var(--panel2);color:var(--text2);
        border:1px solid var(--hairline,var(--line));font-size:12px;font-weight:650;letter-spacing:-.02em;overflow:hidden;white-space:nowrap}
      .find-type .ico {width:18px;height:18px}
      .find-name {min-width:0;display:grid;gap:1px}
      .find-name > * {overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
      .find-name strong {font-weight:570;font-size:14px}
      .find-name span, .find-date {color:var(--muted);font-size:12.5px}
      .find-actions {position:absolute;inset-inline-end:10px;inset-block:0;display:flex;align-items:center;gap:4px;padding-inline-start:10px;
        background:inherit;opacity:0}
      .find-actions .btn.ib {display:grid;place-items:center;min-width:32px;padding:0}
      .find-actions .ico {width:16px;height:16px;margin:0}
      .mitem:is(:hover,:focus-within) .find-actions {opacity:1}
      @media (hover:none) {
        .find-actions {position:static;opacity:1;grid-column:2/-1;padding:0}
      }
    </style>
    <h1>${TH("Files")}</h1>
    <form id="findSearch" role="search">
      <input id="findQuery" type="search" class="hkrec glass-inset" aria-label="${TH("Search files and folders")}"
        placeholder="${TH("Search your files")}">
      <select id="findMode" class="hkrec glass-inset" aria-label="${TH("Search mode")}">
        <option value="name">${TH("By name")}</option><option value="path">${TH("By full path")}</option>
        <option value="semantic">${TH("By meaning")}</option></select>
      <select id="findSort" class="hkrec glass-inset" aria-label="${TH("Sort files")}">
        <option value="mtime:desc">${TH("Newest first")}</option><option value="mtime:asc">${TH("Oldest first")}</option>
        <option value="name:asc">${TH("Name, A to Z")}</option><option value="name:desc">${TH("Name, Z to A")}</option>
        <option value="size:desc">${TH("Largest first")}</option><option value="size:asc">${TH("Smallest first")}</option>
        <option value="extension:asc">${TH("File type")}</option><option value="path:asc">${TH("Folder")}</option></select>
      <button type="button" class="btn ib" popovertarget="findMenu" aria-label="${TH("More Files options")}" title="${TH("Refresh and saved filters")}">${icon("more")}</button>
      <div class="answer-options" id="findMenu" popover="auto" role="group" aria-label="${TH("Files options")}">
        <button type="button" id="findRefresh" disabled>${icon("timeline")}${TH("Refresh index")}</button>
        <details id="findSavedFilters"><summary>${TH("Saved filters")}</summary>
          <select data-saved-options class="hkrec" aria-label="${TH("Saved Files filters")}"></select>
          <button type="button" data-filter-save>${TH("Save filter")}</button><button type="button" data-filter-remove>${TH("Remove saved filter")}</button>
          <p data-filter-status role="status"></p></details>
      </div>
    </form>
    <div class="find-note"><p id="findStatus" role="status"></p><p id="findMessage" role="status"></p>
      <button id="findRetry" class="btn sm" hidden>${TH("Try again")}</button></div>
    <p id="findError" role="alert"></p>
    <button id="findContentIndex" type="button" class="btn" hidden>Ask about your files</button>
    <details id="findAsk" class="mtrans glass-surface" hidden>
      <summary>Ask about these files</summary>
      <form id="findAskForm">
        <fieldset><legend id="findSelection"></legend><div id="findChoices"></div></fieldset>
        <label for="findQuestion">Question about selected files</label>
        <input id="findQuestion" type="text" maxlength="1800" class="hkrec glass-inset" autocomplete="off" required>
        <button id="findAskSubmit" class="btn go" type="submit" disabled>Ask</button>
        <button id="findCompare" class="btn" type="button" disabled>Compare two files</button>
      </form>
      <p id="findAskStatus" role="status"></p><div id="findAnswer"></div>
    </details>
    <div id="findResults" class="rows mlist" aria-label="Search results"></div>
    <button id="findMore" class="btn" hidden>More results</button>
    <details class="mtrans glass-surface" id="findScope"><summary>${TH("Folders to search")}</summary>
      <p>Enter one absolute local path per line, or browse to add a folder. Apply starts indexing.
        Applying an empty list clears the index.</p>
      <textarea class="hkrec glass-inset" id="findRoots" rows="4" aria-label="Local roots, one per line"
        placeholder="${folderExample}" disabled></textarea>
      <div class="row">
        <button class="btn" id="findBrowse" disabled>Browse folders</button>
        <label><input type="checkbox" id="findLive" disabled> Keep index updated</label>
        <button class="btn go" id="findApply" disabled>Apply</button>
      </div>
      <div class="glass-inset" id="findPicker" hidden>
        <p id="findLocation"></p>
        <select id="findFolders" class="hkrec glass-inset" size="6" aria-label="Available folders"></select>
        <div class="row"><button id="findInto" class="btn">Browse selected</button>
          <button id="findUp" class="btn">Up</button>
          <button id="findAdd" class="btn">Add current folder</button>
          <button id="findClose" class="btn">Close browser</button></div>
      </div>
    </details>
    <details class="mtrans glass-surface"><summary>${TH("Search tips and index details")}</summary>
      <p id="findCoverage"></p>
      <p>Spaces require all terms. Use double quotes for phrases, <code>|</code> for alternatives
        and <code>!</code> to exclude. Alternatives bind first. A backslash searches the path.
        Wildcards match the whole name, as in <code>receipt-??.pdf</code> or <code>*invoice*</code>.
        In a full path, use a separate <code>**</code> component to span folders.</p>
      <ul><li><code>file: ext:pdf;docx !draft</code> finds PDF and Word files whose names omit “draft”.</li>
        <li><code>folder: "project notes"</code> matches folders by name.</li>
        <li><code>path:\archive\ size:&gt;1mb</code> filters by location and file size.</li>
        <li><code>dm:2026-01-01..2026-01-31</code> filters by local modification date.
          Dates also accept today and yesterday. Size and date filters accept comparisons.</li></ul>
      <p>Search by meaning runs when you press ${window.capyRuntimePlatform === "macos" ? "Return" : "Enter"}. It uses Capy’s configured local file
        index and shows ranked files inside the applied roots. Its coverage depends on that index.</p>
      <p>Filename search scans file and folder metadata. It skips linked, hidden, system, offline and excluded folders
        and files, including AppData and the installation data folder. Scan counts include selected roots.
        On Windows and macOS, live updates monitor changes in the selected folders. A notification overflow
        triggers a root rescan. Where notifications are unavailable, Find rescans the affected roots
        at intervals of at least one minute. Reopening Files after restart or unlock resumes enabled live updates.</p>
    </details>
  </div>`;
  const view = main.querySelector("#capyFindView");
  const el = (id) => view.querySelector("#find" + id);
  const request = (action, body = {}) => capyToolRequest("find", action, body);
  const query = el("Query"), mode = el("Mode"), roots = el("Roots"), live = el("Live");
  const results = el("Results"), more = el("More");
  const files = new Map(), selected = new Set(), ask = el("Ask"), question = el("Question");
  const maxFiles = 4;
  const revision = navRevision;
  let asking = null, covered = false;
  const canHandoff = () => view.isConnected && revision === navRevision && !document.hidden && !covered;
  let serial = 0, pickerSerial = 0, timer, statusTimer, lastScan, next = null, currentFolder, parentFolder;
  let loadingScope = true, mutating = false, statusSerial = 0, appliedRoots = [];
  const sort = () => { const [by, order] = el("Sort").value.split(":"); return {sort:by, order}; };
  query.value = String(initialQuery ?? "");
  query.focus();
  el("ContentIndex").onclick = () => openCapyUtility("askfiles", query.value);

  function resetAnswer() {
    asking?.abort();
    asking = null;
    el("AskStatus").textContent = el("Answer").textContent = "";
  }
  function askControls() {
    el("AskSubmit").disabled = !!asking || !selected.size || !question.value.trim();
    el("Compare").disabled = !!asking || selected.size !== 2;
    el("Selection").textContent = `Files to include (${selected.size} selected, up to ${maxFiles})`;
    for (const input of el("Choices").querySelectorAll("input")) {
      input.disabled = !input.checked && selected.size >= maxFiles;
    }
  }
  function renderChoices() {
    ask.hidden = !files.size;
    if (!files.size) return;
    const group = el("Choices");
    group.replaceChildren();
    const names = new Set(), duplicates = new Set();
    for (const file of files.values()) {
      if (names.has(file.label)) duplicates.add(file.label);
      names.add(file.label);
    }
    for (const file of files.values()) {
      const label = document.createElement("label"), input = document.createElement("input");
      input.type = "checkbox";
      input.checked = selected.has(file.id);
      label.title = file.path;
      label.append(input, " " + (duplicates.has(file.label) ? file.path : file.label));
      input.onchange = () => {
        if (input.checked) selected.add(file.id); else selected.delete(file.id);
        resetAnswer();
        askControls();
      };
      group.append(label);
    }
    askControls();
  }
  function discardQuestion() {
    resetAnswer();
    question.value = "";
    ask.open = false;
    selected.clear();
    for (const input of el("Choices").querySelectorAll("input")) input.checked = false;
    askControls();
  }
  const visit = new AbortController(), listener = {signal: visit.signal};
  const bridge = window.chrome?.webview;
  const macQuickLook = bridge?.platform === "macos";
  function overlayVisibility(event) {
    if (event.data?.type === "show") covered = false;
    if (event.data?.type === "hide") { covered = true; discardQuestion(); }
    if (event.data?.type === "quick-look-error" && canHandoff()) failure(new Error("Quick Look couldn’t open this file."));
  }
  bridge?.addEventListener("message", overlayVisibility);
  document.addEventListener("visibilitychange", () => { if (document.hidden) discardQuestion(); }, listener);
  window.addEventListener("pagehide", discardQuestion, listener);
  const navigation = new MutationObserver(() => {
    if (view.isConnected) return;
    asking?.abort();
    visit.abort();
    bridge?.removeEventListener?.("message", overlayVisibility);
    navigation.disconnect();
  });
  navigation.observe(main, {childList:true});
  question.oninput = () => { resetAnswer(); askControls(); };
  async function fileQuestion(event, compare = false) {
    event.preventDefault();
    const text = compare ? "Show the textual differences between these documents." : question.value.trim();
    const scope = [...selected].map(id => files.get(id));
    if (compare && scope.length !== 2) return;
    if (!canHandoff() || asking || !text || !scope.length || scope.length > maxFiles || scope.some(file => !file)) return;
    const controller = asking = new AbortController();
    const current = () => asking === controller && canHandoff();
    askControls();
    el("Answer").textContent = "";
    el("AskStatus").textContent = compare ? "Comparing selected documents…" : "Reading selected files…";
    try {
      const attachments = scope.map(file => ({kind:"file", id:file.id}));
      const payload = attachments.length === 1 ? {question:text, attachment:attachments[0]} : {question:text, attachments};
      const options = {credentials:"same-origin", mode:"same-origin", redirect:"error", cache:"no-store", signal:controller.signal};
      const response = await _fetch(compare ? "/api/attachments/compare" : "/api/attachments/ask", {...options, method:"POST",
        headers:{"Content-Type":"application/json", "X-MyRecall":"1"}, body:JSON.stringify(payload)});
      if (!current()) return;
      if (response.status === 423) return utilityLockScreen("files");
      const reply = await response.json();
      if (!current()) return;
      if (!response.ok || typeof reply.answer !== "string" || !reply.answer.trim()) {
        throw new Error(reply.error || "Couldn’t answer from these files.");
      }
      const lock = await _fetch("/api/lock/status", options);
      const unlocked = lock.ok && (await lock.json()).locked === false;
      if (!current()) return;
      if (!unlocked) return utilityLockScreen("files");
      el("Answer").textContent = reply.answer;
      el("AskStatus").textContent = (compare ? "Compared " : "Asked about ") + scope.map(file => file.label).join(", ") + "." +
        (reply.excerpt ? " Comparison covers the available excerpts." : "") + (reply.truncated ? " Some differences were omitted." : "");
    } catch (error) {
      if (current()) el("AskStatus").textContent = error.message || "Couldn’t answer from these files.";
    } finally {
      if (current()) { asking = null; askControls(); }
    }
  }
  el("AskForm").onsubmit = event => fileQuestion(event);
  el("Compare").onclick = event => fileQuestion(event, true);
  mountWorkspaceFilters(el("SavedFilters"), "files", () => ({query:query.value, mode:mode.value, ...sort()}), filter => {
    query.value = filter.query; mode.value = filter.mode; 
    const choices = [...el("Sort").options].map(o => o.value);  // an older filter can hold an order the menu no longer lists
    el("Sort").value = [filter.sort + ":" + filter.order, filter.sort + ":asc"].find(v => choices.includes(v)) || "name:asc";
    el("Menu").hidePopover();
    search();
  });
  function clearResults() {
    resetAnswer();
    files.clear(); selected.clear();
    ask.open = false; ask.hidden = true;
    question.value = "";
    el("Choices").replaceChildren();
    next = null;
    more.hidden = true;
    results.replaceChildren();
    el("Message").textContent = "";
  }
  function failure(error) {
    if (!view.isConnected) return;
    el("Error").textContent = error?.message || "Find could not complete the request.";
  }
  function formatSize(bytes) {
    if (bytes === null) return T("Folder");
    if (bytes < 1000) return bytes + " B";
    const unit = Math.min(4, Math.floor(Math.log(bytes) / Math.log(1000)));
    return (bytes / 1000 ** unit).toLocaleString(undefined, {maximumFractionDigits: unit > 1 ? 1 : 0})
      + " " + ["B", "KB", "MB", "GB", "TB"][unit];
  }
  function fileDate(ts) {
    const day = new Date(ts * 1000), now = new Date(Date.now());
    const days = Math.round((new Date(now.toDateString()) - new Date(day.toDateString())) / 864e5);
    if (days === 0) return fmtTime(ts);
    if (days === 1) return T("Yesterday");
    if (days > 1 && days < 7) return day.toLocaleDateString([], {weekday:"long"});
    return day.toLocaleDateString([], {month:"short", day:"numeric", ...(day.getFullYear() === now.getFullYear() ? {} : {year:"numeric"})});
  }
  // The folder a file is in, with the home folder as ~ the way Finder and Terminal write it.
  const folderOf = path => String(path || "").replace(/[\\/][^\\/]*$/, "").replace(/^\/Users\/[^/]+(?=\/|$)/, "~") || "/";
  const typeOf = row => {
    const ext = row.kind === "folder" ? "" : /\.([a-z0-9]{1,4})$/i.exec(row.name || "")?.[1];
    return ext ? esc(ext.toUpperCase()) : icon(row.kind === "folder" ? "projects" : "files");
  };
  async function search(append = false) {
    clearTimeout(timer);
    const id = ++serial;
    if (!append) clearResults();
    el("Error").textContent = "";
    const pagingFromButton = append && document.activeElement === more;
    more.disabled = true;
    const firstNew = results.children.length;
    try {
      const page = await request("search", {query: query.value, mode: mode.value, limit: 50,
        ...sort(), offset: append ? next : 0});
      if (!view.isConnected || serial !== id) return;
      const html = page.results.map(r => {
        const label = String(r.name || "").split(/[\\/]/).pop();
        const attachable = r.kind === "file" && typeof r.id === "string" && /^[1-9][0-9]{0,18}\.[0-9a-f]{64}$/.test(r.id) && label;
        if (attachable && !files.has(r.id)) {
          files.set(r.id, {id:r.id, label, path:r.path});
          if (!append && canHandoff() && selected.size < maxFiles) selected.add(r.id);
        }
        const quickLook = macQuickLook && attachable && /\.(pdf|docx?|pptx?|xlsx?|txt|md|csv|tsv|json|log|png|jpe?g|webp|bmp|gif|tiff?|heic)$/i.test(label);
        const reveal = macQuickLook ? T("Show in Finder") : T("Reveal in Explorer");
        return `<div class="mitem" tabindex="0"${quickLook ? ' aria-keyshortcuts="Space"' : ""}>
        <span class="find-type" aria-hidden="true">${typeOf(r)}</span>
        <div class="find-name"><strong title="${esc(r.name)}">${esc(label || r.name)}</strong>
          <span title="${esc(r.path)}">${esc(folderOf(r.path))} · ${esc(formatSize(r.size))}</span></div>
        <time class="find-date" title="${esc(new Date(r.mtime * 1000).toLocaleString())}">${esc(fileDate(r.mtime))}</time>
        <div class="find-actions">${quickLook ? `<button class="btn sm" type="button" data-quick-look>${TH("Quick Look")}</button>` : ""}
        ${attachable ? `<button class="btn sm" type="button" data-use-file>${TH("Use in Capy")}</button>` : ""}
        <button class="btn sm ib" type="button" data-find-reveal="${esc(r.path)}" aria-label="${esc(reveal)}" title="${esc(reveal)}">${icon("projects")}</button>
        <button class="btn sm ib" type="button" data-copy="${esc(r.path)}" aria-label="${TH("Copy path")}" title="${TH("Copy path")}">${icon("copy")}</button></div></div>`;
      }).join("");
      results.insertAdjacentHTML("beforeend", html);
      for (let i = firstNew; i < results.children.length; i++) {
        const row = results.children[i];
        const button = row.querySelector("[data-use-file]");
        if (!button) continue;
        const file = files.get(page.results[i - firstNew].id);
        const preview = row.querySelector("[data-quick-look]");
        if (preview) {
          preview.onclick = () => {
            if (canHandoff()) bridge.postMessage("quick-look:" + file.id);
          };
          row.onkeydown = event => {
            if (event.target !== row || event.key !== " " || event.repeat) return;
            event.preventDefault();
            preview.click();
          };
        }
        button.onclick = async () => {
          if (!canHandoff() || !button.isConnected || button.disabled) return;
          button.disabled = true;
          try {
            if (typeof window.useInCapy !== "function") throw new Error("Capy’s composer is unavailable.");
            const accepted = await window.useInCapy({kind:"file", id:file.id, label:file.label});
            if (accepted === false) throw new Error("Couldn’t attach this file. Search again and retry.");
          } catch (error) {
            if (button.isConnected) failure(error);
          } finally { button.disabled = false; }
        };
      }
      renderChoices();
      if (pagingFromButton && (document.activeElement === more || document.activeElement === document.body)) {
        results.children[firstNew]?.focus();
      }
      next = page.next_offset;
      more.hidden = next == null;
      const n = results.children.length;
      if (!n && !appliedRoots.length) results.replaceChildren(emptyState({scene:"files", title:T("Pick folders to search"),
        text:T("Choose the folders Capy indexes, then find any file by its name or by what’s inside it."),
        action:T("Choose folders"), run:() => {
          const scope = el("Scope");
          scope.open = true;
          scope.scrollIntoView({block:"nearest"});
          (el("Browse").disabled ? el("Roots") : el("Browse")).focus();
        }}));
      el("Message").textContent = [page.notice, n && next != null ? T("Showing the first {count}.", {count:n.toLocaleString()})
        : !n && appliedRoots.length ? T("No matching files.") : ""].filter(Boolean).join(" ");
      if (mode.value === "semantic" && page.notice && typeof filesIndexOffer === "function") {
        const offer = await filesIndexOffer();
        if (offer && view.isConnected && serial === id) {
          el("Message").textContent = offer.title + " " + T("Showing matches by name.") + " ";
          el("Message").append(Object.assign(document.createElement("button"), {type:"button", className:"btn sm", textContent:offer.action}));
          el("Message").lastElementChild.dataset.filesIndex = offer.kind;
        }
      }
    } catch (error) {
      if (serial === id) failure(error);
    } finally {
      if (serial === id) {
        more.disabled = false;
        if (pagingFromButton && !more.hidden && document.activeElement === document.body) more.focus();
      }
    }
  }
  function editSearch() {
    clearTimeout(timer);
    ++serial;
    clearResults();
    el("Error").textContent = "";
    const semantic = mode.value === "semantic";
    el("Sort").disabled = semantic;
    if (semantic) el("Message").textContent = macQuickLook ? T("Press Return to search by meaning.") : T("Press Enter to search by meaning.");
    else timer = setTimeout(() => { if (view.isConnected) search(); }, 180);
  }
  query.oninput = editSearch;
  mode.onchange = editSearch;
  el("Sort").onchange = () => search();
  el("Search").onsubmit = (e) => { e.preventDefault(); search(); };
  more.onclick = () => search(true);
  results.onclick = async (e) => {
    const reveal = e.target.closest("button[data-find-reveal]");
    if (reveal) {
      reveal.disabled = true;
      try {
        await request("reveal", {path: reveal.dataset.findReveal});
        el("Message").textContent = macQuickLook ? "Selected in Finder." : "Selected in Explorer.";
      } catch (error) {
        el("Error").textContent = error.message || "Unable to select this item.";
      } finally {
        reveal.disabled = false;
      }
      return;
    }
    const button = e.target.closest("button[data-copy]");
    if (!button) return;
    try {
      await navigator.clipboard.writeText(button.dataset.copy);
      el("Message").textContent = "Path copied.";
    } catch {
      el("Error").textContent = "Clipboard unavailable. Select the displayed path to copy it.";
    }
  };
  view.onkeydown = (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      e.preventDefault(); query.focus(); query.select();
    }
    const row = e.target.closest(".mitem");
    if (e.key === "ArrowDown" && (row || e.target === query)) {
      const target = row ? row.nextElementSibling : results.firstElementChild;
      if (target) { e.preventDefault(); target.focus(); }
    }
    if (row && e.key === "ArrowUp") {
      e.preventDefault(); (row.previousElementSibling || query).focus();
    }
  };
  function renderStatus(s, populate) {
    appliedRoots = s.roots;
    el("ContentIndex").hidden = appliedRoots.length !== 0;
    // One short line by the search box. The details are under Search tips and index details.
    const files = Tn(s.count, "{count} file", "{count} files", {count:s.count.toLocaleString()});
    const state = {scanning: T("Scanning, {count} seen so far", {count:s.scanned.toLocaleString()}), waiting: T("Up to date"),
      locked: T("Scan stopped when Capy locked"), error: T("Scan interrupted"),
      idle: s.live ? T("Updates paused") : s.roots.length ? T("Updates when you refresh") : ""}[s.phase];
    el("Status").textContent = (!s.roots.length ? [T("No folders chosen yet")]
      : [s.roots.length === 1 ? T("{files} in 1 folder", {files}) : T("{files} in {count} folders", {files, count:s.roots.length}), state])
      .filter(Boolean).join(" · ");
    const monitor = s.phase !== "waiting" ? "" : {windows:T("Watching for file changes."), macos:T("Watching for file changes."),
      mixed:T("Watching for changes, and rescanning some folders on a timer."), timer:T("Rescanning on a timer.")}[s.monitor] || "";
    el("Coverage").textContent = [s.last_scan ? T("Last scanned {time}. {skipped} items excluded and {missing} unavailable.",
      {time:new Date(s.last_scan * 1000).toLocaleString(), skipped:(s.skipped || 0).toLocaleString(), missing:(s.inaccessible || 0).toLocaleString()}) : "", monitor]
      .filter(Boolean).join(" ");
    if (populate) {
      roots.value = s.roots.join("\n");
      live.checked = s.live;
      if (!s.roots.length) el("Scope").open = true;
    }
    el("Refresh").disabled = mutating || !s.roots.length || s.phase === "scanning";
    el("Browse").disabled = roots.disabled = live.disabled = el("Apply").disabled = mutating;
    clearTimeout(statusTimer);
    if (s.phase === "scanning" || s.phase === "waiting") {
      statusTimer = setTimeout(() => { if (view.isConnected) readStatus(); }, s.phase === "scanning" ? 700 : 1800);
    }
  }
  async function readStatus(initial = false) {
    const id = ++statusSerial;
    try {
      const s = await request(initial ? "resume" : "status");
      if (!view.isConnected || id !== statusSerial) return;
      el("Retry").hidden = true;
      renderStatus(s, initial);
      const changed = lastScan !== s.last_scan;
      lastScan = s.last_scan;
      if (mode.value !== "semantic" && (initial || (changed && !ask.open))) await search();
    } catch (error) {
      if (id === statusSerial && view.isConnected) {
        el("Status").textContent = T("The file list couldn’t be checked.");
        el("Retry").hidden = false;
        failure(error);
      }
    } finally {
      if (initial) loadingScope = false;
    }
  }
  el("Retry").onclick = async () => {
    if (loadingScope || mutating) return;
    const initial = roots.disabled;
    el("Retry").disabled = true;
    el("Error").textContent = "";
    await readStatus(initial);
    el("Retry").disabled = false;
    if (view.isConnected) (el("Retry").hidden ? query : el("Retry")).focus();
  };
  async function update(action) {
    if (mutating || loadingScope) return;
    mutating = true;
    ++statusSerial; ++serial; ++pickerSerial;
    el("Picker").hidden = true;
    if (action === "apply") clearResults();
    clearTimeout(statusTimer); clearTimeout(timer);
    el("Browse").disabled = roots.disabled = live.disabled = el("Apply").disabled = el("Refresh").disabled = true;
    el("Error").textContent = "";
    try {
      const body = action === "apply" ? {roots: roots.value.split(/\r?\n/).map(s => s.trim()).filter(Boolean),
        live: live.checked} : {};
      const s = await request(action, body);
      if (!view.isConnected) return;
      mutating = false;
      renderStatus(s, action === "apply");
      lastScan = s.last_scan;
      clearResults();
      if (mode.value !== "semantic") await search();
    } catch (error) {
      failure(error);
      mutating = false;
      if (view.isConnected) await readStatus();
    }
  }
  el("Apply").onclick = () => update("apply");
  el("Refresh").onclick = () => { el("Menu").hidePopover(); update("refresh"); };

  async function browse(path) {
    const id = ++pickerSerial;
    try {
      el("Error").textContent = "";
      const b = await request("browse", {path});
      if (!view.isConnected || id !== pickerSerial) return;
      currentFolder = b.path; parentFolder = b.parent;
      el("Picker").hidden = false;
      el("Location").textContent = (b.path || "Local drives") + (b.truncated ? " · First 250 folders. You can also enter a path above." : "");
      el("Folders").innerHTML = b.folders.map(p => `<option value="${esc(p)}">${esc(p)}</option>`).join("");
      el("Folders").selectedIndex = b.folders.length ? 0 : -1;
      el("Into").disabled = !b.folders.length;
      el("Up").disabled = el("Add").disabled = !b.path;
      el("Folders").focus();
    } catch (error) {
      if (id === pickerSerial) failure(error);
    }
  }
  el("Browse").onclick = () => browse("");
  el("Close").onclick = () => { ++pickerSerial; el("Picker").hidden = true; el("Browse").focus(); };
  el("Into").onclick = el("Folders").ondblclick = () => { if (el("Folders").value) browse(el("Folders").value); };
  el("Up").onclick = () => browse(parentFolder);
  el("Add").onclick = () => {
    ++pickerSerial;
    const choices = roots.value.split(/\r?\n/).filter(Boolean);
    if (!choices.includes(currentFolder)) choices.push(currentFolder);
    roots.value = choices.join("\n");
    el("Picker").hidden = true;
    el("Apply").focus();
  };
  await readStatus(true);
}
