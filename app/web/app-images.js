"use strict";
// Capy Space app, part 2 of 3: Create (text-to-image) and the photo editor.
// Loaded after app.js, which holds the shared helpers ($, api, card), the timeline and search.

// ---------------------------------------------------------------- create (text-to-image)
const cr = { engine: "fast", style: "none", count: 1, size: 768, prompt: "", seed: -1, poll: null,
  starting:false, job:null };
const STYLE_LABELS = { none: "No style", photo: "Photo", cinematic: "Cinematic", oil: "Oil painting", watercolor: "Watercolor",
  anime: "Anime", "3d": "3D render", pixel: "Pixel art", sketch: "Sketch" };

function genCard(im) {
  return `<div class="card" data-gen="${esc(im.name)}"><img loading="lazy" src="/api/create/img/${encodeURIComponent(im.name)}" alt="">
    <div class="meta"><div class="t"><span>${esc(im.model || "")}${im.seconds ? ` · ${im.seconds}s` : ""}</span><span>seed ${esc(im.seed ?? "")}</span></div>
    <div class="title" title="${esc(im.prompt || "")}">${esc(im.prompt || "")}</div>
    <div class="acts"><button class="btn" data-genedit="${esc(im.name)}">Edit</button><button class="btn" data-genup="${esc(im.name)}">Upscale</button><button class="btn" data-genreveal="${esc(im.name)}">Show in folder</button>
    <button class="btn" data-genseed="${esc(im.seed ?? -1)}">Reuse seed</button>
    <a class="btn" href="/api/create/img/${encodeURIComponent(im.name)}?clean=1" download="capy-image.png">Download without metadata</a></div></div></div>`;
}

async function showCreate(openJob = null) {
  setNav("create");
  main.innerHTML = '<div class="empty" role="status">Opening Image Creator…</div>';
  const loading = main.firstElementChild;
  let info;
  try { info = await api("/api/create/info"); }
  catch {
    if (loading.isConnected) {
      loading.innerHTML = 'Couldn’t load Image Creator. <button class="btn">Try again</button>';
      loading.querySelector("button").onclick = () => showCreate(openJob);
    }
    return;
  }
  if (!loading.isConnected) return;
  const eng = info.engines;
  const engines = [["fast", "Fast (512 × 512)"], ["best", "Standard"], ["light", "Lower memory"]]
    .filter(([engine]) => eng[engine]);
  if (!eng[cr.engine]) {
    cr.engine = engines[0]?.[0] || "best";
    cr.count = 1;
  }
  const ready = !!eng[cr.engine];
  const seg = (key, opts) => `<span class="seg">${opts.map(([v, l]) =>
    `<button data-c${key}="${v}" class="${String(cr[key]) === String(v) ? "on" : ""}">${l}</button>`).join("")}</span>`;
  main.innerHTML = `<div class="create"><h1>Image Creator</h1>
    <label for="cprompt" class="sr-only">Image description</label><textarea id="cprompt" placeholder="Describe the image you want to create">${esc(cr.prompt)}</textarea>
    <div class="row"><label for="cstyle">Style</label><select id="cstyle" class="btn">
      ${Object.entries(STYLE_LABELS).map(([value,label]) =>
        `<option value="${value}" ${cr.style === value ? "selected" : ""}>${label}</option>`).join("")}</select></div>
    <div class="row">
      <button class="btn go" id="cgo" ${ready ? "" : "disabled"}>Create</button>
      ${isNativeMacApp() ? '<button class="btn" id="csetup">Media setup</button>' : ""}
    </div>
    <details class="create-options" ${ready ? "" : "hidden"}><summary>Image options</summary>
    <div class="row"><button class="btn" id="cenh">Suggest prompt details</button><span id="cenhst" role="status"></span></div>
    ${engines.length > 1 ? `<div class="eng" aria-label="Rendering mode">${engines.map(([engine, label]) =>
      `<button type="button" data-ceng="${engine}" class="${cr.engine === engine ? "on" : ""}" aria-pressed="${cr.engine === engine}">${label}</button>`).join("")}</div>` : ""}
    <div class="row">Images ${seg("count", cr.engine === "fast" ? [[1, "1"], [2, "2"], [4, "4"]] : [[1, "1"], [2, "2"]])}
      ${cr.engine !== "fast" ? `Size ${seg("size", [[512, "512"], [768, "768"], [1024, "1024"]])}` : ""}
      <label for="cseed">Seed</label> <input type="number" id="cseed" value="${cr.seed}" style="width:120px" title="-1 = random">
      <button class="btn" id="cpreview" ${ready ? "" : "disabled"}>Quick preview</button>
      <label><input type="checkbox" id="conac" ${cr.onAC ? "checked" : ""}> Wait until plugged in</label></div>
    ${cr.engine === "fast" ? `<div class="row">Avoid <input type="text" id="cneg" placeholder="(optional) things to leave out, e.g. text, watermark" style="flex:1"></div>` : ""}
    </details>
    <div id="cstatus" role="status" tabindex="-1">${ready ? "" : esc(info.setup || "No image engine is available.")}</div><div class="grid gen" id="cres"></div>
    <h2>Recent creations</h2><div class="grid gen" id="crecent"></div></div>`;
  const prompt = $("#cprompt");
  $("#cprompt").addEventListener("input", (e) => (cr.prompt = e.target.value));
  $("#cprompt").addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) $("#cgo").click(); });
  $("#cstyle").onchange = e => { cr.style = e.target.value; };
  main.querySelectorAll("[data-ceng],[data-ccount],[data-csize]").forEach((b) => b.addEventListener("click", () => {
    const d = b.dataset;
    if (d.ceng) {
      cr.engine = d.ceng;
      cr.count = 1;
      return showCreate().then(() => {
        const choice = main.querySelector(`[data-ceng="${d.ceng}"]`);
        if (choice) { choice.closest("details").open = true; choice.focus(); }
      });
    }
    if (d.ccount) cr.count = +d.ccount; if (d.csize) cr.size = +d.csize;
    b.parentElement.querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b));
  }));
  $("#cenh").addEventListener("click", async () => {
    const p = prompt.value.trim(), feedback = $("#cenhst");
    if (!p) return;
    feedback.innerHTML = `<span class="spinner"></span>Suggesting prompt details…`;
    try {
      const r = await api("/api/create/enhance", {prompt:p});
      if (!prompt.isConnected || prompt.value.trim() !== p) { feedback.textContent = ""; return; }
      prompt.value = cr.prompt = r.prompt; feedback.textContent = "Done - edit it if you like.";
    } catch { feedback.textContent = "Couldn’t enhance the prompt. Try again."; }
  });
  $("#cgo").onclick = () => startCreate(false);
  $("#cpreview").onclick = () => startCreate(true);
  $("#conac").onchange = e => { cr.onAC = e.target.checked; };
  $("#csetup")?.addEventListener("click", () => window.chrome?.webview?.postMessage("media-setup"));
  if (typeof openJob === "string" && /^[0-9a-f]{12}$/.test(openJob)) {
    cr.job = openJob;
    $("#cstatus").focus();
  }
  if (cr.starting || cr.job) $("#cgo").disabled = $("#cpreview").disabled = true;
  if (cr.job) pollCreate(cr.job, $("#cstatus"));
  loadRecentCreations($("#crecent"));
}

