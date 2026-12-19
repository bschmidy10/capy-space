"use strict";
// The toolbar popup: "Ask about this page", with an optional question. The background worker does the send.
const $ = id => document.getElementById(id);
const status = $("status");
let tab = null;

function show(section) {
  $("ask").hidden = section !== "ask";
  $("connect").hidden = section !== "connect";
}

async function start() {
  [tab] = await chrome.tabs.query({active: true, currentWindow: true});
  const {key} = await capySettings();
  if (!key) {
    show("connect");
    $("key").focus();
    return;
  }
  show("ask");
  const refusal = capyCanRead(tab);
  let host = "";
  try { host = new URL(tab.url).hostname; } catch { /* no address: capyCanRead explains */ }
  $("pageTitle").textContent = (tab && tab.title) || host || "This page";
  $("pageHost").textContent = host ? " · " + host : "";
  if (refusal) {
    status.textContent = refusal;
    $("send").disabled = $("question").disabled = true;
    return;
  }
  $("question").focus();
}

$("askForm").addEventListener("submit", async event => {
  event.preventDefault();
  const send = $("send");
  if (send.disabled) return;
  send.disabled = true;
  status.textContent = "Sending the page to Capy…";
  let result;
  try {
    result = await chrome.runtime.sendMessage({type: "capy-ask", tabId: tab.id, question: $("question").value});
  } catch {
    result = {ok: false, error: "Capy couldn't take this page. Try again."};
  }
  if (result && result.ok) {
    status.textContent = "Sent. Capy is opening with the page.";
    setTimeout(() => window.close(), 900);
    return;
  }
  send.disabled = false;
  status.textContent = (result && result.error) || "Capy couldn't take this page. Try again.";
  if (result && result.needsKey) show("connect");
});

$("question").addEventListener("keydown", event => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    $("askForm").requestSubmit();
  }
});

$("connectForm").addEventListener("submit", async event => {
  event.preventDefault();
  const {port} = await capySettings();
  try {
    await capySaveSettings({port, key: $("key").value});
  } catch (error) {
    status.textContent = error.message;
    return;
  }
  status.textContent = "Checking the connection…";
  const check = await capyRequest("/status");
  if (!check.ok) {
    status.textContent = check.error;
    return;
  }
  status.textContent = check.data && check.data.locked ? "Connected. Unlock Capy before you ask." : "Connected.";
  $("key").value = "";
  await start();
});

$("settings").addEventListener("click", event => {
  event.preventDefault();
  chrome.runtime.openOptionsPage();
});

start().catch(() => { status.textContent = "Couldn't read this tab."; });
