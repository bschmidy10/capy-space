"use strict";
// Capy Space hub, part 4 of 5: live web answers: cards, sources, and citations.
// Loaded after hub-conversation.js.

// ---------------------------------------------------------------- live web answers: cards, sources
const WEB_LABEL = { weather: T("Weather · Open-Meteo"), news: T("News · Google News"), markets: T("Markets"), web: T("Web") };
// Keep destinations inert until a user click clears the server-side policy.
const sourceLink = url => /^https?:\/\//i.test(url || "")
  ? `href="#" data-source-url="${esc(url)}"` : `aria-disabled="true"`;
main.addEventListener("click", async event => {
  const link = event.target.closest("[data-source-url]");
  if (!link) return;
  event.preventDefault();
  try {
    const r = await _fetch("/api/open-source-link", {method:"POST",
      headers:{"X-MyRecall":"1","Content-Type":"application/json"}, body:JSON.stringify({url:link.dataset.sourceUrl})});
    if (!r.ok) throw new Error((await r.json()).error || T("The source could not be opened."));
  } catch (err) { alert(err.message); }
});
function webCards(cards) {
  return (cards || []).map((c) => {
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
