"use strict";
// Store layout choices and opaque project IDs only. Titles are fetched under the current unlock.
window.capyLayout = (() => {
  const key = "capy.layout.v1";
  const sections = {today:"Today", tools:"Tools", clips:"Recent copies", favorites:"Favorites"};
  const links = {clicktodo:"Click to Do", keepawake:"Keep awake", timeline:"Screen history", files:"Files", clipboard:"Clipboard", projects:"Projects", people:"People",
    snippets:"Snippets", meetings:"Meeting notes", recap:"Day in review", alerts:"Alerts", filefix:"Quick file fixes", capyplugins:"Plugins",
    timespent:"Where my time went", capyshield:"Capy Shield"};
  const primary = ["timeline","files","clipboard","projects","people"], secondary = ["snippets","meetings"];
  function load() {
    try {
      const value = JSON.parse(localStorage.getItem(key));
      if (value && typeof value === "object" && !Array.isArray(value)) return value;
    } catch { /* unavailable or corrupt storage */ }
    return {};
  }
  let model = load();
  const list = id => Array.isArray(model[id]) ? model[id] : [];
  const order = (id, options) => [...new Set([...list(id).filter(k => options.includes(k)), ...options])];
  function save() {
    try { localStorage.setItem(key, JSON.stringify(model)); }
    catch { return false; }
    return true;
  }
  const nav = document.querySelector("#appNav nav");
  function sidebar() {
    if (!nav) return;
    const group = nav.querySelector(".nav-group");
    for (const [id, keys, parent, before] of [["primary",primary,nav,nav.querySelector("#navToolsLabel")],
      ["secondary",secondary,group,group?.querySelector('[data-nav="tools"]')]]) {
      if (!parent || !before) continue;
      for (const name of order(id, keys)) {
        const button = parent.querySelector('[data-nav="'+name+'"]');
        if (button) { button.hidden = list("hiddenNav").includes(name); parent.insertBefore(button, before); }
      }
    }
  }
  sidebar();
  function editor() {
    const d = document.createElement("dialog");
    d.className = "glass-raised home-editor";
    d.setAttribute("aria-labelledby","layoutTitle");
    document.body.append(d);
    const before = JSON.stringify(model);
    function redraw() {
      const group = (name, id, options, hide, labels) =>
        '<fieldset><legend>'+TH(name)+'</legend>'+order(id,options).map((k,i) =>
          '<div class="layout-choice"><label><input type="checkbox" data-list="'+hide+'" value="'+k+'" '+
          (list(hide).includes(k) === (hide === "favorites") ? "checked" : "")+'> '+TH(labels[k])+'</label>'+
          (hide === "favorites" ? "" : [-1,1].map(step =>
            '<button type="button" class="btn sm" data-move="'+id+'" data-choice="'+k+'" data-step="'+step+
            '" aria-label="'+TH(step < 0 ? "Move up" : "Move down")+" · "+TH(labels[k])+'" '+
            (i+step < 0 || i+step >= options.length ? "disabled" : "")+'>'+(step < 0 ? "↑" : "↓")+'</button>').join(""))+
          '</div>').join("")+'</fieldset>';
      const flag = (id,label) => '<label><input type="checkbox" data-flag="'+id+'" '+(model[id] ? "checked" : "")+'> '+TH(label)+'</label>';
      d.innerHTML = '<h2 id="layoutTitle">'+TH("Customize Home")+'</h2><div class="layout-scroll">'+
        (window.chrome?.webview?.platform === "macos" ? flag("compact","Start with a compact question box on Mac") : "")+
        group("Home sections","sections",Object.keys(sections),"hidden",sections)+flag("noHints","Hide suggested questions")+
        group("Sidebar","primary",primary,"hiddenNav",links)+group("Sidebar tools","secondary",secondary,"hiddenNav",links)+
        group("Favorite pages","links",Object.keys(links),"favorites",links)+
        '<p class="muted">'+TH("Pinned chats and projects appear in Favorites when unlocked.")+'</p></div>'+
        '<div class="layout-actions"><button class="btn" data-reset>'+TH("Reset")+'</button><button class="btn" data-cancel>'+TH("Cancel")+
        '</button><button class="btn primary" data-save>'+TH("Save")+'</button></div><span role="status"></span>';
    }
    redraw();
    d.onchange = e => {
      const {flag,list:id} = e.target.dataset, {checked,value} = e.target;
      if (flag) model[flag] = checked;
      if (id) model[id] = [...list(id).filter(k => k !== value), ...(checked === (id==="favorites") ? [value] : [])];
    };
    d.onclick = e => {
      const b = e.target.closest("button"); if (!b) return;
      const {move,choice,step} = b.dataset;
      if (move) {
        const options = {sections:Object.keys(sections),primary,secondary}[move];
        const next = order(move, options), i = next.indexOf(choice);
        next.splice(i,1); next.splice(i+Number(step),0,choice); model[move]=next;
        redraw();
        d.querySelector('[data-choice="'+choice+'"]:not(:disabled)')?.focus();
      } else if (b.hasAttribute("data-reset")) { model={projects:list("projects")}; redraw(); }
      else if (b.hasAttribute("data-cancel")) d.close();
      else if (b.hasAttribute("data-save")) {
        if (!save()) { d.querySelector('[role="status"]').textContent = T("Couldn’t save these choices."); return; }
        d.returnValue="saved"; sidebar(); d.close();
        document.querySelector(".ov-dash")?.applyLayout?.();
      }
    };
    d.onclose = () => { if (d.returnValue !== "saved") model=JSON.parse(before); d.remove(); };
    d.showModal();
  }
  function decorate(dash, signal) {
    const rows = [...dash.querySelectorAll(".ov-row")], fav = document.createElement("section");
    fav.className = "ov-row ov-favorites";
    fav.innerHTML = '<h2>'+TH("Favorites")+'</h2><div class="favorite-links"></div>';
    const controls = document.createElement("div");
    controls.className = "home-layout-actions";
    controls.innerHTML = '<button type="button" class="ov-link">'+TH("Customize Home")+'</button>';
    controls.querySelector("button").onclick = editor;
    for (const [mode, label] of [["resume", T("Resume work")], ["search", T("Search everything")]]) {
      const b = document.createElement("button");
      b.className = "ov-link";
      b.type = "button";
      b.textContent = label;
      b.onclick = () => window.capyAssist.open(mode);
      controls.append(b);
    }
    const follow=document.createElement("button");
    follow.className="ov-link"; follow.type="button"; follow.textContent=T("Follow-ups");
    follow.onclick=()=>capyWork.follow(); controls.append(follow);
    dash.prepend(controls);
    const nodes = {today:rows[0],tools:rows[1],clips:rows[2],favorites:fav};
    let version = 0;
    function disclosure(row, key) {
      row.classList.toggle("ov-collapsed",list("collapsed").includes(key));
      const heading = row.querySelector("h2");
      if (!heading.querySelector("button")) {
        const b = document.createElement("button"); b.type="button"; b.className="ov-disclosure";
        b.textContent=heading.textContent; heading.replaceChildren(b);
        b.onclick=()=>{
          const collapsed = row.classList.toggle("ov-collapsed");
          model.collapsed=[...list("collapsed").filter(s=>s!==key),...(collapsed?[key]:[])]; save();
          b.setAttribute("aria-expanded", String(!collapsed));
        };
      }
      heading.firstElementChild.setAttribute("aria-expanded",String(!row.classList.contains("ov-collapsed")));
    }
    dash.loadFavorites = async granted => {
      const revision = ++version;
      const box = fav.querySelector(".favorite-links"); box.replaceChildren();
      const add = (label,run) => {
        const b=document.createElement("button"); b.type="button"; b.className="ov-chip"; b.textContent=label; b.onclick=run; box.append(b);
      };
      for (const name of Object.keys(links)) if (list("favorites").includes(name)) add(T(links[name]),()=>openShellDestination(name));
      const show = () => { fav.hidden = !box.childElementCount || list("hidden").includes("favorites"); };
      show();
      if (!granted || hub.temporary || list("hidden").includes("favorites")) return;
      const current = () => revision===version && !signal.aborted && capyOnScreen() && !hub.temporary && window.capyUnlocked && chatUnlocked === true;
      if (list("projects").length) {
        const projects=await quietApi("/api/projects").catch(()=>null);
        if (!current()) return;
        for (const p of projects?.projects || []) if (list("projects").includes(p.id)) add(p.name,()=>showProject(p.id));
      }
      if (!current()) return;
      for (const c of chatHistory.rows.filter(c=>c.pinned).slice(0,6)) add(c.title,()=>document.querySelector("#chatHistory")?.openSaved?.(c.id));
      show();
    };
    dash.applyLayout=()=>{
      for (const id of order("sections",Object.keys(nodes))) {
        const row=nodes[id]; if (!row) continue;
        row.hidden=list("hidden").includes(id); disclosure(row,id); dash.append(row);
      }
      dash.classList.toggle("ov-no-hints",!!model.noHints);
      dash.loadFavorites(window.capyUnlocked === true && capyOnScreen());
    };
    dash.applyLayout();
    signal.addEventListener("abort",()=>{ version++; },{once:true});
    window.addEventListener("capy-pins-changed",()=>dash.loadFavorites(window.capyUnlocked),{signal});
  }
  function pinProject(container,id) {
    const b=document.createElement("button"); b.className="btn sm"; b.type="button";
    const render=()=>{ b.textContent=list("projects").includes(id)?T("Unpin from Home"):T("Pin to Home"); };
    b.onclick=()=>{ model.projects=list("projects").includes(id)?list("projects").filter(v=>v!==id):[...list("projects"),id]; save(); render(); };
    container.querySelector(".project-pin")?.remove(); b.classList.add("project-pin"); container.prepend(b); render();
  }
  let small=false;
  function compact(value) {
    const bridge=window.chrome?.webview;
    value = Boolean(value && model.compact && bridge?.platform==="macos" && document.body.classList.contains("overlay") &&
      !document.body.matches(".mac-window,.mac-side-panel") && !hub.chat.length && !hub.image && document.querySelector("#homeRecent"));
    if (small===value) return;
    small=value;
    document.body.classList.toggle("capy-compact",value);
    bridge?.postMessage(value?"compact-start":"compact-end");
  }
  document.addEventListener("click",e=>{ if (small && e.target.closest("button,summary,a")) compact(false); },true);
  document.addEventListener("submit",()=>compact(false),true);
  document.addEventListener("keydown",e=>{ if (small && (e.key==="Tab" || e.metaKey || e.ctrlKey || e.key==="Enter")) compact(false); },true);
  document.addEventListener("input",e=>{ if (small && e.target.id==="hubq" && e.target.scrollHeight>110) compact(false); },true);
  return {decorate, pinProject, editor, compact};
})();