async function loadRecentCreations(gallery) {
  try {
    const recent = await api("/api/create/recent");
    if (gallery.isConnected) gallery.innerHTML = recent.length ? recent.map(genCard).join("") : '<div class="empty">No recent creations.</div>';
  } catch { if (gallery.isConnected) gallery.textContent = "Recent creations are unavailable."; }
}

async function startCreate(preview = false) {
  if (cr.starting || cr.job) return;
  cr.prompt = $("#cprompt").value.trim(); cr.seed = +($("#cseed").value || -1);
  if (!cr.prompt) return $("#cprompt").focus();
  cr.starting = true;
  $("#cgo").disabled = $("#cpreview").disabled = true;
  try {
    const job = await api("/api/create", { prompt: cr.prompt, engine: cr.engine, style: cr.style, count: cr.count,
      size: cr.size, seed: cr.seed, negative: $("#cneg") ? $("#cneg").value : "", preview, on_ac:!!cr.onAC });
    cr.job = job.id;
    if ($("#cstatus")) pollCreate(job.id, $("#cstatus"));
  } catch {
    const status = $("#cstatus");
    if (status) { status.textContent = "Couldn’t start creation. Try again."; $("#cgo").disabled = $("#cpreview").disabled = false; }
  } finally { cr.starting = false; }
}

function bindImageCancel(button, jobId) {
  button.textContent = "Cancel";
  button.hidden = false;
  button.disabled = false;
  button.onclick = async () => {
    button.disabled = true;
    button.textContent = "Cancelling…";
    try { await api("/api/create/cancel", {id:jobId}); }
    catch {
      button.textContent = "Retry cancellation";
      button.disabled = false;
    }
  };
}

