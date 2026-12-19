"use strict";
// Capy Space hub, part 4 of 5: live web answers: cards, sources, citations and refreshing scores.
// Loaded after hub-conversation.js.

// ---------------------------------------------------------------- live web answers: cards, sources, refreshing scores
const WEB_LABEL = { sports: T("Live scores · ESPN"), weather: T("Weather · Open-Meteo"), news: T("News · Google News"), markets: T("Markets"), web: T("Web") };
// Keep destinations inert until a user click clears the server-side policy.
const sourceLink = url => /^https?:\/\//i.test(url || "")
  ? `href="#" data-source-url="${esc(url)}"` : `aria-disabled="true"`;
main.addEventListener("click", async event => {
  const refresh = event.target.closest("[data-refresh-live-scores]");
  if (refresh) {
    const index = Number(refresh.closest(".msg.ai")?.id.slice(1));
    const message = hub.chat[index];
    if (message?.web?.kind === "scoreboard" && !message.pending && message.generation) {
      await restartChatAnswer(message, true);
      document.getElementById("m" + index)?.querySelector("[data-refresh-live-scores]")?.focus({preventScroll:true});
    }
    return;
  }
  if (event.target.closest("[data-scoreboard-settings]")) {
    await showScoreboard();
    return;
  }
  const link = event.target.closest("[data-source-url]");
  if (!link) return;
  event.preventDefault();
  try {
    const r = await _fetch("/api/open-source-link", {method:"POST",
      headers:{"X-MyRecall":"1","Content-Type":"application/json"}, body:JSON.stringify({url:link.dataset.sourceUrl})});
    if (!r.ok) throw new Error((await r.json()).error || T("The source could not be opened."));
  } catch (err) { alert(err.message); }
});
function liveScoreHeader(msg) {
  const freshness = msg.web.freshness;
  const checkedAt = Number(freshness?.checked_at);
  const time = checkedAt > 0 ? new Date(checkedAt * 1000).toLocaleTimeString([], {hour:"numeric", minute:"2-digit", second:"2-digit"}) : "";
  const coverage = [...(freshness?.missing || []), ...(freshness?.partial || [])];
  const state = time ? T("Checked {time}", {time}) : T("Fresh result unavailable");
  return `<div class="chat-detail-actions"><b>${TH("ESPN live scores")}</b>
    <span class="muted">${esc(state)}${coverage.length ? " · " + TH("Incomplete coverage for {leagues}", {leagues: coverage.join(", ")}) : ""}</span>
    ${msg.generation ? `<button class="btn sm" type="button" data-refresh-live-scores ${msg.pending ? "disabled" : ""}>${TH("Refresh live scores")}</button>` : ""}</div>`;
}
const logo = (u) => u ? `<img class="tlogo" src="/api/web/img?u=${encodeURIComponent(u)}" alt="" loading="lazy">` : `<span class="tlogo"></span>`;

function gameStatus(g) {
  if (g.state === "in") return `<span class="live">● LIVE</span> ${esc(g.detail)}`;
  if (g.state === "post") return esc(g.detail || "Final");
  const d = new Date(g.date), today = new Date();
  const day = d.toDateString() === today.toDateString() ? "Today" : d.toDateString() === new Date(Date.now() + 864e5).toDateString() ? "Tomorrow"
    : d.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" });
  return `${day} ${d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}`;
}

