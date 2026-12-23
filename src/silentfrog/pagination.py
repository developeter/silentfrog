"""Recognise the pages of one paginated list from their addresses.

Google does not expect ``/blog/``, ``/blog/2/`` and ``/blog?page=3`` to have
titles or descriptions of their own.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from urllib.parse import parse_qsl, urlencode, urlparse

_PAGE_PARAMS = frozenset({"page", "paged", "pg"})
_PAGE_FOLDER = re.compile(r"/(?:page|pagina|seite)[/-]?\d+$", re.IGNORECASE)
_BARE_NUMBER = re.compile(r"/\d{1,4}$")


def _without_page_marker(url: str) -> str:
    parsed = urlparse(url)
    query = [(name, value) for name, value in parse_qsl(parsed.query) if not _is_page_param(name, value)]
    path = _PAGE_FOLDER.sub("", parsed.path.rstrip("/"))
    return parsed._replace(path=path, query=urlencode(query)).geturl()


def _is_page_param(name: str, value: str) -> bool:
    return name.lower() in _PAGE_PARAMS and value.isdigit()


def first_of_each_sequence(urls: Sequence[str]) -> list[str]:
    """``urls`` with every paginated list reduced to its first member.

    ``/blog/2`` belongs to ``/blog`` only when ``/blog`` is in ``urls`` too: on its
    own, a number at the end may as well be a product id.
    """
    keys = {url: _without_page_marker(url) for url in urls}
    known = set(keys.values())
    first: dict[str, str] = {}
    for url in sorted(urls, key=lambda item: (len(item), item)):
        parent = _BARE_NUMBER.sub("", keys[url])
        first.setdefault(parent if parent in known else keys[url], url)
    return list(first.values())


__all__ = ["first_of_each_sequence"]