async function pollCreate(id, status) {
  if (!status.isConnected || cr.job !== id) return;
  clearTimeout(cr.poll);
  let j;
  try { j = await api(`/api/create/job/${id}`); } catch {
    if (status.isConnected && cr.job === id) {
      status.innerHTML = 'Couldn’t check this job. <button class="btn">Check again</button>';
      status.querySelector("button").onclick = e => { e.currentTarget.disabled = true; pollCreate(id, status); };
    }
    return;
  }
  if (!status.isConnected || cr.job !== id) return;
  const pct = Math.round((j.progress || 0) * 100), secs = Math.round(Date.now() / 1000 - j.started);
  if (j.status === "running" || j.status === "queued") {
    if (!status.querySelector("#ccancel")) {
      status.innerHTML = '<div class="row"><span class="spinner"></span><span data-progress></span><button class="btn" id="ccancel">Cancel</button></div><div class="prog"><div></div></div>';
      bindImageCancel(status.querySelector("#ccancel"), id);
    }
    status.querySelector("[data-progress]").textContent = j.status === "queued" ? (j.phase === "waiting for power" ? "Waiting for power" : "Queued") :
      `Generating · ${j.phase || ""} · ${pct}% · ${secs}s`;
    status.querySelector(".prog div").style.setProperty("--progress", String(Math.min(100, Math.max(0, pct)) / 100));
    $("#cres").innerHTML = (j.images || []).map((im) => genCard({ ...im, prompt: j.prompt })).join("");
    cr.poll = setTimeout(() => pollCreate(id, status), j.engine === "fast" ? 400 : 1500);
    return;
  }
  cr.job = null;
  $("#cgo").disabled = $("#cpreview").disabled = false;
  $("#cstatus").innerHTML = j.status === "done"
    ? `<div class="row">Saved to MyRecall Creations in ${j.seconds}s.</div>`
    : j.status === "cancelled" ? "Creation cancelled. Choose Create to try again."
    : `<div class="answer">Generation failed: ${esc(j.error || "unknown error")}</div>${j.prompt ? '<button type="button" class="btn" id="cretryDraft">Load prompt for retry</button>' : ""}`;
  if ($("#cretryDraft")) $("#cretryDraft").onclick = () => {
    $("#cprompt").value = cr.prompt = j.prompt;
    $("#cprompt").focus();
  };
  $("#cres").innerHTML = (j.images || []).map((im) => genCard({ ...im, prompt: j.prompt })).join("");
  loadRecentCreations($("#crecent"));
}

// ---------------------------------------------------------------- photo editor (NPU: LaMa, SAM2, U2Net, Depth)
const ed = { id: null, w: 0, h: 0, name: "image", tool: "click", size: 40, v: 0, amount: 0.6, busy: false };

function showEditor(upscale = false, replace = false) {
  setNav("edit");
  if (!replace && $("#edwork")?.hasChildNodes()) return;
  ed.id = null; ed.busy = false;
  main.innerHTML = `<h2>Edit photo</h2>
    <div class="drop" id="eddrop"><b>Drop a photo here, or click to choose one</b>
      Edit a photo or increase its resolution.
      <input type="file" id="edfile" accept="image/*" hidden></div><div id="edwork" style="overflow-wrap:anywhere"></div>`;
  wireImagePicker($("#eddrop"), $("#edfile"), (file, name) => loadEditor(file, name, upscale === true));
}

