"""Turn untrusted HTML from job boards into safe plain text."""
from __future__ import annotations

import html
import re
from html.parser import HTMLParser

MAX_DESCRIPTION_CHARS = 50_000
_BLOCK_TAGS = {"p", "br", "li", "div", "h1", "h2", "h3", "h4", "tr", "ul", "ol"}
_SKIP_TAGS = {"script", "style"}


class _Stripper(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP_TAGS:
            self._skip += 1
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in _SKIP_TAGS and self._skip:
            self._skip -= 1
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_to_text(raw: str | None, *, unescape_first: bool = False) -> str:
    """Strip tags/scripts, collapse whitespace, cap length. Output is never rendered as HTML."""
    if not raw:
        return ""
    if unescape_first:  # Greenhouse double-escapes its HTML
        raw = html.unescape(raw)
    p = _Stripper()
    p.feed(raw)
    p.close()
    text = "".join(p.parts)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    return text[:MAX_DESCRIPTION_CHARS]


def clean_line(s: str | None, limit: int = 500) -> str:
    return " ".join((s or "").split())[:limit]
