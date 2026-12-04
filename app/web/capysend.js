"use strict";

async function showCapySend() {
  setNav("capysend");
  main.innerHTML = `<section class="hub capytools" id="capy-send">
    <style>
      #capy-send :is([tabindex],select):focus-visible {outline:2px solid var(--accent);outline-offset:2px}
      #capy-send .send-fields {display:flex;align-items:end;flex-wrap:wrap;gap:10px;margin:10px 0}
      #capy-send .send-fields label {display:grid;gap:4px;max-width:100%;min-width:0}
      #capy-send .send-fields :is(input,select) {width:100%;min-width:0}
      #capy-send .send-fields input[type=number] {width:7em}
      #capy-send .send-fields p {flex-basis:100%;margin:0}
      #capy-send :is([data-review],[data-offer]):empty {display:none}
      #capy-send :is([data-review],[data-offer]):not(:empty) {padding:12px;border-radius:10px}
    </style>
    <h1 tabindex="-1">Capy Send</h1>
    <p class="muted">Transfer files with an encrypted LocalSend v2 device on your LAN.</p>
    <p role="status" aria-live="polite" data-message></p>
    <button class="btn" data-action="retry" hidden>Retry transfer status</button>
    <section class="mrec glass-surface" aria-labelledby="send-receive-title">
    <h2 id="send-receive-title">Receive files</h2>
    <div class="rows send-fields" data-start>
      <label>Listen on <select class="glass-inset" data-interfaces aria-label="Local network interface"></select></label>
      <label data-manual hidden>Private IPv4 address <input class="glass-inset" data-bind placeholder="192.168.1.20" spellcheck="false"></label>
      <label>Port <input class="glass-inset" data-port type="number" min="1" max="65535" value="53317"></label>
      <button class="btn" data-action="start">Start listening</button>
      <p class="muted">Choose the local address on the same Wi-Fi or Ethernet network as the other device.</p>
    </div>
    <div class="rows" data-listener></div>
    <div class="rows glass-raised" data-offer></div>
    </section>
    <section class="mrec glass-surface" aria-labelledby="send-file-title">
    <h2 id="send-file-title">Send a file</h2>
    <div class="rows send-fields">
      <label>Receiving device IPv4 <input class="glass-inset" data-address placeholder="192.168.1.21" spellcheck="false"></label>
      <label>Port <input class="glass-inset" data-peer-port type="number" min="1" max="65535" value="53317"></label>
      <button class="btn" data-action="connect">Connect to device</button>
    </div>
    <div class="rows send-fields">
      <label>Device <select class="glass-inset" data-peers><option value="">Connect to a device</option></select></label>
      <label>Local file path <input class="glass-inset" data-path type="text" placeholder="Paste the full path" spellcheck="false"></label>
      <button class="btn" data-action="browse">Browse file</button>
      <button class="btn" data-action="preview">Review file</button>
    </div>
    <div class="rows glass-raised" data-review></div><div class="rows" data-job></div>
    </section>
    <p class="muted">Up to 256 MiB per offer. Receiving supports up to 32 regular files per offer and 1 GiB in the inbox.
    Browser downloads, folders, PIN requests and unencrypted devices are unsupported.</p>
  </section>`;
  const root = main.querySelector("#capy-send");
  const el = (key) => root.querySelector("[" + key + "]");
  const request = (action, body = {}) => capyToolRequest("send", action, body);
  const message = (value) => { el("data-message").textContent = value; };
  const bytes = (n) => Number(n).toLocaleString() + " bytes";
  function btn(action, label, id) {
    const transfer = id === undefined ? "" : ' data-transfer="' + esc(String(id)) + '"';
    return '<button class="btn" data-action="' + action + '"' + transfer + '>' + label + "</button>";
  }
  let review = null, state = null, timer, busy = false;
  let draftRevision = 0, statusRevision = 0;
  const actionButton = name => root.querySelector('[data-action="' + name + '"]');
  const pathInput = el("data-path");
  const filePath = () => pathInput.value.trim().replace(/^"(.*)"$/, "$1");
  function syncControls() {
    const unavailable = busy || !state;
    const bind = adapterList.value === "manual" ? el("data-bind").value.trim() : adapterList.value;
    const portReady = key => el(key).value !== "" && el(key).validity.valid;
    actionButton("start").disabled = unavailable || !bind || !portReady("data-port");
    actionButton("connect").disabled = unavailable || !el("data-address").value.trim() || !portReady("data-peer-port");
    actionButton("preview").disabled = unavailable || !peerList.value || !filePath();
    actionButton("retry").disabled = busy;
  }
  function invalidate() {
    ++draftRevision;
    review = null;
    el("data-review").replaceChildren();
  }
  const adapterList = el("data-interfaces");
  adapterList.addEventListener("change", () => { el("data-manual").hidden = adapterList.value !== "manual"; });
  const peerList = el("data-peers");
  peerList.addEventListener("change", invalidate);
  pathInput.addEventListener("input", invalidate);
  root.addEventListener("input", syncControls);
  root.addEventListener("change", syncControls);
  root.querySelector("h1").focus();

  function update(box, html) {
    if (box._capyHtml !== html) {
      box.innerHTML = html;
      box._capyHtml = html;
    }
  }
  function render(s) {
    const oldPeer = state?.peers?.find(p => p.key === peerList.value);
    state = s;
    actionButton("retry").hidden = true;
    el("data-start").hidden = s.running;
    const adapters = s.interfaces || [];
    if (JSON.stringify(adapters) !== adapterList.dataset.signature) {
      const previous = adapterList.value;
      adapterList.replaceChildren(new Option("Choose a local address", ""));
      adapters.forEach(ip => adapterList.add(new Option(ip, ip)));
      adapterList.add(new Option("Enter an address", "manual"));
      adapterList.value = previous === "manual" || adapters.includes(previous) ? previous :
        adapters.length === 1 ? adapters[0] : adapters.length ? "" : "manual";
      adapterList.dataset.signature = JSON.stringify(adapters);
      el("data-manual").hidden = adapterList.value !== "manual";
    }
    const listener = s.running
      ? '<p>Listening on <strong>' + esc(s.address) + ":" + esc(String(s.port)) + "</strong></p>" +
        '<p class="muted">TLS SHA-256 <code>' + esc(s.fingerprint) + "</code></p>" +
        '<p>Save location <code>' + esc(s.inbox) + "</code></p>" +
        (s.received ? "<p>Last received: " + esc(s.received) + "</p>" : "") +
        (s.address.startsWith("127.") ? "" : s.discovering ? "<p>Discovering devices on this LAN…</p>" :
          btn("announce", "Discover devices for 30 seconds") + "<p class='muted'>For two Capy devices, choose Discover on both within 30 seconds.</p>") + " "
      : '<p class="muted">Listener off</p>';
    update(el("data-listener"), listener + (s.fingerprint ? btn("stop", "Stop Capy Send") : ""));
    const offer = s.offer;
    let offerHTML = "";
    if (offer) {
      offerHTML = "<h3>" + (offer.state === "pending" ? "Incoming offer" : "Receiving files") + "</h3><p>" +
        esc(offer.alias) + " · " + esc(offer.address) + "</p><p>TLS SHA-256 <code>" + esc(offer.fingerprint) +
        "</code></p><ul>" + offer.files.map(f => "<li>" + esc(f.name) + " · " + bytes(f.size) + "</li>").join("") + "</ul>";
      offerHTML += offer.state === "pending"
        ? btn("accept", "Accept these files", offer.id) + " " + btn("decline", "Decline", offer.id)
        : "<p>" + Number(offer.completed) + " of " + offer.files.length + " saved</p>" + btn("cancel", "Cancel remaining files", offer.id);
    }
    update(el("data-offer"), offerHTML);
    const peers = s.peers || [];
    const prev = peerList.value;
    const signature = JSON.stringify(peers);
    if (signature !== peerList.dataset.signature) {
      peerList.replaceChildren(new Option("Select a device", ""));
      peers.forEach(p => peerList.add(new Option(p.alias + " · " + p.key, p.key)));
      peerList.value = peers.some(p => p.key === prev) ? prev : peers.length === 1 ? peers[0].key : "";
      peerList.dataset.signature = signature;
      const selected = peers.find(p => p.key === peerList.value);
      if (peerList.value !== prev || oldPeer?.fingerprint !== selected?.fingerprint || oldPeer?.alias !== selected?.alias) invalidate();
    }
    const j = s.job;
    update(el("data-job"), j ? "<h3>" + esc(j.name) + "</h3><p>" + esc(j.message) + " · " +
      bytes(j.sent) + " of " + bytes(j.size) + "</p>" + (j.state === "sending" ? btn("cancel-send", "Cancel send", j.id) : "") : "");
  }
  async function refresh() {
    if (!root.isConnected) return;
    const id = ++statusRevision;
    try {
      const s = await request("status");
      if (root.isConnected && id === statusRevision) render(s);
    } catch (error) {
      if (!root.isConnected || id !== statusRevision) return;
      state = null;
      invalidate();
      for (const key of ["data-offer", "data-listener", "data-job"]) update(el(key), "");
      actionButton("retry").hidden = false;
      message(error.message || "Transfer status is unavailable.");
    } finally {
      if (root.isConnected && id === statusRevision) syncControls();
    }
  }
  function schedule() {
    clearTimeout(timer);
    if (!root.isConnected || (!state?.running && state?.job?.state !== "sending")) return;
    timer = setTimeout(async () => {
      if (!root.isConnected || busy) return;
      if (!document.hidden) await refresh();
      schedule();
    }, 1800);
  }
  root.addEventListener("click", async (event) => {
    const button = event.target.closest("button[data-action]");
    if (!root.isConnected || !button || button.disabled || busy) return;
    const action = button.dataset.action;
    busy = true;
    ++statusRevision;
    syncControls();
    button.disabled = true;
    clearTimeout(timer);
    message("");
    try {
      if (action === "retry") {
        message("Reading transfer status…");
      } else if (action === "start") {
        const ip = adapterList.value === "manual" ? el("data-bind").value.trim() : adapterList.value;
        if (!ip) throw new Error("Choose a local address first.");
        await request(action, {address: ip, port: el("data-port").value});
      } else if (action === "connect") {
        invalidate();
        const {peer} = await request(action, {address: el("data-address").value.trim(), port: el("data-peer-port").value});
        await refresh();
        if (!state || !root.isConnected) return;
        peerList.value = peer.key;
        message("Connected to " + peer.alias);
      } else if (action === "browse") {
        const id = draftRevision;
        const {path} = await request("pick-file");
        if (!root.isConnected || id !== draftRevision) return;
        if (typeof path === "string" && path) {
          invalidate();
          el("data-path").value = path;
        }
      } else if (action === "preview") {
        const path = filePath();
        const peer = peerList.value;
        invalidate();
        const id = draftRevision;
        const result = await request(action, {path, peer});
        if (!root.isConnected || id !== draftRevision || path !== filePath() || peer !== peerList.value) return;
        review = result;
        el("data-review").innerHTML = '<h3 tabindex="-1">Confirm transfer</h3><p>' + esc(path) + " · " + bytes(review.size) +
          "</p><p>To " + esc(review.peer.alias) + " · " + esc(review.peer.key) + "</p><p>Verify the device's TLS SHA-256 " +
          "<code>" + esc(review.peer.fingerprint) + "</code></p>" + btn("send", "Send this file") + " " + btn("dismiss", "Dismiss review");
        el("data-review").querySelector("h3").focus();
      } else if (action === "dismiss") {
        invalidate();
        pathInput.focus();
      } else if (action === "send" && review) {
        const selection = review.selection;
        invalidate();
        await request(action, {selection, confirmed: true});
      } else if (["accept", "decline", "cancel"].includes(action) && state.offer) {
        if (button.dataset.transfer === state.offer.id) await request(action, {id: button.dataset.transfer});
      } else if (action === "cancel-send" && state.job) {
        if (button.dataset.transfer === state.job.id) await request(action, {id: button.dataset.transfer});
      } else if (action === "stop" || action === "announce") {
        await request(action);
        if (action === "stop") invalidate();
        else message("Looking for LocalSend devices on the selected LAN.");
      }
    } catch (error) {
      message(error.message || "Capy Send could not complete the action.");
    } finally {
      if (root.isConnected) {
        await refresh();
        busy = false;
        button.disabled = false;
        syncControls();
        if (action === "retry" && state) {
          message("Transfer status updated.");
          root.querySelector("h1").focus();
        } else if (document.activeElement === document.body) {
          if (!state) actionButton("retry").focus();
          else if (button.isConnected && !button.disabled) button.focus();
        }
        schedule();
      }
    }
  });
  syncControls();
  await refresh();
  schedule();
}

