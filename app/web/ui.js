"use strict";
// Capy Space shell: line icons, the sidebar, and which page is active. Loaded before app.js / hub.js / meetings.js.
CapyI18n.apply(document.body);  // the text in index.html, before anything reads or copies it
function applyTheme(t) {  // "auto" follows Windows light/dark via prefers-color-scheme (see index.html)
  t = ["auto", "dark", "light"].includes(t) ? t : "auto";
  document.documentElement.dataset.theme = t;
  localStorage.mrTheme = t;
}
applyTheme(localStorage.mrTheme || "auto");  // before first paint: no flash
// Density (Comfortable or Compact) and answer text size, from Settings › Appearance & shortcuts. Cached like the theme.
function applyReading({density, text_size} = {}) {
  const root = document.documentElement;
  if (density !== undefined) {
    density = density === "compact" ? "compact" : "comfortable";
    root.dataset.density = density;
    localStorage.mrDensity = density;
  }
  if (text_size !== undefined) {
    text_size = ["large", "larger"].includes(text_size) ? text_size : "standard";
    root.dataset.textSize = text_size;
    localStorage.mrTextSize = text_size;
  }
}
applyReading({density:localStorage.mrDensity || "comfortable", text_size:localStorage.mrTextSize || "standard"});
const ICON_PATHS = {
  tools: '<rect x="3.5" y="3.5" width="6.5" height="6.5" rx="1.6"/><rect x="3.5" y="14" width="6.5" height="6.5" rx="1.6"/><rect x="14" y="14" width="6.5" height="6.5" rx="1.6"/><path d="M17.25 3v7.5M13.5 6.75H21"/>',
  screenshot: '<path d="M4 8V6a2 2 0 0 1 2-2h2M16 4h2a2 2 0 0 1 2 2v2M20 16v2a2 2 0 0 1-2 2h-2M8 20H6a2 2 0 0 1-2-2v-2"/><circle cx="12" cy="12" r="3.2"/>',
  scrollshot: '<rect x="5" y="3" width="14" height="18" rx="2"/><path d="M9 8h6M9 11.5h6"/><path d="M12 14.5v4m-2-2 2 2 2-2"/>',
  windows: '<rect x="3" y="4.5" width="18" height="15" rx="2"/><path d="M12 4.5v15"/>',
  awake: '<path d="M5 9h11v5.5a5 5 0 0 1-5 5h-1a5 5 0 0 1-5-5z"/><path d="M16 11h1.5a2.5 2.5 0 0 1 0 5H16"/><path d="M8.5 3.5c-.6.8-.6 1.7 0 2.5M12 3.5c-.6.8-.6 1.7 0 2.5"/>',
  shieldoff: '<path d="M6.5 10.5v-3a4 4 0 0 1 7.7-1.6"/><rect x="4.5" y="10.5" width="15" height="10" rx="2.2"/><path d="M12 14.5v2.5"/>',
  plug: '<path d="M7 3v5m6-5v5M5 8h10v3a5 5 0 0 1-10 0zm5 8v2a3 3 0 0 0 3 3h3"/>',
  capyfind: '<path d="M12 6H9L7.4 4H3v14h6"/><circle cx="15.7" cy="12.3" r="4.2"/><path d="m18.7 15.5 3.2 3.5"/>',
  capyshield: '<path d="m12 3 8 3v5.5c0 4.7-3.6 7.9-8 10-4.4-2.1-8-5.3-8-10V6z"/><path d="m8.8 12 2.1 2.1 4.5-4.5"/>',
  filefix: '<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h4"/><path d="M14 3v5h5M19 8l-5-5"/><path d="m14.5 21 6-6m-6 0 2-2 4 4-2 2"/>',
  dropshelf: '<path d="M3 15h18l-2 5H5z"/><path d="M12 3v9m-3.5-3.5L12 12l3.5-3.5"/>',
  home: '<path d="M3.5 10.2 12 3.5l8.5 6.7V19a1.5 1.5 0 0 1-1.5 1.5h-4.2v-5.6H9.2v5.6H5A1.5 1.5 0 0 1 3.5 19z"/>',
  chat: '<path d="M12 3.2l1.7 4.4 4.4 1.7-4.4 1.7L12 15.4 10.3 11 5.9 9.3l4.4-1.7z"/><path d="M18.6 14.6l.8 2 2 .8-2 .8-.8 2-.8-2-2-.8 2-.8z"/><path d="M5.6 15.6l.6 1.5 1.5.6-1.5.6-.6 1.5-.6-1.5-1.5-.6 1.5-.6z"/>',
  timeline: '<path d="M3.5 12a8.5 8.5 0 1 0 2.6-6.1L3.5 8.4"/><path d="M3.5 3.8v4.6h4.6"/><path d="M12 7.5V12l3.2 2"/>',
  timespent: '<path d="M4 20.5h16"/><path d="M6.5 17v-5M10.5 17V7M14.5 17v-7M18.5 17v-3"/>',
  projects: '<path d="M3.5 8V6a1.5 1.5 0 0 1 1.5-1.5h4l1.8 2h8.2A1.5 1.5 0 0 1 20.5 8v1"/><rect x="3.5" y="9" width="17" height="10.5" rx="1.8"/><path d="M8 13.5h8"/>',
  recap: '<path d="M3 17.5h18"/><path d="M6.5 17.5a5.5 5.5 0 0 1 11 0"/><path d="M12 4v3M4.6 9.1l2 1.6M19.4 9.1l-2 1.6"/><path d="M8 21h8"/>',
  recall: '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m20.5 20.5-5.2-5.2"/><path d="M10.5 7.6l.8 2.1 2.1.8-2.1.8-.8 2.1-.8-2.1-2.1-.8 2.1-.8z"/>',
  askfiles: '<path d="M14 3H6.5A1.5 1.5 0 0 0 5 4.5v15A1.5 1.5 0 0 0 6.5 21h11a1.5 1.5 0 0 0 1.5-1.5V8z"/><path d="M14 3v5h5"/><path d="M9.6 12.2a2.4 2.4 0 1 1 3.2 2.3c-.5.2-.8.6-.8 1.1v.4"/><path d="M12 18.4h.01"/>',
  files: '<path d="M3 7V5.5A1.5 1.5 0 0 1 4.5 4H9l2 2.2h8.5A1.5 1.5 0 0 1 21 7.7V11"/><path d="M3 7v11.5A1.5 1.5 0 0 0 4.5 20H11"/><circle cx="16.5" cy="16" r="3.2"/><path d="m21 20.5-2.2-2.2"/>',
  meetings: '<rect x="9" y="2.8" width="6" height="11.4" rx="3"/><path d="M5.2 11a6.8 6.8 0 0 0 13.6 0"/><path d="M12 17.8v3.4"/><path d="M8.6 21.2h6.8"/>',
  create: '<rect x="3" y="3.5" width="18" height="17" rx="2.5"/><circle cx="9" cy="9.2" r="1.9"/><path d="m21 15.5-4.6-4.6L6.5 20.5"/>',
  edit: '<path d="M4 20 14.6 9.4"/><path d="m15.8 3.5.7 1.9 1.9.7-1.9.7-.7 1.9-.7-1.9-1.9-.7 1.9-.7z"/><path d="m19.5 10.5.5 1.3 1.3.5-1.3.5-.5 1.3-.5-1.3-1.3-.5 1.3-.5z"/><path d="m8.2 3.8.4 1 1 .4-1 .4-.4 1-.4-1-1-.4 1-.4z"/>',
  chats: '<rect x="3" y="4" width="18" height="16" rx="2.5"/><path d="M9.5 4v16"/><path d="M5.5 8.5h1.5M5.5 11.5h1.5"/>',
  pin: '<path d="M9 3.5h6l-1 5 3 3.5H7l3-3.5z"/><path d="M12 15.5V21"/>',
  rename: '<path d="M4 20h4L19 9a2.1 2.1 0 0 0-3-3L5 17z"/><path d="m14.5 7.5 3 3"/>',
  sidepanel: '<rect x="3" y="4" width="18" height="16" rx="2.5"/><path d="M14.5 4v16"/><path d="M17 8.5h1.5M17 11.5h1.5"/>',
  upscale: '<path d="M14.5 3.5h6v6"/><path d="M9.5 20.5h-6v-6"/><path d="m20.5 3.5-7 7"/><path d="m3.5 20.5 7-7"/>',
  clicktodo: '<path d="m4.5 4.5 6.4 15.4 2.3-6.7 6.7-2.3z"/><path d="m13.6 13.6 5 5"/>',
  captions: '<rect x="2.8" y="5" width="18.4" height="14" rx="2.5"/><path d="M10.4 10.2a2 2 0 1 0 0 3.6"/><path d="M16.6 10.2a2 2 0 1 0 0 3.6"/>',
  settings: '<path d="M4 6.5h9.5M17.5 6.5H20M4 12h3M11 12h9M4 17.5h11.5M19.5 17.5H20"/><circle cx="15.5" cy="6.5" r="2"/><circle cx="9" cy="12" r="2"/><circle cx="17.5" cy="17.5" r="2"/>',
  camera: '<path d="M3 8.5A2 2 0 0 1 5 6.5h2.2l1.6-2h6.4l1.6 2H19a2 2 0 0 1 2 2V18a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/><circle cx="12" cy="13" r="3.6"/>',
  prefs: '<circle cx="12" cy="12" r="3"/><path d="M19.4 14.6a1.6 1.6 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.6 1.6 0 0 0-2.7 1.1v.2a2 2 0 1 1-4 0v-.1a1.6 1.6 0 0 0-2.7-1.2l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.6 1.6 0 0 0-1.1-2.7h-.2a2 2 0 1 1 0-4h.1a1.6 1.6 0 0 0 1.2-2.7l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.6 1.6 0 0 0 2.7-1.1v-.2a2 2 0 1 1 4 0v.1a1.6 1.6 0 0 0 2.7 1.2l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.6 1.6 0 0 0 1.1 2.7h.2a2 2 0 1 1 0 4h-.1a1.6 1.6 0 0 0-1.5.9z"/>',
  pause: '<rect x="6.5" y="5" width="3.8" height="14" rx="1.2"/><rect x="13.7" y="5" width="3.8" height="14" rx="1.2"/>',
  play: '<path d="M7.5 4.8v14.4a.8.8 0 0 0 1.2.7l11.4-7.2a.8.8 0 0 0 0-1.4L8.7 4.1a.8.8 0 0 0-1.2.7z"/>',
  trash: '<path d="M4 7h16"/><path d="M9.5 7V4.5h5V7"/><path d="m6 7 1 12.5A1.5 1.5 0 0 0 8.5 21h7a1.5 1.5 0 0 0 1.5-1.5L18 7"/><path d="M10 11v6M14 11v6"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="m20.5 20.5-4.5-4.5"/>',
  attach: '<path d="m20.2 11.6-8.1 8.1a5 5 0 0 1-7.1-7.1l8.5-8.5a3.3 3.3 0 0 1 4.7 4.7l-8.5 8.5a1.7 1.7 0 0 1-2.4-2.4l7.8-7.8"/>',
  screen: '<rect x="2.8" y="4" width="18.4" height="12.5" rx="2"/><path d="M8.5 20.5h7M12 16.5v4"/>',
  speaker: '<path d="M4 9.5h3.5L12 5.5v13l-4.5-4H4z"/><path d="M15.5 9a4.2 4.2 0 0 1 0 6"/><path d="M18.3 6.5a8 8 0 0 1 0 11"/>',
  speakeroff: '<path d="M4 9.5h3.5L12 5.5v13l-4.5-4H4z"/><path d="m16 9.5 5 5M21 9.5l-5 5"/>',
  mic: '<rect x="9" y="2.8" width="6" height="11.4" rx="3"/><path d="M5.2 11a6.8 6.8 0 0 0 13.6 0"/><path d="M12 17.8v3.4"/>',
  stop: '<rect x="6" y="6" width="12" height="12" rx="2.5"/>',
  send: '<path d="M4.5 12h13"/><path d="m12 5.5 6.5 6.5-6.5 6.5"/>',
  lock: '<rect x="4.5" y="10.5" width="15" height="10" rx="2.2"/><path d="M8 10.5V7.5a4 4 0 0 1 8 0v3"/><path d="M12 14.5v2.5"/>',
  agent: '<path d="M4 4.5 9.6 19l2.1-5.9 5.9-2.1z"/><path d="M17.5 3.5l.7 1.8 1.8.7-1.8.7-.7 1.8-.7-1.8-1.8-.7 1.8-.7z"/><path d="M19.5 14.5l.5 1.3 1.3.5-1.3.5-.5 1.3-.5-1.3-1.3-.5 1.3-.5z"/>',
  brain: '<path d="M9 4.5a3 3 0 0 0-3 3 3 3 0 0 0-2 5.2A3.2 3.2 0 0 0 7 17.5a2.8 2.8 0 0 0 5 1.5V6a2.5 2.5 0 0 0-3-1.5z"/><path d="M15 4.5a3 3 0 0 1 3 3 3 3 0 0 1 2 5.2 3.2 3.2 0 0 1-3 4.8 2.8 2.8 0 0 1-5 1.5"/><path d="M8.5 11h1.5M14 11h1.5M12 9v4"/>',
  talk: '<path d="M4 6.5A2.5 2.5 0 0 1 6.5 4h11A2.5 2.5 0 0 1 20 6.5v7a2.5 2.5 0 0 1-2.5 2.5H11l-4.5 4v-4h0A2.5 2.5 0 0 1 4 13.5z"/><path d="M8.5 9v2M11 7.5v5M13.5 8.5v3M16 9.5v1"/>',
  snippets: '<path d="M4 7h9M4 12h6M4 17h9"/><path d="m15 10 5 2-5 2"/><path d="M17.5 5.5 16 18.5"/>',
  clipboard: '<rect x="5" y="4.5" width="14" height="16.5" rx="2"/><path d="M9 4.5V3.8A1.3 1.3 0 0 1 10.3 2.5h3.4A1.3 1.3 0 0 1 15 3.8v.7"/><path d="M8.5 10h7M8.5 13.5h7M8.5 17h4"/>',
  rewind: '<path d="M11 7.5 5 12l6 4.5z"/><path d="M19 7.5 13 12l6 4.5z"/><path d="M3 20.5h18"/>',
  globe: '<circle cx="12" cy="12" r="8.8"/><path d="M3.2 12h17.6"/><path d="M12 3.2c2.4 2.5 3.6 5.4 3.6 8.8s-1.2 6.3-3.6 8.8c-2.4-2.5-3.6-5.4-3.6-8.8s1.2-6.3 3.6-8.8z"/>',
  whatsnew: '<path d="M12 3v3M12 18v3M3 12h3M18 12h3M5.6 5.6l2.1 2.1M16.3 16.3l2.1 2.1M5.6 18.4l2.1-2.1M16.3 7.7l2.1-2.1"/><circle cx="12" cy="12" r="2.5"/>',
  // Ask Capy's chat controls
  compose: '<path d="M12 20.5h8.5"/><path d="M15.8 4.2a2.1 2.1 0 0 1 3 3L8 18l-4 1 1-4z"/>',
  more: '<circle cx="5.5" cy="12" r="1.1" fill="currentColor"/><circle cx="12" cy="12" r="1.1" fill="currentColor"/><circle cx="18.5" cy="12" r="1.1" fill="currentColor"/>',
  archive: '<rect x="3.5" y="4" width="17" height="4.5" rx="1.2"/><path d="M5 8.5v9.5a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8.5"/><path d="M10 12.5h4"/>',
  incognito: '<path d="M3.5 12s3-6 8.5-6c1.8 0 3.3.6 4.6 1.5M20.5 12s-3 6-8.5 6c-1.8 0-3.3-.6-4.6-1.5"/><path d="M9.6 14.4a3.4 3.4 0 0 1 4.8-4.8"/><path d="m4 20 16-16"/>',
  details: '<circle cx="12" cy="12" r="8.5"/><path d="M12 11v5.5M12 7.6v.1"/>',
  spark: '<path d="M12 3.5c.6 3.9 2.6 5.9 6.5 6.5-3.9.6-5.9 2.6-6.5 6.5-.6-3.9-2.6-5.9-6.5-6.5 3.9-.6 5.9-2.6 6.5-6.5z"/><path d="M18.5 15.5c.2 1.4.9 2.1 2.3 2.3-1.4.2-2.1.9-2.3 2.3-.2-1.4-.9-2.1-2.3-2.3 1.4-.2 2.1-.9 2.3-2.3z"/>',
  chevron: '<path d="m7 10 5 5 5-5"/>',
  copy: '<rect x="8.5" y="8.5" width="11.5" height="11.5" rx="2.2"/><path d="M15.5 8.5V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v7.5a2 2 0 0 0 2 2h2.5"/>',
  popout: '<rect x="3.5" y="6" width="14.5" height="14.5" rx="2.2"/><path d="M13.5 3.5h7v7M20.5 3.5l-8 8"/>',
  alerts: '<path d="M6 9a6 6 0 0 1 12 0c0 6.5 2.5 8.5 2.5 8.5h-17S6 15.5 6 9z"/><path d="M10.2 20.5a2 2 0 0 0 3.6 0"/>',
  bell: '<path d="M6 9a6 6 0 0 1 12 0c0 6.5 2.5 8.5 2.5 8.5h-17S6 15.5 6 9z"/><path d="M10.2 20.5a2 2 0 0 0 3.6 0"/>',
  note: '<path d="M14.5 3.5H6a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/><path d="M14.5 3.5V9H20M8 13h8M8 16.5h5"/>',
};
// Capy artwork generated by app/make_icons.py.
const capyArt = {
  midnight: "#0A0B12",
  full: `<g class="cbody">
  <g class="ears">
    <path fill="#D59A72" stroke="#422E32" stroke-width="3.6" stroke-linejoin="round" stroke-linecap="round" d="M77 41C77 34 80 27 86 26C91 24 94 28 92 34C91 38 89 41 86 44Z"/>
    <path fill="#895744" d="M82 37C82 33 85 29 88 30C90 31 88 36 86 38L84 37L82 38Z"/>
    <path fill="#F4CC99" stroke="#422E32" stroke-width="3.6" stroke-linejoin="round" stroke-linecap="round" d="M25 49C20 44 18 36 21 31C24 27 30 28 35 32C39 35 40 39 40 44L33 50Z"/>
    <path fill="#895744" d="M28 43C25 41 23 36 25 34C28 32 32 35 35 40L31 41L29 44Z"/>
  </g>
  <path fill="#F4CC99" d="M12 84C12 67 18 51 32 41C41 34 53 32 64 32C80 31 92 40 99 52C102 57 107 60 111 62C116 65 120 69 120 74L120 85C120 90 117 94 113 97C107 107 84 114 59 114C36 114 12 106 12 84Z"/>
  <path fill="#FFE4B9" d="M13 76C16 61 24 48 38 39C46 34 56 32 65 32C72 32 76 33 80 35C67 35 55 39 47 45L34 52C25 58 18 69 13 76Z"/>
  <path fill="#D59A72" d="M12 82C18 94 32 99 45 99C57 99 67 95 76 89L87 79C96 69 98 57 91 45L88 40C93 44 96 48 99 52C102 57 107 60 111 62C116 65 120 69 120 74L120 85C120 90 117 94 113 97C107 107 84 114 59 114C36 114 12 106 12 82Z"/>
  <path fill="#E7B081" d="M52 87C53 79 60 75 73 72C87 69 99 63 106 61C113 62 120 69 120 74L120 85C120 90 116 94 111 96L106 98C100 99 96 98 92 96C86 102 80 104 72 104C58 104 50 98 52 87Z"/>
  <path fill="#C58B69" d="M52 90C59 93 67 93 75 90L90 82L103 80L114 76L120 72L120 85C120 90 116 94 111 96L106 98C100 99 96 98 92 96C86 102 80 104 72 104C60 104 51 98 52 90Z"/>
  <path fill="#895744" d="M52 89C51 83 56 77 63 75L59 78C55 81 54 85 52 89Z"/>
  <path fill="none" stroke="#422E32" stroke-width="3.6" stroke-linejoin="round" stroke-linecap="round" d="M12 84C12 67 18 51 32 41C41 34 53 32 64 32C80 31 92 40 99 52C102 57 107 60 111 62C116 65 120 69 120 74L120 85C120 90 117 94 113 97C107 107 84 114 59 114C36 114 12 106 12 84"/>
  <g class="eyes">
    <path fill="#422E32" d="M35.6 66C35.1 61 38.3 56.8 42.7 56.8C46.9 56.8 50.3 60 50.5 64.4C50.8 69.8 47.8 73.2 43.7 73.2C39.8 73.2 36.1 70.3 35.6 66Z"/>
    <path fill="#FFF3DB" d="M42.8 62.3C42.8 63.35 41.95 64.2 40.9 64.2C39.85 64.2 39 63.35 39 62.3C39 61.25 39.85 60.4 40.9 60.4C41.95 60.4 42.8 61.25 42.8 62.3Z"/>
  </g>
  <g class="eyes">
    <path fill="#422E32" d="M78 56.5C77.8 52.1 80.2 48.8 83.7 48.8C87.1 48.8 89.9 51.7 90 55.9C90.1 60.1 87.8 63 84.5 63.1C81.2 63.2 78.2 60.5 78 56.5Z"/>
    <path fill="#FFF3DB" d="M83.9 53.6C83.9 54.48 83.18 55.2 82.3 55.2C81.42 55.2 80.7 54.48 80.7 53.6C80.7 52.72 81.42 52 82.3 52C83.18 52 83.9 52.72 83.9 53.6Z"/>
  </g>
  <path fill="#422E32" d="M75 80C77 77 82 78 86 81L87 84C85 86 81 85 78 83L75 82Z"/>
  <path fill="#422E32" d="M102 76C102 73 107 69 112 69L112 72C111 74 107 77 104 77Z"/>
  <path fill="none" stroke="#422E32" stroke-width="2.15" stroke-linejoin="round" stroke-linecap="round" d="M79 96C83 99 89 96 92 92C95 95 101 93 105 90"/>
  <path fill="none" stroke="#422E32" stroke-width="2.15" stroke-linejoin="round" stroke-linecap="round" d="M92 92L92 89"/>
  <g class="orange">
    <path fill="none" stroke="#422E32" stroke-width="4.25" stroke-linejoin="round" stroke-linecap="round" d="M38.76 30.47C38.38 29.3 40.17 27.47 43.76 25.39C47.34 23.31 52.41 21.15 57.86 19.38C63.31 17.61 68.69 16.38 72.81 15.95C76.93 15.53 79.46 15.95 79.84 17.13C80.22 18.3 78.43 20.13 74.84 22.21C71.26 24.29 66.19 26.45 60.74 28.22C55.29 29.99 49.91 31.22 45.79 31.65C41.67 32.07 39.14 31.65 38.76 30.47"/>
    <path fill="none" stroke="#C5B7EF" stroke-width="2.25" stroke-linejoin="round" stroke-linecap="round" d="M38.76 30.47C38.38 29.3 40.17 27.47 43.76 25.39C47.34 23.31 52.41 21.15 57.86 19.38C63.31 17.61 68.69 16.38 72.81 15.95C76.93 15.53 79.46 15.95 79.84 17.13C80.22 18.3 78.43 20.13 74.84 22.21C71.26 24.29 66.19 26.45 60.74 28.22C55.29 29.99 49.91 31.22 45.79 31.65C41.67 32.07 39.14 31.65 38.76 30.47"/>
    <path fill="#FF8843" d="M46 23C46 17 50 13 56 14L60 15C65 13 70 16 71 22C72 29 68 34 60 34C52 35 46 31 46 23Z"/>
    <path fill="#DC683D" d="M48 29C53 31 62 28 66 24C68 22 69 19 69 18C74 24 70 34 60 34C54 35 50 33 48 29Z"/>
    <path fill="none" stroke="#422E32" stroke-width="2.4" stroke-linejoin="round" stroke-linecap="round" d="M46 23C46 17 50 13 56 14L60 15C65 13 70 16 71 22C72 29 68 34 60 34C52 35 46 31 46 23"/>
    <path fill="none" stroke="#422E32" stroke-width="4.25" stroke-linejoin="round" stroke-linecap="round" d="M74.84 22.21C71.26 24.29 66.19 26.45 60.74 28.22C55.29 29.99 49.91 31.22 45.79 31.65"/>
    <path fill="none" stroke="#C5B7EF" stroke-width="2.25" stroke-linejoin="round" stroke-linecap="round" d="M79.84 17.13C80.22 18.3 78.43 20.13 74.84 22.21C71.26 24.29 66.19 26.45 60.74 28.22C55.29 29.99 49.91 31.22 45.79 31.65C41.67 32.07 39.14 31.65 38.76 30.47"/>
  </g>
</g>`,
  compact: `<g class="cbody">
  <g class="ears">
    <path fill="#D59A72" stroke="#422E32" stroke-width="4.6" stroke-linejoin="round" stroke-linecap="round" d="M77 41C77 34 80 27 86 26C91 24 94 28 92 34C91 38 89 41 86 44Z"/>
    <path fill="#895744" d="M82 37C82 33 85 29 88 30C90 31 88 36 86 38L84 37L82 38Z"/>
    <path fill="#F4CC99" stroke="#422E32" stroke-width="4.6" stroke-linejoin="round" stroke-linecap="round" d="M25 49C20 44 18 36 21 31C24 27 30 28 35 32C39 35 40 39 40 44L33 50Z"/>
    <path fill="#895744" d="M28 43C25 41 23 36 25 34C28 32 32 35 35 40L31 41L29 44Z"/>
  </g>
  <path fill="#F4CC99" d="M12 84C12 67 18 51 32 41C41 34 53 32 64 32C80 31 92 40 99 52C102 57 107 60 111 62C116 65 120 69 120 74L120 85C120 90 117 94 113 97C107 107 84 114 59 114C36 114 12 106 12 84Z"/>
  <path fill="#D59A72" d="M12 82C18 94 32 99 45 99C57 99 67 95 76 89L87 79C96 69 98 57 91 45L88 40C93 44 96 48 99 52C102 57 107 60 111 62C116 65 120 69 120 74L120 85C120 90 117 94 113 97C107 107 84 114 59 114C36 114 12 106 12 82Z"/>
  <path fill="#E7B081" d="M52 87C53 79 60 75 73 72C87 69 99 63 106 61C113 62 120 69 120 74L120 85C120 90 116 94 111 96L106 98C100 99 96 98 92 96C86 102 80 104 72 104C58 104 50 98 52 87Z"/>
  <path fill="#C58B69" d="M52 90C59 93 67 93 75 90L90 82L103 80L114 76L120 72L120 85C120 90 116 94 111 96L106 98C100 99 96 98 92 96C86 102 80 104 72 104C60 104 51 98 52 90Z"/>
  <path fill="none" stroke="#422E32" stroke-width="4.6" stroke-linejoin="round" stroke-linecap="round" d="M12 84C12 67 18 51 32 41C41 34 53 32 64 32C80 31 92 40 99 52C102 57 107 60 111 62C116 65 120 69 120 74L120 85C120 90 117 94 113 97C107 107 84 114 59 114C36 114 12 106 12 84"/>
  <g class="eyes">
    <path fill="#422E32" d="M51.5 67C51.5 71.64 47.69 75.4 43 75.4C38.31 75.4 34.5 71.64 34.5 67C34.5 62.36 38.31 58.6 43 58.6C47.69 58.6 51.5 62.36 51.5 67Z"/>
  </g>
  <g class="eyes">
    <path fill="#422E32" d="M91.3 59C91.3 63.09 88.03 66.4 84 66.4C79.97 66.4 76.7 63.09 76.7 59C76.7 54.91 79.97 51.6 84 51.6C88.03 51.6 91.3 54.91 91.3 59Z"/>
  </g>
  <path fill="#422E32" d="M75 80C77 77 82 78 86 81L87 84C85 86 81 85 78 83L75 82Z"/>
  <path fill="#422E32" d="M102 76C102 73 107 69 112 69L112 72C111 74 107 77 104 77Z"/>
  <path fill="none" stroke="#422E32" stroke-width="3.6" stroke-linejoin="round" stroke-linecap="round" d="M79 96C83 99 89 96 92 92C95 95 101 93 105 90"/>
  <g class="orange">
    <path fill="none" stroke="#422E32" stroke-width="6" stroke-linejoin="round" stroke-linecap="round" d="M38.76 30.47C38.38 29.3 40.17 27.47 43.76 25.39C47.34 23.31 52.41 21.15 57.86 19.38C63.31 17.61 68.69 16.38 72.81 15.95C76.93 15.53 79.46 15.95 79.84 17.13C80.22 18.3 78.43 20.13 74.84 22.21C71.26 24.29 66.19 26.45 60.74 28.22C55.29 29.99 49.91 31.22 45.79 31.65C41.67 32.07 39.14 31.65 38.76 30.47"/>
    <path fill="none" stroke="#C5B7EF" stroke-width="4" stroke-linejoin="round" stroke-linecap="round" d="M38.76 30.47C38.38 29.3 40.17 27.47 43.76 25.39C47.34 23.31 52.41 21.15 57.86 19.38C63.31 17.61 68.69 16.38 72.81 15.95C76.93 15.53 79.46 15.95 79.84 17.13C80.22 18.3 78.43 20.13 74.84 22.21C71.26 24.29 66.19 26.45 60.74 28.22C55.29 29.99 49.91 31.22 45.79 31.65C41.67 32.07 39.14 31.65 38.76 30.47"/>
    <path fill="#FF8843" d="M46 23C46 17 50 13 56 14L60 15C65 13 70 16 71 22C72 29 68 34 60 34C52 35 46 31 46 23Z"/>
    <path fill="none" stroke="#422E32" stroke-width="2.4" stroke-linejoin="round" stroke-linecap="round" d="M46 23C46 17 50 13 56 14L60 15C65 13 70 16 71 22C72 29 68 34 60 34C52 35 46 31 46 23"/>
    <path fill="none" stroke="#422E32" stroke-width="6" stroke-linejoin="round" stroke-linecap="round" d="M74.84 22.21C71.26 24.29 66.19 26.45 60.74 28.22C55.29 29.99 49.91 31.22 45.79 31.65"/>
    <path fill="none" stroke="#C5B7EF" stroke-width="4" stroke-linejoin="round" stroke-linecap="round" d="M79.84 17.13C80.22 18.3 78.43 20.13 74.84 22.21C71.26 24.29 66.19 26.45 60.74 28.22C55.29 29.99 49.91 31.22 45.79 31.65C41.67 32.07 39.14 31.65 38.76 30.47"/>
  </g>
</g>`,
};
// End generated Capy artwork.

