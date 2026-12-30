"use strict";

async function showCapyShield(initialText = "", initialImage = null) {
  setNav("capyshield");
  main.innerHTML = `<section class="capytools" aria-label="${TH("Capy Shield")}">
    <h1>${TH("Capy Shield")}</h1>
    <p>${TH("Prepare a copy on this device and review the exact content and recipient.")}</p>
    <p id="shield-policy" role="status">${TH("Checking Shield protection. Sending is disabled.")}</p>
    <button class="btn" id="shield-status-retry" hidden>${TH("Retry Shield status")}</button>
    <section id="shield-ai" aria-label="AI apps"></section>
    <style>
      .capytools[aria-label="${TH("Capy Shield")}"] :is([tabindex],select):focus-visible {outline:2px solid var(--accent);outline-offset:2px}
      .shield-workspace {display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,24rem),1fr));gap:16px;align-items:start;margin:16px 0}
      .shield-workspace .mrec {margin:0;min-width:0}
      .shield-workspace h2,#shield-custom-review h2 {margin:0 0 8px;font-size:1.12rem;text-transform:none;color:var(--text)}
      .shield-workspace textarea {width:100%;display:block;resize:vertical;margin:6px 0 12px}
      .shield-workspace .muted,#shield-custom-review .muted {font-size:.92em;line-height:1.5}
      .shield-workspace label,.shield-workspace summary {font-weight:600}
      .shield-workspace .row {gap:8px}
      .shield-workspace p:empty,.shield-workspace pre:empty {display:none}
      #shield-image h3 {margin:0 0 8px;font-size:1rem}
      #shield-local-tools .row {margin-top:12px}
      .shield-workspace .btn:disabled {opacity:.55;cursor:default}
      #shield-custom-prepare {color:var(--accent);border-color:var(--accent)}
      #shield-image {border-top:1px solid var(--line);margin-top:16px;padding-top:16px}
      #shield-custom {border-top:3px solid var(--accent);display:grid;gap:12px}
      #shield-custom h2,#shield-custom p,#shield-custom-review p {margin:0}
      .shield-targets {display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,12rem),1fr));gap:10px}
      .shield-targets select {display:block;width:100%;margin-top:4px}
      #shield-custom-review {min-width:0;border-color:var(--accent)}
      #shield-custom-review h3 {font-size:.98rem;margin:16px 0 6px}
      #shield-custom-label-list {display:grid;grid-template-columns:auto minmax(0,1fr);gap:4px 12px;margin:0 0 12px}
      #shield-custom-label-list dd {margin:0;overflow-wrap:anywhere}
      #shield-hide textarea {width:100%;resize:vertical;margin:6px 0 12px}
      #shield-custom-destination {display:grid;grid-template-columns:auto minmax(0,1fr);gap:4px 12px;margin:0}
      #shield-custom-destination dt {color:var(--muted)}
      #shield-custom-destination dd {margin:0;overflow-wrap:anywhere}
      #shield-custom-final-text,#shield-custom-wire,#shield-wire,#shield-custom-answer,#shield-private-answer,#shield-public-answer {
        background:Canvas;color:CanvasText;padding:12px;border-radius:8px;white-space:pre-wrap}
      #shield-custom-answer:empty,#shield-private-answer:empty,#shield-public-answer:empty {display:none}
      #shield-custom-final-text:empty::before {content:"${TH("No text included")}";color:var(--muted)}
      #shield-custom-image-frame {background:Canvas;overflow:auto;max-height:65vh;margin:8px 0;border:1px solid var(--space-rim)}
      #shield-custom-final-image {display:block;max-width:100%;height:auto}
      #shield-custom-visual:has(#shield-custom-actual:checked) #shield-custom-final-image {max-width:none;width:auto}
      #shield-custom-image-notice {font-weight:600}
      #shield-custom-raw {margin:14px 0}
      #shield-custom-wire {white-space:pre-wrap;overflow:auto;max-height:18rem}
      #shield-custom-wire-nav {margin-top:8px}
      #shield-custom-confirm:disabled {cursor:not-allowed;color:var(--muted)}
    </style>
    <div class="rows">
      <div class="shield-workspace"><section class="mrec glass-surface" aria-labelledby="shield-source-title">
        <h2 id="shield-source-title">${TH("Private original")}</h2>
        <label for="shield-text">${TH("Original text or question")}</label>
        <textarea class="glass-inset" id="shield-text" rows="5" maxlength="12000" autocomplete="off" spellcheck="false"></textarea>
        <div class="row">
          <label for="shield-custom-scan">${TH("Local scan")}</label>
          <select class="glass-inset" id="shield-custom-scan"><option value="gemma">${TH("Rules + on-device review")}</option><option value="rules">${TH("Quick rules only")}</option></select>
          <button class="btn" id="shield-custom-prepare">${TH("Prepare redacted copy")}</button>
        </div>
        <section id="shield-image" aria-label="${TH("Image masks")}"></section>
        <button class="btn primary" id="shield-custom-recheck" hidden>${TH("Recheck and preview exact request")}</button>
      </section>
      <section class="mrec glass-surface" id="shield-custom" aria-labelledby="shield-custom-title">
        <h2 id="shield-custom-title">${TH("Editable redacted copy")}</h2>
        <p class="muted">${TH("Check for names and secrets the scan missed. Edits here apply only to the copy.")}</p>
        <div>
          <label for="shield-custom-text">${TH("Text for the provider")}</label>
          <textarea class="glass-inset" id="shield-custom-text" rows="4" maxlength="12000" autocomplete="off" spellcheck="false"
            aria-describedby="shield-custom-prep-status" placeholder="${TH("Prepare the original to edit its copy here.")}" disabled></textarea>
          <p class="muted" id="shield-custom-prep-status" role="status"></p>
          <details id="shield-custom-labels" hidden><summary>${TH("What the labels stand for")}</summary>
            <p class="muted">${TH("This list stays on this device. Capy puts the real words back in the reply.")}</p>
            <dl id="shield-custom-label-list"></dl></details>
          <button class="btn" id="shield-custom-copy" hidden>${TH("Copy to paste elsewhere")}</button>
        </div>
        <div>
          <label><input type="checkbox" id="shield-custom-include-image" aria-describedby="shield-custom-image-status" disabled> ${TH("Include the masked image")}</label>
          <p class="muted" id="shield-custom-image-status"></p>
        </div>
        <div class="shield-targets">
          <label>${TH("Provider")}<select class="glass-inset" id="shield-custom-provider"><option value="">${TH("Choose a provider")}</option></select></label>
          <label>${TH("Model")}<select class="glass-inset" id="shield-custom-model" disabled></select></label>
        </div>
        <div class="row"><button class="btn primary" id="shield-custom-preview" disabled>${TH("Preview exact request")}</button></div>
        <p class="muted" role="status" id="shield-custom-status"></p>
      </section></div>
      <section id="shield-custom-review" class="mrec glass-surface" aria-labelledby="shield-custom-review-title" hidden>
        <h2 id="shield-custom-review-title" tabindex="-1">${TH("Review exact outgoing request")}</h2>
        <h3>${TH("Recipient")}</h3>
        <dl id="shield-custom-destination">
          <dt>${TH("Provider")}</dt><dd id="shield-custom-final-provider"></dd>
          <dt>${TH("Model")}</dt><dd id="shield-custom-final-model"></dd>
          <dt>${TH("Endpoint")}</dt><dd id="shield-custom-endpoint"></dd>
        </dl>
        <h3>${TH("Outgoing text")}</h3><pre id="shield-custom-final-text"></pre>
        <div id="shield-custom-visual" hidden>
          <h3>${TH("Outgoing image")}</h3>
          <label><input id="shield-custom-actual" type="checkbox"> ${TH("Inspect at actual size")}</label>
          <div id="shield-custom-image-frame" tabindex="0" aria-label="${TH("Outgoing image detail")}">
            <img id="shield-custom-final-image" alt="${TH("Exact image prepared for this provider")}">
          </div>
          <p id="shield-custom-image-notice"></p>
          <p class="muted">${TH("Check faces, text and the background. If you spot a private detail, mask it and review a fresh copy.")}</p>
          <div class="row" style="margin-top:8px">
            <button class="btn" id="shield-custom-edit-image">${TH("Mask a missed detail")}</button>
            <button class="btn" id="shield-custom-omit-image">${TH("Leave image out")}</button>
          </div>
        </div>
        <details id="shield-custom-raw"><summary>Exact request JSON</summary>
          <div class="row" id="shield-custom-wire-nav" hidden>
            <button class="btn" id="shield-custom-wire-prev">${TH("Previous page")}</button>
            <span id="shield-custom-wire-page" role="status"></span>
            <button class="btn" id="shield-custom-wire-next">${TH("Next page")}</button>
          </div>
          <pre id="shield-custom-wire" tabindex="0" aria-label="Exact request JSON"></pre>
        </details>
        <p class="muted">${TH("Sending reveals the reviewed content, your IP address and any account used to the provider. Shield collects no analytics.")}</p>
        <p id="shield-custom-permission"></p>
        <p class="muted" id="shield-custom-expiry"></p>
        <div class="row" style="margin-top:12px">
          <button class="btn" id="shield-custom-confirm" aria-describedby="shield-custom-final-provider shield-custom-final-model shield-custom-endpoint shield-custom-permission shield-custom-expiry" disabled>${TH("Confirm and send once")}</button>
          <button class="btn" id="shield-custom-open-library" hidden>${TH("Open public request library")}</button>
          <button class="btn" id="shield-custom-dismiss">${TH("Dismiss preview")}</button>
        </div>
      </section>
      <section class="mrec glass-surface" id="shield-custom-result" hidden><h2>${TH("Provider reply")}</h2><pre id="shield-custom-answer"></pre></section>
      <details class="mtrans glass-surface" id="shield-hide">
        <summary>${TH("Always hide")}</summary>
        <p class="muted" id="shield-hide-help">${TH("One word or phrase per line, such as your name, your employer or a project. Capy hides these from cloud models and connected AI apps. The list is encrypted on this device.")}</p>
        <textarea class="glass-inset" id="shield-hide-terms" rows="4" autocomplete="off" spellcheck="false" aria-label="${TH("Always hide")}" aria-describedby="shield-hide-help" disabled></textarea>
        <div class="row"><button class="btn" id="shield-hide-save" disabled>${TH("Save list")}</button></div>
        <p class="muted" id="shield-hide-status" role="status"></p>
      </details>
      <details class="mtrans glass-surface" id="shield-local-tools">
        <summary id="shield-local-summary">${TH("Local tools for the original text")}</summary>
        <div class="row"><button class="btn go" id="shield-ask">${TH("Ask privately")}</button>
          <button class="btn" id="shield-redact">${TH("Preview redactions")}</button>
          <button class="btn" id="shield-suggest" disabled>${TH("Suggest a public question")}</button></div>
        <p class="muted">${TH("Private questions and redaction previews stay on this device.")}</p>
        <div id="shield-private-status" role="status"></div>
        <pre id="shield-private-answer"></pre>
        <button class="btn" id="shield-choose" hidden>${TH("Choose this question")}</button>
      </details>
      <details class="mtrans glass-surface" id="shield-library">
        <summary>${TH("Public request library")}</summary>
        <p>Choose a fixed request for a provider. You can inspect the exact JSON before sending it once.
          Sending a question reveals its topic to the provider. The provider also sees connection and authentication information.</p>
        <div class="row"><label for="shield-provider">${TH("Provider")}</label>
        <select class="glass-inset" id="shield-provider"><option value="">${TH("Choose a provider")}</option></select>
        <label for="shield-model">${TH("Model")}</label><select class="glass-inset" id="shield-model" disabled></select>
        <label for="shield-request">${TH("Public request")}</label>
        <select class="glass-inset" id="shield-request"><option value="">${TH("Choose a request")}</option></select></div>
        <p id="shield-setup" class="muted"></p><p id="shield-prompt"></p>
        <button class="btn" id="shield-preview" disabled>${TH("Preview outgoing request")}</button>
        <div id="shield-export-status" role="status"></div>
        <div id="shield-review" hidden>
          <p id="shield-destination" tabindex="-1"></p><pre id="shield-wire" tabindex="0" aria-label="Exact public request JSON"></pre>
          <button class="btn go" id="shield-confirm" disabled>${TH("Confirm and send once")}</button>
          <button class="btn" id="shield-dismiss">${TH("Dismiss preview")}</button>
        </div>
        <section id="shield-result" hidden>
          <h3>${TH("Provider reply")}</h3><pre id="shield-public-answer"></pre>
          <button class="btn" id="shield-combine">${TH("Combine privately")}</button>
        </section>
      </details>
      <section id="shield-client"></section>
      <details class="mtrans glass-surface"><summary>${TH("Connecting an agent")}</summary>
        <p>Hermes, OpenClaw and Codex CLI manage their own context and tools. A client that supports
          a custom OpenAI-compatible chat endpoint can use the optional local text bridge with its
          session key. Client-specific compatibility depends on the API and features it requires.</p>
        <p>Interactive provider requests use Shield’s preview and confirmation controls.
          Other agent traffic and tools are outside Shield's control.</p>
      </details>
    </div></section>`;
  const root = main.firstElementChild;
  const el = id => root.querySelector("#shield-" + id);
  const request = (action, body) => capyToolRequest("shield", action, body);
  const note = (id, message) => { el(id).textContent = message; };
  const provider = el("provider");
  const model = el("model");
  const library = el("request");
  const privateInput = el("text");
  privateInput.value = initialText;
  initialText = "";
  let catalog, disposeImage;
  let protection = "unavailable", statusRevision = 0;
  let pending = null, publicDeadline = 0, publicTimer;
  let revision = 0;
  let privateRevision = 0;
  let privateBody = null;
  let suggested = null;
  let reference = "";
  let sending = false;
  let disposed = false;
  const navigation = typeof navRevision === "number" ? navRevision : null;
  const active = () => !disposed && root.isConnected && main.contains(root) &&
    (navigation === null || navigation === navRevision);
  const options = items => items.map(item =>
    `<option value="${esc(item.id)}">${esc(item.label)}</option>`).join("");

  function discard(token) {
    // A preview arriving after navigation can still be retired on the local server.
    // Lock, shutdown or transport failure leaves the server's short expiry in force.
    if (token) request("discard", {token}).catch(() => {});
  }
  function releasePrivateBody() {
    if (privateBody) {
      privateBody.text = "";
      delete privateBody.reference;
      privateBody = null;
    }
  }
  const custom = mountShieldCustom({el, request, active, discard, imageEditor: () => disposeImage, options,
    protection: () => protection});
  mountShieldAlwaysHide({el, request, active, changed: custom.sourceChanged});
  function applyProtection(value) {
    const next = value?.healthy === true && typeof value.enabled === "boolean"
      ? (value.enabled ? "protected" : "unprotected") : "unavailable";
    note("policy", next === "protected" ? T("Shield is on. Names, contact details, account numbers and passwords are swapped for labels on this device. A question goes to a cloud model only after that check, and only when you confirm it.") :
      next === "unprotected" ? T("Shield is off. Obvious personal details are still labelled, but names the rules miss can be sent. Read the preview before you confirm.") :
      T("Shield protection status is unavailable. You can preview locally. Sending is disabled."));
    el("status-retry").hidden = next !== "unavailable" && !!catalog;
    if (next === protection) return;
    protection = next;
    clearPreview();
    note("export-status", "");
    custom.policyChanged();
  }
  // The header and the open Shield view share only the two public status flags.
  const policyEvent = "capy-shield-protection";
  function headerUpdated(event) {
    if (!active()) return;
    statusRevision++;
    applyProtection(event.detail);
  }
  function publishProtection(value) {
    if (typeof window === "undefined") { applyProtection(value); return; }
    const valid = value?.healthy === true && typeof value.enabled === "boolean";
    window.dispatchEvent(new CustomEvent(policyEvent, {detail: {
      enabled: value?.enabled !== false, healthy: valid
    }}));
  }
  if (typeof window !== "undefined") {
    window.addEventListener(policyEvent, headerUpdated);
    window.addEventListener("focus", loadStatus);
  }
  const lockButton = typeof document !== "undefined" && document.querySelector("#lockBtn");
  const lockView = () => { if (active()) utilityLockScreen("capyshield"); };
  if (lockButton) lockButton.addEventListener("click", lockView);
  const observer = new MutationObserver(() => {
    if (active() && typeof document !== "undefined" && document.querySelector(".lockov")) lockView();
    if (active() || disposed) return;
    disposed = true;
    observer.disconnect();
    if (typeof window !== "undefined") {
      window.removeEventListener(policyEvent, headerUpdated);
      window.removeEventListener("focus", loadStatus);
    }
    if (lockButton) lockButton.removeEventListener("click", lockView);
    clearTimeout(publicTimer);
    custom.dispose();
    revision++;
    discard(pending);
    pending = suggested = null;
    reference = "";
    releasePrivateBody();
    privateInput.value = "";
    for (const field of root.querySelectorAll("input, textarea, select")) field.value = "";
    for (const id of ["private-answer", "private-status", "public-answer", "export-status", "wire", "destination"]) note(id, "");
    el("review").hidden = el("result").hidden = el("choose").hidden = true;
    try {
      if (typeof disposeImage === "function") disposeImage();
    } finally {
      disposeImage = null;
      root.replaceChildren();
    }
  });
  observer.observe(main, {childList: true});
  const navButton = typeof document !== "undefined" && document.querySelector('.nav [data-nav="capyshield"]');
  if (navButton) observer.observe(navButton, {attributes: true, attributeFilter: ["class"]});
  if (typeof document !== "undefined") observer.observe(document.body, {childList: true});
  try { disposeImage = mountShieldImage(el("image"), initialImage, custom.imageChanged); }
  catch { note("image", T("The local image editor is unavailable.")); }
  initialImage = null;
  custom.imageChanged();
  try { mountAiAccess(el("ai")); }
  catch { note("ai", "AI app access is unavailable."); }
  try { mountShieldClient(el("client")); }
  catch { note("client", T("The local client bridge is unavailable.")); }

  function syncPrivateButtons(busy) {
    el("ask").disabled = el("redact").disabled = el("combine").disabled = busy;
    el("suggest").disabled = busy || !catalog;
  }
  function forgetSuggestion() {
    suggested = null;
    el("choose").hidden = true;
  }
  privateInput.oninput = () => {
    custom.sourceChanged();
    privateRevision++;
    if (suggested || privateBody) {
      note("private-answer", "");
      note("private-status", privateBody ? T("Text changed. Run again for the edited text.") : "");
    }
    forgetSuggestion();
  };
  async function runPrivate(action, withReference = false) {
    if (!active() || privateBody) return;
    if (!privateInput.value.trim()) {
      note("private-status", T("Enter your text or question first."));
      privateInput.focus();
      return;
    }
    const current = privateRevision;
    forgetSuggestion();
    privateBody = {text: privateInput.value};
    if (withReference) privateBody.reference = reference;
    syncPrivateButtons(true);
    note("private-status", action === "redact" ? T("Checking locally…") : T("Preparing an on-device reply…"));
    note("private-answer", "");
    try {
      const result = await request(action, privateBody);
      if (!active() || current !== privateRevision) return;
      if (action === "suggest") {
        const entry = catalog.library.find(item => item.id === result.request);
        if (!entry) throw new Error(T("Choose a question from the public library."));
        suggested = entry.id;
        note("private-status", `Local suggestion · ${entry.label}`);
        note("private-answer", entry.request);
        el("choose").hidden = false;
      } else {
        note("private-status", action === "redact" ? `Redacted regions: ${result.count}` : "On-device reply");
        note("private-answer", result.text);
      }
    } catch (error) {
      if (active() && current === privateRevision) note("private-status", error.message || T("Private request failed."));
    } finally {
      releasePrivateBody();
      if (active()) syncPrivateButtons(false);
    }
  }

  el("ask").onclick = () => runPrivate("local");
  el("redact").onclick = () => runPrivate("redact");
  el("suggest").onclick = () => runPrivate("suggest");
  el("combine").onclick = () => {
    if (!active()) return;
    el("local-tools").open = true;
    el("local-summary").focus();
    return runPrivate("local", true);
  };
  el("choose").onclick = () => {
    if (!active() || !suggested || sending) return;
    library.value = suggested;
    forgetSuggestion();
    selectionChanged();
    el("library").open = true;
    provider.focus();
  };

  function clearPreview() {
    clearTimeout(publicTimer);
    publicDeadline = 0;
    revision++;
    discard(pending);
    pending = null;
    el("review").hidden = el("confirm").disabled = true;
    note("wire", "");
    note("destination", "");
    el("preview").disabled = sending || !provider.value || !library.value;
  }
  const selectedProvider = () => catalog?.providers.find(item => item.id === provider.value);
  function selectionChanged() {
    clearPreview();
    reference = "";
    note("public-answer", "");
    note("export-status", "");
    el("result").hidden = true;
    const p = selectedProvider();
    const item = catalog?.library.find(item => item.id === library.value);
    note("prompt", item?.request || "");
    let setup = "";
    if (p) {
      setup = p.optional_key
        ? `Use a server already serving the model alias ${p.model} at ${p.endpoint}. Optional server credential: ${p.credential_env}.`
        : `Server credential: ${p.credential_env}.`;
      const selected = p.models?.find(m => m.id === model.value);
      if (selected?.note) setup += " " + selected.note;
      if (p.id === "lmstudio") setup += " LM Link may run inference on another device.";
    }
    note("setup", setup);
  }
  provider.onchange = () => {
    const p = selectedProvider();
    fillShieldModels(model, p, options);
    selectionChanged();
  };
  model.onchange = library.onchange = selectionChanged;
  function expirePublicPreview() {
    const restoreFocus = typeof document !== "undefined" && el("review").contains(document.activeElement);
    clearPreview();
    note("export-status", T("Preview expired. Preview the request again to send."));
    if (restoreFocus) el("preview").focus();
  }
  el("dismiss").onclick = () => {
    clearPreview();
    note("export-status", T("Preview dismissed."));
    el("preview").focus();
  };
  el("preview").onclick = async () => {
    if (!active() || sending) return;
    selectionChanged();
    const current = revision, started = Date.now();
    el("preview").disabled = true;
    note("export-status", T("Preparing preview…"));
    try {
      const body = {provider: provider.value, request: library.value};
      if (model.value && model.value !== selectedProvider()?.model) body.model = model.value;
      const result = await request("preview", body);
      if (current !== revision || !active()) {
        discard(result.token);
        return;
      }
      note("destination", `POST ${result.endpoint} · ${result.provider} · ${result.model}`);
      note("wire", result.body);
      note("export-status", `Confirming reveals this topic to the provider. Preview expires in ${result.expires_in} seconds.`);
      pending = result.token;
      if (pending) {
        publicDeadline = started + result.expires_in * 1000;
        if (!Number.isFinite(result.expires_in) || publicDeadline <= Date.now()) return expirePublicPreview();
        publicTimer = setTimeout(expirePublicPreview, publicDeadline - Date.now());
      }
      el("confirm").disabled = protection === "unavailable" || !pending;
      if (protection === "unavailable") note("export-status", T("Local preview only. Shield status is unavailable."));
      el("review").hidden = false;
      el("destination").focus();
    } catch (error) {
      if (current === revision && active()) note("export-status", error.message || T("Preview failed."));
    } finally {
      if (current === revision && active()) el("preview").disabled = false;
    }
  };
  el("confirm").onclick = async () => {
    if (!active() || protection === "unavailable" || !pending || sending) return;
    if (Date.now() >= publicDeadline) return expirePublicPreview();
    const token = pending;
    pending = null;
    sending = true;
    provider.disabled = model.disabled = library.disabled = true;
    clearPreview();
    note("export-status", T("Sending the reviewed request…"));
    try {
      const result = await request("confirm", {token});
      if (!active()) return;
      reference = result.text;
      note("public-answer", reference);
      el("result").hidden = false;
      note("export-status", T("Request complete."));
    } catch (error) {
      if (active()) note("export-status", error.message || T("Request failed. Preview again to retry."));
    } finally {
      sending = false;
      if (active()) {
        provider.disabled = library.disabled = false;
        model.disabled = (selectedProvider()?.models?.length || 1) < 2;
        clearPreview();
      }
    }
  };

  async function loadStatus() {
    if (!active()) return;
    const id = ++statusRevision;
    try {
      const result = await request("status", {});
      if (!active()) return;
      if (id === statusRevision) publishProtection(result.protection);
      if (catalog) return;
      catalog = result;
      custom.setProviders(catalog.providers);
      provider.insertAdjacentHTML("beforeend", options(catalog.providers));
      library.insertAdjacentHTML("beforeend", options(catalog.library));
      el("status-retry").hidden = protection !== "unavailable";
      note("custom-status", "");
      note("export-status", "");
      syncPrivateButtons(!!privateBody);
    } catch (error) {
      if (!active() || id !== statusRevision) return;
      publishProtection(null);
      if (!catalog) {
        note("custom-status", T("Provider choices could not be loaded."));
        note("export-status", error.message || T("Public library unavailable."));
      }
    }
  }
  el("status-retry").onclick = async () => {
    const retry = el("status-retry");
    retry.disabled = true;
    await loadStatus();
    if (!active()) return;
    retry.disabled = false;
    (retry.hidden ? privateInput : retry).focus();
  };
  await loadStatus();
}

