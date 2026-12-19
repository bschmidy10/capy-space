"use strict";
// Capy Space browser extension: the right-click menu, the popup's requests and a badge when a send fails.
importScripts("capy.js");

const MENU_PAGE = "capy-ask-page";
const MENU_SELECTION = "capy-ask-selection";

function createMenus() {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({id: MENU_PAGE, title: "Ask Capy about this page", contexts: ["page"]});
    chrome.contextMenus.create({id: MENU_SELECTION, title: "Ask Capy about “%s”", contexts: ["selection"]});
  });
}

chrome.runtime.onInstalled.addListener(createMenus);
chrome.runtime.onStartup.addListener(createMenus);

async function report(tab, result) {
  const tabId = tab && typeof tab.id === "number" ? tab.id : undefined;
  if (result.ok) {
    await chrome.action.setBadgeText({tabId, text: ""});
    await chrome.action.setTitle({tabId, title: "Ask Capy about this page"});
    return;
  }
  await chrome.action.setBadgeBackgroundColor({tabId, color: "#b3261e"});
  await chrome.action.setBadgeText({tabId, text: "!"});
  await chrome.action.setTitle({tabId, title: result.error || "Capy couldn't take this page."});
  if (result.needsKey) chrome.runtime.openOptionsPage();
}

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  if (info.menuItemId !== MENU_PAGE && info.menuItemId !== MENU_SELECTION) return;
  const selection = info.menuItemId === MENU_SELECTION ? info.selectionText || "" : "";
  const result = await capySendTab(tab, {selection});
  await report(tab, result).catch(() => {});
});

// The popup asks here, so the send finishes even when Capy takes focus and the popup closes.
chrome.runtime.onMessage.addListener((message, sender, reply) => {
  if (sender.id !== chrome.runtime.id || !message || message.type !== "capy-ask" || !Number.isInteger(message.tabId)) return false;
  (async () => {
    const tab = await chrome.tabs.get(message.tabId);
    const result = await capySendTab(tab, {question: message.question});
    await report(tab, result).catch(() => {});
    reply(result);
  })().catch(() => reply({ok: false, error: "Capy couldn't take this page. Try again."}));
  return true;  // the reply comes later
});