function capy(size = 40, state = "idle", orb = true) {
  const compact = size <= 32;
  const inset = compact ? 1 : 3;
  const edge = 128 - 2 * inset;
  return `<span class="capy ${state}" style="width:${size}px;height:${size}px" aria-hidden="true"><svg viewBox="0 0 128 128" focusable="false">
    ${orb ? `<rect x="${inset}" y="${inset}" width="${edge}" height="${edge}" rx="27" fill="${capyArt.midnight}"/>` : ""}
    ${compact ? capyArt.compact : capyArt.full}</svg></span>`;
}
const thinking = (label = T("Preparing a reply…")) => `<span class="capythink">${capy(24, "thinking")}<span>${label}</span><i></i><i></i><i></i></span>`;

// ---------------------------------------------------------------- Capy's mood
// The Capy beside the brand name shows what Capy is doing: thinking while a reply is written, listening while the
// microphone is open, asleep while screen history is paused and offline while the service doesn't answer. One mood
// at a time, most important first. Reduce Motion keeps each mood as a still pose with its badge.
const capyMoodState = {offline:false, listening:false, thinking:false, asleep:false};
const CAPY_MOOD_ORDER = ["offline", "listening", "thinking", "asleep"];
const CAPY_MOOD_BADGES = {
  thinking: '<svg viewBox="0 0 16 16" aria-hidden="true"><circle cx="4" cy="8" r="1.5"/><circle cx="8" cy="8" r="1.5"/><circle cx="12" cy="8" r="1.5"/></svg>',
  listening: '<svg viewBox="0 0 16 16" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M4 6.5v3M8 4.5v7M12 6.5v3"/></svg>',
  asleep: '<svg viewBox="0 0 16 16" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M5 5h6L5 11h6"/></svg>',
  offline: '<svg viewBox="0 0 16 16" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M4.5 4.5l7 7M11.5 4.5l-7 7"/></svg>',
};
function capyMoodLabel(mood) {
  return {thinking:T("Capy is thinking"), listening:T("Capy is listening"),
    asleep:T("Capy is asleep while screen history is paused"), offline:T("Capy is offline")}[mood] || "";
}
function currentCapyMood() { return CAPY_MOOD_ORDER.find(mood => capyMoodState[mood]) || "idle"; }
function renderCapyMood() {
  const mood = currentCapyMood();
  if (document.body.dataset.capyMood === mood) return;
  document.body.dataset.capyMood = mood;
  for (const holder of document.querySelectorAll(".brand-mood")) {
    holder.dataset.mood = mood;
    holder.querySelector(".capy").className = "capy " + (mood === "idle" ? "still" : mood);
    holder.querySelector(".mood-badge").innerHTML = CAPY_MOOD_BADGES[mood] || "";
  }
  const home = document.querySelector(".brand-home"), label = capyMoodLabel(mood);
  if (home) {
    home.setAttribute("aria-label", label ? T("Capy Space home. {mood}", {mood:label}) : T("Capy Space home"));
    home.title = label;
  }
}
// setCapyMood("thinking", true): each source says only whether its own mood applies.
function setCapyMood(mood, on) {
  if (!(mood in capyMoodState) || capyMoodState[mood] === !!on) return;
  capyMoodState[mood] = !!on;
  renderCapyMood();
}
(() => {
  const image = document.querySelector(".brand-home img");
  if (typeof image?.replaceWith !== "function") return;  // no brand image (headless fixtures with a stand-in DOM)
  const holder = document.createElement("span");
  holder.className = "brand-mood";
  holder.dataset.mood = "idle";
  holder.innerHTML = capy(28, "still") + '<i class="mood-badge" aria-hidden="true"></i>';
  image.replaceWith(holder);
  renderCapyMood();
})();

