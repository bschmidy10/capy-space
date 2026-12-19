"use strict";
// Capy Space: a small Markdown renderer for chat replies. Local models answer in Markdown (code fences, tables,
// lists, links), so replies render it instead of showing raw backticks and pipes.
//
// Safety: every piece of reply text is HTML-escaped before any tag is added, and the only tags added are the fixed
// ones below. Links are kept only for http(s) addresses and stay inert (href="#"): a click goes through the same
// server-side check as web sources (data-source-url, handled in hub-web.js). Nothing here runs a reply's own markup.
//
// It also renders half-finished text while a reply streams: an unclosed code fence shows as code so far.
const CapyMarkdown = (() => {
  const ESCAPES = {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"};
  const escape = (text) => String(text).replace(/[&<>"']/g, (c) => ESCAPES[c]);
  const tr = (text) => (typeof T === "function" ? T(text) : text);
  // Only plain web addresses become links: no javascript:, data:, file: or credentials.
  const safeUrl = (url) => {
    if (!/^https?:\/\/[^\s<>"'`\\]+$/i.test(url)) return null;
    try {
      const parsed = new URL(url);
      return /^https?:$/.test(parsed.protocol) && parsed.hostname && !parsed.username && !parsed.password ? url : null;
    } catch { return null; }
  };
  const link = (url, labelHtml) =>
    `<a class="md-link" href="#" data-source-url="${escape(url)}" rel="noopener noreferrer" title="${escape(url)}">${labelHtml}</a>`;

  // ---------------------------------------------------------------- inline: code, links, emphasis
  function inline(raw) {
    const stash = [];
    const keep = (html) => "\u0000" + (stash.push(html) - 1) + "\u0000";
    let text = String(raw).replace(/\u0000/g, "");
    text = text.replace(/(`+)([^`\n]+?)\1(?!`)/g, (_, ticks, code) => keep(`<code>${escape(code.trim() || code)}</code>`));
    text = text.replace(/\[([^\]\n]{1,400})\]\(\s*<?([^()\s<>]+(?:\([^()\s<>]*\))?[^()\s<>]*)>?(?:\s+"[^"\n]*")?\s*\)/g, (whole, label, url) => {
      const safe = safeUrl(url);
      return safe ? keep(link(safe, emphasis(escape(label)))) : label;
    });
    text = text.replace(/\bhttps?:\/\/[^\s<>"'`\u0000]+/gi, (url) => {
      const trail = /[.,;:!?)\]]+$/.exec(url)?.[0] || "";
      const bare = url.slice(0, url.length - trail.length);
      // Keep a closing parenthesis that belongs to the address, as in a Wikipedia link.
      const open = (bare.match(/\(/g) || []).length, close = (bare.match(/\)/g) || []).length;
      const back = trail.startsWith(")") && open > close ? ")" : "";
      const address = bare + back;
      const safe = safeUrl(address);
      return safe ? keep(link(safe, escape(address))) + trail.slice(back.length) : url;
    });
    let html = emphasis(escape(text));
    for (let depth = 0; depth < 4 && html.includes("\u0000"); depth++) {
      html = html.replace(/\u0000(\d+)\u0000/g, (_, n) => stash[Number(n)] ?? "");
    }
    return html.replace(/\u0000/g, "");
  }

  function emphasis(html) {
    return html
      .replace(/\*\*(?=\S)([\s\S]*?\S)\*\*/g, "<strong>$1</strong>")
      .replace(/(^|[^\w])__(?=\S)([\s\S]*?\S)__(?!\w)/g, "$1<strong>$2</strong>")
      .replace(/(^|[^\w*])\*(?=[^\s*])([^*\n]*?[^\s*])\*(?![\w*])/g, "$1<em>$2</em>")
      .replace(/(^|[^\w])_(?=[^\s_])([^_\n]*?[^\s_])_(?!\w)/g, "$1<em>$2</em>")
      .replace(/~~(?=\S)([^~\n]*?\S)~~/g, "<del>$1</del>");
  }

  // ---------------------------------------------------------------- blocks
  const FENCE = /^ {0,3}(`{3,}|~{3,})\s*([\w+#.-]*)[^\n`]*$/;
  const HEADING = /^ {0,3}(#{1,6})\s+(.*?)\s*#*\s*$/;
  const RULE = /^ {0,3}([-*_])(?:\s*\1){2,}\s*$/;
  const QUOTE = /^ {0,3}>\s?(.*)$/;
  const BULLET = /^(\s*)([-*+•])\s+(.*)$/;
  const NUMBER = /^(\s*)(\d{1,9})[.)]\s+(.*)$/;
  const TABLE_RULE = /^\s*\|?\s*:?-{1,}:?\s*(?:\|\s*:?-{1,}:?\s*)*\|?\s*$/;

  const cells = (line) => {
    let row = line.trim();
    if (row.startsWith("|")) row = row.slice(1);
    if (row.endsWith("|") && !row.endsWith("\\|")) row = row.slice(0, -1);
    const out = [];
    let cell = "", inCode = false;
    for (let i = 0; i < row.length; i++) {
      if (row[i] === "\\" && row[i + 1] === "|") { cell += "|"; i++; continue; }
      if (row[i] === "`") inCode = !inCode;
      if (row[i] === "|" && !inCode) { out.push(cell.trim()); cell = ""; }
      else cell += row[i];
    }
    out.push(cell.trim());
    return out;
  };
  const isTableStart = (lines, i) => lines[i].includes("|") && i + 1 < lines.length &&
    lines[i + 1].includes("-") && TABLE_RULE.test(lines[i + 1]) && (lines[i + 1].includes("|") || cells(lines[i]).length > 1);
  const startsBlock = (lines, i) => {
    const line = lines[i];
    return FENCE.test(line) || HEADING.test(line) || RULE.test(line) || QUOTE.test(line) ||
      BULLET.test(line) || NUMBER.test(line) || isTableStart(lines, i);
  };

  function table(lines, i) {
    const head = cells(lines[i]);
    const align = cells(lines[i + 1]).map((c) => c.startsWith(":") && c.endsWith(":") ? "center" : c.endsWith(":") ? "right" : c.startsWith(":") ? "left" : "");
    const rows = [];
    let j = i + 2;
    while (j < lines.length && lines[j].trim() && lines[j].includes("|")) rows.push(cells(lines[j++]));
    const style = (n) => align[n] ? ` style="text-align:${align[n]}"` : "";
    const cell = (tag, values) => head.map((_, n) => `<${tag}${style(n)}>${inline(values[n] ?? "")}</${tag}>`).join("");
    const html = `<div class="md-table" tabindex="0" role="group" aria-label="${escape(tr("Table"))}"><table>` +
      `<thead><tr>${cell("th", head)}</tr></thead>` +
      (rows.length ? `<tbody>${rows.map((r) => `<tr>${cell("td", r)}</tr>`).join("")}</tbody>` : "") + "</table></div>";
    return [html, j];
  }

  function code(lines, i) {
    const [, fence, language] = FENCE.exec(lines[i]);
    const body = [];
    let j = i + 1;
    const close = new RegExp("^ {0,3}" + fence[0] + "{" + fence.length + ",}\\s*$");
    while (j < lines.length && !close.test(lines[j])) body.push(lines[j++]);
    const lang = language ? `<span class="md-code-lang">${escape(language)}</span>` : "<span></span>";
    const html = `<div class="md-code">` +
      `<div class="md-code-bar">${lang}<button type="button" class="md-copy" data-copy-code aria-label="${escape(tr("Copy code"))}">${escape(tr("Copy"))}</button></div>` +
      `<pre tabindex="0"><code${language ? ` class="language-${escape(language)}"` : ""}>${escape(body.join("\n"))}</code></pre></div>`;
    return [html, j + 1];
  }

  // Lists nest by indentation. A wrapped, indented line continues the item above it.
  function list(lines, i) {
    const root = [];
    const stack = [];  // {indent, list, container}
    let item = null, j = i;
    while (j < lines.length) {
      const line = lines[j];
      if (!line.trim()) {
        let k = j + 1;
        while (k < lines.length && !lines[k].trim()) k++;
        if (k < lines.length && (BULLET.test(lines[k]) || NUMBER.test(lines[k]))) { j = k; continue; }
        break;
      }
      const match = RULE.test(line) ? null : BULLET.exec(line) || NUMBER.exec(line);
      if (!match) {
        if (!item || (!/^\s/.test(line) && startsBlock(lines, j))) break;
        item.text += "\n" + line.trim();
        j++;
        continue;
      }
      const indent = match[1].replace(/\t/g, "    ").length;
      const ordered = !BULLET.test(line);
      while (stack.length && indent < stack.at(-1).indent) stack.pop();
      let top = stack.at(-1);
      const open = container => {
        const next = {ordered, start: ordered ? Number(match[2]) : 1, items: []};
        container.push(next);
        return next;
      };
      if (!top) stack.push(top = {indent, container: root, list: open(root)});
      else if (indent > top.indent && item) stack.push(top = {indent, container: item.lists, list: open(item.lists)});
      else if (top.list.ordered !== ordered) top.list = open(top.container);
      item = {text: match[3], lists: []};
      top.list.items.push(item);
      j++;
    }
    const render = (l) => {
      const tag = l.ordered ? "ol" : "ul";
      const start = l.ordered && l.start !== 1 ? ` start="${l.start}"` : "";
      return `<${tag}${start}>${l.items.map((entry) =>
        `<li>${entry.text.split("\n").map(inline).join("<br>")}${entry.lists.map(render).join("")}</li>`).join("")}</${tag}>`;
    };
    return [root.map(render).join(""), j];
  }

  function blocks(lines, depth) {
    const out = [];
    let i = 0;
    while (i < lines.length) {
      const line = lines[i];
      if (!line.trim()) { i++; continue; }
      let html, next;
      if (FENCE.test(line)) [html, next] = code(lines, i);
      else if (HEADING.test(line)) {
        const [, marks, text] = HEADING.exec(line);
        [html, next] = [`<p class="md-heading md-h${marks.length}"><strong>${inline(text)}</strong></p>`, i + 1];
      } else if (RULE.test(line)) [html, next] = ["<hr>", i + 1];
      else if (QUOTE.test(line)) {
        const quoted = [];
        next = i;
        while (next < lines.length && lines[next].trim() && QUOTE.test(lines[next])) quoted.push(QUOTE.exec(lines[next++])[1]);
        html = `<blockquote>${depth < 3 ? blocks(quoted, depth + 1) : inline(quoted.join(" "))}</blockquote>`;
      } else if (isTableStart(lines, i)) [html, next] = table(lines, i);
      else if (BULLET.test(line) || NUMBER.test(line)) [html, next] = list(lines, i);
      else {
        const para = [line];
        next = i + 1;
        while (next < lines.length && lines[next].trim() && !startsBlock(lines, next)) para.push(lines[next++]);
        html = `<p>${para.map((l) => inline(l.trim())).join("<br>")}</p>`;
      }
      out.push(html);
      i = next;
    }
    return out.join("");
  }

  function render(text) {
    const source = String(text ?? "").replace(/\r\n?/g, "\n");
    if (!source.trim()) return "";
    return `<div class="md">${blocks(source.split("\n"), 0)}</div>`;
  }

  return {render, inline, escape, safeUrl};
})();
if (typeof module !== "undefined") module.exports = CapyMarkdown;
