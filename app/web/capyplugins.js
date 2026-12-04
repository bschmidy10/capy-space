"use strict";

// A sample belongs to the document's initial URL. Back, history edits and later
// visits to Plugins must never replace a person's current choice or review.
let pluginDecisionOnEntry = (() => {
  const params = new URLSearchParams(location.search);
  return params.get("view") === "capyplugins" && params.getAll("example").length === 1 &&
    params.get("example") === "decision";
})();

async function showCapyPlugins() {
  setNav("capyplugins");
  const navigation = navRevision;
  let startDecision = pluginDecisionOnEntry;
  pluginDecisionOnEntry = false;
  main.innerHTML = `<section class="hub capytools" id="capy-plugins">
    <button type="button" class="btn sm" id="plugin-back" hidden>Back to Plugins</button>
    <div class="plugin-heading">
      <h1 id="plugin-title" tabindex="-1">Plugins</h1>
      <button type="button" class="btn" id="plugin-access" aria-controls="plugin-permissions" hidden>Access &amp; permissions</button>
    </div>
    <div id="plugin-discovery" hidden>
      <div role="search" aria-label="Installed plugins" class="plugin-search">
        <input class="glass-inset" type="search" id="plugin-search" aria-label="Search plugins and tasks"
          placeholder="Search plugins and tasks" maxlength="200" autocomplete="off" spellcheck="false">
        <button type="button" class="btn sm" id="plugin-clear" hidden>Clear search</button>
      </div>
      <p id="plugin-matches" role="status"></p>
      <section aria-labelledby="plugin-tools-title" id="plugin-tools-stage" hidden>
        <h2 id="plugin-tools-title">Local tools</h2>
        <div class="plugin-tools" id="plugin-tools"></div>
      </section>
      <button type="button" class="btn glass-surface plugin-card" id="plugin-cloud" aria-controls="plugin-public"
        aria-label="Cloud tasks" aria-describedby="plugin-cloud-description" hidden>
        <span class="plugin-card-copy"><strong>Cloud tasks</strong><span class="muted" id="plugin-cloud-description"></span></span>
      </button>
      <section aria-labelledby="plugin-worksheets-title" id="plugin-worksheets" hidden>
        <h2 id="plugin-worksheets-title">Cloud tasks</h2>
        <div class="plugin-tools" id="plugin-task-matches"></div>
      </section>
    </div>
    <section class="plugin-stage glass-surface" id="plugin-permissions" aria-label="Plugin access" hidden>
      <p id="plugin-protection"></p>
      <dl class="plugin-access-list">
        <div id="plugin-file-access" hidden><dt>Quote files</dt><dd>The two files you choose are compared on this device.<span id="plugin-checklist-access" hidden> The optional provider checklist uses a fixed public prompt.</span></dd></div>
        <div id="plugin-sports-access" hidden><dt>League subscriptions</dt><dd>Opening Sports Scores reads the local cache. Applying a league subscription enables scheduled requests to ESPN for that league.</dd></div>
        <div id="plugin-provider-access" hidden><dt>Provider requests</dt><dd>You choose a provider and model, inspect the exact request, and confirm each send once. Private follow-up uses your notes on this device.</dd></div>
      </dl>
      <details id="plugin-providers"><summary>Supported providers and models</summary><ul id="plugin-provider-names"></ul></details>
      <button type="button" class="btn" id="plugin-shield-settings" hidden>Open Shield settings</button>
    </section>
    <section class="plugin-stage glass-surface" aria-labelledby="plugin-files-title" id="plugin-files" hidden>
      <h2 id="plugin-files-title">Choose two local quotes</h2>
      <p class="muted" id="plugin-file-help">Choose a UTF-8 text file or PDF for each quote. The files stay on this device.
        Each can contain up to 1 MiB, 12 PDF pages, 8,000 text characters and 200 nonblank lines.</p>
      <div class="plugin-fields">
        <div><label for="plugin-file-a">Quote A</label><input class="glass-inset" type="file" id="plugin-file-a" accept=".txt,.pdf" aria-describedby="plugin-file-help"></div>
        <div><label for="plugin-file-b">Quote B</label><input class="glass-inset" type="file" id="plugin-file-b" accept=".txt,.pdf" aria-describedby="plugin-file-help"></div>
      </div>
      <label class="plugin-check" id="plugin-ocr-choice" hidden><input type="checkbox" id="plugin-ocr">Read scanned PDF pages with on-device OCR</label>
      <label class="plugin-check" id="plugin-check-choice" hidden><input type="checkbox" id="plugin-checklist">Get an optional public cost and warranty checklist</label>
    </section>
    <section class="plugin-stage glass-surface" aria-labelledby="plugin-choose" id="plugin-public" hidden>
      <h2 id="plugin-choose">Choose a public task</h2>
      <div class="plugin-fields" id="plugin-picker">
        <div><label for="plugin-kind">Plugin</label><select class="glass-inset" id="plugin-kind" disabled></select></div>
        <div><label for="plugin-task">Task</label><select class="glass-inset" id="plugin-task" disabled></select></div>
      </div>
      <details id="plugin-prompt-details"><summary>Read the public prompt</summary>
        <p id="plugin-purpose"></p><p id="plugin-prompt"></p>
      </details>
      <div class="plugin-fields">
        <div><label for="plugin-provider">Provider</label><select class="glass-inset" id="plugin-provider" disabled></select></div>
        <div><label for="plugin-model">Model</label><select class="glass-inset" id="plugin-model" disabled></select></div>
      </div>
      <p id="plugin-policy-help" class="muted" hidden>Shield status is unavailable. Provider previews require a verified policy.</p>
      <button type="button" class="btn" id="plugin-preview" disabled>Preview exact request</button>
    </section>
    <p role="status" id="plugin-status"></p>
    <button type="button" class="btn" id="plugin-retry" hidden>Retry loading plugins</button>
    <section class="plugin-stage glass-surface" aria-labelledby="plugin-review-title" id="plugin-review" hidden>
      <h2 id="plugin-review-title" tabindex="-1">Review before sending</h2>
      <dl><dt>Provider</dt><dd id="plugin-target"></dd><dt>Model</dt><dd id="plugin-target-model"></dd>
        <dt>Destination</dt><dd><code id="plugin-endpoint"></code></dd>
        <dt>Expires</dt><dd id="plugin-expiry"></dd></dl>
      <p class="muted">Confirming sends this public prompt to the displayed destination using the configured provider account.</p>
      <strong id="plugin-wire-label">Exact request body</strong>
      <pre id="plugin-wire" tabindex="0" aria-labelledby="plugin-wire-label"></pre>
      <div class="row">
        <button type="button" class="btn go" id="plugin-confirm" disabled>Confirm and send once</button>
        <button type="button" class="btn" id="plugin-dismiss">Discard preview</button>
      </div>
    </section>
    <section class="plugin-stage glass-surface" aria-labelledby="plugin-reply-title" id="plugin-result" hidden>
      <h2 id="plugin-reply-title" tabindex="-1">Provider reply</h2>
      <pre id="plugin-reply" tabindex="0" aria-labelledby="plugin-reply-title"></pre>
      <div class="row" id="plugin-result-actions" hidden>
        <button type="button" class="btn" id="plugin-use-privately" aria-controls="plugin-followup" aria-expanded="false">Use privately</button>
        <button type="button" class="btn" id="plugin-new">Choose another task</button>
      </div>
    </section>
    <section class="plugin-stage glass-surface" id="plugin-compare-stage" aria-labelledby="plugin-compare-title" hidden>
      <h2 id="plugin-compare-title">Compare on this device</h2>
      <p class="muted" id="plugin-compare-help">The on-device comparison works without a cloud key.</p>
      <button type="button" class="btn go" id="plugin-compare" disabled>Compare quotes privately</button>
      <p id="plugin-compare-status" role="status"></p>
      <div id="plugin-evidence" hidden><h3 id="plugin-evidence-title" tabindex="-1">Comparison and sources</h3>
        <div id="plugin-rows"></div>
      </div>
    </section>
    <section class="plugin-stage glass-surface" id="plugin-followup" aria-labelledby="plugin-private-title" hidden>
      <h2 id="plugin-private-title">Private follow-up</h2>
      <p class="muted" id="plugin-private-help">Capy Space uses the reply and your notes together on this device.</p>
      <label>Private notes or question<textarea class="glass-inset" id="plugin-private" rows="3" maxlength="12000" autocomplete="off" spellcheck="false" aria-describedby="plugin-private-help"></textarea></label>
      <button type="button" class="btn" id="plugin-apply" disabled>Use reply on this device</button>
      <p role="status" id="plugin-local-status"></p>
      <div id="plugin-local-result" hidden><h3 id="plugin-local-title" tabindex="-1">On-device answer</h3>
        <pre id="plugin-answer" tabindex="0" aria-labelledby="plugin-local-title"></pre></div>
    </section>
  </section>`;
  const root = main.firstElementChild;
  const el = id => root.querySelector("#plugin-" + id);
  const kind = el("kind"), task = el("task"), provider = el("provider"), model = el("model");
  const privateText = el("private"), reviewBox = el("review"), reply = el("reply");
  const status = el("status"), localStatus = el("local-status");
  const request = (action, body = {}) => capyToolRequest("plugins", action, body);
  const lockButton = document.querySelector("#lockBtn");
  let plugins = [], providers = [], quoteManifest, view = "landing";
  let catalogReady = false, protection = null, headerRevision = 0;
  let backTarget = "#plugin-cloud";
  let quoteVersion = 0;
  let review = null, expiryTimer, version = 0, localVersion = 0;
  let previewing = false, sending = false, applying = false, disposed = false;
  const mounted = () => !disposed && root.isConnected && main.contains(root) && navigation === navRevision;
  const active = () => mounted() && !document.querySelector(".lockov");
  const selectedPlugin = () => view === "quotes" ? quoteManifest : plugins.find(item => item.id === kind.value);
  const selectedProvider = () => providers.find(item => item.id === provider.value);
  const selectedTask = () => selectedPlugin()?.requests.find(item => item.id === (view === "quotes" ? "checklist" : task.value));
  const selectedModel = () => selectedProvider()?.models.find(item => item.id === model.value);

  const quotes = mountQuoteComparison(el, {
    active: () => active() && view === "quotes",
    checklist: () => reply.textContent,
    changed: () => {
      ++quoteVersion;
      clearReply();
      invalidateReview();
    }
  });

  function updateControls() {
    const quoteMode = view === "quotes";
    const cloud = view === "cloud";
    const hasReply = !!reply.textContent;
    el("discovery").hidden = el("access").hidden = view !== "landing" || !catalogReady;
    el("permissions").hidden = view !== "access";
    el("policy-help").hidden = protection !== null;
    el("back").hidden = view === "landing";
    el("public").hidden = quoteMode ? !el("checklist").checked : !cloud || !!review || sending || hasReply;
    el("result-actions").hidden = !cloud || !hasReply;
    kind.disabled = sending || !plugins.length;
    task.disabled = sending || !selectedPlugin()?.requests.length;
    provider.disabled = sending || !providers.length;
    model.disabled = sending || !selectedProvider()?.models.length;
    el("preview").disabled = el("public").hidden || sending || previewing || protection === null || !selectedTask() || !selectedModel() ||
      (quoteMode && (!el("checklist").checked || !quotes.localOrigin()));
    el("confirm").disabled = !review || protection === null;
    el("apply").disabled = !cloud || el("followup").hidden || applying || sending || !hasReply || !privateText.value.trim();
    if (quoteMode) quotes.sync();
  }

  function populate(select, items, placeholder) {
    select.replaceChildren();
    if (placeholder) select.add(new Option(placeholder, ""));
    for (const item of items) select.add(new Option(item.label || item.id, item.id));
  }
  function listTasks() {
    const plugin = selectedPlugin();
    el("purpose").textContent = plugin?.description || "";
    populate(task, plugin?.requests || []);
    el("prompt").textContent = selectedTask()?.request || "";
  }
  function listModels() {
    const p = selectedProvider();
    populate(model, p?.models || [], p ? null : "Choose a provider first");
    if (p?.models.some(item => item.id === p.model)) model.value = p.model;
  }

  function discard(token) {
    if (typeof token === "string" && token) request("discard", {token}).catch(() => {});
  }
  function clearReview() {
    clearTimeout(expiryTimer);
    const token = review?.token;
    review = null;
    reviewBox.hidden = el("confirm").disabled = true;
    for (const id of ["target", "target-model", "endpoint", "expiry", "wire"]) el(id).textContent = "";
    return token;
  }
  function invalidateReview(message = "") {
    ++version;
    previewing = false;
    discard(clearReview());
    status.textContent = message;
    updateControls();
  }
  function clearLocalAnswer() {
    ++localVersion;
    applying = false;
    localStatus.textContent = el("answer").textContent = "";
    el("local-result").hidden = true;
  }
  function clearReply() {
    clearLocalAnswer();
    privateText.value = "";
    el("followup").hidden = true;
    el("use-privately").setAttribute("aria-expanded", "false");
    el("use-privately").textContent = "Use privately";
    reply.textContent = "";
    el("result").hidden = true;
  }
  function edit(event) {
    if (event.target !== privateText) {
      if (view === "quotes") quotes.clear();
      clearReply();
      if (event.target === kind) listTasks();
      if (event.target === task) el("prompt").textContent = selectedTask()?.request || "";
      if (event.target === provider) listModels();
    } else {
      clearLocalAnswer();
    }
    if (review || previewing) invalidateReview("Selection or text changed. Preview again to send.");
    else {
      if (!sending) status.textContent = "";
      updateControls();
    }
  }
  for (const select of [kind, task, provider, model]) select.onchange = edit;
  privateText.oninput = edit;

  function expire() {
    const restoreFocus = reviewBox.contains(document.activeElement);
    invalidateReview("Preview expired. Preview the request again to send.");
    if (restoreFocus) el("preview").focus();
  }
  el("dismiss").onclick = () => {
    invalidateReview("Preview discarded.");
    el("preview").focus();
  };

  el("preview").onclick = async () => {
    if (!active() || document.hidden || el("preview").disabled) return;
    const selection = {plugin: selectedPlugin().id, request: selectedTask().id, provider: provider.value, model: model.value};
    invalidateReview("Preparing preview on this device…");
    const current = version, started = Date.now();
    previewing = true;
    updateControls();
    try {
      const p = await request("preview", selection);
      if (!active() || current !== version || document.hidden) {
        discard(p.token);
        return;
      }
      if (p.confirmable !== true || typeof p.token !== "string" || !p.token ||
          p.provider !== selectedProvider()?.label || p.model !== selection.model ||
          typeof p.endpoint !== "string" || !p.endpoint.startsWith("https://") ||
          typeof p.body !== "string" || !p.body || !Number.isFinite(p.expires_in) || p.expires_in <= 0) {
        discard(p.token);
        throw new Error("A complete, confirmable request preview is unavailable.");
      }
      const deadline = started + p.expires_in * 1000;
      review = {token: p.token, deadline};
      if (Date.now() >= deadline) return expire();
      el("target").textContent = p.provider;
      el("target-model").textContent = p.model;
      el("endpoint").textContent = "POST " + p.endpoint;
      el("wire").textContent = p.body;
      el("expiry").textContent = new Date(deadline).toLocaleTimeString();
      reviewBox.hidden = false;
      status.textContent = "";
      expiryTimer = setTimeout(expire, deadline - Date.now());
      el("review-title").focus();
    } catch (error) {
      if (active() && current === version) status.textContent = error.message || "Could not prepare the preview.";
    } finally {
      if (active() && current === version) {
        previewing = false;
        updateControls();
      }
    }
  };

  el("confirm").onclick = async () => {
    if (!active() || document.hidden || sending || !review || protection === null) return;
    if (Date.now() >= review.deadline) return expire();
    const quotedAt = quoteVersion;
    const token = clearReview();  // Consume locally before awaiting transport, including on failure.
    sending = true;
    if (view === "quotes") quotes.clear();
    clearReply();
    updateControls();
    status.textContent = "Waiting for the provider…";
    try {
      const result = await request("confirm", {token});
      if (!active() || quotedAt !== quoteVersion) return;
      if (typeof result.text !== "string" || !result.text.trim()) throw new Error("The provider returned an empty reply.");
      reply.textContent = result.text;
      el("result").hidden = false;
      status.textContent = "";
      el("reply-title").focus();
    } catch (error) {
      if (active() && quotedAt === quoteVersion) {
        status.textContent = (error.message || "The request failed.") + " Preview again for another send.";
      }
    } finally {
      if (active()) {
        sending = false;
        updateControls();
        if (!reply.textContent && view === "cloud") el("preview").focus();
      }
    }
  };

  el("apply").onclick = async () => {
    if (!active() || el("apply").disabled) return;
    clearLocalAnswer();
    const current = localVersion;
    applying = true;
    updateControls();
    localStatus.textContent = "Waiting for the on-device model…";
    try {
      const result = await capyToolRequest("shield", "local", {text: privateText.value, reference: reply.textContent});
      if (!active() || current !== localVersion) return;
      if (typeof result.text !== "string" || !result.text.trim()) throw new Error("The local model returned an empty answer.");
      el("answer").textContent = result.text;
      el("local-result").hidden = false;
      localStatus.textContent = "";
      el("local-title").focus();
    } catch (error) {
      if (active() && current === localVersion) localStatus.textContent = error.message || "On-device follow-up failed.";
    } finally {
      if (active() && current === localVersion) { applying = false; updateControls(); }
    }
  };

  function dispose() {
    if (disposed) return;
    disposed = true;
    el("search").value = "";
    observer.disconnect();
    lifecycle.abort();
    quotes.reset();
    clearReply();
    invalidateReview();
    root.replaceChildren();
  }
  function lock() {
    if (!mounted()) return;
    dispose();
    utilityLockScreen("capyplugins");
  }
  const lifecycle = new AbortController();
  const listener = {signal: lifecycle.signal};
  const observer = new MutationObserver(() => {
    if (!mounted()) dispose();
    else if (document.querySelector(".lockov")) lock();
  });
  observer.observe(main, {childList: true});
  observer.observe(document.body, {childList: true});
  const nav = document.querySelector('.nav [data-nav="capyplugins"]');
  if (nav) observer.observe(nav, {attributes: true, attributeFilter: ["class"]});
  lockButton?.addEventListener("click", lock, listener);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden && (review || previewing)) invalidateReview("Preview closed. Preview again to send.");
  }, listener);
  function showProtection(policy) {
    protection = policy?.healthy === true && typeof policy.enabled === "boolean" ? policy.enabled : null;
    el("protection").textContent = protection === null ? "Shield status is unavailable. Provider sending is disabled." :
      protection ? "Shield protection is on." : "Shield protection is off.";
  }
  window.addEventListener("capy-shield-protection", event => {
    ++headerRevision;
    showProtection(event.detail);
    if (review || previewing) invalidateReview("Shield protection changed. Preview again to send.");
    else updateControls();
  }, listener);
  window.addEventListener("pagehide", event => {
    dispose();
    // Re-enter through the usual lock check when restored from the browser's history cache.
    if (event.persisted) window.addEventListener("pageshow", () => {
      if (navigation === navRevision && main.contains(root)) openCapyUtility("capyplugins");
    }, {once: true});
  }, listener);

  function openQuotes(tool) {
    ++quoteVersion;
    backTarget = '#plugin-tools button[data-plugin="quote-compare"]';
    view = "quotes";
    clearReply();
    invalidateReview();
    el("title").textContent = tool.label;
    el("picker").hidden = true;
    el("files").hidden = el("compare-stage").hidden = false;
    el("check-choice").hidden = !selectedTask() || !providers.length;
    el("choose").textContent = "Review the public checklist request";
    el("purpose").textContent = "Only this fixed prompt goes to the provider after you approve it.";
    el("prompt").textContent = selectedTask()?.request || "";
    provider.value = "";
    listModels();
    updateControls();
    el("title").focus();
  }
  function openCloud(plugin, item, returnTo = "#plugin-cloud") {
    if (!active() || view !== "landing" || !plugins.length) return;
    backTarget = returnTo;
    view = "cloud";
    if (item) {
      kind.value = plugin.id;
      listTasks();
      task.value = item.id;
      el("prompt").textContent = item.request;
    }
    el("title").textContent = "Cloud tasks";
    if (!providers.length) status.textContent = "No cloud providers are available.";
    updateControls();
    el("title").focus();
  }
  el("cloud").onclick = () => openCloud();
  function openDecisionExample() {
    const plugin = plugins.find(p => p.id === "decision-review");
    const item = plugin?.requests.find(r => r.id === "checklist");
    if (!item) {
      status.textContent = "The decision example is unavailable in this catalog.";
      return;
    }
    openCloud(plugin, item);
    const target = providers.find(p => p.id === "openai");
    if (target?.models.some(m => m.id === "gpt-4.1-mini")) {
      provider.value = target.id;
      listModels();
      model.value = "gpt-4.1-mini";
      updateControls();
    }
  }
  el("access").onclick = () => {
    if (!active() || view !== "landing" || !catalogReady) return;
    backTarget = "#plugin-access";
    view = "access";
    el("title").textContent = "Access & permissions";
    updateControls();
    el("title").focus();
  };
  el("shield-settings").onclick = () => {
    if (!active() || view !== "access" || typeof showShieldSettings !== "function") return;
    dispose();
    showShieldSettings();
  };
  el("use-privately").onclick = () => {
    if (!active() || view !== "cloud" || !reply.textContent) return;
    const opening = el("followup").hidden;
    el("followup").hidden = !opening;
    el("use-privately").setAttribute("aria-expanded", String(opening));
    el("use-privately").textContent = opening ? "Close private follow-up" : "Use privately";
    if (!opening) clearLocalAnswer();
    updateControls();
    if (opening) privateText.focus();
  };
  el("new").onclick = () => {
    if (!active() || view !== "cloud" || !reply.textContent) return;
    clearReply();
    invalidateReview();
    el("prompt-details").open = false;
    kind.focus();
  };
  el("back").onclick = async () => {
    if (!active()) return;
    const trigger = backTarget;
    dispose();
    await openCapyUtility("capyplugins");
    main.querySelector(trigger)?.focus();
  };
  function glyph(key) {
    const mark = document.createElement("span");
    mark.className = "plugin-glyph";
    mark.setAttribute("aria-hidden", "true");
    if (typeof icon === "function") mark.innerHTML = icon(key);
    return mark;
  }
  function catalogCard(label, detail, symbol) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "btn glass-surface plugin-card";
    button.setAttribute("aria-label", label);
    const copy = document.createElement("span");
    copy.className = "plugin-card-copy";
    const name = document.createElement("strong");
    name.textContent = label;
    const description = document.createElement("span");
    description.className = "muted";
    description.textContent = detail;
    copy.append(name, description);
    button.append(glyph(symbol), copy);
    return button;
  }
  function filterCatalog() {
    const words = el("search").value.trim().toLowerCase().split(/\s+/).filter(Boolean);
    const matches = button => words.every(word => button.dataset.search.includes(word));
    let tools = 0, tasks = 0;
    for (const button of el("tools").children) {
      button.hidden = !matches(button);
      if (!button.hidden) tools++;
    }
    for (const button of el("task-matches").children) {
      button.hidden = !words.length || !matches(button);
      if (!button.hidden) tasks++;
    }
    el("tools-stage").hidden = !tools;
    el("worksheets").hidden = !tasks;
    el("cloud").hidden = !!words.length || !plugins.length;
    el("clear").hidden = !el("search").value;
    const count = tools + tasks;
    el("matches").textContent = !words.length ? "" : !count ? "No matching plugins or tasks." :
      count === 1 ? "1 match" : count + " matches";
  }
  el("search").oninput = filterCatalog;
  el("clear").onclick = () => {
    el("search").value = "";
    filterCatalog();
    el("search").focus();
  };
  function listWorksheets() {
    const box = el("task-matches");
    box.replaceChildren();
    const providerNames = providers.map(p => p.label).join(" ");
    for (const plugin of plugins) {
      for (const item of plugin.requests) {
        const button = catalogCard(item.label, plugin.label, "globe");
        button.dataset.search = ["cloud provider", providerNames, plugin.label, plugin.description,
          item.label, item.request].join(" ").toLowerCase();
        button.setAttribute("aria-label", item.label + " · " + plugin.label);
        button.onclick = () => openCloud(plugin, item, "#plugin-search");
        box.append(button);
      }
    }
    el("cloud-description").textContent = plugins.map(plugin => plugin.label).join(" · ");
  }
  function listLocalTools(tools) {
    const box = el("tools");
    for (const tool of tools) {
      if (!["sports-scores", "quote-compare"].includes(tool.id)) continue;
      const quotes = tool.id === "quote-compare";
      const button = catalogCard(tool.label, tool.description, quotes ? "clipboard" : "timeline");
      button.dataset.plugin = tool.id;
      const topics = quotes ? "PDF text OCR citations " + (quoteManifest?.requests[0]?.request || "") :
        "teams leagues subscriptions ESPN scores";
      button.dataset.search = ["local", tool.label, tool.description, topics].join(" ").toLowerCase();
      const description = button.querySelector(".muted");
      description.id = "plugin-about-" + tool.id;
      button.setAttribute("aria-describedby", description.id);
      button.onclick = () => {
        if (!active() || view !== "landing") return;
        if (tool.id === "quote-compare") return openQuotes(tool);
        if (typeof window.showScoreboard !== "function") {
          status.textContent = "Sports Scores is unavailable in this build.";
          return;
        }
        dispose();
        window.showScoreboard();
      };
      box.append(button);
    }
  }

  async function loadCatalog() {
    const retry = el("retry");
    const retrying = !retry.hidden, policyAtRequest = headerRevision;
    retry.disabled = true;
    status.textContent = "Loading plugins…";
    try {
      const catalog = await request("status");
      if (!active()) return;
      const localTools = catalog.local_plugins || [];
      const localIds = new Set(localTools.map(tool => tool.id));
      quoteManifest = catalog.plugins.find(item => item.id === "quote-compare");
      plugins = catalog.plugins.filter(item => !localIds.has(item.id) && item.id !== "sports-scores" && item.id !== "quote-compare");
      providers = catalog.providers;
      if (headerRevision === policyAtRequest) showProtection(catalog.protection);
      el("file-access").hidden = !localIds.has("quote-compare");
      el("checklist-access").hidden = !providers.length || !quoteManifest?.requests.some(r => r.id === "checklist");
      el("sports-access").hidden = !localIds.has("sports-scores");
      el("provider-access").hidden = !providers.length || (!plugins.length && !quoteManifest);
      el("providers").hidden = !providers.length;
      el("provider-names").replaceChildren(...providers.map(p => {
        const row = document.createElement("li");
        const name = document.createElement("strong"), models = document.createElement("span");
        name.textContent = p.label;
        models.textContent = p.models.map(model => model.id).join(" · ");
        row.append(name, models);
        return row;
      }));
      el("shield-settings").hidden = typeof showShieldSettings !== "function";
      el("tools").replaceChildren();
      listLocalTools(localTools);
      listWorksheets();
      filterCatalog();
      catalogReady = true;
      populate(kind, plugins);
      populate(provider, providers, "Choose a provider");
      listTasks();
      listModels();
      status.textContent = !plugins.length && !localTools.length ? "No built-in plugins are available." : "";
      retry.hidden = true;
      updateControls();
      if (startDecision && view === "landing") {
        startDecision = false;
        openDecisionExample();
      } else if (retrying) el("title").focus();
    } catch (error) {
      if (!active()) return;
      status.textContent = error.message || "Could not load the built-in plugins.";
      retry.hidden = retry.disabled = false;
      if (retrying) retry.focus();
    }
  }
  el("cloud").prepend(glyph("globe"));
  el("retry").onclick = loadCatalog;
  el("title").focus();
  await loadCatalog();
}