// Opens Settings on one group and puts focus on one field there (opening the disclosure that holds it).
async function openPrefsField(section, field) {
  await showPrefs();
  const prefs = main.querySelector("#preferences");
  if (!prefs?.isConnected) return;
  prefs.querySelector(`[data-section="${section}"]`)?.click();
  const target = prefs.querySelector("#" + field);
  const disclosure = target?.closest("details");
  if (disclosure) disclosure.open = true;
  target?.scrollIntoView({block:"center"});
  target?.focus({preventScroll:true});
}

// ---------------------------------------------------------------- friendly empty states
// An empty page gets a small Capy with the page's own prop, one line on what will appear, and one "try this" button.
// emptyState({scene:"clipboard", title, text, action, run}) returns an element; `run` handles the button.
function emptyState({scene, title, text, action = "", run = null}) {
  const box = document.createElement("div");
  box.className = "empty-state";
  box.dataset.scene = scene;
  box.innerHTML = `<span class="empty-art" aria-hidden="true">${capy(76, "still", false)}<span class="empty-prop">${icon(scene)}</span></span>
    <h2 class="empty-title"></h2><p class="empty-text"></p>`;
  box.querySelector(".empty-title").textContent = title;
  box.querySelector(".empty-text").textContent = text;
  if (action && run) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "btn empty-try";
    button.innerHTML = icon("spark") + "<span></span>";
    button.lastElementChild.textContent = action;
    button.addEventListener("click", run);
    box.append(button);
  }
  return box;
}

