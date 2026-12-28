"""Isolated, resource-bounded HTML conversion for webfetch.

Reads a page from stdin and writes it as the format its argument names. A page
of a few hundred kilobytes can keep the converters busy for minutes.
"""

from __future__ import annotations

import os
import resource
import sys
from html.parser import HTMLParser

from bs4 import BeautifulSoup
from markdownify import ATX, markdownify
from typing_extensions import override

MAX_CPU_SECONDS = 30
MAX_ADDRESS_SPACE = 512 * 1024 * 1024
#: Nested lists are indented, so Markdown can be larger than its page.
MAX_OUTPUT = 10 * 1024 * 1024

_SKIP_TEXT_TAGS = frozenset(
    {"script", "style", "noscript", "iframe", "object", "embed"}
)


class _VisibleTextExtractor(HTMLParser):
    """Collect visible text, skipping script/style chrome like htmlparser2."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._parts: list[str] = []

    @override
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Increment skip depth for chrome tags and anything nested in them."""
        del attrs  # Visible text does not depend on tag attributes.
        if self._skip_depth > 0 or tag in _SKIP_TEXT_TAGS:
            self._skip_depth += 1

    @override
    def handle_endtag(self, tag: str) -> None:
        """Decrement skip depth on any close while skipping."""
        if self._skip_depth > 0:
            self._skip_depth -= 1

    @override
    def handle_data(self, data: str) -> None:
        """Append text that is not inside a skipped tag."""
        if self._skip_depth == 0:
            self._parts.append(data)

    def text(self) -> str:
        """Return concatenated visible text."""
        return "".join(self._parts).strip()


def extract_text(html: str) -> str:
    """Return visible text from *html*, dropping script/style/chrome tags."""
    parser = _VisibleTextExtractor()
    parser.feed(html)
    parser.close()
    return parser.text()


def convert_to_markdown(html: str) -> str:
    """Convert HTML to Markdown with Turndown-equivalent options.

    Turndown ``remove`` drops script/style/meta/link *and* their
    contents. markdownify ``strip`` keeps the text, so those tags are
    decomposed first.
    """
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "meta", "link"]):
        tag.decompose()
    return markdownify(
        str(soup),
        heading_style=ATX,
        bullets="-",
    )


CONVERTERS = {"markdown": convert_to_markdown, "text": extract_text}


def main() -> None:
    """Apply hard process limits, then convert the page on stdin."""
    resource.setrlimit(resource.RLIMIT_AS, (MAX_ADDRESS_SPACE, MAX_ADDRESS_SPACE))
    resource.setrlimit(resource.RLIMIT_CPU, (MAX_CPU_SECONDS, MAX_CPU_SECONDS + 1))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    resource.setrlimit(resource.RLIMIT_NOFILE, (32, 32))
    # Agents' runs share the processors with this conversion and go first.
    os.nice(10)
    html = sys.stdin.buffer.read().decode("utf-8", errors="replace")
    output = CONVERTERS[sys.argv[1]](html).encode("utf-8", errors="replace")
    if len(output) > MAX_OUTPUT:
        sys.exit("The converted page exceeds the output limit")
    sys.stdout.buffer.write(output)


if __name__ == "__main__":
    main()
