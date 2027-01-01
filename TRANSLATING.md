# Translating Capy Space

Capy Space's interface is in English today. This page explains how its text is set up so it can be translated,
how to add a language, and what is still to do.

## How UI text works

Capy's main interface is the web UI in `app/web/`, shared by the Mac and Windows apps. Its English text stays in the
code, wrapped in a call that looks up the translation (the approach gettext uses):

```js
status.textContent = T("Screen history paused.");                    // plain text
main.innerHTML = `<h1>${TH("Capy is locked")}</h1>`;                // TH(): escaped for HTML templates
note.textContent = T("Unlock with {method}", {method});              // placeholders in braces
count.textContent = Tn(n, "{count} tool", "{count} tools");          // plurals
```

The text in `app/web/index.html` (labels, buttons, `aria-label`, `title` and `placeholder` attributes) needs no
markup: `CapyI18n.apply()` translates it when the page loads. Add `translate="no"` to an element whose text must
stay as it is.

`tools/i18n_extract.py` collects all of it into **`app/web/locales/messages.json`**, the one file that lists every
message in the interface and the files it appears in. Run it after changing UI text:

```bash
python3 tools/i18n_extract.py            # updates messages.json and translations.js
python3 tools/i18n_extract.py --check    # what the tests run: fails if either file is out of date
python3 tools/i18n_extract.py --status   # how complete each translation is
python3 tools/i18n_extract.py --todo -v  # English text in the scripts that isn't wrapped in T() yet
```

When you write new UI text, wrap it in `T()` (or `TH()` in a template). Whole sentences translate better than
pieces glued together, so prefer `T("Couldn’t open {title}.", {title})` to `"Couldn’t open " + title + "."`.

## Adding a language

1. Create `app/web/locales/<code>.json`, named by language code (`fr.json`, `de.json`, `pt-BR.json`). It maps each
   English message from `messages.json` to its translation:

   ```json
   {
    "Pause history": "Suspendre l’historique",
    "Unlock with {method}": "Déverrouiller avec {method}",
    "{count} tool": {"one": "{count} outil", "other": "{count} outils"}
   }
   ```

   Keep every `{placeholder}`. A plural message (one with `"plural"` in `messages.json`) takes an object keyed by
   the language's [plural categories](https://www.unicode.org/cldr/charts/latest/supplemental/language_plural_rules.html)
   (`one`, `few`, `many`, `other`...). Leave out anything you haven't translated: it shows in English.
2. Run `python3 tools/i18n_extract.py`. It bundles the finished translations into `app/web/translations.js`, which
   the app loads.
3. Run the tests (`python -m unittest tests.test_i18n`). They check that every translation keeps its placeholders.

Capy picks the first language in the system's preferred languages that has a translation, and falls back to
English. It takes the closest match: `pt-PT` reads `pt-BR` when there's no `pt-PT`, and `zh-CN` reads `zh-Hans`, but
`zh-TW` never gets Simplified Chinese. On the Mac, also add the code to `CFBundleLocalizations` in
`macos/Resources/Info.plist`: the app's web view only tells the page about languages the app lists there. To try a language without changing your system, open Capy's window in a browser, run
`CapyI18n.choose("fr")` in the developer console and reload (`CapyI18n.choose("")` goes back to the system
language).

## Finding untranslated text

The pseudo-language `qps-ploc` shows every translatable string accented and in brackets, like
`[Páúsé hístórý······]`. Run `CapyI18n.choose("qps-ploc")` and reload: anything still in plain English isn't
wrapped in `T()` yet, and the padding shows where longer translations would overflow.

## What's done and what's next

Done:

- Translations of the shell, the Ask Capy home and chat, the Chats panel, search, Toolbox shortcuts and the newest
  wording on other pages (761 of 1,775 messages) into German (`de`), Spanish (`es`),
  French (`fr`), Japanese (`ja`), Brazilian Portuguese (`pt-BR`) and Simplified Chinese (`zh-Hans`). They were
  machine-assisted: a native speaker's review is welcome, especially of the snippet and file-renaming help text.
- The translation runtime (`app/web/i18n.js`), the message catalog and the bundling script, with tests
- All of the shell in `index.html`: navigation, header, command palette, tool list, viewer controls
- The shell scripts: `ui.js` (unlock sheet, workspace names, overlay controls), `toolsview.js` (Tools),
  `hub-voice.js`, `hub-web.js` and `shieldclient.js`
- Ask Capy: `hub.js`, `hub-conversation.js` and `hub-routing.js`, marked and translated

Still in English (`--todo` counts about 570 strings, some of which aren't UI text):

- Marked for translation but not translated yet: `settings.js`, `features.js`, `capyshield.js`, `meetings.js`,
  `app.js` and `app-status.js` (`--status` shows how many messages each language still lacks)
- Not marked yet, largest first: `capyfind.js`, `shieldimage.js`, `keepawake.js`. Each can be converted on its own.
- Messages the Python server sends to the UI (errors and statuses in `app/*.py`)
- The Mac app's own text in `macos/Sources` (menu bar, permission prompts, setup): Swift's String Catalogs
  (`Localizable.xcstrings` with `String(localized:)`) are the native route
- The Windows tray menu (`app/tray.py`) and the installer (`installer/CapySpace.iss`, which Inno Setup can
  translate with its own language files)
- Dates and times already follow the system's locale.