const icon = (k, cls = "") => `<svg class="ico ${cls}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICON_PATHS[k] || ""}</svg>`;
// gradient chip colours for the home tiles
const TILE_COLORS = {
  capyfind: ["#795431","#ab6845"], capyshield: ["#665399","#3b6789"],
  filefix: ["#b45d2a","#8a3f6b"], dropshelf: ["#2f6f9f","#3b8f6a"],
  chat: ["#6366f1", "#8b5cf6"], timeline: ["#0ea5e9", "#6366f1"], recall: ["#8b5cf6", "#d946ef"],
  askfiles: ["#10b981", "#0ea5e9"], files: ["#14b8a6", "#22c55e"], meetings: ["#f43f5e", "#f97316"],
  create: ["#ec4899", "#8b5cf6"], edit: ["#a855f7", "#6366f1"], upscale: ["#06b6d4", "#3b82f6"],
  clicktodo: ["#f59e0b", "#ef4444"], captions: ["#64748b", "#0ea5e9"], settings: ["#64748b", "#6366f1"],
  camera: ["#0ea5e9", "#14b8a6"], prefs: ["#475569", "#64748b"], rewind: ["#f97316", "#ec4899"], clipboard: ["#22c55e", "#0ea5e9"], snippets: ["#8b5cf6", "#0ea5e9"],
};

// ---------------------------------------------------------------- device lock
// Any request the server refuses with 423 (locked) shows the unlock sheet, then is retried once.
const _fetch = window.fetch.bind(window);
let _unlocking = null;
let capyUnlockMethod = /Macintosh/.test(globalThis.navigator?.userAgent || "") ? "Touch ID" : "Windows Hello";
// The snapshot viewer also handles arrows and Escape on document. When another
// modal is above it, leave those keys to the active dialog and its native controls.
function keepDialogKeys(event) {
  if (["ArrowLeft","ArrowRight","Escape"].includes(event.key)) event.stopPropagation();
}
function showShellDialog(dialog) {
  dialog.addEventListener("keydown", keepDialogKeys);
  dialog.showModal();
}
function requireUnlock() {
  window.hideClipboard?.();
  if (_unlocking) return _unlocking;
  const mac = capyUnlockMethod === "Touch ID";
  const method = mac ? T("Touch ID or Mac password") : capyUnlockMethod;
  _unlocking = new Promise((resolve, reject) => {
    const ov = document.createElement("dialog");
    ov.className = "lockov";
    ov.setAttribute("aria-labelledby", "unlockTitle");
    ov.innerHTML = `<div class="lockcard"><div class="lockic">${icon("lock")}</div><h2 id="unlockTitle">${TH("Capy Space is locked")}</h2>
      <p>${TH("Unlock to view your saved history, meeting notes and file answers.")}</p>
      <button class="btn go" id="unlk">${TH("Unlock with {method}", {method})}</button>
      <button class="btn" id="unlkx" autofocus>${TH("Not now")}</button><div class="muted" id="unlkmsg" role="status"></div></div>`;
    document.body.appendChild(ov);
    showShellDialog(ov);
    const done = ok => {
      if (!ov.open) return;
      ov.close();
      ov.remove();
      _unlocking = null;
      if (ok) resolve(); else reject(new Error(T("Capy Space is locked")));
    };
    ov.addEventListener("cancel", event => { event.preventDefault(); done(false); });
    const go = async () => {
      const b = ov.querySelector("#unlk"), m = ov.querySelector("#unlkmsg");
      b.disabled = true;
      m.textContent = mac ? T("Use Touch ID or enter your password in the macOS prompt…")
        : T("Look at the camera, touch the fingerprint reader or enter your PIN…");
      try {
        const r = await (await _fetch("/api/unlock", { method: "POST", headers: { "X-MyRecall": "1" } })).json();
        if (!ov.open) return;
        if (r.unlocked) { if (window.refreshStatus) refreshStatus(); return done(true); }
        m.textContent = r.result === "Canceled" ? T("Cancelled.") : T("Not unlocked ({reason}).", {reason: r.result || T("unknown")});
      } catch (e) { m.textContent = T("Couldn’t open the system unlock prompt: {error}", {error: e.message}); }
      b.disabled = false;
    };
    ov.querySelector("#unlk").addEventListener("click", go);
    ov.querySelector("#unlkx").addEventListener("click", () => done(false));
    go();  // ask straight away, like Recall does
  });
  return _unlocking;
}
window.fetch = async (url, opts) => {
  let r = await _fetch(url, opts);
  if (r.status === 423 && !String(url).includes("/api/unlock")) {
    await requireUnlock();
    r = await _fetch(url, opts);
  }
  return r;
};

