"use strict";

async function showCapyFind(initialQuery = "") {
  setNav("files");
  const folderExample = window.capyRuntimePlatform === "macos" ? "/Users/you/Documents/Projects" : "C:\\Projects";
  main.innerHTML = String.raw`<div class="hub capytools" id="capyFindView">
    <style>
      #capyFindView #findSearch {margin-bottom:10px}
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
    </style>
    <h1>Files</h1>
    <section class="mrec glass-surface" aria-label="File search">
    <form id="findSearch" class="row">
      <input id="findQuery" type="search" class="hkrec glass-inset" aria-label="Search files and folders"
        placeholder="Search filenames or enter a filter">
      <select id="findMode" class="hkrec glass-inset" aria-label="Search mode">
        <option value="name">Filename</option><option value="path">Full path</option>
        <option value="semantic">By meaning</option></select>
      <button class="btn go">Search</button>
    </form>
    <div class="row">
      <label>Sort by <select id="findSort" class="hkrec glass-inset">
        <option value="name">Name</option><option value="path">Path</option>
        <option value="mtime">Modified</option><option value="size">Size</option>
        <option value="extension">Extension</option><option value="kind">Type</option></select></label>
      <select id="findOrder" class="hkrec glass-inset" aria-label="Sort direction">
        <option value="asc">Ascending</option><option value="desc">Descending</option></select>
      <button id="findRefresh" class="btn" disabled>Refresh index</button>
    </div>
    <details id="findSavedFilters"><summary>Saved filters</summary><div class="row">
      <select data-saved-options class="hkrec" aria-label="Saved Files filters"></select>
      <button class="btn" type="button" data-filter-save>Save filter</button><button class="btn" type="button" data-filter-remove>Remove saved filter</button></div>
      <p data-filter-status role="status"></p></details>
    <p id="findStatus" class="muted" role="status"></p>
    <button id="findRetry" class="btn" hidden>Retry index status</button>
    </section>
    <p id="findMessage" role="status"></p><p id="findError" role="alert"></p>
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
    <details class="mtrans glass-surface" id="findScope"><summary>Indexed folders</summary>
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
    <details class="mtrans glass-surface"><summary>Search help and index coverage</summary>
      <p>Spaces require all terms. Use double quotes for phrases, <code>|</code> for alternatives
        and <code>!</code> to exclude. Alternatives bind first. A backslash searches the path.
        Wildcards match the whole name, as in <code>receipt-??.pdf</code> or <code>*invoice*</code>.
        In a full path, use a separate <code>**</code> component to span folders.</p>
      <ul><li><code>file: ext:pdf;docx !draft</code> finds PDF and Word files whose names omit “draft”.</li>
        <li><code>folder: "project notes"</code> matches folders by name.</li>
        <li><code>path:\archive\ size:&gt;1mb</code> filters by location and file size.</li>
        <li><code>dm:2026-01-01..2026-01-31</code> filters by local modification date.
          Dates also accept today and yesterday. Size and date filters accept comparisons.</li></ul>
      <p>Local semantic search runs on Search or Enter. It uses Capy’s configured local file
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
  mountWorkspaceFilters(el("SavedFilters"), "files", () => ({query:query.value, mode:mode.value, sort:el("Sort").value, order:el("Order").value}), filter => {
    query.value = filter.query; mode.value = filter.mode; el("Sort").value = filter.sort; el("Order").value = filter.order;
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
    if (bytes === null) return "Folder";
    if (bytes < 1024) return bytes + " B";
    const unit = Math.min(4, Math.floor(Math.log(bytes) / Math.log(1024)));
    return (bytes / 1024 ** unit).toLocaleString(undefined, {maximumFractionDigits: 1})
      + " " + ["B", "KiB", "MiB", "GiB", "TiB"][unit];
  }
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
        sort: el("Sort").value, order: el("Order").value, offset: append ? next : 0});
      if (!view.isConnected || serial !== id) return;
      const html = page.results.map(r => {
        const label = String(r.name || "").split(/[\\/]/).pop();
        const attachable = r.kind === "file" && typeof r.id === "string" && /^[1-9][0-9]{0,18}\.[0-9a-f]{64}$/.test(r.id) && label;
        if (attachable && !files.has(r.id)) {
          files.set(r.id, {id:r.id, label, path:r.path});
          if (!append && canHandoff() && selected.size < maxFiles) selected.add(r.id);
        }
        const quickLook = macQuickLook && attachable && /\.(pdf|docx?|pptx?|xlsx?|txt|md|csv|tsv|json|log|png|jpe?g|webp|bmp|gif|tiff?|heic)$/i.test(label);
        return `<div class="mitem glass-surface" tabindex="0"${quickLook ? ' aria-keyshortcuts="Space"' : ""}>
        <strong>${esc(r.name)}</strong><div>${esc(r.path)}</div>
        <div class="muted">${esc(formatSize(r.size))} · ${esc(new Date(r.mtime * 1000).toLocaleString())}</div>
        ${attachable ? '<button class="btn sm" type="button" data-use-file>Use in Capy</button>' : ""}
        ${quickLook ? '<button class="btn sm" type="button" data-quick-look>Quick Look</button>' : ""}
        <button class="btn sm" type="button" data-find-reveal="${esc(r.path)}">${macQuickLook ? "Show in Finder" : "Reveal in Explorer"}</button>
        <button class="btn sm" type="button" data-copy="${esc(r.path)}">Copy path</button></div>`;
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
      el("Message").textContent = [page.notice, n ? n + (next == null ? " shown" : " shown, more available")
        : appliedRoots.length ? "No matching entries." : ""].filter(Boolean).join(" ");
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
    el("Sort").disabled = el("Order").disabled = semantic;
    if (semantic) el("Message").textContent = "Press Enter or Search to search by meaning.";
    else timer = setTimeout(() => { if (view.isConnected) search(); }, 180);
  }
  query.oninput = editSearch;
  mode.onchange = editSearch;
  el("Sort").onchange = el("Order").onchange = () => search();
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
    const phase = {scanning: "Scanning · " + s.scanned.toLocaleString() + " seen",
      waiting: {windows: "Watching for file changes", macos: "Watching for file changes", mixed: "Watching changes · timed fallback for some roots",
        timer: "Timed rescan fallback"}[s.monitor] || "Automatic updates active",
      locked: "Scan stopped at lock. Reopen Files or refresh to resume.",
      error: "Scan interrupted. Refresh to retry.", idle: s.live ? "Refresh to resume updates." : s.roots.length ? "Manual updates" : ""}[s.phase];
    const coverage = s.last_scan ? "Last update " + new Date(s.last_scan * 1000).toLocaleString()
      + " · " + s.skipped + " excluded · " + s.inaccessible + " unavailable in this pass" : "";
    el("Status").textContent = [s.count.toLocaleString() + " indexed", !s.roots.length ? "No folders chosen yet" : s.roots.length + (s.roots.length === 1 ? " folder" : " folders"), phase, coverage]
      .filter(Boolean).join(" · ");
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
        el("Status").textContent = "Index status is unavailable.";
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
  el("Refresh").onclick = () => update("refresh");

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
