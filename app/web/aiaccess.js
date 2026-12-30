"use strict";
// Capy Shield › AI apps: let Claude Desktop and other MCP apps search Capy's memory, one approved request at a time.
// Requests waiting for an answer show at the top of Capy Shield; the settings and the full log are below them.

const AI_ACCESS_DECISIONS = {
  allowed: "Allowed", denied: "Denied", expired: "No answer", busy: "Too many at once", locked: "Capy locked", failed: "Search failed"
};

function aiAccessDecision(decision) {
  return T(AI_ACCESS_DECISIONS[decision] || "Denied");
}

function mountAiAccess(container) {
  container.innerHTML = `<div class="ai-pending" data-pending aria-live="assertive"></div>
    <details class="pref utility-client glass-surface" data-settings><summary>${TH("Let AI apps search your memory")}</summary>
    <p>${TH("Claude Desktop and other AI apps that support MCP can search your screen history, files and meeting notes. Each search waits for you to press Allow here, Capy must be unlocked, and nothing can be changed or deleted. While Shield is on, personal details in the results are swapped for labels: contact details, account numbers, passwords, your Always hide list and the people from your meetings, unless the search names them. Other names can still show.")}</p>
    <p data-state role="status"></p>
    <div class="row">
      <button type="button" class="btn primary" data-claude hidden>${TH("Connect Claude Desktop")}</button>
      <button type="button" class="btn" data-other>${TH("Set up another app")}</button>
      <button type="button" class="btn" data-off hidden>${TH("Turn off")}</button>
    </div>
    <p data-note role="status"></p>
    <div data-config hidden><p class="muted">${TH("Add this to the app’s MCP settings. It contains a key: anyone with it can ask you for searches, so keep it private. Setting up another app replaces this key.")}</p>
      <textarea class="glass-inset" data-json rows="9" readonly spellcheck="false" aria-label="${TH("MCP settings for another app")}"></textarea></div>
    <h3>${TH("Requests")}</h3>
    <div data-log></div>
    <button type="button" class="btn sm" data-clear hidden>${TH("Clear this list")}</button>
  </details>`;
  const $q = sel => container.querySelector(sel);
  const pending = $q("[data-pending]"), state = $q("[data-state]"), note = $q("[data-note]");
  const claude = $q("[data-claude]"), other = $q("[data-other]"), off = $q("[data-off]");
  const config = $q("[data-config]"), json = $q("[data-json]"), log = $q("[data-log]"), clear = $q("[data-clear]");
  let timer = 0, busy = false, last = null;
  const request = (action, body = {}) => capyToolRequest("shield", action, body);

  function when(seconds) {
    const date = new Date(seconds * 1000);
    return new Date().toDateString() === date.toDateString()
      ? date.toLocaleTimeString([], {hour: "numeric", minute: "2-digit"})
      : date.toLocaleString([], {month: "short", day: "numeric", hour: "numeric", minute: "2-digit"});
  }

  function renderPending(rows) {
    pending.replaceChildren(...rows.map(r => {
      const card = document.createElement("section");
      card.className = "mrec glass-surface ai-request";
      card.setAttribute("aria-label", T("Request from {app}", {app: r.client}));
      const head = document.createElement("h2");
      head.textContent = T("{app} wants to search your {what}", {app: r.client, what: T(r.what).toLowerCase()});
      const query = document.createElement("p");
      query.className = "ai-query";
      query.textContent = "“" + r.query + "”";
      const scope = document.createElement("p");
      scope.className = "muted";
      const parts = [];
      if (r.app) parts.push(T("only in {app}", {app: r.app}));
      if (r.days) parts.push(Tn(r.days, "only the last day", "only the last {count} days"));
      const left = Math.max(0, Math.round(r.expires - Date.now() / 1000));
      parts.push(T("{seconds} s left to answer. No answer means no.", {seconds: left}));
      scope.textContent = parts.join(" · ");
      const row = document.createElement("div");
      row.className = "row";
      const allow = document.createElement("button");
      allow.className = "btn primary";
      allow.textContent = T("Allow once");
      const deny = document.createElement("button");
      deny.className = "btn";
      deny.textContent = T("Deny");
      allow.onclick = () => decide(r.id, true, allow, deny);
      deny.onclick = () => decide(r.id, false, allow, deny);
      row.append(allow, deny);
      card.append(head, query, scope, row);
      return card;
    }));
  }

  function renderLog(rows) {
    clear.hidden = !rows.length;
    if (!rows.length) {
      log.innerHTML = `<p class="muted">${TH("No AI app has asked yet.")}</p>`;
      return;
    }
    const table = document.createElement("table");
    table.className = "ai-log";
    table.innerHTML = `<thead><tr><th scope="col">${TH("App")}</th><th scope="col">${TH("Searched")}</th><th scope="col">${TH("For")}</th>` +
      `<th scope="col">${TH("Your answer")}</th><th scope="col">${TH("When")}</th></tr></thead><tbody></tbody>`;
    const body = table.querySelector("tbody");
    for (const r of rows) {
      const tr = document.createElement("tr");
      const answer = aiAccessDecision(r.decision) + (r.decision === "allowed" ? " · " + Tn(r.results, "{count} result", "{count} results") : "");
      for (const text of [r.client, T(r.what), r.query, answer, when(r.ts)]) {
        const td = document.createElement("td");
        td.textContent = text;
        tr.append(td);
      }
      body.append(tr);
    }
    log.replaceChildren(table);
  }

  function render(s) {
    last = s;
    renderPending(s.pending || []);
    const cd = s.claude_desktop || {};
    state.textContent = s.enabled
      ? (cd.connected ? T("On. Claude Desktop is connected. Restart Claude Desktop if Capy’s tools don’t show yet.") : T("On. Apps you set up can ask to search."))
      : T("Off. No AI app can search Capy.");
    claude.hidden = !cd.installed;
    claude.textContent = cd.connected ? T("Reconnect Claude Desktop") : T("Connect Claude Desktop");
    off.hidden = !s.enabled;
    if (!s.enabled) config.hidden = true;
    renderLog(s.log || []);
  }

  async function refresh() {
    clearTimeout(timer);
    if (!container.isConnected) return;
    try {
      if (!busy) render(await request("ai-status"));
    } catch (e) {
      if (!container.isConnected) return;
      note.textContent = e.message;
    }
    if (!container.isConnected) return;
    // Faster while something is waiting for an answer; a new request also opens this view.
    timer = setTimeout(refresh, last && (last.pending || []).length ? 1000 : 3000);
  }

  async function decide(id, allow, ...buttons) {
    buttons.forEach(b => b.disabled = true);
    try {
      const result = await request("ai-decide", {id, allow});
      if (container.isConnected) renderPending(result.pending || []);
    } catch (e) {
      if (container.isConnected) note.textContent = e.message;
    }
    refresh();
  }

  async function act(action, after) {
    busy = true;
    [claude, other, off].forEach(b => b.disabled = true);
    note.textContent = "";
    try {
      const result = await request(action);
      if (!container.isConnected) return;
      after(result);
    } catch (e) {
      if (container.isConnected) note.textContent = e.message;
    } finally {
      busy = false;
      [claude, other, off].forEach(b => b.disabled = false);
      refresh();
    }
  }

  claude.onclick = () => act("ai-connect-claude", () => {
    config.hidden = true;
    note.textContent = T("Claude Desktop is set up. Quit and reopen Claude Desktop, then ask it about something you saw, a file or a meeting.");
  });
  other.onclick = () => act("ai-connect", result => {
    json.value = JSON.stringify(result.config, null, 2);
    config.hidden = false;
    json.focus();
    json.select();
    note.textContent = T("A new key was made. Apps set up earlier need these settings again.");
  });
  off.onclick = () => act("ai-off", result => {
    config.hidden = true;
    json.value = "";
    note.textContent = result.removed_from_claude ? T("Turned off and removed from Claude Desktop.") : T("Turned off. Apps you set up can no longer ask.");
  });
  clear.onclick = () => act("ai-clear-log", () => { note.textContent = T("The list of requests was cleared."); });
  refresh();
}
