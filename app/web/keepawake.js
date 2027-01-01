"use strict";
// Keep awake: a session you start (for a while or until you turn it off) and rules (downloads, apps, presenting).
// The same panel shows in Tools › Keep awake and Settings › Features & power › Keep awake.

const KA_TIMES = [[0, "Until I turn it off"], [30, "30 minutes"], [60, "1 hour"], [120, "2 hours"], [300, "5 hours"], [480, "8 hours"]];

function toolboxError(e) {  // api() errors carry the server's {"error"} as their message
  return e.message || "try again.";
}

function keepAwakeSummary(r) {
  if (r.error) return r.error;
  if (r.blocked && !r.active) return r.blocked;
  if (!r.active) return "Off. Your computer sleeps as usual.";
  const until = r.manual?.until ? ` until ${new Date(r.manual.until * 1000).toLocaleTimeString([], {hour:"numeric", minute:"2-digit"})}` : "";
  const why = r.reasons.map(x => x === "Turned on by you" ? `turned on by you${until}` : x).join(" · ");
  return `Awake${r.display ? ", screen on" : ", screen may sleep"}: ${why}.`;
}

function showKeepAwake() {
  setNav("keepawake");
  main.innerHTML = `<section class="hub capytools" id="keep-awake" aria-labelledby="kaTitle">
    <h1 id="kaTitle" tabindex="-1">Keep awake</h1>
    <p class="muted">Stop your computer from going to sleep for a while, or whenever one of your rules applies.</p>
    <div class="prefs" id="kabox"><div class="pref"><span class="spinner"></span></div></div></section>`;
  return renderKeepAwake();
}

