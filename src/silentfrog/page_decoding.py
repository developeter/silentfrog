"""Turn raw response bytes into text the parsers can trust.

Pages declare their encoding in the HTTP header, a BOM, or a ``<meta charset>``;
a good share of older sites still serve ISO-8859-1 / Windows-1252. Decoding
those as UTF-8 drops every accented letter, which corrupts titles, word counts
and keywords, so the declared encoding always wins here.
"""

from __future__ import annotations

import gzip
import io
import re
import zlib
from collections.abc import Mapping

from w3lib.encoding import html_to_unicode

_GZIP_MAGIC = b"\x1f\x8b"
# The sitemap protocol caps an uncompressed file at 50 MB; the margin keeps a
# slightly oversized one readable while a decompression bomb stays bounded.
_MAX_GUNZIP_BYTES = 64 * 1024 * 1024
_HTML_TYPES = frozenset({"text/html", "application/xhtml+xml"})
_TEXTUAL_MARKERS = ("text/", "/xml", "+xml", "json", "javascript")
_TEXTUAL_SUFFIXES = (".xml", ".txt", ".xml.gz", ".txt.gz")
_GZIPPED_SITEMAP = re.compile(r"sitemap[^/]*\.gz$")


def header_value(headers: Mapping[str, str], name: str) -> str:
    """Case-insensitive header lookup. HTTP/2 and several HTTP/1.1 servers send
    lowercase names, so ``headers.get("X-Robots-Tag")`` misses real directives.
    A repeated header yields one value per line."""
    expected = name.lower()
    return "\n".join(value for key, value in headers.items() if key.lower() == expected)


def media_type(content_type: str) -> str:
    """Bare type of a Content-Type header; the first one when it was repeated."""
    first = content_type.strip().partition("\n")[0]
    return first.split(";", 1)[0].strip().lower()


def is_html(content_type: str) -> bool:
    """Whether a page audit makes sense. An undeclared type counts as HTML."""
    kind = media_type(content_type)
    return not kind or kind in _HTML_TYPES


def has_textual_body(content_type: str, url: str) -> bool:
    """False for images, video, PDFs and downloads: their bytes are never parsed,
    so the crawler can stop at the headers instead of pulling the whole file."""
    kind = media_type(content_type)
    if not kind or any(marker in kind for marker in _TEXTUAL_MARKERS):
        return True
    path = url.split("?", 1)[0].lower()
    return path.endswith(_TEXTUAL_SUFFIXES) or bool(_GZIPPED_SITEMAP.search(path))


def decode_body(raw: bytes, content_type: str = "") -> str:
    _encoding, text = html_to_unicode(content_type, _gunzip(raw), auto_detect_fun=_guess_undeclared)
    return text


def _gunzip(raw: bytes) -> bytes:
    if not raw.startswith(_GZIP_MAGIC):
        return raw
    try:
        return gzip.GzipFile(fileobj=io.BytesIO(raw)).read(_MAX_GUNZIP_BYTES)
    except (OSError, EOFError, zlib.error):
        return raw


def _guess_undeclared(raw: bytes) -> str:
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError:
        return "cp1252"
    return "utf-8"


__all__ = ["decode_body", "has_textual_body", "header_value", "is_html", "media_type"]