let navRevision = 0;
// One table of destination names. Page titles, the sidebar, the command palette and tool list, the answer modes and
// the home shortcuts all read it, so a page has the same name everywhere (DESIGN.md: matching names).
const workspaceNames = {
  home:T("Ask Capy"), timeline:T("Screen history"), files:T("Files"), clipboard:T("Clipboard"), snippets:T("Snippets"), tools:T("All tools"),
  prefs:T("Settings"), capyshield:T("Capy Shield"),
  meetings:T("Meeting notes"), agent:T("Do it for me"), captions:T("Live captions"), talk:T("Voice conversation"),
  filefix:T("Quick file fixes"),
  recall:T("Ask about history"), settings:T("Device settings"), whatsnew:T("What's new"),
  projects:T("Projects"), recap:T("Day in review"), alerts:T("Alerts"),
  keepawake:T("Keep awake"), recentlydeleted:T("Recently deleted"),
};
const otherDestinationNames = {context:T("Ask about a window"), clicktodo:T("Click to Do"), report:T("Report a problem")};
// "Settings" alone is Capy's own; the computer's settings are named after the platform.
function deviceSettingsName() {
  const platform = window.capyRuntimePlatform || window.chrome?.webview?.platform ||
    (/Mac/.test(navigator.platform) ? "macos" : /Win/.test(navigator.platform) ? "windows" : "");
  return platform === "macos" ? T("Mac settings") : platform === "windows" ? T("Windows settings") : T("Device settings");
}
function capyDestinationName(id) {
  if (id === "settings") return deviceSettingsName();
  return workspaceNames[id] || otherDestinationNames[id] || "";
}
// The tool list and the palette's pages take their labels from the table ("Tools" in the sidebar is a section name).
function applyDestinationNames() {
  for (const button of document.querySelectorAll("#toolGroups [data-nav], #workspaceDestinations [data-launch]")) {
    const id = button.dataset.nav || button.dataset.launch, name = capyDestinationName(id);
    if (!name || id === "tools") continue;
    const label = button.querySelector(".lbl, .command-name") || button;
    if (label === button) {
      // Keep the icon the shell adds in front of the text.
      const text = [...button.childNodes].find(node => node.nodeType === Node.TEXT_NODE && node.textContent.trim());
      if (text) text.textContent = name; else button.append(name);
    } else label.textContent = name;
    if (button.title) button.title = name;
  }
}
applyDestinationNames();
const workspaceBack = document.getElementById("workspaceBack");
const workspaceForward = document.getElementById("workspaceForward");
function isNativeMacApp() {
  return window.chrome?.webview?.platform === "macos";
}
const commandOnMac = isNativeMacApp() || /Mac/.test(navigator.platform);
const historySearchPlaceholder = commandOnMac ? T("Search your screen history… (⌘F)") : T("Search your screen history… (Ctrl+F)");
document.getElementById("q").placeholder = historySearchPlaceholder;
for (const [button, command, keys] of [
  [workspaceBack, "back", commandOnMac ? ["Meta+[", "⌘["] : ["Alt+ArrowLeft", "Alt+←"]],
  [workspaceForward, "forward", commandOnMac ? ["Meta+]", "⌘]"] : ["Alt+ArrowRight", "Alt+→"]],
]) {
  button.setAttribute("aria-keyshortcuts", keys[0]);
  document.querySelector(`[data-command="${command}"] kbd`).textContent = keys[1];
}
addEventListener("scroll", () => document.body.classList.toggle("page-scrolled", scrollY > 8), {passive:true});
const workspaceTrail = [];
let workspaceIndex = -1;
let workspaceRestore = 0;
let workspaceFocus = "";
const workspaceSearch = {files:"findQuery", clipboard:"clq", tools:"toolsSearch", prefs:"prefSearch",
  meetings:"msearch", snippets:"snipSearch"};
const workspaceMain = document.getElementById("main");
workspaceMain.addEventListener("focusin", event => { workspaceFocus = event.target.id || ""; });

function captureWorkspace() {
  const entry = workspaceTrail[workspaceIndex];
  if (!entry || entry.id !== document.body.dataset.workspace || document.hidden ||
      document.body.classList.contains("overlay-hidden") || document.querySelector(".lockov") ||
      workspaceMain.querySelector("[data-utility-locked],.clip-locked")) return;
  const field = document.getElementById(workspaceSearch[entry.id]);
  const clip = workspaceMain.querySelector('.cl-row:has([data-select][aria-pressed="true"])');
  const selection = entry.id === "timeline" ? window.currentHistorySelection?.() : Number(clip?.dataset.clip);
  entry.state = {
    query: field?.value.slice(0, 1000) || "",
    focus: workspaceFocus,
    selected: Number.isSafeInteger(selection) && selection > 0 ? selection : null,
    scroll: window.scrollY,
  };
}

function clearWorkspaceState() {
  workspaceRestore++;
  workspaceFocus = "";
  for (const entry of workspaceTrail) entry.state = null;
}
document.addEventListener("visibilitychange", () => { if (document.hidden) clearWorkspaceState(); });
window.addEventListener("capy-shield-protection", clearWorkspaceState);
function syncWorkspaceTrail() {
  workspaceBack.disabled = workspaceIndex < 1;
  workspaceForward.disabled = workspaceIndex >= workspaceTrail.length - 1;
}
async function stepWorkspace(offset) {
  const next = workspaceIndex + offset;
  if (next < 0 || next >= workspaceTrail.length) return;
  captureWorkspace();
  const entry = workspaceTrail[next], state = entry.state;
  const request = ++workspaceRestore;
  workspaceIndex = next;
  syncWorkspaceTrail();
  await openShellDestination(entry.id, state);
  if (request !== workspaceRestore || workspaceTrail[workspaceIndex] !== entry ||
      document.querySelector("dialog:modal,.viewer.open,.tour")) return;
  const root = workspaceMain;
  if (root.querySelector("[data-utility-locked],.clip-locked")) return;
  const field = document.getElementById(workspaceSearch[entry.id]);
  if (state?.query && field && !field.disabled && field.value !== state.query) {
    field.value = state.query;
    field.dispatchEvent(new Event("input", {bubbles:true}));
  }
  const previous = state?.focus && document.getElementById(state.focus);
  const focus = [previous, field].find(el => el && root.contains(el) && el.checkVisibility() && !el.disabled) || root;
  focus.focus({preventScroll:true});
  if (state) window.scrollTo({top:state.scroll, behavior:"instant"});
}
workspaceBack.onclick = () => stepWorkspace(-1);
workspaceForward.onclick = () => stepWorkspace(1);
window.addEventListener("keydown", event => {
  if (event.defaultPrevented || event.isComposing || event.shiftKey || event.ctrlKey ||
      document.querySelector("dialog:modal,.viewer.open")) return;
  const modifier = commandOnMac ? event.metaKey && !event.altKey : event.altKey && !event.metaKey;
  if (!modifier) return;
  const back = event.key === (commandOnMac ? "[" : "ArrowLeft");
  const forward = event.key === (commandOnMac ? "]" : "ArrowRight");
  if ((back && !workspaceBack.disabled) || (forward && !workspaceForward.disabled)) {
    event.preventDefault();
    stepWorkspace(back ? -1 : 1);
  }
});
function setNav(id) {
  if (id !== "home") window.capyLayout?.compact(false);
  if (id === "capyfind" || id === "askfiles") id = "files";
  if (workspaceTrail[workspaceIndex]?.id !== id) {
    captureWorkspace();
    workspaceRestore++;
  }
  if (document.body.dataset.workspace !== id) {
    workspaceFocus = "";
    // A new page settles in (CSS only animates it when Reduce Motion is off).
    const main = document.getElementById("main");
    main.classList.remove("page-enter");
    void main.offsetWidth;
    main.classList.add("page-enter");
  }
  navRevision++;
  document.getElementById("workspaceTitle").textContent = capyDestinationName(id) || T("Capy Space");
  document.body.dataset.workspace = id;
  if (Object.hasOwn(workspaceNames, id) && workspaceTrail[workspaceIndex]?.id !== id) {
    workspaceTrail.splice(workspaceIndex + 1, workspaceTrail.length, {id, state:null});
    if (workspaceTrail.length > 40) workspaceTrail.shift();
    workspaceIndex = workspaceTrail.length - 1;
    syncWorkspaceTrail();
  }
  document.querySelectorAll(".nav [data-nav]").forEach(b => {
    const current = b.dataset.nav === id;
    b.classList.toggle("on", current);
    if (current) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
  });
  const toolIsOpen = !!document.querySelector("#toolGroups [data-nav].on") && !document.querySelector("#appNav [data-nav].on");
  for (const link of document.querySelectorAll('#appNav [data-nav],.workspace-nav [data-nav]')) {
    link.classList.toggle("section-current", (link.dataset.nav === "prefs" && id === "capyshield") ||
      (link.dataset.nav === "tools" && toolIsOpen));
  }
}
document.getElementById("main").addEventListener("animationend", (e) => {
  if (e.animationName === "page-enter" && e.target.parentElement === e.currentTarget) e.currentTarget.classList.remove("page-enter");
});
const drawerMQ = matchMedia("(max-width:760px)");
const sidebar = document.getElementById("appNav");
const shell = sidebar.parentNode;
const drawer = document.getElementById("navDrawer");
const navTrigger = document.querySelector(".nav-trigger");
function syncDrawer() {
  const narrow = drawerMQ.matches;
  const focused = document.activeElement;
  document.body.classList.toggle("nav-drawer", narrow);
  document.querySelector(".workspace-nav").hidden = !narrow;
  if (narrow) {
    drawer.appendChild(sidebar);
    if (sidebar.contains(focused)) navTrigger.focus();
  } else {
    hideDrawer();
    shell.prepend(sidebar);
    if (focused === navTrigger || drawer === focused || sidebar.contains(focused)) {
      const destination = sidebar.contains(focused) && focused.checkVisibility() ? focused : sidebar.querySelector(".brand-home");
      destination.focus();
    }
  }
}
function hideDrawer() { if (drawer.open) drawer.close(); }
navTrigger.onclick = () => {
  if (!drawer.open) showShellDialog(drawer);
  (sidebar.querySelector('[aria-current="page"]') || sidebar.querySelector(".brand-home")).focus();
};
document.getElementById("closeNav").onclick = hideDrawer;
syncDrawer();
drawerMQ.addEventListener("change", syncDrawer);
sidebar.addEventListener("click", e => { if (e.target.closest("[data-nav],.brand-home")) hideDrawer(); });
const sideCollapse = document.getElementById("sideCollapse");
const OVERLAY = new URLSearchParams(location.search).get("overlay") === "1" && !!window.chrome?.webview;
function setCollapsed(collapsed) {
  document.body.classList.toggle("side-collapsed", collapsed);
  sideCollapse.title = collapsed ? T("Expand navigation") : T("Collapse navigation");
  sideCollapse.setAttribute("aria-label", sideCollapse.title);
  sideCollapse.setAttribute("aria-expanded", String(!collapsed));
}
const savedSidebar = localStorage.getItem("mrSideCollapsed");
// The overlay opens with the labeled sidebar too: it groups the library and the most-used tools.
setCollapsed(savedSidebar === "1");
sideCollapse.onclick = () => {
  const collapsed = !document.body.classList.contains("side-collapsed");
  setCollapsed(collapsed);
  localStorage.mrSideCollapsed = collapsed ? "1" : "";
};