function fillShieldModels(select, provider, options) {
  const models = provider?.models || (provider ? [{id: provider.model}] : []);
  select.innerHTML = options(models.map(m => ({id: m.id, label: m.id === provider.model ? m.id + " (default)" : m.id})));
  select.value = provider?.model || "";
  select.disabled = models.length < 2;
}

// Read the serialized provider request, including any prompt or raster produced by final preparation.
function shieldOutgoingContent(wire, expectImage) {
  const body = JSON.parse(wire);
  const unsupported = () => { throw new Error(T("Shield could not display the complete outgoing request.")); };
  const texts = [];
  let image = "";
  function addImage(url) {
    // Only inert inline raster formats are eligible. A provider URL must never initiate a fetch here.
    const prefix = typeof url === "string" && /^data:image\/(?:png|jpeg|webp);base64,/.exec(url);
    if (image || !prefix || url.length === prefix[0].length || /[^A-Za-z0-9+/=]/.test(url.slice(prefix[0].length))) unsupported();
    image = url;
  }
  function readContent(content) {
    if (typeof content === "string") { texts.push(content); return; }
    if (!Array.isArray(content)) unsupported();
    for (const part of content) {
      if (typeof part?.text === "string" && (!part.type || ["text", "input_text"].includes(part.type))) texts.push(part.text);
      else if (part?.type === "image_url") addImage(part.image_url?.url);
      else if (part?.type === "input_image") addImage(part.image_url);
      else if (part?.type === "image" && part.source?.type === "base64") {
        addImage("data:" + part.source.media_type + ";base64," + part.source.data);
      } else if (part?.inlineData || part?.inline_data) {
        const data = part.inlineData || part.inline_data;
        addImage("data:" + (data.mimeType || data.mime_type) + ";base64," + data.data);
      } else unsupported();
    }
  }
  if (body.system !== undefined) readContent(body.system);
  if (body.instructions !== undefined) readContent(body.instructions);
  if (body.systemInstruction !== undefined) readContent(body.systemInstruction.parts);
  if (typeof body.input === "string") readContent(body.input);
  else {
    const messages = body.messages ?? body.input ?? body.contents;
    if (!Array.isArray(messages)) unsupported();
    for (const message of messages) readContent(message.content ?? message.parts);
  }
  if (!!image !== expectImage || (!image && !texts.some(text => text.length))) unsupported();
  return {text: texts.join("\n\n"), image};
}

