"""HTML to readable text.

Keeps what matters for research and citation: heading levels (as ``#`` lines,
the same convention :mod:`studio.research.quotes` uses for locators), tables
(as ``| cell | cell |`` rows), paragraphs and list items on their own lines.
Drops scripts, styles, navigation noise and attribute soup. This is not a
general Markdown converter; it is tuned for article and documentation pages.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser

_SKIP_TAGS = frozenset({"script", "style", "noscript", "template", "svg", "iframe", "object"})
_BLOCK_END_TAGS = frozenset(
    {
        "p",
        "div",
        "li",
        "ul",
        "ol",
        "section",
        "article",
        "header",
        "footer",
        "aside",
        "blockquote",
        "pre",
    }
)
_HEADING_TAGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}
_WHITESPACE = re.compile(r"\s+")


class _Extractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self._parts: list[str] = []
        self._skip_depth = 0
        self._heading: tuple[int, list[str]] | None = None  # (level, collected text parts)
        self._title_parts: list[str] = []
        self._in_title = False
        # Table state: cells of the row currently being built.
        self._table_depth = 0
        self._row_cells: list[str] = []
        self._cell: list[str] | None = None

    # -- helpers ---------------------------------------------------------
    def _emit(self, text: str) -> None:
        target = self._cell if self._cell is not None else self._parts
        target.append(text)

    def _flush_row(self) -> None:
        if self._row_cells:
            self._parts.append("| " + " | ".join(self._row_cells) + " |")
            self._row_cells = []

    # -- HTMLParser interface --------------------------------------------
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if tag == "title":
            self._in_title = True
        elif tag in _HEADING_TAGS:
            self._heading = (_HEADING_TAGS[tag], [])
        elif tag == "br":
            self._emit("\n")
        elif tag in ("td", "th"):
            self._cell = []
        elif tag == "tr":
            self._flush_row()
        elif tag == "table":
            self._table_depth += 1
        elif tag in _BLOCK_END_TAGS and self._parts and self._parts[-1] != "\n":
            self._emit("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP_TAGS:
            if self._skip_depth:
                self._skip_depth -= 1
            return
        if self._skip_depth:
            return
        if tag == "title":
            self._in_title = False
            self.title = _WHITESPACE.sub(" ", "".join(self._title_parts)).strip()
        elif tag in _HEADING_TAGS and self._heading is not None:
            level, parts = self._heading
            self._heading = None
            text = _WHITESPACE.sub(" ", "".join(parts)).strip()
            self._parts.append("\n" + "#" * level + " " + text + "\n")
        elif tag in ("td", "th") and self._cell is not None:
            self._row_cells.append(_WHITESPACE.sub(" ", "".join(self._cell)).strip())
            self._cell = None
        elif tag == "tr":
            self._flush_row()
        elif tag == "table":
            self._table_depth = max(0, self._table_depth - 1)
        elif tag in _BLOCK_END_TAGS:
            self._emit("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        if self._in_title:
            self._title_parts.append(data)
            return
        collapsed = _WHITESPACE.sub(" ", data)
        if not collapsed.strip():
            # Keep structural newlines, drop pure-whitespace runs.
            if "\n" in collapsed and self._parts and self._parts[-1] != "\n":
                self._emit("\n")
            return
        if self._heading is not None:
            self._heading[1].append(collapsed)
        else:
            self._emit(collapsed)


def extract_html(html: str | bytes) -> tuple[str | None, str]:
    """Convert *html* to ``(title, text)``.

    ``title`` comes from ``<title>`` (None when absent). ``text`` keeps
    headings as ``#``-prefixed lines and tables as pipe rows; blank-line runs
    are collapsed.
    """
    if isinstance(html, bytes):
        html = html.decode("utf-8", errors="replace")
    parser = _Extractor()
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # noqa: BLE001 - malformed HTML should still yield text
        pass
    text = "".join(parser._parts)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return parser.title or None, text.strip() + "\n" if text.strip() else ""