// Both presentations use app.js's existing mode handler for search and submission.
const modeSelect = document.getElementById("searchMode");
const modeButtons = Array.from(document.querySelectorAll("header .modes [data-mode]"));
for (const button of modeButtons) {
  modeSelect.add(new Option(button.textContent, button.dataset.mode));
  button.addEventListener("click", () => {
    modeSelect.value = button.dataset.mode;
    document.getElementById("q").setAttribute("aria-label", button.dataset.queryLabel);
    for (const other of modeButtons) other.setAttribute("aria-pressed", String(other === button));
  });
}
modeSelect.onchange = () => modeButtons.find(button => button.dataset.mode === modeSelect.value)?.click();
const picker = document.getElementById("toolPicker");
const toolQuery = document.getElementById("toolQuery");
const pickerResults = document.getElementById("toolPickerResults");
const workspaceCommands = document.getElementById("workspaceCommands");
const commandFeedback = document.createElement("p");
commandFeedback.setAttribute("role", "status");
commandFeedback.className = "command-feedback";
document.getElementById("commandTrigger").insertAdjacentElement("afterend", commandFeedback);
window.capyRuntimePlatform = window.chrome?.webview?.platform || "";
function supportsCapyTool(button) {
  const platform = window.capyRuntimePlatform || (commandOnMac ? "macos" : "windows");
  if (button.hasAttribute("data-windows-only")) return platform === "windows";
  if (button.hasAttribute("data-desktop-only")) return platform === "windows" || platform === "macos";  // Click to Do
  if (button.hasAttribute("data-mac-only")) return platform === "macos";  // App uninstaller
  return true;
}
function preferredTool(buttons, query) {
  const name = query.trim().toLowerCase();
  const label = button => (button.querySelector(".command-name, strong") || button).textContent.trim().toLowerCase();
  return buttons.find(button => label(button) === name) ||
    buttons.find(button => label(button).startsWith(name)) || buttons[0];
}
function matchesTool(button, category, words) {
  if (!supportsCapyTool(button)) return false;
  const description = button.dataset.description || "";
  const searchable = [category, button.textContent, button.dataset.nav, button.dataset.keywords, description].join(" ").toLowerCase();
  return words.every(word => searchable.includes(word));
}
let toolMatches = 0;
// "Nothing found" waits until the search of saved items ends too.
function syncNothingFound() {
  const found = document.getElementById("everythingResults");
  document.getElementById("noTools").hidden = toolMatches > 0 || !window.capyAssist?.settled() ||
    !!found.querySelector(".found");
}
function filterTools() {
  const words = toolQuery.value.toLowerCase().match(/\S+/g) || [];
  let matches = 0;
  const destinations = document.getElementById("workspaceDestinations");
  const pages = Array.from(destinations.querySelectorAll("button"));
  const pageIds = new Set(pages.map(page => page.dataset.launch));
  for (const button of pages) {
    button.hidden = (!words.length && !button.hasAttribute("data-quick")) || !matchesTool(button, "pages navigation", words);
    if (!button.hidden) matches++;
  }
  destinations.hidden = matches === 0;
  let actionCount = 0;
  for (const button of workspaceCommands.querySelectorAll("button")) {
    const available = {
      window: window.capyRuntimePlatform === "macos" && OVERLAY,
      updates: isNativeMacApp(),
      resume: true,
      back: !workspaceBack.disabled,
      forward: !workspaceForward.disabled,
      pause: !document.getElementById("toggle").disabled && !document.getElementById("toggle").dataset.paused,
    }[button.dataset.command];
    button.hidden = !words.length || !available || !matchesTool(button, "commands", words);
    if (!button.hidden) actionCount++;
  }
  workspaceCommands.hidden = !actionCount;
  matches += actionCount;
  for (const group of picker.querySelectorAll(".tool-category")) {
    const category = group.querySelector("summary").textContent.toLowerCase();
    let count = 0;
    for (const b of group.querySelectorAll("button")) {
      b.hidden = pageIds.has(b.dataset.nav) || !matchesTool(b, category, words);
      if (!b.hidden) count++;
    }
    group.hidden = !words.length || !count;
    group.open = words.length > 0 && count > 0;
    matches += count;
  }
  toolMatches = matches;
  const q = toolQuery.value.trim();
  const ask = document.getElementById("askFromSearch");
  ask.hidden = !q;
  ask.lastElementChild.textContent = T("Ask Capy “{question}”", {question:q});
  window.capyAssist?.find(q);
  syncNothingFound();
  pickerResults.scrollTop = 0;
}
const commandTrigger = document.getElementById("commandTrigger");
commandTrigger.querySelector("kbd").textContent = commandOnMac ? "⌘K" : "Ctrl+K";
commandTrigger.setAttribute("aria-keyshortcuts", commandOnMac ? "Meta+K" : "Control+K");
commandTrigger.onclick = openToolPicker;
// ⌘K searches everything. ⇧⌘K and ⇧⌘F did the same job before there was one search, so they still open it.
// ⌘F goes to the search field of the page that's open.
window.addEventListener("keydown", event => {
  if (event.isComposing || event.defaultPrevented || event.altKey || event.repeat ||
      !(commandOnMac ? event.metaKey && !event.ctrlKey : event.ctrlKey && !event.metaKey)) return;
  const key = event.key.toLowerCase();
  if ((key !== "k" && key !== "f") || document.querySelector("dialog:modal:not(#navDrawer),.lockov,.viewer.open")) return;
  if (key === "f" && !event.shiftKey) {
    const field = document.getElementById(workspaceSearch[document.body.dataset.workspace] || "q");
    if (!field?.checkVisibility() || field.disabled) return;
    event.preventDefault();
    field.focus(); field.select();
    return;
  }
  event.preventDefault();
  openToolPicker();
});
function openToolPicker() {
  hideDrawer();
  if (picker.open) return;
  toolQuery.value = ""; filterTools(); showShellDialog(picker); toolQuery.focus();
}
document.getElementById("toolPickerBtn")?.addEventListener("click", openToolPicker);
document.getElementById("closeTools").onclick = () => picker.close();
toolQuery.oninput = filterTools;
picker.addEventListener("close", () => { toolQuery.value = ""; window.capyAssist?.find(""); });
picker.addEventListener("keydown", event => {
  if (event.isComposing) return;
  if (event.key === "Escape") {
    event.preventDefault();
    event.stopPropagation();
    picker.close();
    return;
  }
  if (event.altKey || event.metaKey || event.ctrlKey) return;
  const buttons = [...picker.querySelectorAll(
    "#workspaceCommands button, #workspaceDestinations button, .tool-category[open] button, #everythingResults button, #askFromSearch"
  )].filter(button => !button.hidden && !button.closest("[hidden]"));
  const index = buttons.indexOf(document.activeElement);
  if (event.key === "ArrowDown" || event.key === "ArrowUp") {
    const next = event.key === "ArrowDown" ? buttons[index + 1] : index < 0 ? buttons.at(-1) : buttons[index - 1];
    if (next || index === 0) {
      event.preventDefault();
      (next || toolQuery).focus();
    }
  } else if (event.key === "Enter" && document.activeElement === toolQuery && toolQuery.value.trim()) {
    event.preventDefault();
    // With no page or tool to open, Enter waits for the saved items before it settles on asking Capy.
    if (toolMatches) preferredTool(buttons, toolQuery.value)?.click();
    else window.capyAssist.whenFound(() => (picker.querySelector("#everythingResults button:not([hidden])") ||
      document.getElementById("askFromSearch")).click());
  }
});
picker.addEventListener("click", e => {
  if (e.target === picker) { const r=picker.getBoundingClientRect(); if (e.clientX<r.left || e.clientX>r.right || e.clientY<r.top || e.clientY>r.bottom) picker.close(); return; }
  const b = e.target.closest("button");
  if (!b || b.id === "closeTools" || b.closest("#everythingResults")) return;
  if (b.id === "askFromSearch") {
    const question = toolQuery.value.trim();
    picker.close();
    showHome(); handle(question, "auto");
    return;
  }
  if (b.dataset.command) {
    picker.close();
    commandFeedback.textContent = "";
    if (b.dataset.command === "window" && window.capyRuntimePlatform === "macos" && OVERLAY) {
      window.chrome.webview.postMessage("toggle-workspace");
    } else if (b.dataset.command === "updates" && isNativeMacApp()) {
      window.chrome.webview.postMessage("check-for-updates");
    } else if (b.dataset.command === "resume") {
      window.capyAssist.open("resume");
    } else if (["back", "forward"].includes(b.dataset.command)) {
      stepWorkspace(b.dataset.command === "back" ? -1 : 1);
    } else if (b.dataset.command === "pause") {
      setScreenHistoryPaused(true).then(() => { commandFeedback.textContent = T("Screen history paused."); })
        .catch(() => { commandFeedback.textContent = T("Couldn’t pause screen history. Try again."); });
    }
    return;
  }
  if (b.dataset.launch) {
    picker.close();
    openShellDestination(b.dataset.launch);
    return;
  }
  picker.close();
  if (b.dataset.utility) openCapyUtility(b.dataset.utility);
  if (b.hasAttribute("data-guide")) startTour(0);
  if (b.dataset.prompt) { showHome(); handle(b.dataset.prompt,"auto"); }
}, true);
async function toggleToolDock() {
  if (isNativeMacApp()) {  // the Mac app docks its own panel; no round trip through the server
    window.chrome.webview.postMessage("toggle-side-panel");
    return;
  }
  const r = await fetch("/api/hub/dock", {method:"POST", headers:{"Content-Type":"application/json","X-MyRecall":"1"}, body:"{}"});
  if (!r.ok) throw new Error(T("Open the compact panel from the Capy Space window."));
}
document.getElementById("dockBtn")?.addEventListener("click", () => toggleToolDock().catch(error => alert(error.message)));

