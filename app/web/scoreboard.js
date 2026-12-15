"use strict";

// A reopened plugin waits for an earlier Apply before reading the saved subscriptions.
let scoreboardSave = null;

async function showScoreboard() {
  setNav("capyplugins");
  const navigation = navRevision;
  const leagues = ["nfl", "nba", "nhl", "mlb", "wnba"];
  main.innerHTML = `<section class="capytools" id="sports-scores" aria-labelledby="sports-title">
    <style>
      #sports-scores {max-width:58rem;min-width:0}
      #sports-scores h2 {font-size:1.2rem;color:var(--text);text-transform:none}
      #sports-scores .mrec {margin:12px 0}
      #sports-scores fieldset {margin:0;padding:0;border:0;min-width:0}
      #sports-scores legend,#sports-scores h3 {font-size:1rem;font-weight:650;color:var(--text)}
      #sports-scores .sports-options {display:flex;flex-wrap:wrap;gap:8px;margin:12px 0}
      #sports-scores .sports-options label {display:inline-flex;align-items:center;gap:6px;
        padding:5px 10px;border:1px solid var(--space-rim);border-radius:8px;cursor:pointer}
      #sports-scores .sports-options label:has(:checked) {border-color:var(--accent)}
      #sports-scores input {accent-color:var(--accent2)}
      #sports-scores :focus-visible {outline:2px solid var(--accent);outline-offset:2px}
      #sports-scores button:disabled {opacity:.55}
      #sports-scores .sports-games {padding:0;list-style:none;margin:0}
      #sports-scores .sports-games li {border-top:1px solid var(--line);padding:10px 0}
      #sports-scores .sports-meta {display:flex;flex-wrap:wrap;align-items:baseline;gap:3px 12px}
      #sports-scores h3,#sports-scores .sports-meta p {margin:0}
      #sports-scores .sports-teams {display:grid;grid-template-columns:minmax(0,1fr) auto;gap:2px 12px;margin:6px 0 0}
      #sports-scores .sports-teams dd {margin:0;text-align:right;font-weight:650;font-variant-numeric:tabular-nums}
      #sports-scores .sports-live {color:var(--ok)}
      #sports-scores .sports-failure {color:var(--text);border-inline-start:3px solid var(--warn);padding-inline-start:8px}
    </style>
    <button class="btn" type="button" data-back>‹ Back to Plugins</button>
    <h1 id="sports-title" tabindex="-1">Sports Scores</h1>
    <section class="mrec glass-surface" aria-label="Scoreboard settings">
      <fieldset disabled aria-describedby="sports-privacy"><legend>League subscriptions</legend>
        <p class="muted" id="sports-privacy">ESPN receives requests for your subscribed leagues about once a minute around live games and every 15 minutes when idle. Your questions stay on this device. Clear all leagues and choose Apply to stop requests.</p>
        <div class="sports-options">${leagues.map(id => `<label class="glass-inset"><input type="checkbox" value="${id}">${id.toUpperCase()}</label>`).join("")}</div>
      </fieldset>
      <div class="row"><button type="button" class="btn go" data-apply disabled>Apply</button>
        <button type="button" class="btn" data-retry hidden>Reload saved subscriptions</button>
        <span class="muted" role="status" data-notice>Loading subscriptions…</span></div>
    </section>
    <h2>Cached scores</h2>
    <p class="muted">While this page is visible, it checks the local scores cache every 25 seconds.</p>
    <div data-feed aria-busy="true"></div>
  </section>`;
  const root = main.firstElementChild;
  const find = selector => root.querySelector(selector);
  const fields = find("fieldset"), apply = find("[data-apply]"), notice = find("[data-notice]");
  const feed = find("[data-feed]"), boxes = [...fields.querySelectorAll("input")];
  const request = (action, body = {}) => capyToolRequest("plugins", "sports-" + action, body);
  let status = null, feedRevision = 0, disposed = false;
  let follows = null;
  let pollTimer = null, reading = false, lastMarkup = null;
  const offMessage = "Subscriptions are off. Choose a league and apply to start receiving scores.";
  const mounted = () => !disposed && navigation === navRevision && root.isConnected && main.contains(root);
  const active = () => mounted() && !document.querySelector(".lockov");
  const selected = () => boxes.filter(box => box.checked).map(box => box.value);
  const events = new AbortController();
  if (window.chrome?.webview?.platform === "macos") {
    api("/api/activity/follow").then(result => {
      if (active() && result.available && Array.isArray(result.games)) follows = new Set(result.games);
    }).catch(() => {});
  }
  feed.addEventListener("click", async event => {
    const button = event.target.closest("[data-follow-game]");
    if (!button || !active() || !follows) return;
    const key = button.dataset.followGame;
    button.disabled = true;
    try {
      const result = await api("/api/activity/follow", {game:key, follow:!follows.has(key)});
      if (!active() || !Array.isArray(result.games)) return;
      follows = new Set(result.games);
      const following = follows.has(key);
      button.setAttribute("aria-pressed", String(following));
      button.textContent = following ? "Following game" : "Follow game";
      notice.textContent = following ? "Capy will notify you when this game has a confirmed final." : "Game unfollowed.";
    } catch {
      if (active()) notice.textContent = "Couldn’t update this game. Try again.";
    } finally { button.disabled = false; }
  }, {signal:events.signal});
  function dispose() {
    if (disposed) return;
    disposed = true;
    clearTimeout(pollTimer);
    lastMarkup = null;
    observer.disconnect();
    events.abort();
    status = null;
    fields.disabled = apply.disabled = true;
    for (const box of boxes) box.checked = false;
    feed.replaceChildren();
    root.replaceChildren();
  }
  function lock() {
    if (!mounted()) return;
    dispose();
    utilityLockScreen("capyplugins");
  }
  const observer = new MutationObserver(() => {
    if (!mounted()) dispose();
    else if (!active()) lock();
  });
  observer.observe(main, {childList:true});
  observer.observe(document.body, {childList:true});
  const nav = document.querySelector('.nav [data-nav="capyplugins"]');
  if (nav) observer.observe(nav, {attributes:true, attributeFilter:["class"]});
  document.querySelector("#lockBtn")?.addEventListener("click", lock, {signal:events.signal});
  window.addEventListener("pagehide", event => {
    dispose();
    if (event.persisted) window.addEventListener("pageshow", () => {
      if (navigation === navRevision && main.contains(root)) openCapyUtility("capyplugins");
    }, {once:true});
  }, {signal:events.signal});
  find("[data-back]").onclick = async () => {
    if (!active()) return;
    dispose();
    await openCapyUtility("capyplugins");
    main.querySelector('#plugin-tools [data-plugin="sports-scores"]')?.focus();
  };

  function syncControls() {
    fields.disabled = !status || !!scoreboardSave;
    apply.disabled = fields.disabled || boxes.every(box => box.checked === status.leagues.includes(box.value));
  }
  function useStatus(value, keepDraft = false) {
    if (value?.healthy !== true || !Array.isArray(value.leagues) || !value.leagues.every(id => leagues.includes(id))) {
      throw Error("Saved leagues could not be verified.");
    }
    status = value;
    if (!keepDraft) for (const box of boxes) box.checked = value.leagues.includes(box.value);
    syncControls();
  }
  const dateFormat = new Intl.DateTimeFormat(undefined, {
    month:"short", day:"numeric", year:"numeric", hour:"numeric", minute:"2-digit", timeZoneName:"short"
  });
  function time(value) {
    if (value == null || value === "") return "";
    const date = new Date(typeof value === "number" ? value * 1000 : value);
    return Number.isFinite(date.getTime()) ? `<time datetime="${date.toISOString()}">${esc(dateFormat.format(date))}</time>` : "";
  }
  function gameRow(game) {
    // New snapshots withhold disputed values. Also guard older cached response shapes.
    const {home, away} = game;
    let conflict = game.result_conflict === true;
    if (game.state === "post" && home && away) {
      if (home.winner === true && away.winner === true) conflict = true;
      if (game.completed === true && [home, away].every(side => /^[0-9]{1,3}$/.test(String(side.score)))) {
        const diff = Number(home.score) - Number(away.score);
        conflict ||= (diff === 0 && game.league !== "nfl") ||
          (typeof home.winner === "boolean" && home.winner !== (diff > 0)) ||
          (typeof away.winner === "boolean" && away.winner !== (diff < 0));
      }
    }
    const state = conflict ? "Conflicting result" : game.state === "in" ? (game.stale ? "Live at last update" : "Live") :
      game.state === "pre" ? "Scheduled" : game.completed === true && game.state === "post" ? "Final" : "Result unconfirmed";
    const showScore = !conflict && (game.state === "in" || game.state === "post");
    const teams = [game.away, game.home].map(team =>
      `<dt>${esc(team?.name || "Team pending")}</dt><dd>${showScore ? esc(team?.score ?? "—") : ""}</dd>`).join("");
    const key = game.league + ":" + game.id;
    const following = follows?.has(key);
    const follow = follows && /^(nfl|nba|nhl|mlb|wnba|mls):\d{1,20}$/.test(key) && (following || game.state === "pre" || game.state === "in")
      ? `<button type="button" class="btn sm" data-follow-game="${esc(key)}" aria-pressed="${!!following}">${following ? "Following game" : "Follow game"}</button>` : "";
    return `<li><div class="sports-meta"><strong class="${game.state === "in" ? "sports-live" : ""}">${esc(state)}</strong>
      ${!conflict && game.detail && game.detail !== state ? `<span>${esc(game.detail)}</span>` : ""}
      <span class="muted">${time(game.date)}</span></div><dl class="sports-teams">${teams}</dl>${follow}</li>`;
  }
  function renderFeed(games, readFailed) {
    const markup = leagues.filter(id => status.leagues.includes(id)).map(id => {
      const meta = status.feeds?.[id] || {};
      const rows = games.filter(game => game?.league === id);
      const updated = time(meta.fetched_at);
      const source = rows[0]?.source || "ESPN";
      const failure = meta.error ? `<p class="sports-failure">Scheduled update failed. ${esc(meta.error)}</p>` : "";
      const stale = updated && meta.stale ? " · May be out of date" : "";
      const empty = readFailed ? "Could not read the local scores cache." : updated ? "No games in the last league update." :
        "Waiting for this league’s first scheduled update.";
      return `<section class="mrec glass-surface" aria-label="${id.toUpperCase()} scores"><div class="sports-meta"><h3>${id.toUpperCase()}</h3>
        <p class="muted">${esc(source)}${updated ? " · Last updated " + updated : ""}${stale}</p></div>${failure}
        ${rows.length ? `<ul class="sports-games">${rows.map(gameRow).join("")}</ul>` : `<p class="muted">${empty}</p>`}</section>`;
    }).join("");
    if (markup !== lastMarkup) feed.innerHTML = markup;
    lastMarkup = markup;
  }
  function schedulePoll() {
    clearTimeout(pollTimer);
    if (active() && !document.hidden && status?.leagues.length && !reading && !scoreboardSave) {
      pollTimer = setTimeout(() => readFeed(true), 25000);
    }
  }
  document.addEventListener("visibilitychange", () => {
    clearTimeout(pollTimer);
    if (!document.hidden && active() && !reading && !scoreboardSave && status?.leagues.length) readFeed(true);
  }, {signal:events.signal});
  async function readFeed(background = false) {
    clearTimeout(pollTimer);
    if (!active() || scoreboardSave) return;
    const revision = ++feedRevision;
    reading = false;
    if (!status.leagues.length) {
      feed.setAttribute("aria-busy", "false");
      lastMarkup = null;
      feed.textContent = offMessage;
      return;
    }
    if (document.hidden) return;
    reading = true;
    feed.setAttribute("aria-busy", "true");
    if (!background) {
      lastMarkup = null;
      feed.textContent = "Reading cached scores…";
    }
    try {
      const result = await request("games");
      if (!active() || revision !== feedRevision || document.hidden || scoreboardSave) return;
      if (!Array.isArray(result?.games)) throw Error("Invalid games response");
      const editing = boxes.some(box => box.checked !== status.leagues.includes(box.value));
      useStatus(result, editing);
      if (status.leagues.length) renderFeed(result.games, false);
      else { lastMarkup = null; feed.textContent = offMessage; }
    } catch {
      if (active() && revision === feedRevision && !document.hidden && !scoreboardSave) renderFeed([], true);
    } finally {
      if (active() && revision === feedRevision) {
        reading = false;
        feed.setAttribute("aria-busy", "false");
        schedulePoll();
      }
    }
  }
  fields.onchange = () => {
    if (!active()) return;
    syncControls();
    notice.textContent = apply.disabled ? "" : "Changes are ready to apply.";
  };
  apply.onclick = async () => {
    if (!active() || apply.disabled || scoreboardSave) return;
    clearTimeout(pollTimer);
    ++feedRevision;
    reading = false;
    feed.setAttribute("aria-busy", "false");
    scoreboardSave = request("settings", {leagues:selected()});
    syncControls();
    notice.textContent = "Saving subscriptions…";
    try {
      const result = await scoreboardSave;
      if (!active()) return;
      useStatus(result);
    } catch {
      if (active()) {
        status = null;
        lastMarkup = null;
        feed.textContent = "Reload subscriptions to verify which scores to show.";
        find("[data-retry]").hidden = false;
        notice.textContent = "Could not verify the save. Reload saved subscriptions before editing again.";
        find("[data-retry]").focus();
      }
      return;
    } finally {
      scoreboardSave = null;
      if (active()) { syncControls(); schedulePoll(); }
    }
    notice.textContent = "Subscriptions saved.";
    await readFeed();
  };
  async function loadSaved() {
    const retry = find("[data-retry]");
    const retrying = !retry.hidden;
    retry.disabled = true;
    notice.textContent = "Loading subscriptions…";
    try {
      if (scoreboardSave) await scoreboardSave.catch(() => {});
      if (!active()) return;
      const result = await request("status");
      if (!active()) return;
      useStatus(result);
      retry.hidden = true;
      if (retrying) boxes[0].focus();
      notice.textContent = "";
      await readFeed();
    } catch {
      if (active()) {
        notice.textContent = "Could not load subscriptions.";
        retry.hidden = false;
        feed.textContent = "Saved leagues are unavailable.";
        feed.setAttribute("aria-busy", "false");
      }
    } finally {
      retry.disabled = false;
      if (retrying && active() && !retry.hidden) retry.focus();
    }
  }
  find("[data-retry]").onclick = loadSaved;
  find("h1").focus();
  await loadSaved();
}
