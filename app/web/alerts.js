"use strict";
// Tell me when: web pages and windows Capy is watching (app/alerts.py, app/alertroutes.py). Most alerts start in Ask
// Capy ("tell me when this page changes"); this page lists them, stops them and starts one from a web address.

let alertsTimer = 0;

function alertStatus(a) {
  const at = ts => new Date(ts * 1000).toLocaleString([], {month:"short", day:"numeric", hour:"numeric", minute:"2-digit"});
  if (a.state === "fired") return a.found ? T("Happened {time}: {found}", {time: at(a.ended), found: a.found}) : T("Happened {time}", {time: at(a.ended)});
  if (a.state === "closed") return T("The window closed {time}, before this happened", {time: at(a.ended)});
  if (a.state === "expired") return a.target === "page" ? T("Ended after 30 days without happening") : T("Ended after a day without happening");
  if (a.state === "stopped") return T("Stopped {time}", {time: at(a.ended)});
  if (a.trouble === "shield") return T("Paused while Capy Shield is on");
  if (a.trouble === "away") return T("Waiting for that window to be visible again");
  if (a.trouble) return a.trouble;
  return [a.price ? T("{price} now", {price: a.price}) : "", T("Last checked {time}", {time: fmtTime(a.checked)})].filter(Boolean).join(" · ");
}

function alertRow(a) {
  const on = a.state === "on";
  const waiting = on && a.trouble;
  return `<li class="org-row alert-row${a.state === "fired" ? " fired" : ""}" data-alert="${esc(a.id)}">
    <span class="alert-mark" aria-hidden="true">${icon(a.target === "page" ? "globe" : "screen")}</span>
    <span class="org-row-main static"><span class="org-row-title" title="${esc(a.label)}">${esc(a.label)}</span>
      <span class="alert-when">${esc(T("Tell me when {condition}", {condition: a.when}))}</span>
      <span class="muted${waiting ? " alert-waiting" : ""}">${esc(alertStatus(a))}</span></span>
    <span class="org-actions">
      ${a.url && /^https?:\/\//i.test(a.url) ? `<a class="btn sm" href="${esc(a.url)}" target="_blank" rel="noopener noreferrer" aria-label="${esc(T("Open {title}", {title: a.label}))}">${TH("Open")}</a>` : ""}
      ${on ? `<button type="button" class="btn sm" data-alert-act="stop" aria-label="${esc(T("Stop watching {title}", {title: a.label}))}">${TH("Stop")}</button>`
        : `${a.target === "page" ? `<button type="button" class="btn sm" data-alert-act="again" aria-label="${esc(T("Watch {title} again", {title: a.label}))}">${TH("Watch again")}</button>` : ""}
      <button type="button" class="btn sm" data-alert-act="delete" aria-label="${esc(T("Remove {title}", {title: a.label}))}">${TH("Remove")}</button>`}</span></li>`;
}

function showAlerts() {
  setNav("alerts");
  main.innerHTML = `<section class="hub organize alerts" aria-labelledby="alertsTitle">
    <div class="org-head"><h1 id="alertsTitle" tabindex="-1">${TH("Alerts")}</h1></div>
    <p class="muted org-lede">${TH("Capy watches a web page or an open window and tells you once when something happens. In Ask Capy, say “tell me when this page changes” or “let me know when the export finishes”.")}</p>
    <form class="org-new alert-new" id="newAlert">
      <label><span>${TH("Web page")}</span><input id="alertUrl" class="hkrec" type="text" inputmode="url" maxlength="2000" placeholder="https://example.com/product" autocomplete="off" spellcheck="false" required></label>
      <label><span>${TH("Tell me when")}</span><input id="alertWhen" class="hkrec" maxlength="200" placeholder="${TH("the price drops below $200 (or leave empty for any change)")}" autocomplete="off"></label>
      <button class="btn primary" type="submit">${TH("Start watching")}</button></form>
    <p class="muted alert-status" id="alertStatus" role="status"></p>
    <div id="alertList"><div class="empty"><span class="spinner"></span></div></div></section>`;
  const form = $("#newAlert"), status = $("#alertStatus");
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const button = form.querySelector("button");
    button.disabled = true;
    status.textContent = T("Reading the page…");
    try {
      const r = await api("/api/alerts/create", {url: $("#alertUrl").value, when: $("#alertWhen").value});
      form.reset();
      status.textContent = T("Watching {title}.", {title: r.alert.label});
      renderAlerts();
    } catch (error) { reportError(error, status); }
    finally { button.disabled = false; }
  });
  clearInterval(alertsTimer);
  alertsTimer = setInterval(() => {
    if (!$("#alertList")) return clearInterval(alertsTimer);
    if (!document.hidden && !$("#alertList").contains(document.activeElement)) renderAlerts(true);
  }, 15000);
  return renderAlerts();
}

async function renderAlerts(quiet = false) {
  const box = $("#alertList"); if (!box) return;
  let r;
  try { r = await api("/api/alerts"); }
  catch (error) { if (!quiet || error?.status === 423) orgFailed(box, error, renderAlerts); return; }
  if (!box.isConnected) return;
  const on = r.alerts.filter(a => a.state === "on"), ended = r.alerts.filter(a => a.state !== "on");
  const group = (id, title, rows) => rows.length ? `<section class="org-group" aria-labelledby="${id}"><h2 id="${id}">${title}</h2>
    <ul class="org-rows">${rows.map(alertRow).join("")}</ul></section>` : "";
  box.innerHTML = group("al-on", TH("Watching"), on) + group("al-ended", TH("Earlier"), ended) ||
    `<div class="empty org-empty"><p><b>${TH("Nothing to watch yet")}</b></p>
      <p class="muted">${TH("Add a web page above, or ask Capy from the page or window you have open.")}</p></div>`;
}

document.addEventListener("click", event => { if (event.target.closest("[data-alerts-open]")) openShellDestination("alerts"); });
document.addEventListener("click", async event => {  // Stop, Watch again and Remove, on the page and in the chat's card
  const button = event.target.closest("[data-alert-act]");
  if (!button || button.disabled) return;
  const id = button.closest("[data-alert]").dataset.alert, act = button.dataset.alertAct;
  const page = !!button.closest("#alertList");
  button.disabled = true;
  try {
    const r = await api(`/api/alerts/${id}/${act}`, {});
    if (page) {
      await renderAlerts();
      $("#alertsTitle")?.focus();
      $("#alertStatus").textContent = act === "stop" ? T("Stopped.") : act === "delete" ? T("Removed.") : T("Watching {title}.", {title: r.alert.label});
    } else {
      hub.chat.forEach(m => { if (m.alert?.id === id) m.alert = r.alert || null; });
      renderConv();
    }
  } catch (error) {
    button.disabled = false;
    if (page) reportError(error, $("#alertStatus"));
    else showActionError(button, error, T("Couldn’t stop that alert. Try again."));
  }
});

// Under Capy's reply to "tell me when…": what it is watching, with Stop.
function alertCard(a) {
  return `<div class="wcard alert-card"><ul class="org-rows">${alertRow(a)}</ul>
    <button type="button" class="ov-link" data-alerts-open>${TH("See all alerts")}</button></div>`;
}
