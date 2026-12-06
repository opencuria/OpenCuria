"""Minimal stubs for markdownify, covering what the backend uses."""

ATX: str

def markdownify(html: str, *, heading_style: str = ..., bullets: str = ...) -> str:
    """Convert *html* to Markdown."""
