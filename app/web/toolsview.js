"use strict";

const quickAccessKey = "capy.tools.quick-access.v1";
const defaultQuickAccess = new Map([["files", T("Find files")], ["create", T("Create image")], ["meetings", T("Meetings")]]);
let unsavedQuickAccess;

function showTools() {
  setNav("tools");
  const revision = navRevision;
  const entries = [];
  const sections = Array.from(document.querySelectorAll("#toolGroups .tool-category"), group => {
    const title = group.querySelector("summary").textContent.trim();
    const items = Array.from(group.querySelectorAll("button")).filter(supportsCapyTool).map(source => {
      const id = source.dataset.nav || source.dataset.utility || source.dataset.toolId;
      const entry = {source, id, title:source.textContent.trim(), category:title, index:entries.length};
      entries.push(entry);
      return entry;
    });
    return {title, items};
  }).filter(group => group.items.length);

  main.innerHTML = `<section class="tools-workspace" aria-labelledby="toolsTitle">
    <div class="tools-heading"><h1 tabindex="-1" id="toolsTitle">${TH("Tools")}</h1>
      <button type="button" class="tools-customize" aria-haspopup="dialog" aria-controls="quickAccessDialog">${icon("settings")}${TH("Customize quick access")}</button>
    </div>
    <div class="tools-filters" role="search" aria-label="${TH("Tool catalog")}">
      <label class="tools-search">${icon("search")}<input type="search" id="toolsSearch" aria-label="${TH("Search tools")}" placeholder="${TH("Search tools")}" autocomplete="off"></label>
      <select aria-label="${TH("Tool category")}"><option value="">${TH("All categories")}</option></select>
    </div>
    <p class="tools-count" role="status"></p>
    <div class="tools-feedback"><span role="status"></span><button type="button" hidden>${TH("Try again")}</button></div>
    <section class="tools-quick-access" aria-labelledby="toolsQuickAccessTitle">
      <h2 id="toolsQuickAccessTitle">${TH("Quick access")}</h2>
      <div class="tools-featured"></div>
    </section>
    <dialog id="quickAccessDialog" aria-labelledby="quickAccessTitle">
      <form><h2 id="quickAccessTitle">${TH("Customize quick access")}</h2>
        <div class="tools-slots"></div>
        <div class="tools-dialog-actions"><button type="button" class="tools-reset">${TH("Reset to defaults")}</button>
          <button type="button" class="btn tools-cancel">${TH("Cancel")}</button><button type="submit" class="btn primary">${TH("Save")}</button></div>
      </form>
    </dialog>
    <div class="tools-catalog"></div>
    <div class="tools-empty" hidden><h2>${TH("No matching tools")}</h2><button class="btn" type="button">${TH("Clear filters")}</button></div>
  </section>`;
  const root = main.querySelector(".tools-workspace");
  const find = selector => root.querySelector(selector);
  const search = find("#toolsSearch"), category = find("select"), featured = find(".tools-featured");
  const quickAccessSection = find(".tools-quick-access");
  const feedback = find(".tools-feedback span"), retry = find(".tools-feedback button");
  const alive = () => root.isConnected && navRevision === revision;
  let attempt = 0;
  const pending = new Set();

  const available = entry => entry.id && entry.source.isConnected && !entry.source.disabled;
  const byId = new Map(entries.filter(available).map(entry => [entry.id,entry]));
  const defaults = [...defaultQuickAccess.keys()].filter(id => byId.has(id));
  function readQuickAccess() {
    try {
      const saved = unsavedQuickAccess ?? localStorage.getItem(quickAccessKey);
      if (!saved || saved.length > 512) return defaults;
      const ids = JSON.parse(saved);
      if (!Array.isArray(ids)) return defaults;
      const canonical = ids.map(id => {
        if (id === "capyfind" || id === "askfiles") return "files";
        return id === "upscale" ? "edit" : id;
      });
      const valid = [...new Set(canonical.filter(id => byId.has(id)))].slice(0,3);
      return valid.length || ids.length === 0 ? valid : defaults;
    } catch { return defaults; }
  }
  let quickAccess = readQuickAccess();
  function toolButton(entry, shortcut = false) {
    const {source, index} = entry;
    const mark = icon(source.dataset.icon);
    const title = esc(shortcut ? (defaultQuickAccess.get(entry.id) || entry.title) : entry.title);
    const description = esc(source.dataset.description || "");
    const id = (shortcut ? "toolsFeature" : "toolsEntry") + index;
    const name = `aria-labelledby="${id}Name" aria-describedby="${id}Hint"`;
    return shortcut ? `<button type="button" class="tools-feature" data-entry="${index}" data-feature="${esc(entry.id)}">
      ${mark}<span>${title}</span>
    </button>` : `<button type="button" class="tools-entry" data-entry="${index}" ${name}>
      <span class="tools-entry-mark" aria-hidden="true">${mark}</span>
      <span class="tools-entry-copy"><strong id="${id}Name">${title}</strong><small id="${id}Hint">${description}</small></span>
      <span class="tools-chevron" aria-hidden="true">›</span></button>`;
  }
  for (const section of sections) category.add(new Option(section.title, section.title));
  function renderQuickAccess() {
    featured.innerHTML = quickAccess.filter(id => byId.has(id) && available(byId.get(id)))
      .map(id => toolButton(byId.get(id), true)).join("");
  }
  renderQuickAccess();
  const catalog = find(".tools-catalog");
  catalog.innerHTML = sections.map((section, i) => `<section class="tools-group" aria-labelledby="toolsGroup${i}">
    <h2 id="toolsGroup${i}">${esc(section.title)}</h2>
    <div>${section.items.map(entry => toolButton(entry)).join("")}</div></section>`).join("");
  const customize = find(".tools-customize"), dialog = find("#quickAccessDialog");
  customize.disabled = !byId.size;
  const slots = Array.from({length:3}, (_,i) => {
    const label = document.createElement("label");
    label.textContent = T("Shortcut {number}", {number: i + 1});
    const select = document.createElement("select");
    select.add(new Option(T("None"), ""));
    for (const section of sections) {
      const group = document.createElement("optgroup");
      group.label = section.title;
      for (const entry of section.items.filter(available)) group.append(new Option(entry.title, entry.id));
      if (group.childElementCount) select.append(group);
    }
    label.append(select);
    find(".tools-slots").append(label);
    return select;
  });
  function syncSlots() {
    for (const slot of slots) {
      for (const option of slot.options) {
        option.disabled = !!option.value && (!available(byId.get(option.value)) ||
          slots.some(other => other !== slot && other.value === option.value));
      }
    }
  }
  function fillSlots(ids) {
    slots.forEach((slot, i) => { slot.value = ids[i] || ""; });
    syncSlots();
  }
  dialog.onchange = syncSlots;
  customize.onclick = () => { fillSlots(quickAccess); showShellDialog(dialog); };
  find(".tools-reset").onclick = () => { fillSlots(defaults); slots[0].focus(); };
  find(".tools-cancel").onclick = () => dialog.close();
  find("#quickAccessDialog form").onsubmit = event => {
    event.preventDefault();
    if (!alive()) return;
    quickAccess = [...new Set(slots.map(slot => slot.value).filter(id => byId.has(id) && available(byId.get(id))))];
    const saved = JSON.stringify(quickAccess);
    let message = T("Quick access saved.");
    try {
      if (saved === JSON.stringify(defaults)) localStorage.removeItem(quickAccessKey);
      else localStorage.setItem(quickAccessKey,saved);
      unsavedQuickAccess = undefined;
    } catch {
      unsavedQuickAccess = saved;
      message = T("Quick access updated for this visit. Browser storage is unavailable.");
    }
    renderQuickAccess(); filter(); dialog.close();
    feedback.textContent = message;
  };
  if (!entries.length) {
    find(".tools-filters").hidden = quickAccessSection.hidden = true;
    feedback.textContent = T("The tool catalog is unavailable.");
    retry.hidden = false;
    retry.onclick = () => { showTools(); document.querySelector("#toolsTitle")?.focus(); };
    return;
  }
  function filter() {
    ++attempt;
    const words = search.value.toLowerCase().match(/\S+/g) || [];
    const filtering = !!(words.length || category.value);
    let count = 0;
    for (const section of catalog.children) {
      let visible = 0;
      for (const row of section.querySelectorAll("[data-entry]")) {
        const entry = entries[Number(row.dataset.entry)];
        row.hidden = !!(category.value && category.value !== entry.category) || !matchesTool(entry.source, entry.category, words);
        if (!row.hidden) visible++;
      }
      section.hidden = !visible;
      count += visible;
    }
    quickAccessSection.hidden = filtering || !featured.childElementCount;
    find(".tools-empty").hidden = count !== 0;
    find(".tools-count").textContent = !filtering ? "" : count ? Tn(count, "{count} tool", "{count} tools") : T("No results");
    feedback.textContent = "";
    retry.hidden = true;
  }
  search.oninput = category.onchange = filter;
  find(".tools-empty button").onclick = () => { search.value = category.value = ""; filter(); search.focus(); };
  search.onkeydown = event => {
    if (event.isComposing) return;
    const first = catalog.querySelector(".tools-group:not([hidden]) .tools-entry:not([hidden])");
    if (event.key === "ArrowDown" && first) {
      event.preventDefault(); first.focus();
    } else if (event.key === "Enter" && first && search.value.trim()) {
      const matches = [...catalog.querySelectorAll(".tools-group:not([hidden]) .tools-entry:not([hidden])")];
      event.preventDefault(); preferredTool(matches, search.value)?.click();
    } else if (event.key === "Escape" && search.value) {
      event.preventDefault(); search.value = ""; filter();
    }
  };

  async function launch(button) {
    const {source, title, index} = entries[Number(button.dataset.entry)];
    if (!alive() || pending.has(index)) return;
    if (!source.isConnected || source.disabled) {
      feedback.textContent = title + " is unavailable.";
      retry.hidden = false;
      retry.onclick = () => { showTools(); document.querySelector("#toolsTitle")?.focus(); };
      return;
    }
    const current = ++attempt;
    const copies = root.querySelectorAll(`[data-entry="${index}"]`);
    pending.add(index);
    for (const copy of copies) copy.setAttribute("aria-disabled","true");
    feedback.textContent = "";
    retry.hidden = true;
    try {
      let opening;
      if (source.id === "dockBtn") opening = toggleToolDock();
      else if (source.dataset.utility) opening = openCapyUtility(source.dataset.utility);
      else if (source.dataset.nav && !source.id) opening = openShellDestination(source.dataset.nav);
      else source.click(); // Keep page-owned actions, prompts and the tour on their existing handlers.
      if (!root.isConnected && document.activeElement === document.body) main.focus();
      const result = await opening;
      if (result?.ok === false) throw new Error();
      if (!alive() || current !== attempt) return;
      if (source.id === "dockBtn" || ["captions","clicktodo","camera"].includes(source.dataset.nav)) {
        feedback.textContent = title + " shortcut sent.";
      }
    } catch {
      if (!alive() || current !== attempt) return;
      feedback.textContent = T("Couldn’t open {title}.", {title});
      retry.hidden = false;
      retry.onclick = () => { button.focus(); launch(button); };
    } finally {
      pending.delete(index);
      for (const copy of copies) copy.removeAttribute("aria-disabled");
    }
  }
  root.addEventListener("click", event => {
    const button = event.target.closest("button[data-entry]");
    if (button) launch(button);
  });
  filter();
}

const toolsLinkParams = new URLSearchParams(location.search);
if (toolsLinkParams.get("view") === "tools" && !toolsLinkParams.get("q") && !toolsLinkParams.get("upscale")) {
  window.addEventListener("DOMContentLoaded", showTools, {once:true});
}
