"""Chat replies render Markdown safely (app/web/markdown.js), checked in Node without a browser."""
from pathlib import Path
import shutil
import subprocess
import unittest

MARKDOWN = Path(__file__).resolve().parents[1] / "app" / "web" / "markdown.js"

CHECKS = r"""
const assert = require("node:assert/strict");
const {render, safeUrl} = require(process.argv[1]);
const html = s => render(s).replace(/^<div class="md">|<\/div>$/g, "");

// Paragraphs, emphasis, inline code and line breaks.
assert.equal(html("Here is **bold**, *em*, ~~gone~~ and `a < b`.\nNext line"),
  "<p>Here is <strong>bold</strong>, <em>em</em>, <del>gone</del> and <code>a &lt; b</code>.<br>Next line</p>");
assert.equal(html("snake_case_name and 2*3*4 stay as written"), "<p>snake_case_name and 2*3*4 stay as written</p>");
assert.equal(render("   \n "), "");

// Fenced code: monospace block with a Copy button, contents escaped and never formatted.
const code = html("```python\nx = '<b>**not bold**</b>'\nprint(x)\n```\nafter");
assert.match(code, /^<div class="md-code"><div class="md-code-bar"><span class="md-code-lang">python<\/span>/);
assert.match(code, /<button type="button" class="md-copy" data-copy-code aria-label="Copy code">Copy<\/button>/);
assert.match(code, /<pre tabindex="0"><code class="language-python">x = &#39;&lt;b&gt;\*\*not bold\*\*&lt;\/b&gt;&#39;\nprint\(x\)<\/code><\/pre><\/div><p>after<\/p>$/);
// A fence still streaming in (not closed yet) shows as code so far.
assert.match(html("Intro\n```js\nconst a = 1;"), /<p>Intro<\/p><div class="md-code">.*<code class="language-js">const a = 1;<\/code>/s);

// Lists: bullets, numbers (with a start), nesting and wrapped lines.
assert.equal(html("- one\n- two\n  continued"), "<ul><li>one</li><li>two<br>continued</li></ul>");
assert.equal(html("3. three\n4. four\n   - nested `x`\n5. five"),
  '<ol start="3"><li>three</li><li>four<ul><li>nested <code>x</code></li></ul></li><li>five</li></ol>');

// Tables with alignment; pipes inside code stay in their cell.
assert.equal(html("| A | B |\n|:--|--:|\n| 1 | `x|y` |"),
  '<div class="md-table" tabindex="0" role="group" aria-label="Table"><table><thead><tr><th style="text-align:left">A</th>' +
  '<th style="text-align:right">B</th></tr></thead><tbody><tr><td style="text-align:left">1</td>' +
  '<td style="text-align:right"><code>x|y</code></td></tr></tbody></table></div>');

// Headings, quotes and rules.
assert.equal(html("## Title\n> quoted **text**\n\n---"),
  '<p class="md-heading md-h2"><strong>Title</strong></p><blockquote><p>quoted <strong>text</strong></p></blockquote><hr>');

// Links: http(s) only, inert until clicked (data-source-url goes through the app's link check), rel=noopener.
assert.equal(html("[docs](https://example.com/a?b=1&c=2)"),
  '<p><a class="md-link" href="#" data-source-url="https://example.com/a?b=1&amp;c=2" rel="noopener noreferrer" ' +
  'title="https://example.com/a?b=1&amp;c=2">docs</a></p>');
assert.match(html("See https://en.wikipedia.org/wiki/Capybara_(rodent)."),
  /data-source-url="https:\/\/en.wikipedia.org\/wiki\/Capybara_\(rodent\)"[^>]*>https:\/\/en.wikipedia.org\/wiki\/Capybara_\(rodent\)<\/a>\.<\/p>$/);
for (const url of ["javascript:alert(1)", "data:text/html,<script>alert(1)</script>", "file:///etc/passwd",
                   "https://user:pw@example.com/", "vbscript:msgbox(1)", "//example.com"]) {
  assert.equal(safeUrl(url), null, url);
  const out = render(`[click](${url})`);
  assert.doesNotMatch(out, /<a\b/i, url);
  assert.doesNotMatch(out, /href="(?!#")|<script/i, url);  // left as plain, escaped text
}

// XSS: no markup from the reply survives, in any block or inline position.
const attacks = [
  '<script>alert(1)</script>', '<img src=x onerror=alert(1)>', '"><svg onload=alert(1)>',
  '[x](https://a.com" onmouseover="alert(1))', '[<img src=x onerror=alert(1)>](https://example.com)',
  '`</code><script>alert(1)</script>`', '```\n</code></pre><script>alert(1)</script>\n```',
  '| <b onclick=alert(1)>h</b> |\n|---|\n| <iframe src=javascript:alert(1)> |',
  '> <a href="javascript:alert(1)">q</a>', '- <style>*{}</style>', '**<u>x</u>**', '\u0000<script>\u0000',
  'https://example.com/"onmouseover="alert(1)', '## <img src=x onerror=alert(1)>',
];
for (const attack of attacks) {
  const out = render(attack);
  assert.doesNotMatch(out, /<(?!\/?(?:div|p|br|strong|em|del|code|pre|span|button|ul|ol|li|table|thead|tbody|tr|th|td|blockquote|hr|a)\b)[a-z]/i, attack);
  // Every tag in the output is one the renderer writes, with only its own attributes.
  for (const [tag] of out.matchAll(/<[^>]+>/g)) {
    assert.match(tag, /^<\/?(?:div|p|br|strong|em|del|code|pre|span|button|ul|ol|li|table|thead|tbody|tr|th|td|blockquote|hr|a)(?: (?:class|tabindex|role|aria-label|type|data-copy-code|data-source-url|rel|title|href|start|style)(?:="[^"<>]*")?)*>$/, attack + " → " + tag);
    assert.doesNotMatch(tag, /\son\w+=/i, attack);
    if (tag.startsWith("<a ")) assert.match(tag, /href="#" data-source-url="https?:\/\/[^"]+"/, attack);
  }
}
console.log("ok");
"""


class MarkdownRenderTests(unittest.TestCase):
    def test_markdown_blocks_links_and_escaping(self):
        node = shutil.which("node")
        if not node:
            raise unittest.SkipTest("Requires Node")
        result = subprocess.run([node, "-e", CHECKS, str(MARKDOWN)], capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "ok")


if __name__ == "__main__":
    unittest.main()