async function loadEditor(blob, name, upscale = false) {
  const work = $("#edwork");
  work.innerHTML = `<div class="upinfo" role="status"><span class="spinner"></span><span>Loading ${esc(name)}…</span></div>`;
  const loading = work.firstElementChild;
  let j;
  try {
    const r = await fetch(`/api/edit/load?name=${encodeURIComponent(name)}`, {method:"POST",
      headers:{"Content-Type":"application/octet-stream", "X-MyRecall":"1"}, body:blob});
    j = await r.json();
    if (!r.ok || !j.id) throw new Error();
  } catch {
    if (loading.isConnected) work.innerHTML = '<div class="answer" role="status">Couldn’t open this image. Choose an image to try again.</div>';
    return;
  }
  if (!loading.isConnected) return;
  const upscaleModes = j.upscale_modes ?? ["quality", "fast"];
  const actions = new Set(j.actions ?? ["erase", "select", "removebg", "blur", "restyle"]);
  const canErase = actions.has("erase"), canSelect = canErase && actions.has("select");
  const initialTool = canSelect ? ed.tool || "click" : canErase ? "brush" : null;
  const upscaleOptions = [["quality", "Best quality"], ["fast", "Fast"]]
    .filter(([value]) => upscaleModes.includes(value))
    .map(([value, label]) => `<option value="${value}">${label}</option>`).join("");
  Object.assign(ed, { id: j.id, w: j.w, h: j.h, name, v: j.version ?? 1, tool: initialTool, canUndo: false, busy: false, history:j.history || ["Original"] });
  $("#eddrop").style.display = "none";
  $("#edwork").innerHTML = `
    <div class="edbar">
      <button class="btn ${ed.tool === "click" ? "on" : ""}" data-tool="click" ${canSelect ? "" : "hidden"} title="Click an object to select it">Click to select</button>
      <button class="btn ${ed.tool === "brush" ? "on" : ""}" data-tool="brush" ${canErase ? "" : "hidden"} title="Paint over what you want to change">Brush</button>
      <input type="range" id="edsize" min="5" max="150" value="${ed.size}" ${canErase ? "" : "hidden"} aria-label="Brush size">
      <button class="btn" id="edclear" ${canErase ? "" : "hidden"}>Clear selection</button>
      <button class="btn primary" id="ederase" ${canErase ? "" : "hidden"}>Erase selection</button>
      <button class="btn" id="edrmbg" ${actions.has("removebg") ? "" : "hidden"}>Remove background</button>
      <button class="btn" id="edblur" ${actions.has("blur") ? "" : "hidden"}>Blur background</button>
      <input type="range" id="edamt" min="0" max="100" value="${ed.amount * 100}" ${actions.has("blur") ? "" : "hidden"} aria-label="Blur strength">
    </div>
    <details ${actions.has("restyle") ? "" : "hidden"}><summary>Restyle photo</summary>
      <div class="edbar"><select id="edstyle" class="btn" aria-label="Photo style">
        ${["watercolor", "oil", "anime", "sketch", "comic", "cyberpunk", "clay", "pixel"].map((s) => `<option value="${s}">${{ oil: "Oil painting", sketch: "Pencil sketch", clay: "3D clay", pixel: "Pixel art" }[s] || s[0].toUpperCase() + s.slice(1)}</option>`).join("")}
      </select>
      <input type="range" id="edstr" min="30" max="90" value="60" title="How much to change: left keeps more of the photo">
      <label class="muted" title="512px instead of 768px: about twice as fast"><input type="checkbox" id="edquick"> quick</label>
      <button class="btn" id="edrestyle">Restyle</button><button class="btn" id="edcancel" hidden>Cancel</button>
      </div>
    </details>
    <div class="edbar">
      <button class="btn" id="edundo" disabled>Undo</button><button class="btn" id="edreset">Reset</button>
      <button class="btn" id="edcmp" title="Hold to see the original">Hold to compare</button>
      <button class="btn" id="edpair" aria-pressed="false">Side-by-side</button>
      <label>Edit history <select class="btn" id="edhistory"></select></label><button class="btn" id="edrestore">Restore edit</button>
      <a class="btn" id="eddl" style="text-decoration:none">Download PNG</a>
      <button class="btn" id="ednew">Open another</button>
    </div>
    <details id="edupoptions"${upscale ? " open" : ""} ${upscaleOptions || isNativeMacApp() ? "" : "hidden"}>
      <summary>Upscale</summary>
      <div class="edbar">
        <label>Size <select class="btn" id="edscale"><option value="2">2×</option><option value="4" selected>4×</option></select></label>
        <label>Model <select class="btn" id="edmodel"${upscaleOptions ? "" : " disabled"}>${upscaleOptions || '<option>Setup required</option>'}</select></label>
        <button class="btn" id="edupscale"${upscaleOptions ? "" : " disabled"}>Upscale photo</button>
        ${upscaleOptions ? "" : '<button type="button" id="edsetup" class="btn">Media setup</button>'}
      </div>
    </details>
    ${isNativeMacApp() && !canErase && !actions.has("removebg") ? '<button type="button" class="btn" id="edMediaSetup">Media setup</button>' : ""}
    <div class="upinfo" id="edinfo" role="status">${canErase ? (canSelect ? "Click or brush over an object, then choose Erase selection." : "Brush over the area to remove, then choose Erase selection.") : ""}</div>
    <div class="stage" id="edstage"><img id="edimg" alt="Current photo"><canvas id="edmask" width="${ed.w}" height="${ed.h}" ${canErase ? "" : "hidden"}></canvas></div>
    <div id="edcomparison" hidden style="display:none;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px">
      <figure style="margin:0"><img alt="Original" style="width:100%"><figcaption>Original</figcaption></figure>
      <figure style="margin:0"><img alt="Current edit" style="width:100%"><figcaption>Current edit</figcaption></figure></div>`;
  refreshEditImage();
  wireEditor();
  $("#edMediaSetup")?.addEventListener("click", () => window.chrome.webview.postMessage("media-setup"));
  return true;
}

function refreshEditImage() {
  $("#edimg").src = `/api/edit/${ed.id}/image.png?version=${ed.v}`;
  if (!$("#edcomparison").hidden) $("#edcomparison figure:last-child img").src = $("#edimg").src;
  $("#edhistory").replaceChildren(...ed.history.map((label, index) => new Option(`${index + 1}. ${label}`, index)));
  $("#edhistory").selectedIndex = ed.history.length - 1;
  const base = ed.name.replace(/\.[^.]+$/, "");
  $("#eddl").href = $("#edimg").src; $("#eddl").download = `${base}_edited.png`;
}

