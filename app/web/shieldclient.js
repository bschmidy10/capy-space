"use strict";
function mountShieldClient(container) {
  const base = location.origin + "/shield/v1";
  container.innerHTML = '<details class="pref utility-client glass-surface"><summary>Connect a local chat client</summary>' +
    '<p>Use Capy’s on-device model from a text-only OpenAI-compatible client. Disable the client’s tools, cloud fallback, and telemetry separately. Other apps control their own network traffic.</p>' +
    '<dl><dt>Base URL</dt><dd><code data-base></code></dd><dt>Model</dt><dd><code>capy-private</code></dd></dl>' +
    '<button type="button" class="btn" data-create>Create client key</button> <button type="button" class="btn" data-revoke hidden>Revoke key</button>' +
    '<p data-note role="status"></p><input class="glass-inset" data-key hidden readonly autocomplete="off" aria-label="Local client key"></details>';
  container.querySelector("[data-base]").textContent = base;
  const create = container.querySelector("[data-create]"), revoke = container.querySelector("[data-revoke]");
  const field = container.querySelector("[data-key]"), note = container.querySelector("[data-note]");
  function render(enabled) {
    create.textContent = enabled ? "Replace client key" : "Create client key";
    revoke.hidden = !enabled;
    note.textContent = enabled ? "Key active until revoked or Capy restarts. Capy must be unlocked." : "Local client access is off.";
  }
  async function act(action) {
    create.disabled = revoke.disabled = true;
    try {
      const result = await capyToolRequest("shield", action, {});
      if (!container.isConnected) return;
      render(!!result.key || !!result.enabled);
      field.hidden = !result.key;
      field.value = result.key || "";
      if (result.key) { field.focus(); field.select(); }
    } catch (e) { if (container.isConnected) note.textContent = e.message; }
    finally { create.disabled = revoke.disabled = false; }
  }
  create.onclick = () => act("client-key");
  revoke.onclick = () => act("client-revoke");
  act("client-status");
}
