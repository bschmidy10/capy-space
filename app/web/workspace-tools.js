"use strict";
window.capyWork = (()=>{
  let current, generation=0;
  function close() {
    generation++;
    if (current) {
      const old=current;
      current=null;
      old.close();
      old.remove();
    }
  }
  window.addEventListener("capy-window-context-revoked",close);
  document.addEventListener("visibilitychange",()=>{ if (!capyOnScreen()) close(); });
  function show(title,markup) {
    close();
    const d=current=document.createElement("dialog");
    d.className="org-picker work-assist work-panel";
    d.setAttribute("aria-labelledby","workTitle");
    d.innerHTML='<div class="chat-details-heading"><h2 id="workTitle">'+esc(title)+'</h2><button type="button" class="btn sm" data-close>'+
      TH("Close")+'</button></div>'+markup+'<div role="status" class="muted"></div>';
    d.onclose=()=>{ if (current===d) current=null; d.remove(); };
    d.querySelector("[data-close]").onclick=close;
    document.body.append(d);
    showShellDialog(d);
    return d;
  }
  async function follow(task="",owner="") {
    const attempt=++generation;
    if (!window.capyUnlocked || chatUnlocked===false) {
      try { await requireUnlock(); } catch { return; }
    }
    if (attempt!==generation || !capyOnScreen()) return;
    const d=show(T("Follow-ups"),'<form><label>'+TH("Waiting for")+
      '<input name="owner" class="hkrec" required maxlength="80" autocomplete="off"></label><label>'+TH("What do you need?")+
      '<input name="task" class="hkrec" required maxlength="200" autocomplete="off"></label><label>'+TH("Check back on")+
      '<input type="date" name="due" class="hkrec"></label><button class="btn go" type="submit">'+TH("Add follow-up")+
      '</button></form><div class="assist-body"></div>');
    const form=d.querySelector("form"), body=d.querySelector(".assist-body"), status=d.querySelector("[role=status]");
    form.elements.task.value=String(task || "").slice(0,200);
    form.elements.owner.value=String(owner || "").slice(0,80);
    form.elements.owner.focus();
    let revision=0;
    async function refresh(change, button) {
      const rev=++revision;
      if (button) button.disabled=true;
      status.textContent="";
      try {
        if (change) {
          await quietApi("/api/promises/waiting",change);
          if (change.task) form.reset();
        }
        if (current!==d || !d.open) return;
        const {waiting=[]}=await quietApi("/api/promises");
        if (current!==d || !d.open || rev!==revision) return;
        body.replaceChildren();
        if (!waiting.length) body.textContent=T("No outstanding follow-ups.");
        for (const item of waiting) {
          const block=document.createElement("section");
          block.innerHTML='<h3>'+esc(item.source.label)+'</h3><p>'+esc(item.task)+'</p><div class="row">'+
            '<strong class="'+(item.overdue?"overdue":"muted")+'">'+esc(item.due_label)+'</strong>'+
            '<button class="btn sm" type="button" data-delay>'+TH("Snooze until tomorrow")+'</button>'+
            '<button class="btn sm" type="button" data-done>'+TH("Done")+'</button></div>';
          block.querySelector("[data-delay]").onclick=e=>{
            const next=new Date();
            next.setDate(next.getDate()+1);
            next.setMinutes(next.getMinutes()-next.getTimezoneOffset());
            refresh({id:item.id,due:next.toISOString().slice(0,10)},e.currentTarget);
          };
          block.querySelector("[data-done]").onclick=e=>refresh({id:item.id,done:true},e.currentTarget);
          body.append(block);
        }
      } catch(e) { if (e.status===423 && current===d) close(); else status.textContent=e.message; }
      finally { if (button) button.disabled=false; }
    }
    form.onsubmit=e=>{
      e.preventDefault();
      if (!form.querySelector("button").disabled) refresh(Object.fromEntries(new FormData(form)),form.querySelector("button"));
    };
    await refresh();
  }
  function analyze(text) {
    const n=text.trim().split(/\s+/).length;
    if (n<20) return 0;
    const sentences=text.split(/[.!?]+(?:\s|$)/).filter(s=>s.trim()).length;
    const paragraphs=text.split(/\n\s*\n/).filter(s=>s.trim()).length;
    return 1+(n/Math.max(1,sentences)<16?1:0)+(n/Math.max(1,paragraphs)<55?2:0)+
      (/\b\w+[’'](?:t|re|ve|ll|d|m|s)\b/i.test(text)?4:0)+
      (/^\s*(?:hi|hey|hello|good morning|good afternoon)\b/im.test(text)?8:0)+
      (/^\s*(?:[-*•]|\d+\.)\s+/m.test(text)?16:0);
  }
  function describe(style) {
    if (!style) return T("Use Capy’s default style.");
    const n=style-1;
    return [n&1?T("Short sentences"):T("Longer sentences"),n&2?T("Short paragraphs"):T("Grouped paragraphs"),
      n&4?T("Contractions"):T("No contractions"),n&8?T("Friendly greetings"):T("Direct openings"),n&16?T("Lists"):T("Prose")].join(" · ");
  }
  function writing(p) {
    const d=show(T("Writing style"),'<p>'+TH("Paste a few messages you wrote. Capy keeps only the five preferences shown below for writing requests. Your examples stay in this editor.")+
      '</p><label>'+TH("Writing samples")+'<textarea rows="6" class="hkrec" autocomplete="off" spellcheck="false" maxlength="12000"></textarea></label>'+
      '<output></output><div class="layout-actions"><button type="button" class="btn" data-default>'+TH("Reset style")+
      '</button><button type="button" class="btn go" data-use disabled>'+TH("Use this style")+'</button></div>');
    const t=d.querySelector("textarea"), save=d.querySelector("[data-use]");
    t.focus();
    const preview=()=>{
      const style=analyze(t.value);
      save.disabled=!style;
      d.querySelector("output").textContent=style?describe(style):T("Enter at least 20 words.");
    };
    t.oninput=preview; preview();
    async function apply(writing_style) {
      try {
        const r=await quietApi("/api/prefs/all",{writing_style});
        if (r.error || r.writing_style!==writing_style) throw Error(T("Couldn’t save writing preferences."));
        p.writing_style=writing_style;
        if ($("#styleSummary")) $("#styleSummary").textContent=describe(writing_style);
        t.value="";
        if (current===d) close();
      } catch(e) { d.querySelector("[role=status]").textContent=e.message; }
    }
    save.onclick=()=>apply(analyze(t.value));
    d.querySelector("[data-default]").onclick=()=>apply(0);
  }
  function resources(h) {
    const m=h.memory || {}, power=h.power || {};
    const size=n=>Number.isFinite(n)?(n>=1024?(n/1024).toFixed(1)+" GB":Math.round(n)+" MB"):T("Unavailable");
    const total=Object.values(h.storage_mb||{}).reduce((a,b)=>a+b,0);
    let delta="";
    try {
      const day=new Date().toISOString().slice(0,10), key="capy.storage.samples";
      const rows=JSON.parse(localStorage.getItem(key)||"[]").filter(r=>r.day<day && Number.isFinite(r.total)).slice(-29);
      if (rows.length) delta=T("{change} MB since {date}",{change:(total-rows[0].total).toFixed(1),date:rows[0].day});
      localStorage.setItem(key,JSON.stringify([...rows,{day,total}]));
    } catch {}
    const items=[[T("App memory"),size(m.footprint_mb)],[T("Peak memory"),size(m.peak_mb)],
      [T("Memory limit"),size(m.hard_mb)],...[...Object.entries(m.engines_mb||{})].map(([k,v])=>[k,size(v)]),
      [T("Chat engine"),h.chat_backend || T("Unavailable")],
      [T("Power mode"),[power.mode,power.ac===true?T("Plugged in"):power.ac===false?T("On battery"):"",
        Number.isFinite(power.percent)?power.percent+"%":""].filter(Boolean).join(" · ") || T("Unavailable")],
      [T("Storage measured"),(total/1000).toFixed(2)+" GB"+(delta?" · "+delta:"")]];
    return '<div class="resource-panel"><div class="row"><b>'+TH("Resources")+'</b><button type="button" class="btn sm" data-refresh-health>'+
      TH("Refresh")+'</button></div><dl>'+items.map(([k,v])=>'<div><dt>'+esc(k)+'</dt><dd>'+esc(v)+'</dd></div>').join("")+
      '</dl><span class="muted">'+esc(power.what || T("Storage changes are sampled when you open Health."))+'</span></div>';
  }
  return {follow,writing,analyze,describe,resources};
})();