function wireEditor() {
  const cv = $("#edmask"), ctx = cv.getContext("2d");
  // Keep the selection at its initial resolution across upscale and undo. The
  // displayed canvas tracks the image, and the erase operation scales the mask.
  const toMask = (e) => { const r = cv.getBoundingClientRect(); return [(e.clientX - r.left) * cv.width / r.width, (e.clientY - r.top) * cv.height / r.height, cv.width / r.width]; };
  let painting = false, last = null;
  const dab = (x, y, k) => {
    ctx.fillStyle = "#ff3030"; ctx.strokeStyle = "#ff3030"; ctx.lineCap = "round"; ctx.lineWidth = ed.size * k;
    if (last) { ctx.beginPath(); ctx.moveTo(last[0], last[1]); ctx.lineTo(x, y); ctx.stroke(); }
    ctx.beginPath(); ctx.arc(x, y, ed.size * k / 2, 0, Math.PI * 2); ctx.fill(); last = [x, y];
  };
  cv.addEventListener("pointerdown", async (e) => {
    if (ed.busy || !ed.tool) return;
    const [x, y, k] = toMask(e);
    if (ed.tool === "brush") { painting = true; last = null; cv.setPointerCapture(e.pointerId); dab(x, y, k); return; }
    setBusy(true, "Finding the object…");
    try {
      const r = await api(`/api/edit/${ed.id}/select?version=${ed.v}`, { x: Math.min(ed.w - 1, Math.round(x * ed.w / cv.width)), y: Math.min(ed.h - 1, Math.round(y * ed.h / cv.height)) });
      if (!cv.isConnected) return;
      await addMask(r.mask, cv);
      if (!cv.isConnected) return;
      setBusy(false, `Selected (confidence ${Math.round(r.score * 100)}%, ${r.seconds}s). Click more spots to add to it, or press Erase selection.`);
    } catch (err) { if (cv.isConnected) setBusy(false, "Selection failed: " + err.message); }
  });
  cv.addEventListener("pointermove", (e) => { if (painting && !ed.busy) { const [x, y, k] = toMask(e); dab(x, y, k); } });
  cv.addEventListener("pointerup", () => { painting = false; last = null; });
  document.querySelectorAll("[data-tool]").forEach((b) => b.addEventListener("click", () => {
    ed.tool = b.dataset.tool; document.querySelectorAll("[data-tool]").forEach((x) => x.classList.toggle("on", x === b));
  }));
  $("#edsize").addEventListener("input", (e) => (ed.size = +e.target.value));
  $("#edamt").addEventListener("input", (e) => (ed.amount = e.target.value / 100));
  $("#edclear").addEventListener("click", () => ctx.clearRect(0, 0, cv.width, cv.height));
  $("#ederase").addEventListener("click", async () => {
    if (ed.busy) return;
    const version = ed.v;
    const blob = await maskBlob(cv);
    if (!cv.isConnected || ed.busy || ed.v !== version) return;
    if (!blob) return setBusy(false, "Select something first: click an object or paint over it.");
    if (await editOp("erase", blob, "Removing the selection…", "Erased")) ctx.clearRect(0, 0, cv.width, cv.height);
  });
  $("#edrmbg").addEventListener("click", () => editOp("removebg", null, "Finding the subject…", "Background removed (transparent PNG)"));
  $("#edblur").addEventListener("click", () => editOp(`blur?amount=${ed.amount}`, null, "Estimating depth and blurring…", "Background blurred"));
  $("#edupscale").addEventListener("click", upscaleEditor);
  $("#edsetup")?.addEventListener("click", () => window.chrome?.webview?.postMessage("media-setup"));
  $("#edrestyle").addEventListener("click", restyle);
  $("#edundo").addEventListener("click", () => editOp("undo", null, "Undoing…", "Undone"));
  $("#edreset").addEventListener("click", async () => {
    if (await editOp("reset", null, "Resetting…", "Back to the original")) ctx.clearRect(0, 0, cv.width, cv.height);
  });
  $("#ednew").addEventListener("click", () => showEditor(false, true));
  $("#edpair").onclick = event => {
    const pair = $("#edcomparison"), show = pair.hidden;
    pair.hidden = !show; pair.style.display = show ? "grid" : "none";
    event.currentTarget.setAttribute("aria-pressed", String(show));
    if (show) {
      pair.querySelector("img").src = `/api/edit/${ed.id}/original.png`;
      pair.querySelector("figure:last-child img").src = `/api/edit/${ed.id}/image.png?version=${ed.v}`;
    }
  };
  $("#edrestore").onclick = () => editOp("restore", JSON.stringify({index:Number($("#edhistory").value)}), "Restoring edit…", "Edit restored");
  const cmp = $("#edcmp");
  const show = (orig) => ($("#edimg").src = orig ? `/api/edit/${ed.id}/original.png` : `/api/edit/${ed.id}/image.png?version=${ed.v}`);
  cmp.addEventListener("pointerdown", () => show(true));
  cmp.onkeydown = e => { if (["Enter"," "].includes(e.key)) { e.preventDefault(); show(true); } };
  cmp.onkeyup = e => { if (["Enter"," "].includes(e.key)) show(false); };
  cmp.onblur = () => { if (cmp.isConnected) show(false); };
  ["pointerup", "pointerleave"].forEach((ev) => cmp.addEventListener(ev, () => show(false)));
}

