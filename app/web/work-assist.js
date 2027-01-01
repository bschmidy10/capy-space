"use strict";
// These views reuse the unlocked, local project sources. No extra index or saved queries.
window.capyAssist = (() => {
  const words = s => [...new Set((s || "").toLowerCase().match(/[\p{L}\p{N}]{3,}/gu) || [])]
    .filter(w => !/^(and|the|for|with|from|this|that|was|are|will|has|had|our|you|meeting|weekly|review|google|chrome|safari)$/.test(w));
  const score = (s, terms) => terms.filter(t => (s || "").toLowerCase().includes(t)).length;
  const key = title => words(title).slice(0, 2).join(" ") || title?.slice(0, 80) || "";
  let dialog, serial = 0;
  function clear() {
    ++serial;
    if (!dialog) return;
    const old = dialog;
    dialog = null;
    old.close();
    old.remove();
  }
  window.addEventListener("capy-window-context-revoked", clear);
  document.addEventListener("visibilitychange", () => { if (!capyOnScreen()) clear(); });

  // Saved items in the one search (⌘K): chats, files, screens, clips and meetings, under the pages and tools.
  let findRevision = 0, findTimer, findDone = true, findNext = null;
  const findBox = () => document.getElementById("everythingResults");
  function endFind(fill) {
    findDone = true;
    const box = findBox(), next = findNext;
    findNext = null;
    box.replaceChildren();
    fill?.(box);
    box.hidden = !box.childNodes.length;
    syncNothingFound();
    next?.();
  }
  const findNote = (text, role) => {
    const p = document.createElement("p");
    p.className = "found-note"; if (role) p.setAttribute("role", role); p.textContent = text;
    return p;
  };
  function find(q) {
    ++findRevision;
    clearTimeout(findTimer);
    findNext = null;
    if (q.length < 2) return endFind();
    if (!window.capyUnlocked || chatUnlocked === false) return endFind(offerUnlock);
    findDone = false;
    const box = findBox();
    if (!box.querySelector(".found")) { box.replaceChildren(findNote(T("Searching…"))); box.hidden = false; }
    findTimer = setTimeout(() => load(q, findRevision), 220);
  }
  // Runs once the search that is under way has ended; a newer search or closing drops it.
  function whenFound(next) { if (findDone) next(); else findNext = next; }
  function offerUnlock(box) {
    const b = document.createElement("button");
    b.type = "button"; b.className = "found";
    b.innerHTML = '<span class="org-result-icon" aria-hidden="true">'+icon("lock")+'</span><span>'+
      TH("Unlock to search your chats, files, clips, meetings and screens")+'</span>';
    b.onclick = async () => {
      try { await requireUnlock(); } catch { return; }
      await refreshStatus();
      const input = document.getElementById("toolQuery");
      if (!input.checkVisibility()) return;
      input.focus();
      find(input.value.trim());
    };
    box.append(b);
  }
  async function load(q, mine) {
    let locked = false;
    const failures = [], terms = words(q);
    const lists = await Promise.all(PICKER_TABS.map(async ([kind, label]) => {
      try {
        const rows = await projectPickerResults(kind, q, quietApi);
        return {kind, label, rows:rows.sort((a,b) => score(b.label,terms)-score(a.label,terms) || b.meta.ts-a.meta.ts)};
      } catch (e) {
        if (e.status === 423) locked = true;
        failures.push(label);
        return {kind, label, rows:[]};
      }
    }));
    if (mine !== findRevision) return;
    if (!capyOnScreen()) return endFind();
    if (locked) return endFind(offerUnlock);
    endFind(box => {
      for (const {kind, label, rows} of lists) if (rows.length) box.append(foundSection(kind, label, rows));
      if (failures.length) box.append(findNote(T("Couldn’t search: {names}", {names:failures.join(", ")})));
    });
  }
  function foundSection(kind, label, rows) {
    const section = document.createElement("section"), id = "found-" + kind;
    section.setAttribute("aria-labelledby", id);
    const render = count => {
      section.innerHTML = '<h3 id="'+id+'">'+esc(label)+'</h3>'+rows.slice(0, count).map((r, i) =>
        '<button type="button" class="found" data-found="'+i+'">'+(r.thumb ? '<img src="'+esc(r.thumb)+'" alt="" loading="lazy">' :
          '<span class="org-result-icon" aria-hidden="true">'+icon(PROJECT_KINDS[kind].icon)+'</span>')+
        '<span class="org-result-text"><b>'+esc(r.label || label)+'</b><span class="muted">'+esc(r.sub || "")+'</span></span></button>').join("")+
        (rows.length > count ? '<button type="button" class="ov-link found-more">'+TH("Show more")+'</button>' : "");
      section.querySelector(".found-more")?.addEventListener("click", () => {
        render(count + 10);
        section.querySelector('[data-found="'+count+'"]').focus();
      });
      for (const b of section.querySelectorAll("[data-found]")) b.onclick = () => openFound(kind, rows[+b.dataset.found], section);
    };
    render(3);
    return section;
  }
  async function openFound(kind, row, section) {
    if (kind === "chat" && (hub.chat.length || hub.temporary)) {
      section.querySelector(".found-note")?.remove();
      section.querySelector("h3").after(findNote(T("Start a new chat in Ask Capy, then open this saved chat."), "alert"));
      return;
    }
    document.getElementById("toolPicker").close();
    const saved = document.querySelector("#chatHistory")?.openSaved;
    if (kind === "chat" && saved) return saved(row.ref.id);
    return openProjectItem({kind, ref:row.ref}, document.getElementById("commandTrigger"));
  }
  const dropFound = () => { if (document.getElementById("toolPicker").open) document.getElementById("toolPicker").close(); };
  window.addEventListener("capy-window-context-revoked", () => find(""));
  document.addEventListener("visibilitychange", () => { if (!capyOnScreen()) dropFound(); });
  function noteBlock(title, lines) {
    const text = lines.filter(Boolean).slice(0, 5);
    return text.length ? '<section><h3>'+esc(title)+'</h3>'+text.map(t=>'<p>'+esc(String(t).slice(0, 520))+'</p>').join("")+'</section>' : "";
  }
  function notes(item, m) {
    const n = m?.notes;
    if (!n) return "";
    return noteBlock(T("Previous meeting"), [item.label, n.summary]) +
      noteBlock(T("Decisions"), n.decisions || []) + noteBlock(T("Open questions"), n.open_questions || []) +
      noteBlock(T("Outstanding actions"), (n.action_items || []).filter(a=>!a.done).map(a=>[a.owner,a.task,a.due].filter(Boolean).join(" · ")));
  }
  async function open(mode, title = "", project = null) {
    if (!capyOnScreen() || dialog) return;
    const attempt = ++serial;
    if (!window.capyUnlocked || chatUnlocked === false) {
      try { await requireUnlock(); } catch { return; }
    }
    if (!capyOnScreen() || attempt !== serial) return;
    window.capyLayout?.compact(false);
    const d = dialog = document.createElement("dialog");
    d.className = "org-picker work-assist";
    d.setAttribute("aria-labelledby", "assistHeading");
    const heading = {resume:T("Resume work"), prep:T("Prepare for meeting"),
      project:T("Suggested items")}[mode];
    d.innerHTML = '<div class="chat-details-heading"><h2 id="assistHeading">'+esc(heading)+'</h2>'+
      '<button type="button" class="btn sm" data-close>'+TH("Done")+'</button></div>'+
      '<div class="assist-context"></div><label class="org-search"><span class="sr-only">'+TH("Search local sources")+
      '</span><input class="hkrec" type="search" autocomplete="off" maxlength="180" placeholder="'+TH("Search chats, files, screens, clips and meetings")+'"></label>'+
      '<div role="status" class="muted"></div><div class="assist-body"></div>';
    document.body.append(d);
    const input = d.querySelector("input"), context = d.querySelector(".assist-context");
    const status = d.querySelector("[role=status]"), body = d.querySelector(".assist-body");
    let revision = 0, timer;
    d.onclose = () => { clearTimeout(timer); if (dialog === d) dialog = null; d.remove(); };
    d.querySelector("[data-close]").onclick = clear;
    const active = () => dialog === d && d.open && capyOnScreen();
    showShellDialog(d);
    input.focus();
    async function request(path) {
      try { return await quietApi(path); }
      catch (e) { if (e.status === 423 && active()) clear(); throw e; }
    }
    async function load() {
      if (!active()) return;
      const mine = ++revision, q = input.value.trim(), terms = words(q);
      const current = () => active() && revision === mine;
      body.replaceChildren();
      status.textContent = T("Searching…");
      const kinds = PICKER_TABS.filter(([k]) => k !== "file" || q);
      const failures = [];
      const lists = await Promise.all(kinds.map(async ([kind,label])=>{
        try {
          const rows = await projectPickerResults(kind, q, request);
          const sorted = rows.filter(r=>!project?.has(kind, r.ref.id))
            .sort((a,b)=>score(b.label,terms)-score(a.label,terms) || b.meta.ts-a.meta.ts);
          return {kind,label,rows:sorted};
        } catch { failures.push(label); return {kind,label,rows:[]}; }
      }));
      if (!current()) return;
      let intro = "";
      if (mode === "prep" || mode === "resume") {
        const match = lists.find(x=>x.kind==="meeting")?.rows[0];
        const detail = mode === "prep" && match ?
          await request("/api/meetings/"+encodeURIComponent(match.ref.id)).catch(()=>{ failures.push(T("Meeting notes")); }) : null;
        if (!current()) return;
        intro = notes(match,detail);
      }
      body.innerHTML = intro;
      let found = 0;
      for (const {kind,label,rows} of lists) {
        if (!rows.length) continue;
        found += rows.length;
        const section = document.createElement("section");
        section.innerHTML = '<h3>'+esc(label)+' · '+rows.length+'</h3><ul class="org-results"></ul>';
        const list = section.querySelector("ul");
        const render = count => {
          list.innerHTML = rows.slice(0,count).map((r,i)=>'<li><span class="org-result-icon" aria-hidden="true">'+
            icon(PROJECT_KINDS[kind].icon)+'</span><span class="org-result-text"><b>'+esc(r.label || label)+
            '</b><span class="muted">'+esc(r.sub || "")+'</span></span><button class="btn sm" type="button" data-result="'+i+'">'+
            (project ? TH("Add") : TH("Open"))+'</button></li>').join("");
          if (rows.length>count) list.insertAdjacentHTML("beforeend",'<li><button type="button" class="ov-link" data-more>'+TH("Show more")+'</button></li>');
          list.querySelector("[data-more]")?.addEventListener("click",()=>render(count+10));
          for (const b of list.querySelectorAll("[data-result]")) {
            const row = rows[+b.dataset.result];
            b.setAttribute("aria-label", b.textContent+" "+row.label);
            if (project && project.has(kind,row.ref.id)) { b.disabled=true; b.textContent=T("Added"); }
            b.onclick = async () => {
              if (!current()) return;
              if (project) {
                b.disabled = true;
                try { await project.add(kind,row); b.textContent=T("Added"); }
                catch (e) { b.disabled=false; status.textContent=e.message; }
                return;
              }
              if (kind==="chat" && (hub.chat.length || hub.temporary)) {
                status.textContent=T("Start a new chat in Ask Capy, then open this saved chat.");
                return;
              }
              clear();
              const saved = document.querySelector("#chatHistory")?.openSaved;
              if (kind === "chat" && saved) await saved(row.ref.id);
              else await openProjectItem({kind,ref:row.ref}, $("#hubq") || document.body);
            };
          }
        };
        render(4);
        body.append(section);
      }
      status.textContent = [found || intro ? "" : T("Nothing found."), failures.length ?
        T("Unavailable on this device") + " · " + failures.join(", ") : ""].filter(Boolean).join(" ");
    }
    input.oninput = () => {
      ++revision; clearTimeout(timer); body.replaceChildren();
      timer = setTimeout(load, 250);
    };
    if (mode === "resume") {
      const today = await request("/api/today").catch(()=>null);
      if (!active() || revision) return;
      for (const m of today?.moments || []) {
        const b = document.createElement("button");
        b.type="button"; b.className="btn sm"; b.textContent=m.title || appName(m.app);
        b.onclick=()=>{ input.value=key(b.textContent); load(); };
        context.append(b);
      }
      title = today?.moments?.[0]?.title || "";
    } else context.textContent = title;
    input.value = key(title);
    await load();
  }
  return {open, find, whenFound, settled:() => findDone, evidence};

  // Highlight verbatim source text. A vocabulary match is a reading aid, never a truth rating.
  function evidence(answer, sources) {
    const refs = /\[(\d{1,2}(?:\s*,\s*\d{1,2})*)\]/g;
    const numbers = s => s.match(/\b\d+(?:[.,]\d+)?\b/g) || [];
    const parts = answer.slice(0,12000).split(/\n+|(?<=[.!?])\s+(?!\[)/u).slice(0,40);
    const excerpts = sources.slice(0,30).map(s=>String(s.text || "").slice(0,8000).match(/[^.!?\n]{1,360}[.!?]?/gu) || []);
    const rows = [];
    for (const part of parts) {
      const claim = part.replace(refs,"").trim(), terms = words(claim).slice(0,20);
      const ids = [...new Set([...part.matchAll(refs)].flatMap(m=>m[1].split(",").map(Number)))];
      if (!claim || (!ids.length && terms.length < 2)) continue;
      const checks = [];
      if (!ids.length) checks.push(TH("No citation for this statement."));
      const values = numbers(claim);
      const rankings = excerpts.map(lines=>{
        let best = "", overlap = 0;
        for (const line of lines) {
          const n = score(line,terms);
          if (n > overlap) { best = line; overlap = n; }
        }
        return {best,overlap};
      });
      for (const n of ids) {
        const r = rankings[n-1];
        if (!r || !r.overlap) {
          checks.push("["+n+"] "+TH("No matching passage found."));
          continue;
        }
        const highlight = r.best.split(/([\p{L}\p{N}]+)/u).map(t=>terms.includes(t.toLowerCase()) ?
          "<mark>"+esc(t)+"</mark>" : esc(t)).join("");
        checks.push('<button class="ov-link" type="button" data-src="'+(n-1)+'">['+n+']</button> “'+highlight+'”');
        if (values.some(v=>!numbers(r.best).includes(v))) checks.push(TH("Check the numbers against this passage."));
      }
      if (values.length && ids.length) {
        const i = rankings.findIndex((r,i)=>!ids.includes(i+1) && r.overlap>=2 && r.overlap>=terms.length*.6 &&
          numbers(r.best).some(v=>!values.includes(v)));
        if (i>=0) checks.push(TH("Another source gives different numbers.")+
          ' <button class="ov-link" type="button" data-src="'+i+'">['+(i+1)+']</button> “'+esc(rankings[i].best)+'”');
      }
      rows.push("<li><strong>"+esc(claim)+"</strong><br>"+checks.join("<br>")+"</li>");
    }
    return rows.length ? '<details class="answer-check"><summary>'+TH("Check against sources")+'</summary><p class="muted">'+
      TH("These are word and number matches. Read the excerpts to verify each claim.")+'</p><ol>'+rows.join("")+'</ol></details>' : "";
  }
})();
