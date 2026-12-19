"use strict";
// Capy Space browser extension: the pieces the background worker, the popup and the settings page share.
// Capy listens on this computer only (127.0.0.1). The extension proves itself with a key from Capy's Settings >
// Answers & memory > Browser extension, and sends a page only when you ask (toolbar button, shortcut or right-click).

const CAPY_DEFAULT_PORT = 18200;
const CAPY_KEY_PREFIX = "capy-browser-";
const CAPY_MAX_TEXT = 300000;
const CAPY_MAX_SELECTION = 16000;
const CAPY_TIMEOUT_MS = 10000;

function capyValidPort(port) {
  return Number.isInteger(port) && port >= 1024 && port <= 65535;
}

function capyValidKey(key) {
  return typeof key === "string" && key.startsWith(CAPY_KEY_PREFIX) && /^[\x21-\x7e]{20,100}$/.test(key);
}

async function capySettings() {
  const stored = await chrome.storage.local.get({port: CAPY_DEFAULT_PORT, key: ""});
  return {port: capyValidPort(stored.port) ? stored.port : CAPY_DEFAULT_PORT, key: capyValidKey(stored.key) ? stored.key : ""};
}

async function capySaveSettings({port, key}) {
  if (!capyValidPort(port)) throw new Error("Enter a port from 1024 to 65535. Capy uses 18200 unless you changed it.");
  key = String(key || "").trim();
  if (!capyValidKey(key)) throw new Error("Paste the key from Capy's Settings. It starts with " + CAPY_KEY_PREFIX + ".");
  await chrome.storage.local.set({port, key});
}

// What a reply means for you, in one sentence. `needsKey` sends you to the settings.
function capyExplain(status, data) {
  if (status === 0) return {error: "Capy Space isn't running on this computer. Open Capy, then try again."};
  if (status === 401) return {error: "Connect the extension: paste a key from Capy's Settings.", needsKey: true};
  if (status === 423) return {error: "Unlock Capy, then try again."};
  if (status === 413) return {error: "This page is too large to send."};
  if (status === 403) return {error: "Capy refused the request. Make sure the port in the extension's settings is Capy's."};
  const message = data && typeof data.error === "string" ? data.error.slice(0, 300) : "";
  return {error: message || "Capy couldn't take this page. Try again."};
}

async function capyRequest(path, body) {
  const {port, key} = await capySettings();
  if (!key) return {ok: false, status: 401, ...capyExplain(401)};
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), CAPY_TIMEOUT_MS);
  try {
    const response = await fetch(`http://127.0.0.1:${port}/browser/v1${path}`, {
      method: body === undefined ? "GET" : "POST",
      headers: {"Authorization": "Bearer " + key, ...(body === undefined ? {} : {"Content-Type": "application/json"})},
      body: body === undefined ? undefined : JSON.stringify(body),
      credentials: "omit", cache: "no-store", redirect: "error", referrerPolicy: "no-referrer", signal: controller.signal,
    });
    let data = null;
    try { data = await response.json(); } catch { /* not JSON: explained by the status */ }
    return response.ok ? {ok: true, status: response.status, data} : {ok: false, status: response.status, ...capyExplain(response.status, data)};
  } catch {
    return {ok: false, status: 0, ...capyExplain(0)};
  } finally {
    clearTimeout(timer);
  }
}

// Runs inside the page (chrome.scripting.executeScript), so it must not use anything from this file.
// The rendered text (innerText skips hidden elements, scripts and styles), the address, the title and any selection.
function capyReadPage(maxText, maxSelection) {
  const clean = value => String(value || "").replace(/\r\n?/g, "\n").replace(/[ \t\u00a0]+/g, " ")
    .replace(/ ?\n ?/g, "\n").replace(/\n{3,}/g, "\n\n").trim();
  const text = document.body ? document.body.innerText : document.documentElement.innerText;
  const selection = window.getSelection ? String(window.getSelection()) : "";
  return {url: location.href, title: document.title || "", text: clean(text).slice(0, maxText),
          selection: clean(selection).slice(0, maxSelection)};
}

function capyCanRead(tab) {
  if (!tab || typeof tab.id !== "number" || tab.id < 0) return "Open a web page first.";
  if (tab.incognito) return "Capy doesn't read private windows.";
  if (tab.url && !/^https?:\/\//i.test(tab.url)) return "Capy can read web pages only, not browser or file pages.";
  return "";
}

// Read the tab and send it to Capy. `selection` is the right-clicked selection, when there is one.
async function capySendTab(tab, {question = "", selection = ""} = {}) {
  const refusal = capyCanRead(tab);
  if (refusal) return {ok: false, error: refusal};
  let page;
  try {
    const [result] = await chrome.scripting.executeScript({target: {tabId: tab.id}, func: capyReadPage,
                                                            args: [CAPY_MAX_TEXT, CAPY_MAX_SELECTION]});
    page = result && result.result;
  } catch {
    return {ok: false, error: "This page can't be read by extensions (for example a store page, a PDF or a browser page)."};
  }
  if (!page || typeof page.url !== "string" || !/^https?:\/\//i.test(page.url)) {
    return {ok: false, error: "Capy can read web pages only, not browser or file pages."};
  }
  if (selection) page.selection = String(selection).slice(0, CAPY_MAX_SELECTION);
  if (!page.text && !page.selection) return {ok: false, error: "This page has no readable text yet. Wait for it to load and try again."};
  const body = {url: page.url, title: page.title, text: page.text, selection: page.selection};
  question = String(question || "").trim();
  if (question) body.question = question.slice(0, 1800);
  return capyRequest("/page", body);
}