function setBusy(b, msg) {
  ed.busy = b;
  const stage = $("#edstage");
  stage.classList.toggle("busy", b);
  stage.setAttribute("aria-busy", String(b));
  const upscaleUnavailable = Boolean($("#edsetup"));
  for (const el of $("#edwork").querySelectorAll(".edbar button, .edbar input, .edbar select")) {
    if (el.id !== "edcancel" && el.id !== "ednew") {
      el.disabled = b || (el.id === "edundo" && !ed.canUndo) ||
        (upscaleUnavailable && ["edmodel", "edupscale"].includes(el.id));
    }
  }
  const download = $("#eddl");
  if (b) download.removeAttribute("href");
  else download.href = `/api/edit/${ed.id}/image.png?version=${ed.v}`;
  if (msg) $("#edinfo").innerHTML = (b ? `<span class="spinner"></span>` : "") + esc(msg);
}

async function addMask(dataUrl, canvas) {
  const img = new Image(); img.src = dataUrl; await img.decode();
  if (!canvas.isConnected) return;
  const tmp = document.createElement("canvas"); tmp.width = canvas.width; tmp.height = canvas.height;
  const t = tmp.getContext("2d"); t.drawImage(img, 0, 0, canvas.width, canvas.height);
  const d = t.getImageData(0, 0, canvas.width, canvas.height);
  for (let i = 0; i < d.data.length; i += 4) {  // white -> red, black -> transparent
    const on = d.data[i] > 127; d.data[i] = 255; d.data[i + 1] = 48; d.data[i + 2] = 48; d.data[i + 3] = on ? 255 : 0;
  }
  t.putImageData(d, 0, 0);
  canvas.getContext("2d").drawImage(tmp, 0, 0);
}

async function maskBlob(canvas) {
  const {width, height} = canvas;
  const src = canvas.getContext("2d").getImageData(0, 0, width, height);
  const out = document.createElement("canvas"); out.width = width; out.height = height;
  const o = out.getContext("2d"), d = o.createImageData(width, height);
  let any = false;
  for (let i = 0; i < d.data.length; i += 4) {
    const on = src.data[i + 3] > 0; any = any || on;
    d.data[i] = d.data[i + 1] = d.data[i + 2] = on ? 255 : 0; d.data[i + 3] = 255;
  }
  if (!any) return null;
  o.putImageData(d, 0, 0);
  return new Promise((res) => out.toBlob(res, "image/png"));
}

async function upscaleEditor() {
  if (ed.busy || !$("#edupscale") || $("#edupscale").disabled) return;
  const stage = $("#edstage"), id = ed.id, version = ed.v;
  const scale = Number($("#edscale").value), mode = $("#edmodel").value;
  const target = `${ed.w * scale} × ${ed.h * scale}`;
  let active = true, timer;
  async function poll() {
    if (!active || !stage.isConnected) return;
    try {
      const status = await api(`/api/edit/${id}/upscale-progress`);
      if (!active || !stage.isConnected) return;
      if (status.version === version && Number.isFinite(status.fraction)) {
        const msg = status.fraction === 0 ? "Preparing the local model. First use can take a minute."
          : `Upscaling to ${target} pixels · ${Math.round(status.fraction * 100)}% of tiles processed.`;
        const info = $("#edinfo");
        if (info.lastChild.textContent !== msg) info.lastChild.textContent = msg;
      }
    } catch { /* The edit response still reports the final result. */ }
    if (active && stage.isConnected) timer = setTimeout(poll, 1000);
  }
  timer = setTimeout(poll, 750);
  try {
    await editOp(`upscale?scale=${scale}&mode=${mode}`, null,
      `Starting ${scale}× upscale to ${target} pixels…`, `Upscaled to ${target} pixels`);
  } finally {
    active = false; clearTimeout(timer);
  }
}

function applyEditState(state) {
  Object.assign(ed, {v:state.version, canUndo:state.can_undo, w:state.w ?? ed.w, h:state.h ?? ed.h, history:state.history || ed.history});
  refreshEditImage();
}

async function recoverEdit(stage, message) {
  if (!stage.isConnected) return;
  // A lost POST reply can still have committed. Read the session without replaying the operation.
  try {
    const state = await api(`/api/edit/${ed.id}/state`);
    if (!stage.isConnected) return;
    if (state.version > ed.v) {
      applyEditState(state);
      message = `Recovered the latest edit · ${ed.w} × ${ed.h} pixels. Review the photo before continuing.`;
    }
  } catch { /* Keep the original failure if the session is also unreachable. */ }
  if (stage.isConnected) setBusy(false, message);
}

async function editOp(action, body, busyMsg, doneMsg) {
  if (ed.busy) return;
  const stage = $("#edstage"), trigger = document.activeElement;
  setBusy(true, busyMsg);
  try {
    const query = action.includes("?") ? "&" : "?";
    const r = await fetch(`/api/edit/${ed.id}/${action}${query}version=${ed.v}`, { method: "POST",
      headers: { "Content-Type": "application/octet-stream", "X-MyRecall": "1" }, body: body || "" });
    const j = await r.json();
    if (!stage.isConnected) return;
    if (!r.ok || j.error) throw new Error(j.error || r.status);
    applyEditState(j);
    setBusy(false, `${doneMsg} · ${j.seconds}s${j.device ? " on " + j.device : ""}.`);
    return true;
  } catch (e) { await recoverEdit(stage, "Failed: " + e.message); }
  finally {
    if (stage.isConnected && trigger?.isConnected && document.activeElement === document.body) trigger.focus();
  }
}

