from __future__ import annotations

from typing import Any, Optional
from urllib.parse import urljoin, urlsplit

import bs4
import humanize  # type: ignore[import]  # humanize ships without typing
from bs4.element import Tag


def _attr(tag: Any, key: str) -> str:
    value = tag.get(key)
    return str(value) if value is not None else ""


def _hr_size(num_bytes: int) -> str:
    pretty = humanize.naturalsize(num_bytes, binary=True)
    return pretty.replace("Bytes", "B").replace("Byte", "B")


def safe_attr(node: Any, name: str) -> Optional[str]:
    getter = getattr(node, "get", None)
    if getter is None:
        return None
    value = getter(name)
    return str(value) if value is not None else None


def resolve_url(base: str, href: str) -> str:
    """``urljoin`` that yields "" for addresses no browser can parse (``http://[x``)."""
    try:
        resolved = urljoin(base, href.strip())
        urlsplit(resolved)  # urljoin does not look at href when base is empty
    except ValueError:
        return ""
    return resolved


def document_base(page_url: str, soup: bs4.BeautifulSoup) -> str:
    """The address relative URLs resolve against: ``<base href>`` when the page has one."""
    base = soup.find("base", href=True)
    return resolve_url(page_url, _attr(base, "href")) or page_url if base else page_url


def as_tag(node: Any) -> Optional[Tag]:
    return node if isinstance(node, bs4.element.Tag) else None


def normalize_text(value: Any) -> str:
    return " ".join(str(value or "").split())
