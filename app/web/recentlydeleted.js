// Recently deleted: a deleted snapshot, clip or saved chat stays here for 7 days (app/recentlydeleted.py).
const RD_KINDS = {moment: {label: T("Snapshot"), icon: "timeline"}, clip: {label: T("Clip"), icon: "clipboard"},
  chat: {label: T("Saved chat"), icon: "chat"}};
let rdFilter = "";

function showRecentlyDeleted(kind = rdFilter) {
  setNav("recentlydeleted");
  rdFilter = kind;
  main.innerHTML = `<section class="hub capytools recently-deleted" aria-labelledby="rdTitle">
    <h1 id="rdTitle" tabindex="-1">${TH("Recently deleted")}</h1>
    <p class="muted">${TH("Snapshots, clips and saved chats you delete one at a time stay here for 7 days, then Capy deletes them for good. Deleting a time range or everything at once skips this list.")}</p>
    <div class="row rd-bar"><div class="seg" role="group" aria-label="${esc(T("Show"))}">
      ${[["", T("All")], ["moment", T("Snapshots")], ["clip", T("Clips")], ["chat", T("Saved chats")]].map(([k, name]) =>
        `<button type="button" class="btn sm" data-kind="${k}" aria-pressed="${k === rdFilter}">${esc(name)}</button>`).join("")}</div>
      <button type="button" class="btn danger sm" id="rdEmpty" hidden>${TH("Empty Recently deleted")}</button></div>
    <p class="muted" id="rdMsg" role="status"></p>
    <div id="rdList" class="docs"><div class="empty"><span class="spinner"></span></div></div></section>`;
  const section = main.querySelector(".recently-deleted");
  section.querySelector(".seg").addEventListener("click", (e) => {
    const b = e.target.closest("[data-kind]");
    if (b) showRecentlyDeleted(b.dataset.kind);
  });
  $("#rdEmpty").addEventListener("click", async () => {
    if (!confirm(T("Delete everything in Recently deleted now? This can’t be undone."))) return;
    try {
      await api("/api/recently-deleted/empty", {confirm: "DELETE"});
      $("#rdMsg").textContent = T("Recently deleted is empty.");
      await renderRecentlyDeleted();
    } catch (error) { reportError(error, $("#rdMsg")); }
  });
  $("#rdList").addEventListener("click", async (e) => {
    const b = e.target.closest("button[data-act]"), row = e.target.closest("[data-item]");
    if (!b || !row) return;
    b.disabled = true;
    try {
      if (b.dataset.act === "restore") {
        const r = await api("/api/recently-deleted/restore", {id: Number(row.dataset.item)});
        $("#rdMsg").textContent = {moment: T("Snapshot restored to Screen history."), clip: T("Clip restored to Clipboard."),
          chat: T("Saved chat restored.")}[r.kind] || T("Restored.");
      } else {
        await api("/api/recently-deleted/delete", {id: Number(row.dataset.item)});
        $("#rdMsg").textContent = T("Deleted for good.");
      }
      await renderRecentlyDeleted();
    } catch (error) { b.disabled = false; showActionError(b, error); }
  });
  return renderRecentlyDeleted();
}

async function renderRecentlyDeleted() {
  const list = $("#rdList");
  if (!list) return;
  const asked = rdFilter;
  let r;
  try { r = await api("/api/recently-deleted" + (asked ? "?kind=" + encodeURIComponent(asked) : "")); } catch (error) {
    if (list.isConnected) list.innerHTML = `<div class="empty"><p>${esc(error.message)}</p></div>`;
    return;
  }
  if (!list.isConnected || asked !== rdFilter) return;
  $("#rdEmpty").hidden = !r.items.length || !!asked;
  if (!r.items.length) {
    list.innerHTML = `<div class="empty"><div class="icon">${icon("trash")}</div><p>${TH("Nothing here. Items you delete show up for 7 days.")}</p></div>`;
    return;
  }
  const when = (t) => new Date(t * 1000).toLocaleString([], {month: "short", day: "numeric", hour: "numeric", minute: "2-digit"});
  list.innerHTML = r.items.map((item) => {
    const kind = RD_KINDS[item.kind] || RD_KINDS.clip;
    return `<div class="doc" data-item="${item.id}"><div class="icon">${icon(kind.icon)}</div><div class="body">
      <div class="name">${esc(item.label)}</div>
      <div class="where">${esc(kind.label)}${item.item_ts ? " · " + esc(when(item.item_ts)) : ""} · ${esc(T("Deleted {when}", {when: when(item.deleted_at)}))}</div>
      <div class="snip">${esc(Tn(item.days_left, "{count} day left", "{count} days left"))}</div></div>
      <span class="row"><button type="button" class="btn go sm" data-act="restore" aria-label="${esc(T("Restore {name}", {name: item.label}))}">${TH("Restore")}</button>
      <button type="button" class="btn danger sm" data-act="purge" aria-label="${esc(T("Delete {name} now", {name: item.label}))}">${TH("Delete now")}</button></span></div>`;
  }).join("");
}