async function restyle() {
  if (ed.busy) return;
  const id = ed.id, version = ed.v, stage = $("#edstage"), cancel = $("#edcancel");
  const style = $("#edstyle").value, strength = $("#edstr").value / 100, quick = $("#edquick").checked;
  let adopting = false;
  setBusy(true, "Describing the photo so the new style keeps the same scene…");
  try {
    const r = await api(`/api/edit/${id}/restyle?version=${version}`, { style, strength, quick });
    if (!stage.isConnected) return;
    bindImageCancel(cancel, r.job);
    const t0 = Date.now();
    for (;;) {
      await new Promise((res) => setTimeout(res, 2000));
      if (!stage.isConnected) return;
      const j = await api(`/api/create/job/${r.job}`);
      if (!stage.isConnected) return;
      const secs = Math.round((Date.now() - t0) / 1000);
      if (j.status === "queued") { setBusy(true, "Restyle queued…"); continue; }
      if (j.status === "running") { setBusy(true, `Restyling as ${style} on the GPU · ${j.phase} · ${Math.round(j.progress * 100)}% · ${secs}s (you can keep using your PC)`); continue; }
      cancel.hidden = true;
      if (j.status === "cancelled") return setBusy(false, "Restyle cancelled. Choose Restyle to try again.");
      if (j.status !== "done") throw new Error(j.error || "failed");
      adopting = true;
      const a = await api(`/api/edit/${id}/adopt?version=${version}`, {name:j.images[0].name});
      if (!stage.isConnected) return;
      applyEditState({...a, can_undo:true});
      return setBusy(false, `Restyled as ${style} in ${j.seconds}s. Undo to go back; a copy is in Pictures › MyRecall Creations.`);
    }
  } catch (e) {
    const message = "Restyle failed: " + e.message;
    if (adopting) await recoverEdit(stage, message);
    else if (stage.isConnected) setBusy(false, message);
  } finally { cancel.hidden = true; }
}

async function editFromUrl(url, name, upscale = false) {
  showEditor(upscale, true);
  const work = $("#edwork");
  const pending = document.createElement("p");
  pending.setAttribute("role", "status");
  pending.textContent = "Opening the photo…";
  work.replaceChildren(pending);
  try {
    const r = await fetch(url);
    if (!r.ok) throw new Error();
    const fileName = name || decodeURIComponent(r.headers.get("X-File-Name") || "image");
    const blob = await r.blob();
    if (!pending.isConnected) return;
    if (await loadEditor(blob, fileName, upscale) && work.isConnected && upscale) await upscaleEditor();
  } catch {
    if (pending.isConnected) pending.textContent = "Couldn’t open this image. Choose another photo.";
  }
}

// A single disclosure follows the selected snapshot between the scrubber and viewer.
const momentPanel = $("#momentAsk"), momentInput = $("#momentQuestion"), momentForm = $("#momentForm");
const momentAnswer = $("#momentAnswer"), momentBasis = $("#momentBasis");
const momentEvidence = $("#momentEvidence"), momentSource = $("#momentSource");
const useViewerMoment = document.createElement("button");
useViewerMoment.type = "button";
useViewerMoment.className = "btn";
useViewerMoment.textContent = "Use in Capy";
useViewerMoment.hidden = true;
$("#vcopy").before(useViewerMoment);
useViewerMoment.onclick = () => {
  const frame = selectedMoment();
  if (!frame || frame.host !== $("#viewerMoment") || frame.id !== viewing?.id || frame.ts !== viewing.ts) return;
  const item = {kind:"moment", id:frame.id, captured_at:frame.ts, label:fmtFull(frame.ts)};
  closeViewer();
  window.useInCapy(item);
};
let rewindMoment = null, momentBinding = null, momentRequest = null;
let momentUnlocked = false, momentStatusVersion = 0, deletingFrames = 0;
let viewerPending = false, viewerRevision = 0;

function clearMomentResult() {
  momentRequest?.abort();
  momentRequest = null;
  momentAnswer.textContent = "";
  momentBasis.textContent = "";
  momentEvidence.querySelector("blockquote").textContent = "";
  momentBasis.hidden = momentEvidence.hidden = momentSource.hidden = true;
  momentSource.textContent = "";
  momentForm.querySelector("button").disabled = false;
}

function selectedMoment() {
  if (!momentUnlocked || deletingFrames || viewerPending || document.querySelector(".lockov")) return null;
  if (viewing && $("#viewer").classList.contains("open")) {
    return viewerRevision === navRevision
      ? {id:viewing.id, ts:viewing.ts, host:$("#viewerMoment"), revision:viewerRevision} : null;
  }
  return rewindMoment?.host.isConnected && rewindMoment.revision === navRevision ? rewindMoment : null;
}