async function renderKeepAwake(status) {
  const el = $("#kabox"); if (!el) return;
  let r;
  try { r = status || await api("/api/keepawake"); } catch {
    el.innerHTML = '<div class="pref"><span role="status">Keep awake couldn’t be loaded.</span><button type="button" class="btn">Try again</button></div>';
    el.querySelector("button").onclick = () => renderKeepAwake();
    return;
  }
  if (!el.isConnected) return;
  const mac = r.platform === "macos";
  const rule = (k, label, help) => `<label class="pref pref-switch"><span class="pref-copy"><b id="ka-l-${k}">${label}</b>
      <span class="muted" id="ka-h-${k}">${help}</span></span>
      <input type="checkbox" data-rule="${k}" aria-labelledby="ka-l-${k}" aria-describedby="ka-h-${k}" ${r.rules[k] ? "checked" : ""}></label>`;
  el.innerHTML = `<div class="pref" style="display:block">
      <p role="status" id="kaState" style="margin:0 0 10px"><b>${esc(keepAwakeSummary(r))}</b></p>
      <div class="row" style="gap:8px;flex-wrap:wrap">
        ${r.manual ? `<button type="button" class="btn primary" id="kaStop">Turn off</button>` : `
        <label for="kaTime" class="muted">Keep awake</label>
        <select id="kaTime" class="hkrec" style="width:200px">${KA_TIMES.map(([m, l]) => `<option value="${m}">${l}</option>`).join("")}</select>
        <label class="row" style="gap:6px"><input type="checkbox" id="kaDisplay" checked> Keep the screen on too</label>
        <button type="button" class="btn primary" id="kaStart">Start</button>`}
      </div>
      ${mac ? `<p class="muted" style="margin:8px 0 0">Closing a MacBook’s lid still puts it to sleep unless it is connected to power and an external display.</p>` : ""}
    </div>
    <h3>Rules</h3>
    ${rule("downloads", "While a download is running", "A browser is still saving a file to your Downloads folder. The screen may sleep.")}
    ${rule("apps", "While these apps are open", "Keeps the screen on too, for calls and recordings.")}
    <div class="pref"><label for="kaApps"><b>Apps</b><br><span class="muted" style="font-weight:400">Separate names with commas.</span></label>
      <input id="kaApps" list="kaAppList" class="hkrec" style="width:300px" value="${esc(r.apps.join(", "))}" placeholder="Zoom, Microsoft Teams">
      <datalist id="kaAppList">${r.app_suggestions.map(a => `<option value="${esc(a)}">`).join("")}</datalist></div>
    ${rule("presenting", "While presenting", mac ? "A Keynote or PowerPoint slideshow fills the screen, or your displays are mirrored to a projector."
      : "A PowerPoint slideshow is showing or Windows presentation mode is on.")}
    <h3>Battery</h3>
    <div class="pref"><label for="kaFloor"><b>Let the computer sleep when the battery drops to</b><br>
      <span class="muted" style="font-weight:400">Ends sessions and rules on battery. 0 turns this off.</span></label>
      <span class="pref-measure"><input type="number" id="kaFloor" min="0" max="90" required value="${r.battery_floor}" class="hkrec" style="width:80px"> %</span></div>
    <label class="pref pref-switch"><span class="pref-copy"><b id="ka-l-bat">Use rules on battery</b> <span class="muted" id="ka-h-bat">When off, rules apply only while plugged in.</span></span>
      <input type="checkbox" id="kaBattery" aria-labelledby="ka-l-bat" aria-describedby="ka-h-bat" ${r.rules_on_battery ? "checked" : ""}></label>
    <label class="pref pref-switch"><span class="pref-copy"><b id="ka-l-low">Pause rules in low-power mode</b> <span class="muted" id="ka-h-low">${mac ? "Low Power Mode, or Capy’s low-power mode." : "Energy saver, or Capy’s Max battery saver power mode."} A session you started keeps going.</span></span>
      <input type="checkbox" id="kaLow" aria-labelledby="ka-l-low" aria-describedby="ka-h-low" ${r.pause_rules_in_low_power ? "checked" : ""}></label>
    <p class="muted" role="status" id="kaMsg"></p>`;
  const busy = async (button, work) => {
    const controls = [...el.querySelectorAll("button, input, select")];
    controls.forEach(c => c.disabled = true);
    try {
      const res = await work();
      if (res.error && !res.active) throw new Error(res.error);
      await renderKeepAwake(res);
      return res;
    } catch (e) {
      const msg = el.querySelector("#kaMsg");
      if (msg) msg.textContent = "Couldn’t change it: " + toolboxError(e);
      controls.forEach(c => c.disabled = false);
    }
  };
  el.querySelector("#kaStart")?.addEventListener("click", e => busy(e.target, () => {
    const minutes = +el.querySelector("#kaTime").value;
    return api("/api/keepawake/start", {minutes: minutes || null, display: el.querySelector("#kaDisplay").checked});
  }));
  el.querySelector("#kaStop")?.addEventListener("click", e => busy(e.target, () => api("/api/keepawake/stop", {})));
  // Each rule saves as it changes. A change made during a save goes out right after it.
  let saving = false, again = false;
  async function configure() {
    if (saving) { again = true; return; }
    const floor = el.querySelector("#kaFloor"), msg = el.querySelector("#kaMsg");
    if (!floor.validity.valid || floor.value === "") { msg.textContent = floor.validationMessage; return; }
    saving = true;
    const rules = Object.fromEntries([...el.querySelectorAll("[data-rule]")].map(b => [b.dataset.rule, b.checked]));
    const apps = el.querySelector("#kaApps").value.split(",").map(a => a.trim()).filter(Boolean);
    try {
      const res = await api("/api/keepawake/configure", {rules, apps, battery_floor: +floor.value,
        rules_on_battery: el.querySelector("#kaBattery").checked, pause_rules_in_low_power: el.querySelector("#kaLow").checked});
      if (res.error && !res.active) throw new Error(res.error);
      if (!msg.isConnected) return;
      el.querySelector("#kaState b").textContent = keepAwakeSummary(res);
      msg.textContent = T("Saved.");
    } catch (e) {
      if (msg.isConnected) msg.textContent = "Couldn’t save it: " + toolboxError(e);
    } finally {
      saving = false;
      if (again) { again = false; if (msg.isConnected) configure(); }
    }
  }
  for (const control of el.querySelectorAll("[data-rule], #kaApps, #kaFloor, #kaBattery, #kaLow")) control.addEventListener("change", configure);
}