document.querySelectorAll(".side [data-icon]").forEach(el => {
  const label = el.querySelector(".lbl")?.textContent;
  if (label) {
    el.setAttribute("aria-label", label);
    if (!el.title) el.title = label;
  }
});
document.querySelectorAll("[data-icon]").forEach((el) => el.insertAdjacentHTML("afterbegin", icon(el.dataset.icon)));
function openShellDestination(id, state = null) {
  const go = {
    home: () => goHome(), context: () => openWindowContext(),
    whatsnew: () => showWhatsNew(),
    tools: () => showTools(), timeline: () => state?.selected ? timeline(false, state.selected) : openTile("timeline"), recall: () => openTile("recall"), askfiles: () => openTile("askfiles"),
    files: () => openCapyUtility("files", state?.query || ""), meetings: () => showMeetings(state?.query || ""), clicktodo: () => openTile("clicktodo"),
    projects: () => showProjects(), recap: () => showRecap(""), alerts: () => showAlerts(),
    keepawake: () => showKeepAwake(), recentlydeleted: () => showRecentlyDeleted(""),
    captions: () => openTile("captions"), settings: () => openTile("settings"),
    capyfind: () => openTile("capyfind"), capyshield: () => openTile("capyshield"),
    talk: () => showTalk(), prefs: () => showPrefs(), clipboard: () => showClipboard(state?.query || "", state?.selected), agent: () => showAgent(),
    snippets: () => showSnippets(state?.query || ""), filefix: () => openTile("filefix"),
  }[id];
  return go?.();
}
function navigateFromButton(e) {
  const b = e.target.closest("[data-nav]");
  if (!b) return;
  if (b.id) return;  // These controls have their own click handlers.
  return openShellDestination(b.dataset.nav);
}
for (const container of [sidebar, picker, document.querySelector(".workspace-nav"), document.getElementById("sessionControls")]) {
  container.addEventListener("click", event => {
    if (event.detail !== 0 || !event.target.closest("[data-nav],.brand-home")) return;
    const before = navRevision;
    queueMicrotask(() => {
      if (navRevision === before || document.querySelector("dialog:modal,.tour,.viewer.open")) return;
      const focused = document.activeElement;
      if (focused === document.body || focused === navTrigger || focused.id === "status" || focused === commandTrigger ||
          sidebar.contains(focused) || picker.contains(focused) || container.contains(focused)) {
        document.getElementById("main").focus();
      }
    });
  }, true);
  container.addEventListener("click", navigateFromButton);
}
const sessionControls = document.getElementById("sessionControls");
const deleteMenu = document.getElementById("menu");
new MutationObserver(() => {
  document.getElementById("menuBtn").setAttribute("aria-expanded", String(deleteMenu.classList.contains("open")));
}).observe(deleteMenu, {attributes:true, attributeFilter:["class"]});
sessionControls.addEventListener("toggle", event => {
  if (event.newState === "closed") deleteMenu.classList.remove("open");
});
sessionControls.addEventListener("click", e => {
  if (e.target.closest("[data-nav],#lockBtn")) e.currentTarget.hidePopover();
});