function syncMoment() {
  if (rewindMoment && (!rewindMoment.host.isConnected || rewindMoment.revision !== navRevision)) rewindMoment = null;
  const next = selectedMoment();
  const valid = next && Number.isSafeInteger(next.id) && next.id > 0 && Number.isFinite(next.ts);
  useViewerMoment.hidden = !(valid && viewing && next.host === $("#viewerMoment"));
  if (valid && momentBinding?.host === next.host && momentBinding.id === next.id &&
      momentBinding.ts === next.ts && momentBinding.revision === next.revision) return;
  if (momentBinding || valid) {
    clearMomentResult();
    momentInput.value = "";
    momentPanel.open = false;
  }
  momentBinding = valid ? next : null;
  momentPanel.hidden = !valid;
  const host = valid ? next.host : $("#viewerMoment");
  if (momentPanel.parentElement !== host) host.append(momentPanel);
}

function setMomentAccess(unlocked) {
  if (!unlocked) window.clearCapyAttachment?.();
  momentUnlocked = unlocked;
  syncMoment();
}

momentPanel.ontoggle = () => {
  if (momentPanel.open && momentBinding) {
    momentBinding.stop?.();
    momentInput.focus();
  } else {
    clearMomentResult();
    momentInput.value = "";
  }
};
momentInput.oninput = clearMomentResult;

const momentFetch = {credentials:"same-origin", mode:"same-origin", redirect:"error", cache:"no-store"};
class SnapshotUnavailable extends Error {}
async function readMoment(openSource) {
  syncMoment();
  const frame = momentBinding, question = momentInput.value.trim();
  if (!frame || !momentPanel.open || momentRequest || (!openSource && !question)) return;
  if (!openSource) clearMomentResult();
  const request = new AbortController();
  momentRequest = request;
  const current = () => {
    syncMoment();
    return momentBinding === frame && momentPanel.open && momentRequest === request;
  };
  const options = {...momentFetch, signal:request.signal};
  momentForm.querySelector("button").disabled = true;
  if (!openSource) momentAnswer.textContent = "Reading this snapshot…";
  try {
    const path = `/api/frame/${frame.id}`;
    // The global fetch wrapper replays requests after Hello. Private questions are single attempts.
    const response = openSource ? await _fetch(path, options) : await _fetch(path + "/question", {
      ...options, method:"POST", headers:{"Content-Type":"application/json", "X-MyRecall":"1"},
      body:JSON.stringify({question, captured_at:frame.ts})
    });
    if (!current()) return;
    if (response.status === 423) {
      ++momentStatusVersion;
      setMomentAccess(false);
      return;
    }
    if (response.status === 404 || response.status === 409) throw new SnapshotUnavailable();
    if (!response.ok) throw new Error();
    const result = await response.json();
    if (!current()) return;
    if ((openSource ? result.id : result.frame_id) !== frame.id ||
        (openSource ? result.ts : result.captured_at) !== frame.ts) throw new SnapshotUnavailable();
    // A long local inference can finish after the user locks Capy.
    const status = await _fetch("/api/lock/status", options);
    const unlocked = status.ok && (await status.json()).locked === false;
    if (!current()) return;
    if (!unlocked) { ++momentStatusVersion; setMomentAccess(false); return; }
    if (openSource) {
      ++viewerRequest;
      showViewerFrame(result);
      momentPanel.open = false;
      $("#vclose").focus();
      return;
    }
    if (!["text","visual","none"].includes(result.source) || typeof result.answer !== "string" ||
        typeof result.quote !== "string") throw new Error();
    momentAnswer.textContent = result.answer;
    momentBasis.textContent = {text:"Snapshot text", visual:"Visual observation", none:"Insufficient evidence"}[result.source];
    momentBasis.hidden = result.source === "text" && Boolean(result.quote);
    momentEvidence.querySelector("blockquote").textContent = result.quote;
    momentEvidence.hidden = !result.quote;
    momentSource.textContent = "Open snapshot · " + fmtFull(frame.ts);
    momentSource.hidden = false;
  } catch (error) {
    if (!current()) return;
    clearMomentResult();
    momentAnswer.textContent = error instanceof SnapshotUnavailable ? "This snapshot is no longer available."
      : openSource ? "Couldn’t open the snapshot." : "Couldn’t answer this question. Try again.";
  } finally {
    if (momentRequest === request) {
      momentRequest = null;
      momentForm.querySelector("button").disabled = false;
    }
  }
}
momentForm.onsubmit = event => { event.preventDefault(); readMoment(false); };
momentSource.onclick = () => readMoment(true);

const momentLifecycle = new MutationObserver(() => {
  if (document.querySelector(".lockov") && momentUnlocked) {
    ++momentStatusVersion;
    setMomentAccess(false);
  }
  if (viewing && viewerRevision !== navRevision) closeViewer();
  syncMoment();
});
momentLifecycle.observe(main, {childList:true});
momentLifecycle.observe($("#appNav"), {attributes:true, subtree:true, attributeFilter:["aria-current"]});
momentLifecycle.observe(document.body, {childList:true});
