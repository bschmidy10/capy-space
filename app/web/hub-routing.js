"use strict";
// Capy Space hub, part 5 of 5: routing a question (Auto mode), the chat, settings, files and image handlers, and the
// entry point that opens the first view. Loaded last of the hub scripts.

const isQuestion = (s) => /\?\s*$/.test(s) || /^(what|what's|whats|when|where|which|who|how|does|do|did|is|are|can|should|according|summari[sz]e|explain|list)\b/.test(s);
const DOC_NOUNS = /\b(files?|documents?|docs?|pdfs?|notes|lease|contract|polic(y|ies)|manual|invoices?|receipts?|statements?|resume|cv|warrant(y|ies)|agreement|reports?|letters?|bills?|insurance|tax(es)?|w-?2|1099|pay ?stubs?|payslips?|syllabus|handbook|spreadsheets?|presentations?|slides|itinerar(y|ies)|bookings?|reservations?|quotes?|estimates?|prescriptions?|paperwork|terms|guide|datasheet|specs?|release notes)\b/;

// The words "lease", "taxes" or "volume" don't make a question about your files or this computer. These decide it, and
// app/questionscope.py is the same rules for the mini bar, voice and the server (tests/test_question_scope.py runs both).
const DOC_THEIRS = new RegExp(String.raw`\b(my|our|mine|ours|we|this|that|these|those|attached|saved|indexed)\b|\baccording to\b|` +
  String.raw`\bi (have|had|saved|got|signed|paid|sent|wrote|received|downloaded)\b|\.(pdf|docx?|xlsx?|pptx?|txt|md|csv)\b|` +
  String.raw`\bthe (?!best|difference|purpose|point|average|typical|usual|standard|meaning)(\w+ ){0,2}(files?|documents?|docs?|pdfs?|notes|lease|contract|polic(y|ies)|` +
  String.raw`manual|invoices?|receipts?|statements?|resume|cv|warrant(y|ies)|agreement|reports?|letters?|bills?|insurance|tax(es)?|handbook|` +
  String.raw`spreadsheets?|presentations?|slides|itinerar(y|ies)|bookings?|reservations?|quotes?|estimates?|paperwork|terms|guide|release notes)\b`);
const DOC_GENERAL = new RegExp(String.raw`^(what('?s| is| are)|explain|define) (an? |some |good |(the )?(best|difference|purpose|point|average|typical|usual|standard|meaning)\b)|` +
  String.raw`^what('?s| is| are) (\w+[ -]){0,2}[\w-]+\s*\??$|` +
  String.raw`^how (do|can|should|would) (i|you|people|someone)\b|^how to\b|^how (do|does) (\w+ ){1,3}work\b|^how (much|long) (do|does)\b|` +
  String.raw`\b(do|would|will) i need\b|\bshould i\b|` +
  String.raw`^(can|could|would|will) you (please )?(help me )?(write|draft|compose|create|make|generate|design)\b`);
const aboutFiles = s => !DOC_GENERAL.test(s) || DOC_THEIRS.test(s);

const DEVICE_ASK = /^(what|what's|whats|which|who|when|where|why|how|does|do|did|is|are|was|were|has|have|should)\b/;
const DEVICE_THIS = new RegExp(String.raw`\b(my|this|the) ((mac|pc|computer|laptop|screen|display)('?s)? )?(brightness|volume|sound|dark mode|light mode|bluetooth|wi-?fi|` +
  String.raw`night (light|shift)|do not disturb|wallpaper|notifications?|screen|battery|power|performance|startup apps|default|text|background|webcam|camera)\b|` +
  String.raw`\bhow (do|can|would|should) i (\w+ )?(turn|switch|change|adjust|set|enable|disable|increase|decrease|lower|raise|reduce|connect|pair|make|dim|mute|unmute|uninstall|blur|stop|hide|save|get)\b|` +
  String.raw`\b(on|off|enabled|disabled|muted|connected)\s*\??$|\bsettings?\b|\btoo (bright|dim|loud|quiet|small)\b`);
const DEVICE_OTHER = new RegExp(String.raw`\b(volume|brightness|battery|battery life|screen|camera) (of|in|for|on) (?!my\b|this\b|the (screen|display|speakers?|mac|pc|computer|laptop|music|sound)\b)|` +
  String.raw`\b(car|truck|bike|scooter|phone|iphone|watch|tesla) battery\b|\b(un)?mute (someone|somebody|people|him|her|them|an? )`);
const aboutDevice = s => !DEVICE_OTHER.test(s) && (!DEVICE_ASK.test(s) || DEVICE_THIS.test(s));

// "what was the name of that restaurant?" looks back; "what was the first computer?" doesn't.
const LOOK_BACK = new RegExp(String.raw`\b(i|my|me|we|our|us|that|those|saw|read|watched|earlier|yesterday|ago|last|screen|opened|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b|` +
  String.raw`\bwhat was the (name|title|link|url|website|site|page|article|video|email|message|error|address|phone number|number|code|price|total|cost)\b`);

// A request for a screenshot ("the screenshot with the tracking number") searches the words read from screenshots.
const SHOT_RE = /\b(screen ?shots?|screen ?grabs?|screen ?caps?|screen captures?)\b/;
// …when it looks one up, not when it asks about one ("was it raining in the screenshot I saved?" stays with history).
const SHOT_LOOKUP = /\b(find|show|search|where|which|open|look(ing)? for|pull up|get|locate)\b|^\s*(my |the |a )?(screen ?shots?|screen ?grabs?)\b|\b(screen ?shots?|screen ?grabs?) (with|of|that|from|showing|containing|mentioning|saying|where|about)\b/;

const BRIEF_RE = /^\s*(?:hey,?\s+)?(?:capy,?\s+)?(good morning|morning|gm|brief me|morning brief(?:ing)?|daily brief(?:ing)?|(?:my|today'?s) briefing|what'?s (?:on )?my day|what'?s up today|catch me up)\b/i;

// "Tell me when…": Capy decides on the server (alerts.parse) whether it's something to watch or an ordinary question.
const ALERT_RE = /^\s*(?:(?:hey|ok|okay)[, ]+)?(?:capy[, ]+)?(?:please\s+)?(?:(?:can|could|will|would) you\s+)?(?:please\s+)?(?:(?:tell|notify|alert|ping|remind|warn) me (?:when|once|as soon as|if)|let me know (?:when|once|as soon as|if)|(?:watch|monitor|keep an eye on) (?:this|the|https?:|\S+\.\w))\b/i;

// With a window in the composer's chip, "summarize this document" and "what's on my screen?" mean that window.
const SHOWN_WINDOW = /\b(this|the current|the open) (window|page|tab|site|website|article|document|doc|pdf|file|report|letter|contract|lease|agreement|resume|invoice|receipt|statement|spreadsheet|sheet|presentation|slides?|form|email|message|thread|conversation|chat|code|error|text)\b|\bon (my|the) screen(?! (yesterday|earlier|before|last|this|when))\b/i;
const SHOWN_NOT = /\b(yesterday|earlier|ago|last (night|week|month|time)|this (morning|week|month)|did i|was|were|rename|delete|move|find|open the)\b/i;

function route(q, priorWeb) {
  const s = q.toLowerCase();
  // Questions about Capy's access must never open a private source just to explain it.
  if (/^(?:(?:hey[, ]+)?capy[, ]+)?(?:what can you do with (?:my )?(?:files|documents|pdfs)|can you (?:see|read|look at) my screen(?: right now)?|are you (?:watching|looking at) my screen)[.?! ]*$/i.test(s.trim())) return "chat";
  if (BRIEF_RE.test(s)) return "chat";  // the morning briefing (built by the server)
  if (!/\b(?:my|mine|our|i|we|clipboard|screen|inbox|meetings?|attached|selected|private)\b/.test(s) &&
      (/^(?:(?:hey[, ]+)?capy[, ]+)?(?:(?:can|could|would|will) you )?(?:please )?(?:search (?:the )?(?:web|internet|online)|web search|look (?:it |this |that )?up|check (?:the )?(?:web|internet)|google|browse (?:the )?(?:web|internet)|find (?:on the web|online))\b/.test(s.trim()) ||
       /\b(?:stock|shares?|trading at|exchange rate|headlines?|service status|outages?|(?:latest|current|newest|new) (?:version|release|release notes|prices?|specs?))\b/.test(s))) return "chat";
  if (ALERT_RE.test(s)) return "chat";
  const meet = meetingRoute(s);
  if (meet) return meet;
  // a question about documents ("…according to the release notes?") beats a setting word like "uninstall"
  if (isQuestion(s) && DOC_NOUNS.test(s) && aboutFiles(s.trim()) && !/^(where|which)\b.*\b(is|are)\b/.test(s)) return "askfiles";
  const asksAdvice = /^(?:please )?(?:draft|write|rewrite|compose|compare|explain)\b|\b(?:troubleshoot|diagnose|debug|root cause|drops?|keeps? (?:failing|crashing)|stopped working|broken|won't (?:open|connect|start)|doesn't work|what (?:would|should) (?:you|i|we) (?:check|try)|why (?:does|is|won't|did))\b/i.test(s.trim());
  if (!asksAdvice && settingsHere() && aboutDevice(s.trim()) && /\b(turn (on|off)|switch (on|off)|brightness|volume|mute|unmute|dark mode|light mode|bluetooth|wi-?fi|night (light|shift)|do not disturb|wallpaper|notifications?|settings?|screen (is )?too|too (bright|dim|loud|quiet)|battery|power (mode|saving|saver)|performance mode|max(imum)? performance|save power|uninstall|startup apps|default (app|browser)|text (is )?too small|blur my background|background blur|eye contact|background noise|webcam|camera effects?)\b/.test(s)) return "settings";
  if (SHOT_RE.test(s) && SHOT_LOOKUP.test(s) && !/\b(take|taking|capture|make|how (do|to|can)|turn (on|off)|settings?|shortcut|keyboard)\b/.test(s)) return "shots";
  if ((aboutFiles(s.trim()) || !/\bhow (do|can|to)\b/.test(s)) && !/\bshow me how\b/.test(s) && /\b(find|open|where('?s| is| are)|locate|look for|search for|show me)\b.*\b(file|files|document|pdf|doc|docx|photo|photos|picture|pictures|image|images|screenshot|spreadsheet|presentation|slides|folder|download|installer|zip)\b/.test(s)) return "files";
  // Match the server's historical_weather_route before generic Recall.
  const weatherQuestion = s.trim().replace(/^i (?:was wondering|wonder|want to know|would like to know)\s+/, "");
  if (/\b(was|were|did|had|yesterday|ago|earlier today|last (night|week|weekend|month|year|monday|tuesday|wednesday|thursday|friday|saturday|sunday))\b/.test(weatherQuestion) &&
      /\b(weather|forecast|temperatures?|precipitation|rain(fall|ed|ing|y)?|snow(fall|ed|ing|y)?|humidity|wind (speed|chill)|how (hot|cold|warm|windy)|was it (hot|cold|warm|windy|sunny|cloudy))\b/.test(weatherQuestion) &&
      !/\b(revenue|sales|earnings|financial|election|economic) forecasts?\b|\brain check\b|\bcold (brew|call|case)\b/.test(weatherQuestion) &&
      !/^(?:please\s+)?(?:write|compose|draft|invent|create|generate)\s+(?:(?:me|a|an|the|short|new|brief)\s+){0,3}(?:poem|story|haiku|song|fiction|joke)\b/.test(weatherQuestion)) {
    if (/\b(i|we|my|our|mine|ours|screen(?:shot)?s?|photos?|videos?|clipboard|calendar|inbox|emails?|messages?|browsing history|thermostat|thermometer|sensor|oven|fridge|cpu|gpu|body temperature|room temperature|weather (app|widget))\b/.test(weatherQuestion)) return "recall";
    if (!/\b(scores?|scoreline|won|win|lost|lose|beat|goals?|touchdowns?)\b/.test(weatherQuestion)) return "chat";
  }
  if (!/\b(my screen|my history|did i|when did i|i saw)\b/.test(s) &&
      (/\b(nfl|nba|nhl|mlb|wnba)\b/.test(s) ||
       /\bhow did .{1,55} (?:do|play|finish) (?:last night|yesterday|today)\b/.test(s))) return "chat";
  if (/^(?:and )?(?:what(?:'s| is| was) )?(?:their|its|the) (?:current |season )?record\b/i.test(s) ||
      (priorWeb && /^(?:and |what about |how about )?(?:their |the )?(?:tally|scoreline|final score)\b/i.test(s)) ||
      (!/\b(my|i|me)\b/.test(s) && /\b(game|score|won|win|season record)\b/.test(s))) return "chat";
  if (/\bnews\b/.test(s) && !/\b(i|my|we|our|screen)\b/.test(s)) return "chat";
  if (/\bwhat was\b/.test(s) && !LOOK_BACK.test(s)) return "chat";
  if (/\b(what was|what did i|when did i|did i see|i saw|was i (looking|reading)|earlier today|yesterday|last week|on my screen|remind me what)\b/.test(s)) return "recall";
  return "chat";
}

// context: what the composer's window chip showed when the question was sent. A window you added (windowSource) goes
// with the question; one Capy only suggested goes as a hint, which Capy uses for a question about the screen.
async function handle(q, mode, voice = false, image = null, windowSource = null, context = null) {
  // Temporary chat takes precedence even if a caller retained an earlier window choice.
  if (hub.temporary) {
    const question = q || T("Describe this image.");
    const msg = {role:"assistant", content:"", html:thinking(), pending:true, privateContext:true,
      request:new AbortController(), generation:{question, image, temporary:true, web:false, deep:!!hub.deep}};
    appendChatTurn({role:"user", content:question, image, privateContext:true}, msg);
    return finishAnswer(msg, () => doChat(msg), question, "chat", image, false);
  }
  if (windowSource) {
    const msg = {role:"assistant", content:"", html:thinking(), via:T("Current window"), pending:true,
      privateContext:true, windowContext:true, request:new AbortController(),
      generation:{question:q, image:null, windowSource, web:false, deep:false}};
    appendChatTurn({role:"user", content:q, question:q, privateContext:true, windowContext:true,
      contextLabel:context?.label || ""}, msg);
    return finishAnswer(msg, () => doChat(msg), q, "chat", null, false);
  }
  const shield = /^(?:open\s+)?capy\s+shield\s*(?::\s*([\s\S]*))?$/i.exec(q.trim());
  if (shield) return openCapyUtility("capyshield", shield[1] || "", image);
  if (image) return handleVision(q || T("Describe this image."), image);
  if (mode === "auto") {
    const tool = /^(?:open\s+)?capy\s+(send|find)\b(?:\s*:\s*|\s+)?(.*)$/i.exec(q.trim());
    if (tool && (tool[1].toLowerCase() === "find" || !tool[2])) {
      return openCapyUtility("capy" + tool[1].toLowerCase(), tool[2]);
    }
  }
  let kind = mode === "auto" ? route(q, hub.chat.at(-1)?.web) : mode;
  if (mode === "auto" && context?.hint && ["askfiles", "files", "recall"].includes(kind) && SHOWN_WINDOW.test(q) && !SHOWN_NOT.test(q)) kind = "chat";
  if (kind === "files" && isQuestion(q.toLowerCase()) && !/^(where|which)\b/i.test(q)) kind = "askfiles";  // a question, not a lookup
  const msg = { role: "assistant", content: "", html: thinking(), via: "", pending: true,
    privateContext: ["files", "shots", "askfiles", "recall", "meetstart", "meetstop", "meetask"].includes(kind),
    // Meeting and setting changes act on the device, so they run to the end; lookups and replies can be stopped.
    request: ["chat", "askfiles", "files", "shots", "recall"].includes(kind) ? new AbortController() : null,
    generation: kind === "chat" ? {question:q, image:null, deep:!!hub.deep, web:!!hub.web,
      ...(context?.hint ? {windowHint:context.hint} : {})} : null };
  appendChatTurn({role:"user", content:q, question:q}, msg);
  const label = { chat: "", recall: T("Saved history"), files: T("File search"), shots: "Screenshots", settings: capyDestinationName("settings"),
    meetstart: T("Meeting notes"), meetstop: T("Meeting notes"), meetask: T("Meeting notes"), askfiles: T("Indexed files") }[kind];
  msg.via = label || "";
  await finishAnswer(msg, () => {
    if (kind.startsWith("meet")) return doMeetingInline(kind, q, msg);
    if (kind === "askfiles") return doAskFilesInline(q, msg);
    if (kind === "chat") return doChat(msg);
    if (kind === "settings") return doSettings(q, msg);
    if (kind === "files") return doFilesInline(q, msg);
    if (kind === "shots") return doShotsInline(q, msg);
    if (kind === "recall") return doLifeInline(q, msg);
  }, q, mode, null, voice || hub.speak);
}

function workLabel(work) {
  return [work?.model, work?.backend, work?.device, work?.ms != null ? work.ms + " ms" : ""].filter(Boolean).join(" · ");
}

async function restartChatAnswer(answer) {
  const index = hub.chat.indexOf(answer);
  if (index < 0) return;
  const {question, image} = answer.generation;
  const next = {role:"assistant", content:"", html:thinking(), via:answer.via, pinned:answer.pinned,
    privateContext:answer.privateContext, generation:answer.generation, pending:true, request:new AbortController()};
  hub.chat[index] = next;
  renderConv();
  await finishAnswer(next, () => doChat(next), question, "chat", image, hub.speak);
}

async function doChat(msg) {
  const signal = msg.request?.signal;
  const turn = hub.chat.indexOf(msg);
  const isolated = !!msg.generation?.windowSource;
  const prior = hub.chat.slice(isolated ? turn - 1 : Math.max(0, turn - 12), turn)
    .filter((m, index, recent) => (isolated || index === recent.length - 1 || !m.windowContext)
      && (m.role === "user" || (m.content && !m.html?.includes("card"))));
  const last = prior[prior.length - 1];
  // only the newest image is sent (older ones would waste the model's context)
  const history = prior.map((m) => (m === last && m.image)
    ? { role: m.role, content: [{ type: "text", text: m.content }, { type: "image_url", image_url: { url: m.image } }] }
    : { role: m.role, content: m.question || m.content });
  const lastQ = String(last?.question || last?.content || "");
  const web = msg.generation?.web ?? !!hub.web;
  const deep = !!((msg.generation?.deep ?? hub.deep) || /\b(think (hard|carefully|deeply|it through)|deep think|step by step|take your time|prove|derive)\b/i.test(lastQ));
  const research = !msg.generation?.temporary && (/^\s*(deep research|research|investigate|dig into|do (some )?research on)\b/i.test(lastQ) || (deep && web));
  if (deep && !research) { msg.via = T("Deep think"); msg.html = `<span class="spinner"></span>Preparing the model…`; renderConv(); }
  if (research) { msg.html = `<span class="spinner"></span>Searching the web…`; renderConv(); }
  const previousReply = hub.chat[hub.chat.indexOf(msg) - 2];
  const previousTurn = previousReply?.role === "assistant" ? previousReply.web?.turn : null;
  const r = await fetch("/api/webchat", { method: "POST", headers: { "Content-Type": "application/json", "X-MyRecall": "1" }, signal,
    body: JSON.stringify({ messages: history, deep, web, previous_turn: previousTurn,
      ...(msg.generation?.temporary ? {temporary:true} : {}),
      ...(msg.generation?.windowSource ? {window_source:msg.generation.windowSource} : {}),
      ...(msg.generation?.windowHint ? {window_hint:msg.generation.windowHint} : {}),
      fresh: turn === 1 }) });
  if (signal?.aborted) return;
  if (!r.ok) throw new Error(r.status === 423 ? T("Unlock Capy and try again.") : `Capy couldn’t load the answer (HTTP ${r.status}).`);
  if (!r.body) throw new Error(T("Capy returned an empty reply. Try again."));
  const reader = r.body.getReader(), dec = new TextDecoder();
  let buf = "";
  msg.content = "";
  let pendingPaint = 0;
  const paint = () => {  // at most once a frame, through the normal render so the answer's buttons stay current
    if (pendingPaint) return;
    pendingPaint = requestAnimationFrame(() => {
      pendingPaint = 0;
      if (!signal?.aborted && hub.chat.includes(msg)) renderConv(msg);
    });
  };
  for (;;) {
    const { value, done } = await reader.read();
    if (signal?.aborted) { await reader.cancel(); return; }
    buf += done ? dec.decode() + "\n" : dec.decode(value, {stream: true});
    let nl;
    while ((nl = buf.indexOf("\n")) >= 0) {
      const line = buf.slice(0, nl); buf = buf.slice(nl + 1);
      if (!line.trim()) continue;
      let ev; try { ev = JSON.parse(line); } catch { throw new Error(T("Capy returned an incomplete reply. Try again.")); }
      if (ev.auto_deep) { msg.via = T("Deep think · automatic"); paint(); }
      if (ev.private_context || ev.screen || ev.briefing || ev.memory || ev.alert) msg.privateContext = true;
      if (ev.web) {  // the live data is here: show the cards right away, the AI's sentence follows
        msg.web = ev.web;
        const w = ev.web, n = (w.sources || []).length;
        msg.via = w.outcome === "source_disabled" ? T("Web off") :
          w.outcome === "privacy_refusal" ? T("Kept local") :
          w.outcome === "absent_evidence" ? T("Unverified") :
          w.research ? T("Web research") : WEB_LABEL[w.kind] || "Web";
        if (n && w.freshness && Number.isFinite(Date.parse(w.freshness))) {
          const time = new Date(w.freshness).toLocaleTimeString([], {hour:"numeric", minute:"2-digit"});
          msg.via += " · " + T("Checked {time}", {time});
        }
        msg.html = w.research ? `<span class="spinner"></span>Writing the report from ${n} sources…` : null;
        paint();
      } else if (ev.model_work || ev.grounding) {
        const work = ev.model_work || ev.grounding.work?.at(-1);
        if (workLabel(work)) msg.workLabel = workLabel(work);
        paint();
      } else if (ev.working) {  // a sum or a date: the model thinks first, so the first word takes a few seconds
        msg.html = thinking(T("Working it out…"));
        paint();
      } else if (ev.note) {
        msg.note = ev.note;
      } else if (ev.screen) {  // 👀 Capy read the window you were using
        msg.screen = ev.screen;
        const asked = hub.chat[hub.chat.indexOf(msg) - 1];
        if (asked?.role === "user" && !asked.contextLabel) {
          asked.contextLabel = [ev.screen.app, ev.screen.title].filter(Boolean).join(" · ");
          renderConv();
        }
        msg.via = "";
        msg.html = thinking(T("Reading the selected window…"));
        paint();
        msg.html = null;
      } else if (ev.briefing) {  // ☀️ the morning briefing's data arrives first; Capy's opener streams after it
        msg.briefing = ev.briefing;
        msg.via = "";
        msg.html = null;
        paint();
      } else if ("alert" in ev) {  // "tell me when…": what Capy is watching now, with Stop (null: it said why not)
        msg.alert = ev.alert;
        msg.via = "";
        msg.html = null;
        paint();
      } else if (ev.memory) {  // Capy saved something: always shown, always undoable
        msg.mem = [...(msg.mem || []), ...(ev.memory.saved || []), ...(ev.memory.learned || []).map((x) => ({ ...x, learned: true }))];
        paint();
      } else if (ev.t != null) {
        msg.content += String(ev.t).replace(/\u2063/g, "");  // separators the model streams aren't part of the text
        const shown = msg.content;
        if ((deep || research) && !shown.trim()) { if (!msg.web) { msg.html = thinking(); paint(); } continue; }
        msg.html = null;
        paint();
      }
    }
    if (done) break;
  }
  if (pendingPaint) cancelAnimationFrame(pendingPaint);
  if (!msg.content.trim() && !msg.web && !msg.briefing && !msg.mem?.length && !msg.note) {
    throw new Error(T("Capy returned an empty reply. Try again."));
  }
  msg.content = (msg.note ? msg.note + "\n\n" : "") + msg.content.replace(/⁣/g, "");
  msg.html = null;
  msg.spoken = msg.content.replace(/\s*\[\d{1,2}\]/g, "");
  renderConv(msg);
}

async function doSettings(q, msg) {
  const res = await api(`/api/settings/search?q=${encodeURIComponent(q)}`);
  const top = res.filter((r, i) => i === 0 || r.score >= res[0].score - 0.06).slice(0, 3);
  msg.content = `Settings for: ${q}`;
  msg.spoken = top.length ? `Here's the ${top[0].title} setting.${top[0].action ? " Press Apply to change it." : ""}` : "I couldn't find a matching setting.";
  msg.settingCards = !!top.length;
  msg.html = !top.length ? T("No matching setting found. Try a setting name such as brightness or volume.") : `<div>${TH("Here’s what matches “{query}”. Nothing changes until you press Apply.", {query: q})}</div>` +
    top.map((r, i) => settingCard(r, `${hub.chat.indexOf(msg)}-${i}`)).join("");
  renderConv();
}

// A setting's value as people say it: "Muted", "On", "Best performance", "40%". Never "true" or "best_performance".
const SETTING_CHOICES = {
  mute: [[true, "Muted"], [false, T("Sound on")]],
  bluetooth: [[true, "On"], [false, "Off"]], wifi: [[true, "On"], [false, "Off"]], dnd: [[true, "On"], [false, "Off"]],
  theme: [["dark", "Dark"], ["light", "Light"]],
};
function settingValueLabel(action, value) {
  if (action === "power_mode") return PWR_LABEL[value] || (value === "custom" ? T("Custom") : T("Unknown"));
  if (action === "brightness" || action === "volume") return Number.isFinite(Number(value)) && value !== null && value !== "" ? `${Math.round(Number(value))}%` : T("Unknown");
  const choice = SETTING_CHOICES[action]?.find(([x]) => x === value || String(x) === String(value));
  if (choice) return T(choice[1]);
  return value === null || value === undefined || value === "" ? T("Unknown") : String(value);
}

function settingCard(r, key) {
  let ctl = "";
  const v = r.suggest;
  if (r.action === "theme") ctl = `<span class="seg">${["dark", "light"].map((t) => `<button type="button" data-val="${t}" class="${v === t ? "on" : ""}">${esc(settingValueLabel("theme", t))}</button>`).join("")}</span>`;
  else if (r.action === "power_mode") ctl = `<span class="seg">${Object.entries(PWR_LABEL).map(([m, l]) => `<button type="button" data-val="${m}" class="${v === m ? "on" : ""}">${l}</button>`).join("")}</span>`;
  else if (r.action === "brightness" || r.action === "volume") ctl = `<input type="range" min="0" max="100" value="${v ?? 50}" aria-label="${esc(r.title)}" class="sv"><b class="svn">${v ?? 50}%</b>`;
  else if (SETTING_CHOICES[r.action]) {
    ctl = `<span class="seg">${[true, false].map((x) => `<button type="button" data-val="${x}" class="${v === x ? "on" : ""}">${esc(settingValueLabel(r.action, x))}</button>`).join("")}</span>`;
  }
  return `<div class="card setting" data-key="${key}" data-action="${r.action || ""}" data-uri="${esc(r.uri)}">
    <div class="meta"><div class="title">${esc(r.title)}</div><div class="snip">${esc(r.description)}</div>
    <div class="row">${ctl}${r.action ? `<button type="button" class="btn primary sapply">${TH("Apply")}</button>` : ""}
      <button type="button" class="btn sopen">${TH("Open {name}", {name: capyDestinationName("settings")})}</button><span class="sres" role="status"></span></div></div></div>`;
}

function wireSettingCards(root) {
  root.querySelectorAll(".card.setting:not([data-wired])").forEach((c) => {
    c.dataset.wired = "1";
    const action = c.dataset.action;
    const buttons = [...c.querySelectorAll(".seg button")];
    const slider = c.querySelector(".sv"), apply = c.querySelector(".sapply");
    const open = c.querySelector(".sopen"), res = c.querySelector(".sres");
    const sync = () => {
      buttons.forEach(b => b.setAttribute("aria-pressed", b.classList.contains("on")));
      if (apply) apply.disabled = !slider && !buttons.some(b => b.classList.contains("on"));
    };
    sync();
    buttons.forEach(b => b.onclick = () => {
      buttons.forEach(x => x.classList.toggle("on", x === b)); sync();
    });
    slider?.addEventListener("input", () => { c.querySelector(".svn").textContent = slider.value + "%"; });
    // Keep the confirmed receipt if opening Settings or an Undo attempt fails.
    const notice = document.createElement("span");
    notice.setAttribute("role", "status");
    res.after(notice);
    open.onclick = async () => {
      open.disabled = true;
      try { await api("/api/settings/open", {uri: c.dataset.uri}); notice.textContent = ""; }
      catch { notice.textContent = T("Couldn’t open {name}. Try again.", {name: capyDestinationName("settings")}); }
      finally { open.disabled = false; }
    };
    apply?.addEventListener("click", async () => {
      const picked = buttons.find(b => b.classList.contains("on"))?.dataset.val;
      const value = slider ? +slider.value : picked === "true" ? true : picked === "false" ? false : picked;
      if (value == null || apply.disabled) return;
      const controls = [...buttons, ...c.querySelectorAll(".sv,.sapply,.sundo")];
      controls.forEach(el => el.disabled = true);
      notice.textContent = "Applying…";
      try {
        const result = await api("/api/settings/apply", {action, value});
        if (result.error) throw Error(result.error);
        const changed = {before: settingValueLabel(action, result.before), after: settingValueLabel(action, result.after)};
        res.innerHTML = `${TH("Changed from {before} to {after}.", changed)} <button type="button" class="btn sundo">${TH("Undo")}</button>`;
        notice.textContent = "";
        const undo = res.querySelector(".sundo");
        undo.onclick = async () => {
          controls.forEach(el => el.disabled = true);
          undo.disabled = true;
          notice.textContent = "Undoing…";
          try {
            const restored = await api("/api/settings/apply", {action, value: result.before});
            if (restored.error) throw Error(restored.error);
            res.textContent = T("Back to {value}.", {value: settingValueLabel(action, restored.after)});
            notice.textContent = "";
            apply.disabled = false;
            if (c.isConnected) apply.focus();
          } catch { notice.textContent = T("Couldn’t undo the change. Try Undo again."); }
          finally { controls.forEach(el => el.disabled = false); undo.disabled = false; sync(); }
        };
      } catch (e) { notice.textContent = "Couldn’t change the setting. " + e.message; }
      finally { controls.forEach(el => el.disabled = false); sync(); }
    });
  });
}

async function doFilesInline(q, msg) {
  const r = await api(`/api/files?q=${encodeURIComponent(q)}`);
  msg.content = `Files for: ${q}`;
  const nFound = r.files.length + r.images.length;
  msg.spoken = nFound ? `I found ${Math.min(r.files.length, 5) + Math.min(r.images.length, 6)} matches. The top one is ${(r.files[0] || r.images[0]).name.replace(/[_-]+/g, " ").replace(/\.\w+$/, "")}.` : "I couldn't find matching files.";
  const docs = r.files.slice(0, 5).map((f) => `<div class="doc"><div class="icon ${f.kind}">${KIND[f.kind] || "FILE"}</div><div class="body">
      <div class="name" data-open="${f.id}">${esc(f.name)}</div><div class="where">${esc(f.folder)}</div></div>
      <div class="acts"><button class="btn" data-open="${f.id}">${TH("Open")}</button><button class="btn" data-reveal="${f.id}">${TH("Show in folder")}</button></div></div>`).join("");
  const imgs = r.images.slice(0, 6).map((f) => `<div class="card" data-open="${f.id}"><img loading="lazy" src="/api/files/thumb/${f.id}" alt=""><div class="meta"><div class="title">${esc(f.name)}</div></div></div>`).join("");
  msg.html = (docs || imgs) ? `${docs ? `<div class="docs">${docs}</div>` : ""}${imgs ? `<div class="grid" style="margin-top:10px">${imgs}</div>` : ""}`
    : `I couldn't find files matching that.`;
  renderConv();
}

// ---------------------------------------------------------------- screenshots: found by the words in them
function shotCards(rows) {
  const mark = (t) => esc(String(t || "").replace(/\s+/g, " ").trim().slice(0, 260)).replace(/\[\[/g, "<mark>").replace(/\]\]/g, "</mark>");
  return `<div class="grid shots">${rows.map((f) => `<div class="card shot" role="button" tabindex="0" data-shot="${f.id}"
      aria-label="${esc(f.name)}, ${esc(fmtFull(f.mtime))}">
    <img loading="lazy" src="/api/screenshots/thumb/${f.id}" alt="">
    <div class="meta"><div class="t"><span>${esc(fmtFull(f.mtime))}</span></div>
      ${f.snippet ? `<div class="snip">${mark(f.snippet)}</div>` : `<div class="title">${esc(f.name)}</div>`}
      <div class="t"><span></span><span><button class="btn" data-shot-reveal="${f.id}" style="padding:3px 9px;font-size:12px">${TH("Show in folder")}</button></span></div>
    </div></div>`).join("")}</div>`;
}

async function doShotsInline(q, msg) {
  const r = await api(`/api/screenshots?q=${encodeURIComponent(q)}`);
  if (!r.enabled) {
    msg.content = T("Screenshot search is off.");
    msg.html = `Screenshot search is off. Turn it on and Capy reads the words in your screenshots on this device, so you can find one by what it says.
      <div style="margin-top:10px"><button class="btn" data-shots-enable>${TH("Turn on screenshot search")}</button></div>`;
    return renderConv();
  }
  const rows = r.results.slice(0, 9), st = r.status || {};
  const reading = st.pending ? ` <span class="muted">Still reading ${st.pending} screenshot${st.pending === 1 ? "" : "s"}.</span>` : "";
  if (!rows.length) {
    msg.content = st.count ? "I couldn't find a screenshot with those words." : "I haven't read any screenshots yet.";
    msg.html = esc(msg.content) + reading;
    msg.spoken = msg.content;
    return renderConv();
  }
  const exact = rows.filter((f) => f.match !== "some").length;
  msg.content = `Screenshots for: ${q}`;
  msg.spoken = `I found ${rows.length} screenshot${rows.length === 1 ? "" : "s"}. The newest match is from ${fmtFull(rows[0].mtime)}.`;
  msg.html = (exact ? "" : `<div class="muted" style="margin-bottom:8px">${TH("No screenshot has every word. These have some of them.")}</div>`) +
    shotCards(rows) + (reading ? `<div style="margin-top:8px">${reading}</div>` : "");
  renderConv();
}

// ---------------------------------------------------------------- Ask my files: answer from passages, cite [n]
function sourceList(ps, only) {
  const snip = (t) => { t = t.replace(/\(page \d+\)/g, " ").replace(/\s+/g, " ").trim(); return esc(t.slice(0, 240)) + (t.length > 240 ? "…" : ""); };
  return `<div class="docs srcs">${ps.map((p, i) => (only && !only.has(i + 1)) ? "" : `<div class="doc">` +
    `<div class="icon ${p.kind}">${KIND[p.kind] || "FILE"}</div><div class="body">` +
    `<div class="name">[${i + 1}] ${esc(p.name)}${p.page ? ` · page ${p.page}` : ""}</div>` +
    `<div class="where">${esc(p.folder)}${p.mtime ? ` · Indexed file modified ${esc(fmtFull(p.mtime))}` : ""}</div><div class="snip">${snip(p.text)}</div></div>` +
    `<div class="acts"><button class="btn" data-file-citation="${i}">${TH("View passage")}</button>` +
    `<button class="btn" data-reveal="${p.file_id}">${TH("Show in folder")}</button></div></div>`).join("")}</div>`;
}

// Why Capy can't read inside files yet, and the button that fixes it: indexing is off, or no folder is chosen.
async function filesIndexOffer() {
  const p = await api("/api/prefs/all").catch(() => null);
  if (!p || (p.fileindex !== false && p.files_roots_effective?.length !== 0)) return null;
  if (!p.files_roots_effective?.length) return {kind:"folders", title:T("Capy can’t read inside your files yet."), action:T("Choose folders"),
    text:T("Capy can’t answer from your files yet, because you haven’t chosen folders for it to read. Searching by name has its own list. Pick the folders Capy may read. What it reads stays on this device.")};
  return {kind:"on", title:T("File reading is off."), action:T("Turn on file reading"),
    text:T("Capy can’t answer from your files because file reading is off. Turn it on and Capy reads the documents and images in the folders you chose. What it reads stays on this device.")};
}

async function doAskFilesInline(q, msg) {
  const {passages: ps, receipt} = await api(`/api/files/passages?q=${encodeURIComponent(q)}`);
  if (!ps.length) {
    msg.content = "I couldn't find anything about that in your indexed files.";
    const offer = await filesIndexOffer();
    if (offer) msg.content = offer.title;
    msg.html = offer ? `${esc(offer.text)}<div style="margin-top:10px"><button type="button" class="btn" data-files-index="${offer.kind}">${esc(offer.action)}</button></div>`
      : esc(msg.content) + ` <span class="muted">${TH("Choose which folders Capy reads in Settings › Features & power.")}</span>`;
    return renderConv();
  }
  const nFiles = new Set(ps.map((p) => p.file_id)).size;
  msg.fileCitations = ps.map(p => ({type:"file", id:p.file_id, page:p.page, label:p.name, ts:p.mtime, text:p.text, kind:p.kind}));
  msg.html = `<span class="spinner"></span>Reading ${ps.length} passages from ${nFiles} file${nFiles > 1 ? "s" : ""}…` + sourceList(ps);
  renderConv();
  const r = await fetch("/api/files/answer", { method: "POST", headers: { "Content-Type": "application/json", "X-MyRecall": "1" },
    body: JSON.stringify({q, receipt, deep:!!hub.deep}), signal:msg.request?.signal });
  if (r.status === 423) { msg.html = msg.content = T("Your files are locked. Unlock Capy to ask about them."); return renderConv(); }
  if (r.status === 409) throw new Error(T("The cited passages expired. Ask again to refresh them."));
  if (!r.ok) throw new Error("File answer failed (" + r.status + ")");
  const work = JSON.parse(r.headers?.get("X-Grounding") || "{}").work?.at(-1);
  if (workLabel(work)) msg.workLabel = workLabel(work);
  const reader = r.body.getReader(), dec = new TextDecoder();
  let text = "";
  const cite = (s) => outsideCode(mdLite(s), text => text.replace(/\[(\d{1,2})\]/g, (m, n) => {
    const p = ps[+n - 1];
    return p ? `<button class="btn sm" type="button" data-file-citation="${+n - 1}" title="${esc(p.name)}${p.page ? " · page " + p.page : ""}">[${n}]</button>` : m;
  }));
  for (;;) {
    const { value, done } = await reader.read(); if (done) break;
    text += dec.decode(value, { stream: true });
    msg.html = cite(text) + sourceList(ps);
    msg.content = text;
    if (hub.chat.includes(msg)) renderConv(msg);
  }
  const used = new Set([...text.matchAll(/\[(\d{1,2})\]/g)].map((m) => +m[1]));
  // The cited passages become source cards under the answer (sourceCards in hub-conversation.js).
  msg.evidence = msg.fileCitations.map((s, i) => ({...s, n: i + 1})).filter(s => used.has(s.n));
  msg.content = text;
  msg.spoken = text.replace(/\[\d+\]/g, "");
  msg.html = cite(text.trim()) + (used.size ? ""
    : `<details style="margin-top:8px"><summary class="muted">${TH("Closest passages")}</summary>${sourceList(ps)}</details>`);
  renderConv();
}

document.addEventListener("click", event => {
  const citation = event.target.closest("[data-file-citation]");
  const bubble = citation?.closest(".msg.ai");
  const source = bubble && hub.chat[Number(bubble.id.slice(1))]?.fileCitations?.[Number(citation.dataset.fileCitation)];
  if (source) openLifeSource(source).catch(() => {});
});

async function doRecallInline(q, msg) {
  const r = await api("/api/ask", { q });
  msg.content = r.answer;
  msg.html = mdLite(r.answer).replace(/\[\\?#(\d+)\]/g, (m, id) => `<a data-id="${id}">[#${id}]</a>`) +
    (r.sources?.length ? `<div class="grid" style="margin-top:10px">${r.sources.slice(0, 4).map((f) => card(f)).join("")}</div>` : "");
  renderConv();
}

// ---------------------------------------------------------------- entry
function goHome() { hub.mode = "auto"; hub.navFrom = null; showHome(); }
document.querySelector(".brand-home").addEventListener("click", goHome);
$("#homeBtn").addEventListener("click", goHome);
const _view = new URLSearchParams(location.search).get("view");
if (_view === "capyshield") window.addEventListener("DOMContentLoaded", showShieldSettings);
else if (["files", "capyfind", "find", "askfiles"].includes(_view)) window.addEventListener("DOMContentLoaded",
  () => openCapyUtility(_view === "askfiles" ? "askfiles" : "files", new URLSearchParams(location.search).get("q") || ""));
else if (Object.hasOwn(CAPY_UTILITY_VIEWS, _view)) window.addEventListener("DOMContentLoaded", () => openCapyUtility(_view));
else if (_view === "home") showHome();
else if (_view === "rewind" || _view === "timeline") openTile("timeline");
else if (_view === "prefs") showPrefs();
else if (_view === "agent") window.addEventListener("DOMContentLoaded", () => showAgent());
else if (_view === "meetings") window.addEventListener("DOMContentLoaded", () => showMeetings());  // meetings.js loads after this file
else if (_view === "clipboard") window.addEventListener("DOMContentLoaded", () => showClipboard());
else if (_view === "snippets") window.addEventListener("DOMContentLoaded", () => showSnippets());  // snippets.js loads after this file
else if (_view === "keepawake") window.addEventListener("DOMContentLoaded", () => openShellDestination(_view));
else if (["projects", "recap", "alerts"].includes(_view)) window.addEventListener("DOMContentLoaded", () => openShellDestination(_view));  // organize.js loads after this file