// ---------------------------------------------------------------- full-screen glass overlay
// In the overlay host (MyRecallOverlay.exe, WebView2) the page covers the whole screen. The host sends
// {type:"show", bg, view} with a pre-blurred backdrop. Ordinary windows share the OS transparency preference.
const reducedTransparency = matchMedia("(prefers-reduced-transparency: reduce)");
const forcedColors = matchMedia("(forced-colors: active)");
let windowsTransparencyReduced = false;
// The Mac host reports Reduce Transparency itself: WebKit doesn't support prefers-reduced-transparency.
let hostTransparencyReduced = false;
function syncTransparency() {
  if (windowsTransparencyReduced || hostTransparencyReduced || forcedColors.matches || reducedTransparency.matches) {
    document.documentElement.dataset.transparency = "reduced";
  } else {
    delete document.documentElement.dataset.transparency;
  }
}
function applyWindowsTransparency(reduced) {
  windowsTransparencyReduced = reduced === true;
  syncTransparency();
}
reducedTransparency.addEventListener("change", syncTransparency);
forcedColors.addEventListener("change", syncTransparency);
syncTransparency();
// The Mac host reports the system accent color and whether the panel is a normal window. Accent text and the
// label on accent fills are adjusted until they reach 4.5:1, so any accent the user picks stays readable.
function accentContrast(a, b) {
  const lum = hex => {
    const c = [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16) / 255)
      .map(v => v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4);
    return .2126 * c[0] + .7152 * c[1] + .0722 * c[2];
  };
  const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p);
  return (x + .05) / (y + .05);
}
function mixHex(a, b, t) {
  const ch = (hex, i) => parseInt(hex.slice(i, i + 2), 16);
  return "#" + [1, 3, 5].map(i => Math.round(ch(a, i) + (ch(b, i) - ch(a, i)) * t).toString(16).padStart(2, "0")).join("");
}
function readableOn(color, background, toward) {
  for (let t = 0; t <= 1; t += .05) {
    const candidate = mixHex(color, toward, t);
    if (accentContrast(candidate, background) >= 4.5) return candidate;
  }
  return toward;
}
let titlebarObserver = null;
// How the Mac host presents the page: "overlay" (full screen), "window" or "side-panel". Only the overlay closes on Esc.
let hostPresentation = null;
function applyHostAppearance(m) {
  if (typeof m.presentation === "string") hostPresentation = m.presentation;
  if (typeof m.reduceTransparency === "boolean") {
    hostTransparencyReduced = m.reduceTransparency;
    syncTransparency();
  }
  if (typeof m.panel === "boolean") {
    document.body.classList.toggle("mac-side-panel", m.panel);
    if (m.panel || m.window) window.capyLayout?.compact(false);
    const dock = document.getElementById("ovdock");
    if (dock) {
      dock.setAttribute("aria-pressed", String(m.panel));
      dock.title = m.panel ? T("Undock the side panel") : T("Dock as a side panel");
    }
  }
  const pop = document.getElementById("ovpop"), close = document.getElementById("ovclose");
  if (pop && typeof m.window === "boolean") {
    pop.title = m.window ? T("Return to overlay") : T("Open as window");
    pop.setAttribute("aria-label", pop.title);
  }
  if (close && typeof m.panel === "boolean") {
    close.title = m.panel ? T("Close side panel") : T("Close overlay (Esc)");
    close.setAttribute("aria-label", m.panel ? T("Close side panel") : T("Close overlay"));
  }
  const hex = /^#[0-9a-f]{6}$/i, root = document.documentElement.style;
  const light = hex.test(m.accent?.light || "") ? m.accent.light : null;
  const dark = hex.test(m.accent?.dark || "") ? m.accent.dark : light;
  if (light) {
    const on = c => accentContrast("#ffffff", c) >= 4.5 ? "#ffffff" : "#1d1d1f";
    root.setProperty("--capy-accent", `light-dark(${light}, ${dark})`);
    root.setProperty("--capy-accent-ink",
      `light-dark(${readableOn(light, "#f7f7f8", "#000000")}, ${readableOn(dark, "#1c1c1e", "#ffffff")})`);
    root.setProperty("--capy-on-accent", `light-dark(${on(light)}, ${on(dark)})`);
  }
  if (typeof m.window !== "boolean") return;
  document.body.classList.toggle("mac-window", m.window);
  titlebarObserver?.disconnect();
  titlebarObserver = null;
  if (!m.window) return;
  // The host keeps a strip under the title bar for dragging the window: over the sidebar when it is shown,
  // across the whole width when the layout is narrow.
  const nav = document.getElementById("appNav");
  let sent = "";
  const report = () => {
    const width = nav.offsetParent && innerWidth > 760 ? String(Math.round(nav.getBoundingClientRect().right)) : "full";
    if (width !== sent) window.chrome.webview.postMessage("titlebar-drag:" + (sent = width));
  };
  titlebarObserver = new ResizeObserver(report);
  titlebarObserver.observe(nav);
  titlebarObserver.observe(document.body);
  report();
}
if (OVERLAY) {
  document.body.classList.add("overlay", "overlay-hidden");
  localStorage.mrOnboarded = "1";  // the overlay has its own WebView2 profile; the tour already ran in the window
  document.body.insertAdjacentHTML("afterbegin", '<div id="ovbg" aria-hidden="true"></div>');
  const hideOverlay = () => window.chrome.webview.postMessage("hide");
  const hasNativeWindow = window.chrome.webview.platform === "macos";
  if (!hasNativeWindow) document.getElementById("dockBtn")?.remove();  // the Mac app can dock itself
  const bar = document.querySelector("header .bar");
  bar.insertAdjacentHTML("beforeend", `<span class="ovctl">${hasNativeWindow ? `
    <button type="button" id="ovdock" aria-label="${TH("Side panel")}" aria-pressed="false" title="${TH("Dock as a side panel")}">${icon("sidepanel")}</button>` : ""}
    <button type="button" id="ovpop" aria-label="${hasNativeWindow ? TH("Open as window") : TH("Open in a window")}" title="${hasNativeWindow ? TH("Open as window") : TH("Open as a normal window (for long jobs beside your apps)")}">${icon("popout")}</button>
    <button type="button" id="ovclose" aria-label="${TH("Close overlay")}" title="${TH("Close overlay (Esc)")}">✕</button></span>`);
  document.getElementById("ovclose").addEventListener("click", hideOverlay);
  document.getElementById("ovdock")?.addEventListener("click", () => window.chrome.webview.postMessage("toggle-side-panel"));
  document.getElementById("ovpop").addEventListener("click", () => {
    if (hasNativeWindow) {
      window.chrome.webview.postMessage("toggle-workspace");
      return;
    }
    const on = document.querySelector(".nav [data-nav].on")?.dataset.nav;
    fetch("/api/hub/popout", { method: "POST", headers: { "Content-Type": "application/json", "X-MyRecall": "1" },
      body: JSON.stringify({ view: ["tools", "prefs", "meetings", "files", "capyfind", "capyshield", "filefix"].includes(on) ? on : "home" }) });
  });
  window.addEventListener("keydown", (e) => {  // capture phase: runs before pages close their own pop-ups
    // Esc while composing (Japanese, Chinese, Korean input) cancels the composition, not Capy.
    if (e.key !== "Escape" || e.defaultPrevented || e.isComposing || e.keyCode === 229) return;
    // A normal window and the docked side panel stay put; only the full-screen overlay closes on Esc.
    if (hasNativeWindow && (hostPresentation ? hostPresentation !== "overlay"
      : document.body.classList.contains("mac-window") || document.body.classList.contains("mac-side-panel"))) return;
    // An open menu, the search and a shortcut field that is recording take Esc first: only they close.
    if (document.activeElement?.dataset.recording || picker.open) return;
    const menu = [...document.querySelectorAll(":popover-open")].at(-1);
    if (menu) {
      e.preventDefault();  // or the Mac panel takes an Esc the page didn't use as its own
      menu.hidePopover();
      return;
    }
    // Escape exits the Mac overlay even during a window review. Let open controls cancel too.
    const busy = document.querySelector(":popover-open, .tour, .viewer.open, dialog[open]:not(#chatDetails), #chatDetails:modal") ||
      (typeof viewing !== "undefined" && viewing);
    if (!busy) e.preventDefault();
    if (hasNativeWindow || !busy) hideOverlay();
  }, true);
  // The host sends a tiny pre-blurred copy of the screen ("prep" on Copilot key down, or with "show"). It is decoded
  // ahead of time; once it's painted the page says "ready" and the host uncloaks the window - no animation to wait for.
  const ovbg = document.getElementById("ovbg");
  let prep = null, handoff = 0, backdropRevision = 0;
  const clearBackdrop = () => {
    ++backdropRevision;
    document.body.classList.remove("overlay-backdrop", "native-backdrop");
    ovbg.style.removeProperty("background-image");
    document.body.style.removeProperty("--ovtint");
  };
  const opaque = () => document.documentElement.dataset.transparency === "reduced";
  new MutationObserver(() => {
    if (opaque() && !document.body.classList.contains("native-backdrop")) clearBackdrop();
  }).observe(document.documentElement,
    {attributes: true, attributeFilter: ["data-transparency"]});
  const tint = (lum) => {  // keep the backdrop light, but dark (or bright, in light mode) enough for text to read
    const light = document.documentElement.dataset.theme === "light" ||
      (document.documentElement.dataset.theme === "auto" && matchMedia("(prefers-color-scheme: light)").matches);
    const a = light ? Math.min(.7, Math.max(.25, (.84 - lum) / (1 - lum)))
      : Math.min(.89, Math.max(.24, (lum - .13) / Math.max(.02, lum - .025)));
    const t = light ? `rgba(245,246,251,${a.toFixed(2)})`
      : `rgba(6,6,10,${a.toFixed(2)})`;
    document.body.style.setProperty("--ovtint", t);
  };
  const painted = (msg, revision) => requestAnimationFrame(() => requestAnimationFrame(() => {
    if (handoff === revision) window.chrome.webview.postMessage(msg);
  }));
  const setBg = async (bg, lum) => {
    clearBackdrop();
    if (opaque() || typeof bg !== "string" || !/^data:image\/(?:jpeg|png);base64,[A-Za-z0-9+/=]+$/.test(bg)) return;
    const revision = backdropRevision;
    const image = new Image();
    image.src = bg;
    try { await image.decode(); } catch { return; }
    if (revision !== backdropRevision || opaque()) return;
    ovbg.style.backgroundImage = `url("${bg}")`;
    tint(Number.isFinite(lum) ? Math.max(0, Math.min(lum, 1)) : .2);
    document.body.classList.add("overlay-backdrop");
  };
  // WKWebView can receive "show" before its panel is ordered in. The window chooser
  // intentionally refuses to run while hidden. Resume just the latest request on visibility.
  let pendingContext = null;
  // WKWebView can keep an active DOM field while the OS is still typing into another app.
  // Finish the current Home request only after AppKit confirms keyboard ownership.
  let pendingKeyboard = null;
  const finishKeyboard = () => {
    const request = pendingKeyboard;
    if (!request?.ready || document.hidden || !document.hasFocus()) return;
    pendingKeyboard = null;
    if (request.revision !== handoff || request.navigation !== navRevision ||
        document.body.classList.contains("overlay-hidden") || hostPresentation !== "overlay" ||
        document.getElementById("homeBtn")?.getAttribute("aria-current") !== "page" ||
        document.querySelector("dialog[open], :popover-open, .lockov")) return;
    const field = document.getElementById("hubq");
    // Don't take focus back from a control the user chose while the window was opening.
    if (!field || (document.activeElement !== document.body && document.activeElement !== field)) return;
    field.focus({preventScroll:true});
    if (document.activeElement === field) {
      window.chrome.webview.postMessage("composer-focused");
      painted("composer-ready", request.revision);
    }
  };
  window.addEventListener("focus", finishKeyboard);
  document.addEventListener("visibilitychange", finishKeyboard);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden || !pendingContext) return;
    const {revision, navigation} = pendingContext;
    pendingContext = null;
    if (revision === handoff && navigation === navRevision) openWindowContext();
  });
  window.chrome.webview.addEventListener("message", async (e) => {
    const m = e.data || {};
    if (hasNativeWindow && m.type === "keyboard-ready") {
      if (pendingKeyboard && m.ticket === pendingKeyboard.ticket) {
        pendingKeyboard.ready = true;
        finishKeyboard();
      }
      return;
    }
    if (hasNativeWindow && m.type === "recover-draft") {
      const revision = handoff;
      const status = await api("/api/status").catch(() => null);
      const input = document.getElementById("hubq");
      if (revision === handoff && status?.lock?.locked === false && !status.private_until &&
          input && !input.value && !hub.temporary && !hub.image && !hub.chat.length && typeof m.text === "string") {
        input.value = m.text;
        input.dispatchEvent(new Event("input", {bubbles:true}));
      }
      return;
    }
    if (hasNativeWindow && m.type === "appearance") {
      applyHostAppearance(m);
      return;
    }
    if (hasNativeWindow && m.type === "service-selection" && m.selection) {
      window.useInCapy?.({...m.selection, kind:"selection"});
      return;
    }
    if (!["prep", "show", "hide"].includes(m.type)) return;
    pendingContext = null;
    pendingKeyboard = null;
    if (hasNativeWindow && typeof m.presentation === "string") {
      // A show is authoritative even if an appearance event was missed while ordered out.
      applyHostAppearance({presentation:m.presentation, panel:m.presentation === "side-panel",
        window:m.presentation === "window"});
    }
    const revision = ++handoff;
    if (m.type === "hide") {
      window.capyLayout?.compact(false);
      clearWorkspaceState();
      document.body.classList.add("overlay-hidden");
      if (hasNativeWindow) {
        // These controls live in the retained page. Don't resume behind an old menu or its scrim.
        hideDrawer();
        if (picker.open) picker.close();
        document.querySelector("#chatDetails:modal")?.close();
        for (const menu of document.querySelectorAll(":popover-open")) menu.hidePopover();
      }
      prep = null; clearBackdrop(); return;
    }
    if (m.type === "prep") { prep = setBg(m.bg, m.lum); await prep; painted("prepped", revision); return; }
    const navigationAtShow = navRevision;
    if (m.bg === "native") {  // macOS supplies the live blur; CSS handles tint and Reduce Transparency.
      clearBackdrop();
      document.body.classList.add("native-backdrop");
    } else if (m.bg) await setBg(m.bg, m.lum);
    else if (prep) await prep;
    else if ("bg" in m) clearBackdrop();  // fresh show whose native capture was unavailable
    if (handoff !== revision) return;
    prep = null;
    document.body.classList.remove("overlay-hidden");
    const nativeHandoff = hasNativeWindow && m.view === "home" && typeof m.keyboardTicket === "string";
    // Give a retained composer the first keyboard opportunity before repopulating dashboard cards.
    let earlyFocus = false;
    if (m.view === "home" && document.getElementById("homeBtn")?.getAttribute("aria-current") === "page") {
      const field = document.getElementById("hubq");
      field?.focus({preventScroll:true});
      if (hasNativeWindow && !nativeHandoff && field && document.activeElement === field) {
        earlyFocus = true;
        window.chrome.webview.postMessage("composer-focused");
      }
    }
    window.capyLayout?.compact(m.view === "home");
    window.dispatchEvent(new Event("capy-overlay-shown"));
    refreshStatus();
    prepareChatModel();
    readWindowAhead();
    painted("ready", revision);
    if (navigationAtShow !== navRevision) return;
    if (m.view === "context") {
      if (hasNativeWindow && document.hidden) pendingContext = {revision, navigation:navigationAtShow};
      else openWindowContext();
      return;
    }
    const resumingHome = m.view === "home" && document.querySelector("#hubform") &&
      document.getElementById("homeBtn")?.getAttribute("aria-current") === "page";
    if (!resumingHome) openShellDestination(m.view);
    const input = document.querySelector("#findQuery, #clq, #toolsSearch, #hubq") || document.querySelector("#q");
    if (input && document.activeElement !== input) input.focus({preventScroll:true});
    if (nativeHandoff) {
      pendingKeyboard = {ticket:m.keyboardTicket, revision, navigation:navRevision, ready:false};
    } else if (hasNativeWindow && input?.id === "hubq" && document.activeElement === input) {
      if (!earlyFocus) window.chrome.webview.postMessage("composer-focused");
      painted("composer-ready", revision);
    }
  });
  // Capy Space's own pop-up pages (e.g. a created image) open on top of the overlay instead of in a hidden window
  window.mrLightbox = (url) => {
    const lb = document.createElement("dialog");
    lb.className = "mrlb";
    lb.setAttribute("aria-label", T("Image preview"));
    lb.innerHTML = `<img alt="${TH("Expanded image")}"><button type="button" class="btn" autofocus aria-label="${TH("Close image preview")}">×</button>`;
    lb.querySelector("img").src = url;
    lb.addEventListener("click", () => lb.close());
    lb.addEventListener("close", () => lb.remove(), {once:true});
    document.body.appendChild(lb);
    showShellDialog(lb);
  };
}

// Someone who opens the panel or clicks into Ask Capy is about to ask: start loading the chat model now, so the first
// answer doesn't also wait for it (seconds on a cold start, or after it was unloaded while idle). At most once a minute.
let chatModelPreparedAt = 0;
function prepareChatModel() {
  if (Date.now() - chatModelPreparedAt < 60000 || typeof api !== "function") return;
  chatModelPreparedAt = Date.now();
  api("/api/llm/prepare", {}).catch(() => {});
}
document.addEventListener("focusin", (e) => { if (e.target?.id === "hubq") prepareChatModel(); });
// Opening the panel with its shortcut usually means a question about the window underneath: the server starts reading
// that window now (in memory only, for at most 20 seconds), so "Use window" answers don't wait for the screen read.
function readWindowAhead() {
  if (window.capyPrivate || (typeof hub !== "undefined" && hub.temporary)) return;
  if (typeof api === "function") api("/api/context/prefetch", {}).catch(() => {});
}
