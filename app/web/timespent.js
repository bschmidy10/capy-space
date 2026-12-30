"use strict";
// Week in review: the week view of Day in review (organize.js showRecap), with active time per day, app and website
// from screen history. Clicking a day opens that day; an app or website opens History filtered to it for that week.

let timeSpentWeek = "";  // the Monday shown ("2026-12-14"); empty means this week

const fmtSpent = (minutes) => {
  const h = Math.floor(minutes / 60), m = minutes % 60;
  return h ? (m ? `${h}h ${m}m` : `${h}h`) : `${m}m`;
};
const isoDay = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
const localDay = (iso) => { const [y, m, d] = iso.split("-").map(Number); return new Date(y, m - 1, d); };
function shiftWeek(iso, weeks) {
  const d = localDay(iso);
  d.setDate(d.getDate() + 7 * weeks);
  return isoDay(d);
}
function weekLabel(r) {
  const a = localDay(r.start), b = localDay(r.end);
  const sameYear = a.getFullYear() === b.getFullYear() && a.getFullYear() === new Date().getFullYear();
  const opts = sameYear ? {month: "short", day: "numeric"} : {month: "short", day: "numeric", year: "numeric"};
  return `${a.toLocaleDateString([], opts)} – ${b.toLocaleDateString([], opts)}`;
}
function comparedWithLastWeek(r) {
  if (!r.previous_minutes) return "";
  const diff = r.minutes - r.previous_minutes;
  if (Math.abs(diff) < 15) return "About the same as the week before.";
  return `${fmtSpent(Math.abs(diff))} ${diff > 0 ? "more" : "less"} than the week before.`;
}

// The switch between the page's two views.
const reviewViews = (week) => `<div class="seg" role="group" aria-label="${TH("Show")}">
  <button type="button" class="btn sm" data-review="day" aria-pressed="${!week}">${TH("Day")}</button>
  <button type="button" class="btn sm" data-review="week" aria-pressed="${week}">${TH("Week")}</button></div>`;

function showTimeSpent(week = timeSpentWeek) {
  setNav("recap");
  document.getElementById("workspaceTitle").textContent = T("Week in review");
  timeSpentWeek = week;
  main.innerHTML = `<section class="hub organize timespent" aria-labelledby="tsTitle">
    <div class="org-head"><h1 id="tsTitle" tabindex="-1">${TH("Week in review")}</h1>${reviewViews(true)}</div>
    <div class="ts-week" role="group" aria-label="Week">
      <button type="button" class="btn sm" data-week="-1" aria-label="Previous week" title="Previous week">‹</button>
      <b id="tsRange" aria-live="polite"></b>
      <button type="button" class="btn sm" data-week="1" aria-label="Next week" title="Next week">›</button>
      <button type="button" class="btn sm" data-week="0" hidden>This week</button>
    </div>
    <div id="tsBody"><div class="empty"><span class="spinner"></span></div></div></section>`;
  main.querySelector('[data-review="day"]').onclick = () => {
    showRecap("");
    main.querySelector('[data-review="day"]').focus();
  };
  return renderTimeSpent();
}

