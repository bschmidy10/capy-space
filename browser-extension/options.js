"use strict";
// Settings: the connection key from Capy and Capy's port.
const $ = id => document.getElementById(id);
const status = $("status");

async function load() {
  const {port, key} = await capySettings();
  $("port").value = port;
  $("key").placeholder = key ? "A key is saved. Paste a new one to replace it." : "capy-browser-…";
}

async function test() {
  status.textContent = "Checking the connection…";
  const check = await capyRequest("/status");
  status.textContent = check.ok ? (check.data && check.data.locked ? "Connected. Capy is locked: unlock it before you ask." : "Connected to Capy.") : check.error;
}

$("form").addEventListener("submit", async event => {
  event.preventDefault();
  const current = await capySettings();
  const typed = $("key").value.trim();
  try {
    await capySaveSettings({port: Number($("port").value), key: typed || current.key});
  } catch (error) {
    status.textContent = error.message;
    return;
  }
  $("key").value = "";
  await load();
  await test();
});

$("test").addEventListener("click", test);
load();