function mountQuoteComparison(el, {active, checklist, changed}) {
  const inputs = [el("file-a"), el("file-b")];
  const optional = el("checklist"), ocr = el("ocr"), compare = el("compare");
  const note = el("compare-status");
  let operation = null;

  function localOrigin() {
    return ["http:", "https:"].includes(location.protocol) &&
      ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname);
  }
  function format(file) {
    if (/\.pdf$/i.test(file.name)) return "pdf";
    if (/\.txt$/i.test(file.name)) return "text";
    return "";
  }
  function selectionError(files) {
    if (!localOrigin()) return "Open Plugins on this device’s localhost address to compare private files.";
    for (const [index, file] of files.entries()) {
      if (!file) continue;
      const source = index ? "Quote B" : "Quote A";
      if (!format(file)) return source + " must be a PDF or UTF-8 .txt file.";
      if (!file.size || file.size > 1024 * 1024) return source + " must be nonempty and at most 1 MiB.";
    }
    return "";
  }
  function sync() {
    const files = inputs.map(input => input.files[0]);
    const error = selectionError(files);
    const hasPDF = files.some(file => file && format(file) === "pdf");
    el("ocr-choice").hidden = !hasPDF;
    if (!hasPDF) ocr.checked = false;
    const reference = optional.checked ? checklist() : "";
    compare.disabled = !!operation || !!error || !files.every(Boolean) || (optional.checked && !reference);
    if (error) note.textContent = error;
    el("compare-help").textContent = optional.checked
      ? !reference ? "Preview and approve the public checklist, or turn it off to compare locally."
        : Array.from(reference).length > 2000 ? "The comparison will use the first 2,000 characters of the approved checklist."
          : "The on-device comparison will use the approved checklist."
      : "The on-device comparison works without a cloud key.";
  }
  function clear() {
    operation?.abort();
    operation = null;
    el("rows").replaceChildren();
    el("evidence").hidden = true;
    note.textContent = "";
  }
  function reset() {
    clear();
    for (const input of inputs) input.value = "";
    optional.checked = ocr.checked = false;
    compare.disabled = true;
  }
  for (const input of [...inputs, optional, ocr]) input.onchange = () => {
    if (!active()) return;
    if (inputs.includes(input)) ocr.checked = false;
    clear();
    changed();
  };

  function readFile(file, signal) {
    return new Promise((resolve, reject) => {
      signal.throwIfAborted();
      const reader = new FileReader();
      const cancel = () => reader.abort();
      signal.addEventListener("abort", cancel, {once:true});
      reader.onloadend = () => {
        signal.removeEventListener("abort", cancel);
        if (signal.aborted || reader.error || typeof reader.result !== "string") {
          reject(new Error("Could not read the selected file."));
        } else {
          resolve({format:format(file), data:reader.result.slice(reader.result.indexOf(",") + 1)});
        }
      };
      reader.readAsDataURL(file);
    });
  }

  compare.onclick = async () => {
    if (!active() || compare.disabled || !localOrigin()) return;
    const files = inputs.map(input => input.files[0]);
    if (!files.every(Boolean) || selectionError(files)) return sync();
    const reference = optional.checked ? checklist() : "";
    if (optional.checked && !reference) return;
    clear();
    const job = operation = new AbortController();
    const current = () => active() && operation === job;
    sync();
    note.textContent = "Reading the selected quotes on this device…";
    try {
      const [a, b] = await Promise.all(files.map(file => readFile(file, job.signal)));
      if (!current()) return;
      const body = {a, b};
      if (ocr.checked) body.ocr = true;
      if (reference) body.checklist = Array.from(reference).slice(0, 2000).join("");
      note.textContent = "Comparing the quotes on this device…";
      // Bind private bytes to the literal loopback origin. Never follow a redirect carrying a POST.
      const response = await _fetch(location.origin + "/api/utilities/plugins/quote-compare", {
        method:"POST", mode:"same-origin", credentials:"same-origin", redirect:"error", referrerPolicy:"no-referrer",
        cache:"no-store", signal:job.signal, headers:{"Content-Type":"application/json", "X-MyRecall":"1"},
        body:JSON.stringify(body)
      });
      if (!current()) return;
      if (response.status === 423) return utilityLockScreen("capyplugins");
      const data = await response.json();
      if (!current()) return;
      if (!response.ok) throw new Error(typeof data.error === "string" ? data.error : "On-device comparison failed.");
      const evidence = renderQuoteEvidence(data, files);
      el("rows").replaceChildren(evidence);
      el("evidence").hidden = false;
      note.textContent = "Comparison complete.";
      el("evidence-title").focus();
    } catch (error) {
      if (current()) note.textContent = error.message || "Could not compare these quotes.";
    } finally {
      if (current()) {
        job.abort();
        operation = null;
        sync();
      }
    }
  };
  return {clear, reset, sync, localOrigin};
}

