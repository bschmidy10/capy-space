"""Content validation shared by the Windows and macOS clipboard listeners."""

from html import escape
from html.parser import HTMLParser

MAX_CHARS = 20_000
MAX_RICH = 128 * 1024


class _Skipped(ValueError):
    """Only static, non-content reasons may reach watcher status."""


def _safe_text(text):
    if not isinstance(text, str) or len(text) > MAX_CHARS or "\0" in text or not text.strip():
        raise _Skipped("empty or invalid text")
    if len(text.encode("utf-16-le")) > 2 * MAX_CHARS:
        raise _Skipped("text too long or incomplete")
    import redact
    if redact.unsafe_copy(text):
        raise _Skipped("sensitive content")
    return text


def _screen(text):
    # The CF_HTML envelope contains machine-generated offsets. Check metadata for
    # explicit secrets here, then apply password heuristics to sanitized visible text.
    import redact
    if redact.PRIVATE_KEY.search(text) or any(redact.find(line) for line in text.splitlines()):
        raise _Skipped("sensitive content")


class _BasicHTML(HTMLParser):
    """Rebuild basic formatting from visible text. Never serialize input attributes."""
    tags = {"b", "strong", "em", "i", "u", "s", "sub", "sup", "code", "pre", "div", "p", "ul", "ol", "li", "br"}
    blocks = {"div", "p", "ul", "ol", "li", "pre"}

    def __init__(self, has_plain):
        super().__init__(convert_charrefs=True)
        self.has_plain = has_plain
        self.output = []
        self.words = []
        self.open_tags = []

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "template", "noscript", "head", "svg", "iframe", "object", "textarea"}:
            raise ValueError("unsupported rich content")
        # Without a plain alternative we cannot establish what styled/unknown elements displayed.
        if not self.has_plain and (attrs or tag not in self.tags | {"html", "body", "div", "span"}):
            raise ValueError("unverified rich text")
        if tag in self.blocks or tag == "br":
            self.words.append("\n")
        if tag in self.tags:
            self.output.append("<" + tag + ">")
            if tag != "br":
                if len(self.open_tags) >= 64:
                    raise ValueError("deep rich content")
                self.open_tags.append(tag)

    def handle_endtag(self, tag):
        if tag in self.tags and tag != "br":
            if not self.open_tags or self.open_tags.pop() != tag:
                raise ValueError("unbalanced rich content")
            self.output.append("</" + tag + ">")
        if tag in self.blocks:
            self.words.append("\n")

    def handle_data(self, data):
        self.words.append(data)
        self.output.append(escape(data, quote=False))

    def sanitized(self, fragment, plain):
        self.feed(fragment)
        self.close()
        if self.open_tags:
            raise ValueError("unbalanced rich content")
        visible = _safe_text("".join(self.words).strip())
        if plain is not None and visible.split() != plain.split():
            raise ValueError("rich and plain text differ")
        payload = "".join(self.output).encode("utf-8")
        if len(payload) > MAX_RICH:
            raise ValueError("rich content too large")
        return "rich", plain or visible, payload