async function renderTimeSpent() {
  const body = $("#tsBody"); if (!body) return;
  const asked = timeSpentWeek;
  let r;
  try { r = await api(`/api/history/week${asked ? `?week=${encodeURIComponent(asked)}` : ""}`); } catch {
    if (!body.isConnected) return;
    body.innerHTML = '<div class="empty"><p>Your week couldn’t be loaded. Unlock Capy and try again.</p><button type="button" class="btn">Try again</button></div>';
    body.querySelector("button").onclick = () => renderTimeSpent();
    return;
  }
  if (!body.isConnected || asked !== timeSpentWeek) return;
  timeSpentWeek = r.start;
  $("#tsRange").textContent = r.this_week ? `This week · ${weekLabel(r)}` : weekLabel(r);
  const section = body.closest(".timespent");
  section.querySelector('[data-week="1"]').disabled = r.this_week;
  section.querySelector('[data-week="0"]').hidden = r.this_week;
  for (const b of section.querySelectorAll("[data-week]")) {
    b.onclick = () => { timeSpentWeek = Number(b.dataset.week) ? shiftWeek(r.start, Number(b.dataset.week)) : ""; showTimeSpent(timeSpentWeek); };
  }
  if (!r.minutes) {
    body.innerHTML = `<div class="empty">${r.this_week ? "No screen history yet this week. Capy counts the time from your snapshots as you work."
      : "No screen history for this week."}</div>`;
    return;
  }
  const today = isoDay(new Date());
  const peak = Math.max(...r.days.map(d => d.minutes), 1);
  const days = r.days.map(d => {
    const name = localDay(d.date).toLocaleDateString([], {weekday: "short"});
    const full = localDay(d.date).toLocaleDateString([], {weekday: "long", month: "long", day: "numeric"});
    const label = d.minutes ? fmtSpent(d.minutes) : (d.date > today ? "\u00a0" : "–");
    return `<li><button type="button" class="ts-day${d.date === today ? " today" : ""}" data-date="${esc(d.date)}" ${d.date > today ? "disabled" : ""}
      title="${esc(full)}: ${esc(d.minutes ? fmtSpent(d.minutes) : "no activity")}">
      <span class="ts-day-value" aria-hidden="true">${esc(label)}</span>
      <span class="ts-day-track"><span class="ts-day-bar" style="height:${(d.minutes / peak * 100).toFixed(1)}%"></span></span>
      <span class="ts-day-name" aria-hidden="true">${esc(name)}</span><span class="sr-only">${esc(full)}: ${esc(d.minutes ? fmtSpent(d.minutes) : "no activity")}</span></button></li>`;
  }).join("");
  const rows = (items, total, label, open) => {
    const top = Math.max(...items.map(i => i.minutes), 1);
    return items.map((item, n) => `<li><button type="button" class="ts-row" data-open="${n}"
        title="Show ${esc(label(item))} in Screen history for this week">
        <span class="ts-name">${esc(label(item))}</span>
        <span class="ts-meter" aria-hidden="true"><span style="width:${(item.minutes / top * 100).toFixed(1)}%"></span></span>
        <span class="ts-time">${esc(fmtSpent(item.minutes))}</span>
        <span class="ts-share muted">${Math.round(item.minutes / total * 100)}%</span></button></li>`).join("");
  };
  body.innerHTML = `<div class="ts-total"><b>${esc(fmtSpent(r.minutes))}</b> <span>active on this computer</span>
      <p class="muted">${esc(comparedWithLastWeek(r))}</p></div>
    <ol class="ts-days" aria-label="Active time each day">${days}</ol>
    <div class="ts-columns">
      <section aria-labelledby="tsApps"><h2 id="tsApps">Apps</h2>
        <ol class="ts-list" data-kind="apps">${rows(r.apps, r.minutes, a => a.name)}</ol>
        ${r.other_apps_minutes >= 1 ? `<p class="muted ts-other">Other apps: ${esc(fmtSpent(r.other_apps_minutes))}</p>` : ""}</section>
      <section aria-labelledby="tsSites"><h2 id="tsSites">Websites</h2>
        ${r.sites.length ? `<ol class="ts-list" data-kind="sites">${rows(r.sites, r.minutes, s => s.site)}</ol>`
          : '<p class="muted">No websites this week. Capy notes the website when a browser window is in front.</p>'}</section>
    </div>
    <p class="muted ts-note">Counted from your screen history: the time until the next snapshot, up to 10 minutes,
      so time away from the computer isn’t counted. Nothing leaves this computer.</p>`;
  const openHistory = filter => {
    historyFilter = {...NO_HISTORY_FILTER, from: r.start, to: r.end, ...filter};
    timeline();
  };
  body.querySelectorAll("[data-date]").forEach(b => b.onclick = () => showRecap(b.dataset.date));
  body.querySelectorAll('[data-kind="apps"] [data-open]').forEach(b => b.onclick = () => openHistory({app: r.apps[b.dataset.open].app}));
  body.querySelectorAll('[data-kind="sites"] [data-open]').forEach(b => b.onclick = () => openHistory({site: r.sites[b.dataset.open].site}));
}