function renderQuoteEvidence(data, files) {
  const fragment = document.createDocumentFragment();
  const invalid = () => new Error("The local comparison returned incomplete source evidence.");
  const add = (parent, tag, value) => {
    const element = document.createElement(tag);
    element.textContent = value;
    parent.append(element);
    return element;
  };
  if (!Array.isArray(data.rows) || !Array.isArray(data.warnings)) throw invalid();
  for (const warning of data.warnings) {
    if (typeof warning !== "string") throw invalid();
    add(fragment, "p", warning);
  }
  if (!data.rows.length) add(fragment, "p", "No comparison terms were identified in the reviewed lines.");
  for (const row of data.rows) {
    if (typeof row.label !== "string" || !row.label.trim()) throw invalid();
    const term = document.createElement("section");
    term.className = "quote-term";
    add(term, "h4", row.label);
    const columns = document.createElement("div");
    columns.className = "plugin-fields";
    term.append(columns);
    for (const [i, side] of ["a", "b"].entries()) {
      const cell = row[side], column = document.createElement("div");
      column.className = "glass-inset";
      if (!cell || !["found","missing","uncertain"].includes(cell.status) || !Array.isArray(cell.citations) ||
          (cell.status === "found" && !cell.citations.length)) throw invalid();
      const alias = "Quote " + side.toUpperCase();
      add(column, "strong", alias + " · " + files[i].name);
      const uncertain = cell.status === "uncertain" || cell.citations.some(c => c.method === "ocr");
      add(column, "p", uncertain ? "Uncertain · check the original" :
        cell.status === "missing" ? "Missing from the reviewed lines" : "Found in the quote");
      for (const c of cell.citations) {
        const validPage = /\.pdf$/i.test(files[i].name) ? Number.isInteger(c.page) && c.page >= 1 : c.page === null;
        if (!validPage || !Number.isInteger(c.line) || c.line < 1 ||
            typeof c.excerpt !== "string" || !c.excerpt.trim() || !["text", "ocr"].includes(c.method)) throw invalid();
        const location = (c.page === null ? "" : "page " + c.page + ", ") + "line " + c.line;
        add(column, "small", alias + " · " + location + (c.method === "ocr" ? " · OCR" : ""));
        add(column, "blockquote", c.excerpt);
      }
      columns.append(column);
    }
    fragment.append(term);
  }
  return fragment;
}