// Your own list of words that never leave this device, on top of what the scan finds.
function mountShieldAlwaysHide({el, request, active, changed}) {
  const panel = el("hide"), terms = el("hide-terms"), save = el("hide-save"), status = el("hide-status");
  async function run(body, done) {
    save.disabled = true;
    status.textContent = "";
    try {
      const result = await request("always-hide", body);
      if (!active()) return;
      terms.value = result.terms.join("\n");
      terms.disabled = false;
      done?.();
    } catch (error) {
      if (active()) status.textContent = error.message || T("The list is unavailable.");
    } finally {
      if (active()) save.disabled = terms.disabled;
    }
  }
  panel.ontoggle = () => { if (panel.open && terms.disabled) run({}); };
  save.onclick = () => run({terms: terms.value.split("\n")}, () => {
    status.textContent = T("List saved.");
    changed();  // a copy prepared with the old list has to be prepared again
  });
}

function mountShieldCustom({el, request, active, discard, imageEditor, options, protection}) {
  const field = name => el("custom-" + name);
  const source = el("text"), text = field("text"), scan = field("scan"), include = field("include-image");
  const prepare = field("prepare"), preview = field("preview"), confirm = field("confirm");
  const provider = field("provider"), model = field("model"), review = field("review"), raw = field("raw");
  const img = field("final-image"), status = field("status"), prepStatus = field("prep-status");
  const recheck = field("recheck");
  let providers = [];
  let prepRevision = 0, revision = 0;
  let preparing = false, previewing = false, sending = false;
  let token = null, wire = "", expiryTimer = null, expiresAt = 0;
  let sendAllowed = false;
  let labels = {}, reviewLabels = {};  // label -> your words, for this draft and for the request under review
  let wirePage = 0;
  const pageSize = 8192;
  const current = id => active() && revision === id;
  const readyImage = () => imageEditor()?.ready?.() === true;

  function sync() {
    prepare.disabled = preparing || !source.value.trim();
    field("copy").hidden = text.disabled || !text.value.trim();
    const selected = providers.find(p => p.id === provider.value)?.models?.find(m => m.id === model.value);
    const textOnly = selected?.images === false;
    include.disabled = !include.checked && (!readyImage() || textOnly);
    field("image-status").textContent = textOnly ? (include.checked ? T("Clear the image checkbox or choose an image-capable model.") : T("This model accepts text only.")) :
      readyImage() ? T("Leave the text copy blank for an image-only request.") :
      imageEditor()?.hasImage?.() ? T("Finish editing or choose another image to include it.") : T("Choose an image in Image masks to include it.");
    preview.disabled = preparing || previewing || sending || !provider.value || !model.value ||
      (include.checked ? (textOnly || !readyImage()) : !text.value.trim());
    recheck.hidden = !include.checked || !imageEditor()?.editingReviewed?.();
    recheck.disabled = preview.disabled;
  }
  function clearReview() {
    revision++;
    previewing = false;
    if (expiryTimer !== null) clearTimeout(expiryTimer);
    expiryTimer = null;
    expiresAt = 0;
    discard(token);
    token = null;
    wire = "";
    reviewLabels = {};
    sendAllowed = false;
    field("open-library").hidden = true;
    review.hidden = confirm.disabled = true;
    raw.open = false;
    showWirePage(0);
    if (img.hasAttribute?.("src")) img.removeAttribute("src");
    field("visual").hidden = true;
    field("actual").checked = false;
    field("result").hidden = true;
    for (const id of ["final-text", "final-provider", "final-model", "endpoint", "permission", "expiry", "image-notice", "answer"]) field(id).textContent = "";
  }
  function showLabels() {
    const rows = Object.entries(labels);
    field("labels").hidden = !rows.length;
    field("label-list").replaceChildren(...rows.flatMap(row => row.map((value, i) => {
      const cell = document.createElement(i ? "dd" : "dt");
      cell.textContent = value;
      return cell;
    })));
  }
  function restoreLabels(answer, known) {
    return String(answer).replace(/\[[A-Z]+_\d+\]/g, label => Object.hasOwn(known, label) ? known[label] : label);
  }
  function expireReview() {
    const restoreFocus = review.contains(document.activeElement);
    clearReview();
    status.textContent = T("Preview expired. Preview again to send.");
    sync();
    if (restoreFocus) preview.focus();
  }
  function changed() {
    const wasReviewing = previewing || !review.hidden;
    clearReview();
    status.textContent = sending ? T("The confirmed request is in progress. Preview your changes separately.") :
      wasReviewing ? T("Draft changed. Preview the request again.") : "";
    sync();
  }
  function sourceChanged() {
    const hadDraft = preparing || !text.disabled;
    prepRevision++;
    preparing = false;
    text.value = "";
    text.disabled = true;
    labels = {};
    showLabels();
    prepStatus.textContent = hadDraft ? T("Prepare again to use the current private text.") : "";
    changed();
  }
  function imageChanged() {
    if (!active()) return;
    if (!imageEditor()?.hasImage?.()) include.checked = false;
    changed();
  }

  scan.onchange = sourceChanged;
  text.oninput = include.onchange = model.onchange = changed;
  provider.onchange = () => {
    fillShieldModels(model, providers.find(p => p.id === provider.value), options);
    changed();
  };
  prepare.onclick = async () => {
    if (!active() || preparing || !source.value.trim()) return;
    sourceChanged();
    const id = prepRevision;
    preparing = true;
    const smart = scan.value === "gemma";
    prepStatus.textContent = smart ? T("Checking with rules and on-device review…") : T("Checking local rules…");
    sync();
    try {
      const result = await request("custom-redact", {text: source.value, smart});
      if (!active() || id !== prepRevision) return;
      if (typeof result.text !== "string") throw new Error(T("The local scan returned no editable text."));
      text.value = result.text;
      text.disabled = false;
      labels = result.replaced || {};
      showLabels();
      prepStatus.textContent = [Tn(result.count, "{count} personal detail hidden.", "{count} personal details hidden."), result.notice].filter(Boolean).join(" ");
      text.focus();
    } catch (error) {
      if (active() && id === prepRevision) prepStatus.textContent = error.message || T("Local preparation failed.");
    } finally {
      if (active() && id === prepRevision) { preparing = false; sync(); }
    }
  };

  field("copy").onclick = async () => {
    const id = prepRevision;
    let message = T("Copied. Read it through before you paste it.");
    try { await navigator.clipboard.writeText(text.value); }
    catch { message = T("Couldn’t copy. Select the text and copy it yourself."); }
    if (active() && id === prepRevision) prepStatus.textContent = message;
  };

  // Inline images can make the wire several MiB long. Render only the inspected page.
  function showWirePage(page) {
    const count = raw.open ? Math.ceil(wire.length / pageSize) : 0;
    wirePage = Math.max(0, Math.min(page, count - 1));
    const boundary = index => {
      const offset = index * pageSize;
      const code = wire.charCodeAt(offset);
      return code >= 0xdc00 && code <= 0xdfff ? offset - 1 : offset;
    };
    const output = field("wire");
    output.textContent = count ? wire.slice(boundary(wirePage), boundary(wirePage + 1)) : "";
    output.scrollTop = 0;
    field("wire-nav").hidden = count < 2;
    field("wire-page").textContent = count > 1 ? `Page ${wirePage + 1} of ${count}` : "";
    field("wire-prev").disabled = wirePage === 0;
    field("wire-next").disabled = wirePage + 1 >= count;
  }
  raw.ontoggle = () => { if (active()) showWirePage(0); };
  field("wire-prev").onclick = () => showWirePage(wirePage - 1);
  field("wire-next").onclick = () => showWirePage(wirePage + 1);
  field("open-library").onclick = () => {
    if (!active()) return;
    el("library").open = true;
    el("provider").focus();
  };
  field("dismiss").onclick = () => {
    if (!active()) return;
    clearReview();
    status.textContent = T("Preview dismissed.");
    sync();
    preview.focus();
  };
  field("edit-image").onclick = () => {
    if (!active() || review.hidden || field("visual").hidden || !readyImage()) return;
    try {
      // The editor copies the decoded image synchronously and calls imageChanged,
      // which retires this token and clears the outgoing body before returning.
      const frame = field("image-frame");
      imageEditor().editReviewed(img, {actual: field("actual").checked, left: frame.scrollLeft, top: frame.scrollTop});
      status.textContent = T("Preview closed for masking. Recheck to review the new request.");
    } catch (error) {
      clearReview();
      status.textContent = error.message || T("Preview again to edit the image.");
      sync();
      preview.focus();
    }
  };
  field("omit-image").onclick = () => {
    if (!active() || review.hidden || !include.checked) return;
    include.checked = false;
    changed();
    status.textContent = text.value.trim() ? T("Image left out. Preview again to review the text-only request.") :
      T("Image left out. Add a text question to prepare a text-only request.");
    (preview.disabled ? (text.disabled ? source : text) : preview).focus();
  };
  recheck.onclick = () => { if (!recheck.hidden && !recheck.disabled) return preview.onclick(); };
  preview.onclick = async () => {
    if (!active() || preview.disabled) return;
    clearReview();
    const id = revision, withImage = include.checked;
    previewing = true;
    sync();
    status.textContent = T("Preparing the exact request on this device…");
    try {
      const body = {provider: provider.value, model: model.value, text: text.value};
      if (withImage) {
        body.image = await imageEditor().snapshot();
        if (!current(id)) return;
        if (!readyImage() || !body.image) throw new Error(T("Finish editing the image, then preview again."));
      }
      const result = await request("custom-preview", body);
      if (!current(id)) { discard(result.token); return; }
      token = typeof result.token === "string" ? result.token : null;
      const imageChecked = !withImage || result.image_verification === "checked";
      if (!imageChecked && token) {
        discard(token);
        token = null;
      }
      sendAllowed = imageChecked && result.send_allowed === true && result.confirmable !== false &&
        !!token && protection() !== "unavailable";
      if (!result.endpoint || !result.provider || !result.model ||
          typeof result.body !== "string" || (token && !(Number.isFinite(result.expires_in) && result.expires_in > 0))) {
        throw new Error(T("Incomplete request preview."));
      }
      const outgoing = shieldOutgoingContent(result.body, withImage);
      wire = result.body;
      reviewLabels = {...labels, ...result.replaced};
      field("final-provider").textContent = result.provider;
      field("final-model").textContent = result.model;
      field("endpoint").textContent = "POST " + result.endpoint;
      field("final-text").textContent = outgoing.text;
      field("visual").hidden = !withImage;
      if (token) {
        expiresAt = Date.now() + result.expires_in * 1000;
        field("expiry").textContent = "Preview expires at " + new Date(expiresAt).toLocaleTimeString() + ".";
        expiryTimer = setTimeout(() => { if (current(id)) expireReview(); }, result.expires_in * 1000);
      }
      if (withImage) {
        const count = result.face_count;
        field("image-notice").textContent = [
          Number.isInteger(count) ? count + (count === 1 ? " face detected." : " faces detected.") : "",
          result.image_notice
        ].filter(Boolean).join(" ");
        img.src = outgoing.image;
        await img.decode();
        if (!current(id)) return;
      }
      review.hidden = false;
      confirm.disabled = !sendAllowed;
      field("permission").textContent = sendAllowed ? "" : !imageChecked ?
        T("Local preview only. The image could not be verified for sending. Mask the missed detail and recheck, or leave the image out.") :
        protection() === "unavailable" ?
        T("Local preview only. Sending is disabled while Shield status is unavailable.") :
        result.held === "image" ? T("Pictures stay on this device while Shield is on. Leave the image out to send the text.") :
        result.held === "destination" ? T("With Shield on, questions go only to the listed cloud providers. This server may forward a request elsewhere.") :
        result.held === "text" ? [T("Not sent. The on-device check for names didn’t finish, so Shield is keeping this here. Try the preview again."), result.text_notice].filter(Boolean).join(" ") :
        T("Local preview only. Preview again to send.");
      field("open-library").hidden = sendAllowed || protection() !== "protected";
      field("review-title").focus();
      status.textContent = T("Review the recipient and outgoing content below.");
    } catch (error) {
      if (current(id)) {
        clearReview();
        status.textContent = error.message || T("Shield could not prepare this preview.");
        sync();
      }
    } finally {
      if (current(id)) { previewing = false; sync(); }
    }
  };
  confirm.onclick = async () => {
    if (!active() || protection() === "unavailable" || !sendAllowed || !token || confirm.disabled || sending) return;
    if (Date.now() >= expiresAt) { expireReview(); return; }
    const reviewed = token, known = reviewLabels;
    token = null;
    sending = true;
    clearReview();
    const id = revision;
    status.textContent = T("Sending the reviewed request once…");
    sync();
    try {
      const result = await request("confirm", {token: reviewed});
      if (!current(id)) return;
      field("answer").textContent = restoreLabels(result.text, known);
      field("result").hidden = false;
      status.textContent = T("Request complete.");
    } catch (error) {
      if (current(id)) status.textContent = (error.message || T("Request failed.")) + " Preview again to make another attempt.";
    } finally {
      sending = false;
      if (active()) {
        if (!current(id)) status.textContent = T("Draft changed. Preview the current request to continue.");
        sync();
      }
    }
  };

  return {
    setProviders(items) {
      providers = items;
      provider.insertAdjacentHTML("beforeend", options(items));
      sync();
    },
    imageChanged, sourceChanged,
    policyChanged() {
      const hadReview = previewing || !review.hidden;
      clearReview();
      if (hadReview) status.textContent = T("Protection changed. Preview the request again.");
      sync();
    },
    dispose() {
      prepRevision++;
      clearReview();
      labels = {};
      showLabels();
      text.value = prepStatus.textContent = status.textContent = field("image-status").textContent = "";
      include.checked = false;
    }
  };
}