function webCards(cards) {
  return (cards || []).map((c) => {
    if (c.type === "scores") return `<div class="wcard"><div class="wh">${esc(c.title)}</div><div class="games">${c.games.map((g) => {
      const side = (t) => t ? `<div class="team ${g.state === "post" && t.winner ? "won" : ""} ${g.state === "post" && t.winner === false ? "lost" : ""}">${logo(t.logo)}
        <b>${esc(t.name || "")}</b><span class="rec">${esc(t.record || "")}</span><span class="sc">${g.state === "pre" ? "" : esc(t.score ?? "")}</span></div>` : "";
      return `<div class="game ${g.state}" data-gid="${esc(g.id)}"><div class="gt">${esc(g.label)} · ${gameStatus(g)}</div>${side(g.away)}${side(g.home)}
        ${g.tv && g.state !== "post" ? `<div class="gtv">📺 ${esc(g.tv)}</div>` : ""}</div>`; }).join("")}</div></div>`;
    if (c.type === "weather") return `<div class="wcard weather"><div class="wnow"><span class="wic">${c.icon}</span><div>
        <div class="wt">${c.temp}${esc(c.deg)}</div><div>${esc(c.cond)} · feels ${c.feels}${esc(c.deg)}</div>
        <div class="muted">${esc(c.place)} · wind ${c.wind} ${esc(c.windu)} · humidity ${c.humidity}%${c.uv != null ? ` · UV ${Math.round(c.uv)}` : ""}</div></div></div>
      <div class="whours">${(c.hours || []).map((h) => `<div><span>${esc(h.h)}</span><b>${h.icon}</b><span>${h.t}°</span><span class="rain">${h.rain ?? 0}%</span></div>`).join("")}</div>
      <div class="wdays">${c.days.map((d) => `<div><span>${esc(d.day)}</span><b>${d.icon}</b><span>${d.hi}° <i>${d.lo}°</i></span><span class="rain">${d.rain ?? 0}%</span></div>`).join("")}</div></div>`;
    if (c.type === "news") return `<div class="wcard"><div class="wh">📰 ${esc(c.title)}</div><div class="news">${c.items.map((n) =>
      `<a ${sourceLink(n.url)}><b>${esc(n.title)}</b><span>${esc(n.source)}${n.age ? " · " + esc(n.age) : ""}</span></a>`).join("")}</div></div>`;
    if (c.type === "quote") return `<div class="wcard"><div class="quotes">${c.items.map((x) => `<div class="quote"><span class="qn">${esc(x.name)} <i>${esc(x.symbol)}</i></span>
        <b>${Number(x.price).toLocaleString([], { maximumFractionDigits: x.price < 10 ? 4 : 2 })} <small>${esc(x.currency)}</small></b>
        ${x.pct != null ? `<span class="${x.pct >= 0 ? "up" : "down"}">${x.change != null ? (x.change >= 0 ? "+" : "") + x.change + " " : ""}(${x.pct >= 0 ? "+" : ""}${x.pct}%)</span>` : ""}
        <span class="muted">${esc(x.note || (x.time ? "as of " + x.time : ""))}</span></div>`).join("")}</div></div>`;
    return "";
  }).join("");
}

function webSources(src) {
  if (!src || !src.length) return "";
  return `<div class="wsrc">${src.slice(0, 8).map((s, i) => `<a ${sourceLink(s.url)} title="${esc(s.title)}">
    <i>${s.n || i + 1}</i>${esc((s.site || "").replace(/^www\./, ""))}</a>`).join("")}</div>`;
}

function citeLinks(html, src) {
  if (!src || !src.length) return html;
  const link = (n) => {
    const s = src.find((x) => (x.n || 0) === +n) || src[+n - 1];
    return s ? `<a class="cite" ${sourceLink(s.url)} title="${esc(s.title)}">${n}</a>` : "";
  };
  return outsideCode(html, text => text.replace(/\[(\d{1,2}(?:\s*,\s*\d{1,2})*)\]/g, (all, list) => {  // [2] and [1, 2, 4]
    const out = list.split(",").map((n) => link(n.trim())).join("");
    return out || all;
  }));
}

// Apply a text change to rendered reply HTML, but not inside tags, code or links: "arr[1]" in a code block isn't a
// citation.
function outsideCode(html, change) {
  let skip = 0;
  return html.split(/(<[^>]*>)/).map(part => {
    const tag = /^<(\/?)(pre|code|a)\b/i.exec(part);
    if (tag) { skip = Math.max(0, skip + (tag[1] ? -1 : 1)); return part; }
    return part.startsWith("<") || skip ? part : change(part);
  }).join("");
}

// Live games refresh themselves every 30 s while their answer is on screen. The poll pauses while Capy is hidden and
// while the answer sits in another branch or off the page, and it ends once the answer is gone from every branch.
function stopLive(msg) { msg?.liveTimer?.stop?.(); if (msg) msg.liveTimer = null; }
function watchLive(msg) {
  if (msg.web?.kind === "scoreboard") return;
  const card = (msg.web?.cards || []).find((c) => c.type === "scores" && c.live && c.live.ids.length);
  if (!card || msg.liveTimer) return;
  msg.liveTimer = schedulePoll(async () => {
    // A turn in another branch keeps its poll and refreshes again when it's back on screen.
    if (!hub.chat.includes(msg) && !hub.branches.some((branch) => branch.includes(msg))) { msg.liveTimer = null; return false; }
    if (!conversationRows.get(msg)?.row.isConnected) return;  // another branch or page: wait
    const r = await api(`/api/web/live?league=${encodeURIComponent(card.live.league)}&ids=${card.live.ids.join(",")}`);
    (r.games || []).forEach((g) => { const i = card.games.findIndex((x) => x.id === g.id); if (i >= 0) card.games[i] = g; });
    if (hub.chat.includes(msg)) renderConv(msg);
    if (!card.games.some((g) => g.state === "in" || g.state === "pre")) { msg.liveTimer = null; return false; }
  }, 30000);
}
