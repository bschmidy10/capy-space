"use strict";
// Capy Space UI text. Loaded before every other script so T() is available everywhere.
//
// English stays in the code as the message itself (the gettext approach): T("Pause history") returns the
// translation for the current language, or the English text when there is none. tools/i18n_extract.py collects
// every T()/Tn() call and every piece of text in index.html into app/web/locales/messages.json, the one file a
// translator works from. See TRANSLATING.md.
//
// Placeholders use braces: T("Deleted {count} snapshots", {count: n}). Keep them in the translation.
// TH() is T() escaped for HTML templates: `<h2>${TH("Capy Space is locked")}</h2>`.
const CapyI18n = (() => {
  const SOURCE = "en";
  // "qps-ploc" is a pseudo-language for spotting text that isn't marked for translation yet: every marked string
  // shows up accented and in brackets, so anything still plain English is missing a T().
  const PSEUDO = "qps-ploc";
  const tables = {};
  const read = (key) => { try { return globalThis.localStorage?.getItem(key) || ""; } catch { return ""; } };
  const requested = () => [read("capyLang"), ...(globalThis.navigator?.languages || [])].filter(Boolean);
  let lang = SOURCE;

  // Chinese is chosen by script, but systems often name only the region: zh-CN means Simplified, zh-TW Traditional.
  const SCRIPTS = {CN: "Hans", SG: "Hans", MY: "Hans", TW: "Hant", HK: "Hant", MO: "Hant"};

  // The most specific translation for a language tag: "zh-Hans-CN" then "zh-Hans" then "zh".
  function match(want) {
    const parts = want.split("-");
    if (parts[0] === "zh" && SCRIPTS[parts[1]?.toUpperCase()]) parts.splice(1, 0, SCRIPTS[parts[1].toUpperCase()]);
    for (let n = parts.length; n > 0; n--) {
      const code = parts.slice(0, n).join("-");
      const found = Object.keys(tables).find((have) => have.toLowerCase() === code.toLowerCase());
      if (found) return found;
    }
    // Then another variety of the same language (pt-PT reads pt-BR), but never the other Chinese script.
    if (parts[0] === "zh") return "";
    return Object.keys(tables).find((have) => have.split("-")[0].toLowerCase() === parts[0].toLowerCase()) || "";
  }

  function pick() {
    for (const want of requested()) {
      if (want === PSEUDO) return PSEUDO;
      if (want.split("-")[0] === SOURCE) return SOURCE;
      const found = match(want);
      if (found) return found;
    }
    return SOURCE;
  }

  const ACCENTS = {a:"á", c:"ç", e:"é", i:"í", n:"ñ", o:"ó", u:"ú", y:"ý", A:"Á", C:"Ç", E:"É", I:"Í", N:"Ñ", O:"Ó", U:"Ú", Y:"Ý"};
  // Accent letters but leave {placeholders} alone, and pad by about a third, as translations often run longer.
  const pseudo = (text) => "[" + text.split(/(\{\w+\})/).map((part, i) => i % 2 ? part : part.replace(/[a-zA-Z]/g, (c) => ACCENTS[c] || c)).join("")
    + "·".repeat(Math.ceil(text.length / 3)) + "]";

  function fill(text, vars) {
    if (!vars) return text;
    return text.replace(/\{(\w+)\}/g, (whole, name) => (name in vars ? String(vars[name]) : whole));
  }

  function lookup(text) {
    if (lang === SOURCE) return text;
    if (lang === PSEUDO) return pseudo(text);
    const found = tables[lang]?.[text];
    return typeof found === "string" && found ? found : text;
  }

  // Plurals: Tn(n, "{count} snapshot", "{count} snapshots"). A translation of a plural is an object keyed by
  // Intl.PluralRules category ("one", "few", "many", "other"...) under the singular English text.
  function plural(count, one, other, vars) {
    vars = {count, ...vars};
    if (lang === PSEUDO) return fill(pseudo(count === 1 ? one : other), vars);
    const forms = lang === SOURCE ? null : tables[lang]?.[one];
    if (forms && typeof forms === "object") {
      const form = forms[new Intl.PluralRules(lang).select(count)] || forms.other;
      if (form) return fill(form, vars);
    }
    return fill(count === 1 ? one : other, vars);
  }

  // Attributes of the static shell that people read or hear.
  const ATTRIBUTES = ["aria-label", "title", "placeholder", "alt", "data-description", "data-query-label"];
  const SKIP = new Set(["SCRIPT", "STYLE", "KBD", "svg", "CODE", "TEXTAREA"]);

  // Translate the text already in the page (index.html). Elements with translate="no" are left as they are.
  function apply(root) {
    if (lang === SOURCE || !root) return;
    const walk = (el) => {
      if (SKIP.has(el.tagName) || el.getAttribute?.("translate") === "no") return;
      for (const name of ATTRIBUTES) {
        const value = el.getAttribute?.(name);
        if (value && /\p{L}/u.test(value)) el.setAttribute(name, lookup(value.trim()));
      }
      for (const node of el.childNodes) {
        if (node.nodeType === 3) {
          const text = node.nodeValue, trimmed = text.trim();
          if (trimmed && /\p{L}/u.test(trimmed)) node.nodeValue = text.replace(trimmed, lookup(trimmed));
        } else if (node.nodeType === 1) walk(node);
      }
    };
    walk(root);
  }

  function use(next) {
    lang = next;
    if (globalThis.document) document.documentElement.lang = lang === PSEUDO ? SOURCE : lang;
  }

  return {
    get lang() { return lang; },
    SOURCE, PSEUDO,
    // Register a translation table: CapyI18n.add("fr", {"Pause history": "Suspendre l’historique", ...}).
    add(code, table) { tables[code] = {...tables[code], ...table}; use(pick()); },
    // Switch language for this browser profile ("" goes back to following the system).
    choose(code) {
      try { code ? localStorage.setItem("capyLang", code) : localStorage.removeItem("capyLang"); } catch { /* private mode */ }
      use(pick());
    },
    languages: () => [SOURCE, ...Object.keys(tables)],
    t: (text, vars) => fill(lookup(text), vars),
    plural, apply,
    init() { use(pick()); },
  };
})();
CapyI18n.init();
const T = CapyI18n.t;
const Tn = CapyI18n.plural;
// T() for text going into innerHTML or an attribute in a template: the translation is escaped like any other text.
const TH = (text, vars) => String(T(text, vars)).replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
