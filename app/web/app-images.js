"use strict";
// Capy Space app, part 2 of 3: the moment panel beside the screen history viewer.
// Loaded after app.js, which holds the shared helpers ($, api, card), the timeline and search.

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
