"use strict";

(() => {
  const endpoint = "/api/utilities/shield/image-preview";
  const maxBytes = 8 * 1024 * 1024;
  const maxPixels = 4 * 1024 * 1024;
  const invalid = "Choose a readable still PNG, JPEG, or WebP image.";
  const tooLarge = "Choose an image up to 8 MiB, 4096 pixels per side and 4194304 pixels total.";
  const failed = "Automatic masking could not finish. Please try again.";
  const mounted = new WeakMap();

  // Canvas encoders can add ancillary chunks (e.g. physical resolution or a color
  // profile). Keep just the chunks needed to decode the new opaque raster.
  async function exportPng(canvas) {
    const png = await new Promise(resolve => canvas.toBlob(resolve, "image/png"));
    if (!png || png.type !== "image/png") throw new Error();
    const bytes = new Uint8Array(await png.arrayBuffer());
    const view = new DataView(bytes.buffer);
    const parts = [bytes.subarray(0, 8)];
    let hasData = false;
    for (let pos = 8; pos + 12 <= bytes.length;) {
      const end = pos + view.getUint32(pos) + 12;
      if (end > bytes.length) throw new Error();
      const tag = String.fromCharCode(...bytes.subarray(pos + 4, pos + 8));
      if (["IHDR", "PLTE", "IDAT", "IEND"].includes(tag)) parts.push(bytes.subarray(pos, end));
      if (tag === "IDAT") hasData = true;
      if (tag === "IEND" && hasData) return new Blob(parts, { type: "image/png" });
      pos = end;
    }
    throw new Error();
  }

  function sizeAllowed(width, height) {
    return [width, height].every(n => Number.isInteger(n) && n > 0 && n <= 4096) && width * height <= maxPixels;
  }
  function base64Bytes(encoded) {
    const binary = atob(encoded);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
    return bytes;
  }
  async function homeRaster(dataUrl) {
    const prefix = typeof dataUrl === "string" && /^data:image\/(png|jpeg|webp);base64,/i.exec(dataUrl);
    if (!prefix) throw new Error(invalid);
    if (dataUrl.length - prefix[0].length > 4 * Math.ceil(maxBytes / 3)) throw new Error(tooLarge);
    const encoded = dataUrl.slice(prefix[0].length);
    if (!encoded.length || encoded.length % 4 || /[^A-Za-z0-9+/=]/.test(encoded)) throw new Error(invalid);
    const bytes = base64Bytes(encoded);
    if (bytes.length > maxBytes) throw new Error(tooLarge);
    const format = prefix[1].toLowerCase();
    const view = new DataView(bytes.buffer);
    const end = bytes.length;
    const matches = {
      png: () => end >= 45 && view.getUint32(0) === 0x89504e47 && view.getUint32(4) === 0x0d0a1a0a &&
        view.getUint32(12) === 0x49484452 && view.getUint32(end - 8) === 0x49454e44 && view.getUint32(end - 4) === 0xae426082,
      jpeg: () => end >= 4 && view.getUint16(0) === 0xffd8 && view.getUint16(end - 2) === 0xffd9,
      webp: () => end >= 20 && view.getUint32(0) === 0x52494646 && view.getUint32(4, true) === end - 8 &&
        view.getUint32(8) === 0x57454250,
    };
    if (!matches[format]()) throw new Error(invalid);
    const blob = new Blob([bytes], {type: "image/" + format});
    const url = URL.createObjectURL(blob);
    const image = new Image();
    try {
      await new Promise((resolve, reject) => {
        image.onload = resolve;
        image.onerror = () => reject(new Error(invalid));
        image.src = url;
      });
      if (!sizeAllowed(image.naturalWidth, image.naturalHeight)) throw new Error(tooLarge);
      await image.decode();
      return blob;
    } finally { URL.revokeObjectURL(url); }
  }

  async function previewBitmap({ width, height, rects, png_b64 }) {
    if (!sizeAllowed(width, height) || !Array.isArray(rects) || rects.length > 16384 ||
        typeof png_b64 !== "string" || png_b64.length > 18 * 1024 * 1024) throw new Error();
    for (const { x, y, w, h } of rects) {
      if (![x, y, w, h].every(Number.isInteger) || x < 0 || y < 0 || w <= 0 || h <= 0 ||
          x + w > width || y + h > height) throw new Error();
    }
    const bytes = base64Bytes(png_b64);
    const header = new DataView(bytes.buffer);
    if (header.getUint32(0) !== 0x89504e47 || header.getUint32(4) !== 0x0d0a1a0a ||
        header.getUint32(12) !== 0x49484452 || header.getUint32(16) !== width ||
        header.getUint32(20) !== height) throw new Error();
    const image = await createImageBitmap(new Blob([bytes], { type: "image/png" }));
    if (image.width !== width || image.height !== height) {
      image.close();
      throw new Error();
    }
    return image;
  }

  window.mountShieldImage = function mountShieldImage(container, initialImage = null, onChange = () => {}) {
    mounted.get(container)?.();
    const root = document.createElement("section");
    root.setAttribute("aria-label", "Local image editor");
    root.style.cssText = "width:100%;min-width:0";
    root.innerHTML = `
      <h3 tabindex="-1">Image masks</h3>
      <div style="display:flex;gap:8px;flex-wrap:wrap">
        <button type="button" class="btn" data-choose>Choose image</button>
        <input hidden type="file" accept="image/png,image/jpeg,image/webp">
        <button type="button" class="btn" data-clear disabled>Remove image</button>
      </div>
      <p class="muted" role="status" aria-live="polite"></p>
      <div data-editor hidden>
        <p data-guide>Drag a rectangle over anything private in the image.</p>
        <label><input type="checkbox" data-actual> Edit at actual size</label>
        <div data-viewport tabindex="0" role="region" aria-label="Image mask drawing area" style="overflow:auto;max-height:65vh">
          <canvas aria-label="Image preview with opaque masks" style="display:block;max-width:100%;height:auto;touch-action:none;cursor:crosshair"></canvas>
        </div>
        <details data-coordinates style="margin-top:8px">
          <summary>Mask by coordinates</summary>
          <form data-region>
            <p class="muted" data-size></p>
            <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:end">
              ${["Left", "Top", "Width", "Height"].map((label, i) => `<label>${label}
                <input class="glass-inset" type="number" required min="${i < 2 ? 0 : 1}" step="1"
                  style="display:block;width:6em;max-width:100%"></label>`).join("")}
              <button class="btn" type="submit">Add rectangle</button>
              <button class="btn" type="button" data-cancel-coordinates hidden>Clear fields</button>
            </div>
          </form>
        </details>
        <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:12px">
          <button type="button" class="btn" data-conceal disabled>Conceal entire image</button>
          <button type="button" class="btn" data-undo disabled>Undo last manual mask</button>
          <button type="button" class="btn" data-save disabled>Save PNG</button>
        </div>
      </div>`;
    container.replaceChildren(root);
    const find = selector => root.querySelector(selector);
    const input = find("input[type=file]"), status = find("[role=status]"), editor = find("[data-editor]");
    const canvas = find("canvas"), undo = find("[data-undo]"), save = find("[data-save]");
    const clear = find("[data-clear]"), conceal = find("[data-conceal]");
    const title = find("h3"), guide = find("[data-guide]"), form = find("[data-region]");
    const coordinates = Array.from(form.querySelectorAll("input"));
    const actual = find("[data-actual]"), viewport = find("[data-viewport]");
    actual.onchange = () => { canvas.style.maxWidth = actual.checked ? "none" : "100%"; };
    const ctx = canvas.getContext("2d", { alpha: false });
    let image = null, masks = [], drag = null, saving = false, automatic = 0;
    // Keep one reviewed raster, even after many review cycles. Earlier manual rectangles
    // retain their pixel grid so undo can replay them on the original editor bitmap.
    let reviewed = null, bakedMasks = 0, correcting = false, coordinatesPending = false;
    let generation = 0, controller = null;
    let selected = false, revision = 0;
    const attached = () => root.parentNode === container && canvas.isConnected && root.contains(canvas);
    const active = () => mounted.get(container) === dispose && attached();
    const live = id => generation === id && active();
    const ready = () => active() && image !== null && drag === null && !coordinatesPending;

    function changed() {
      revision++;
      onChange();
    }
    function reset(hasSelection = false) {
      generation++;
      selected = hasSelection;
      controller?.abort();
      controller = null;
      image?.close();
      image = null;
      masks = [];
      reviewed = null;
      bakedMasks = 0;
      correcting = coordinatesPending = false;
      actual.checked = false;
      actual.onchange();
      title.textContent = "Image masks";
      guide.textContent = "Drag a rectangle over anything private in the image.";
      form.reset();
      find("[data-coordinates]").open = false;
      if (drag && canvas.hasPointerCapture(drag.id)) canvas.releasePointerCapture(drag.id);
      stopDrag();
      saving = false;
      automatic = 0;
      canvas.width = canvas.height = 1;
      editor.hidden = true;
      clear.disabled = !selected;
      conceal.disabled = undo.disabled = save.disabled = true;
      input.value = "";
      status.textContent = "Choose a PNG, JPEG or WebP to check on this device. Maximum file size is 8 MiB.";
    }
    function fullyConcealed() {
      const last = masks.at(-1);
      return last && last.box[2] === last.width && last.box[3] === last.height;
    }
    function controls() {
      save.disabled = !image || saving || !!drag || coordinatesPending;
      undo.disabled = save.disabled || !masks.length;
      conceal.disabled = save.disabled || !!fullyConcealed();
      const regionDisabled = !image || saving || !!drag || !!fullyConcealed();
      for (const input of coordinates) input.disabled = regionDisabled;
      form.querySelector("button[type=submit]").disabled = regionDisabled;
      find("[data-cancel-coordinates]").hidden = !coordinatesPending;
    }
    function counts() {
      status.textContent = fullyConcealed() ? "Entire image concealed. Undo to restore the previous masks." :
        reviewed ? (masks.length - bakedMasks) + " new manual masks on the reviewed image." :
        automatic + " automatic masks and " + masks.length + " manual masks.";
    }
    function rect(a, b) {
      const x = Math.floor(Math.min(a.x, b.x)), y = Math.floor(Math.min(a.y, b.y));
      return [x, y, Math.ceil(Math.max(a.x, b.x)) - x, Math.ceil(Math.max(a.y, b.y)) - y];
    }
    function paint() {
      ctx.drawImage(reviewed || image, 0, 0);
      ctx.fillStyle = "#000";
      for (let i = bakedMasks; i < masks.length; i++) {
        const {box: [x, y, w, h], width, height} = masks[i];
        const left = Math.floor(x * canvas.width / width), top = Math.floor(y * canvas.height / height);
        ctx.fillRect(left, top, Math.ceil((x + w) * canvas.width / width) - left,
          Math.ceil((y + h) * canvas.height / height) - top);
      }
      if (drag) ctx.fillRect(...rect(drag.start, drag.end));
    }
    function stopDrag() {
      if (drag?.frame != null) cancelAnimationFrame(drag.frame);
      drag = null;
    }
    function setRasterSize(raster) {
      canvas.width = raster.width;
      canvas.height = raster.height;
      form.reset();
      find("[data-size]").textContent = `${raster.width} × ${raster.height} pixels. Measure from the top-left corner.`;
      const limits = [raster.width - 1, raster.height - 1, raster.width, raster.height];
      coordinates.forEach((input, i) => { input.max = limits[i]; });
    }
    function addMask(box) {
      masks.push({box, width: canvas.width, height: canvas.height});
    }
    form.oninput = () => {
      coordinatesPending = coordinates.some(field => field.value !== "" || field.validity.badInput);
      status.textContent = coordinatesPending ? "Add the rectangle or clear the fields to continue." : "";
      controls();
      changed();
    };
    function cancelCoordinates() {
      if (!coordinatesPending) return;
      coordinatesPending = false;
      form.reset();
      counts();
      controls();
      changed();
    }
    find("[data-cancel-coordinates]").onclick = () => { cancelCoordinates(); coordinates[0].focus(); };
    find("[data-coordinates]").ontoggle = event => { if (!event.currentTarget.open) cancelCoordinates(); };
    form.onsubmit = event => {
      event.preventDefault();
      if (!active() || !image || saving || drag || fullyConcealed() || !form.reportValidity()) return;
      const [x, y, w, h] = coordinates.map(input => input.valueAsNumber);
      if (x + w > canvas.width || y + h > canvas.height) {
        status.textContent = "The rectangle extends beyond the image. Reduce its width or height.";
        coordinates[x + w > canvas.width ? 2 : 3].focus();
        return;
      }
      coordinatesPending = false;
      form.reset();
      addMask([x, y, w, h]);
      updateMasks();
    };
    function updateMasks() {
      paint();
      counts();
      controls();
      changed();
    }
    function point(event) {
      const r = canvas.getBoundingClientRect();
      return {
        x: Math.max(0, Math.min(canvas.width, (event.clientX - r.left) * canvas.width / r.width)),
        y: Math.max(0, Math.min(canvas.height, (event.clientY - r.top) * canvas.height / r.height)),
      };
    }
    find("[data-choose]").onclick = () => input.click();
    clear.onclick = () => {
      if (!active()) return;
      reset();
      status.textContent = "Image removed.";
      changed();
      find("[data-choose]").focus();
    };
    async function inspect(file, dataUrl = null) {
      if (mounted.get(container) !== dispose) return;
      reset(true);
      const id = generation;
      controller = new AbortController();
      status.textContent = "Checking for sensitive text on this device…";
      changed();
      // A caller can insert a newly mounted container before the next microtask.
      if (!attached()) await Promise.resolve();
      if (!live(id)) {
        if (id === generation) dispose();
        return;
      }
      let message = failed;
      try {
        if (dataUrl !== null) {
          message = invalid;
          file = await homeRaster(dataUrl);
          if (!live(id)) return;
          message = failed;
        }
        if (!file.size || file.size > maxBytes) throw new Error(file.size ? tooLarge : invalid);
        // The hub's fetch wrapper unlocks and replays a request. A private draft expires on lock.
        const localFetch = typeof _fetch === "function" ? _fetch : fetch;
        const response = await localFetch(endpoint, {
          method: "POST", mode: "same-origin", credentials: "same-origin", redirect: "error",
          cache: "no-store", referrerPolicy: "no-referrer", signal: controller.signal,
          headers: { "Content-Type": "application/octet-stream", "X-MyRecall": "1" }, body: file.slice(),
        });
        if (!live(id)) return;
        if (!response.ok) {
          if (response.status === 413) message = tooLarge;
          else if (response.status === 415) message = invalid;
          else if ([401, 403, 423].includes(response.status)) {
            message = "Unlock Capy Shield and choose the image again.";
            if (response.status === 423 && typeof utilityLockScreen === "function") utilityLockScreen("capyshield");
          } else {
            const problem = await response.json();
            if ([invalid, tooLarge].includes(problem?.error)) message = problem.error;
          }
          throw new Error();
        }
        const data = await response.json();
        if (!live(id)) return;
        const bitmap = await previewBitmap(data);
        if (!live(id)) { bitmap.close(); return; }
        image = bitmap;
        setRasterSize(image);
        automatic = data.rects.length;
        paint();
        editor.hidden = false;
        counts();
        controls();
        changed();
      } catch (error) {
        if ([invalid, tooLarge].includes(error.message)) message = error.message;
        if (live(id)) {
          reset(true);
          status.textContent = message;
          changed();
        }
      } finally {
        if (live(id)) controller = null;
      }
    }
    input.onchange = () => { if (input.files[0]) inspect(input.files[0]); };
    canvas.onpointerdown = event => {
      if (!ready() || saving || fullyConcealed() || event.button !== 0) return;
      canvas.setPointerCapture(event.pointerId);
      const start = point(event);
      drag = { id: event.pointerId, start, end: start, frame: null };
      controls();
      changed();
    };
    canvas.onpointermove = event => {
      if (drag?.id !== event.pointerId) return;
      drag.end = point(event);
      // Pointerdown already invalidated the review. Only the canvas changes until release.
      if (drag.frame === null) drag.frame = requestAnimationFrame(() => {
        drag.frame = null;
        paint();
      });
    };
    canvas.onpointerup = event => {
      if (drag?.id !== event.pointerId) return;
      const box = rect(drag.start, point(event));
      if (box[2] && box[3]) addMask(box);
      stopDrag();
      updateMasks();
    };
    canvas.onpointercancel = canvas.onlostpointercapture = event => {
      if (drag?.id !== event.pointerId) return;
      stopDrag();
      updateMasks();
    };
    conceal.onclick = () => {
      if (conceal.disabled || !ready()) return;
      addMask([0, 0, canvas.width, canvas.height]);
      updateMasks();
      undo.focus();
    };
    undo.onclick = () => {
      if (undo.disabled || !ready()) return;
      masks.pop();
      if (masks.length < bakedMasks) {
        reviewed = null;
        bakedMasks = 0;
        setRasterSize(image);
        title.textContent = "Image masks";
        guide.textContent = "Earlier mask undone. Check the edited image and preview the request again.";
      }
      updateMasks();
      if (undo.disabled) conceal.focus();
    };
    save.onclick = async () => {
      if (save.disabled) return;
      const id = generation;
      saving = true;
      controls();
      try {
        const png = await exportPng(canvas);
        if (!live(id)) return;
        const url = URL.createObjectURL(png);
        try {
          const link = document.createElement("a");
          link.href = url;
          link.download = "shield-image.png";
          link.click();
          status.textContent = "PNG prepared for saving on this device.";
        } finally {
          setTimeout(() => URL.revokeObjectURL(url), 1000);
        }
      } catch {
        if (live(id)) status.textContent = "PNG export failed. Please try again.";
      } finally {
        if (live(id)) { saving = false; controls(); }
      }
    };
    reset();
    function dispose() {
      if (mounted.get(container) !== dispose) return;
      observer.disconnect();
      mounted.delete(container);
      reset();
      root.remove();
      changed();
    }
    // Also invalidate a detach followed by reattachment in the same turn.
    function checkAttachment(records) {
      if (!attached() || records.some(record => Array.from(record.removedNodes).some(node => node.contains(canvas)))) {
        dispose();
      }
    }
    const observer = new MutationObserver(checkAttachment);
    for (let node = canvas.parentNode; node; node = node.parentNode || node.host) {
      observer.observe(node, { childList: true });
    }
    if (!canvas.isConnected) observer.observe(container.ownerDocument, { childList: true, subtree: true });
    dispose.hasImage = () => selected;
    dispose.ready = ready;
    dispose.editingReviewed = () => correcting;
    dispose.editReviewed = (img, view) => {
      if (!ready() || saving || !img.complete || !sizeAllowed(img.naturalWidth, img.naturalHeight)) {
        throw new Error("The reviewed image is unavailable. Preview the request again.");
      }
      // Copy the decoded wire pixels before invalidation removes the immutable review's src.
      const base = document.createElement("canvas");
      base.width = img.naturalWidth;
      base.height = img.naturalHeight;
      base.getContext("2d", {alpha: false}).drawImage(img, 0, 0);
      reviewed = base;
      correcting = true;
      bakedMasks = masks.length;
      setRasterSize(base);
      title.textContent = "Mask the reviewed image";
      guide.textContent = "Draw over the missed detail or enter a rectangle below. Then recheck the image on this device.";
      actual.checked = view.actual;
      actual.onchange();
      updateMasks();
      title.focus();
      viewport.scrollTo(view.left, view.top);
    };
    dispose.snapshot = async () => {
      if (!ready()) throw new Error("The masked image is not ready.");
      const current = revision;
      const png = await exportPng(canvas);
      const dataUrl = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result);
        reader.onerror = () => reject(reader.error);
        reader.readAsDataURL(png);
      });
      checkAttachment(observer.takeRecords());
      if (!ready() || revision !== current) throw new Error("The masked image changed.");
      return dataUrl.slice("data:image/png;base64,".length);
    };
    mounted.set(container, dispose);
    if (initialImage !== null) inspect(null, initialImage);
    initialImage = null;
    return dispose;
  };
})();
