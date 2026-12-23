"""Read schema.org microdata and RDFa into the same shape as JSON-LD.

``{"@type": "Product", "offers": {"@type": "Offer", "price": "3"}}`` comes out
whichever syntax the page uses, so one set of rules validates all three.
Items from other vocabularies (``typeof="mw:File"``) are not structured data
for search engines and are left out.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

import bs4
from bs4 import BeautifulSoup

from .crawler_utils import _attr, document_base, normalize_text, resolve_url

Tag = bs4.element.Tag
Item = dict[str, Any]

_SCHEMA_NAME = re.compile(r"(schema:|(?:https?:)?//(?:www\.)?schema\.org/|schema\.org/)?([A-Za-z]\w*)")
_URL_ATTRS = ("href", "src", "data")
_TEXT_ATTRS = ("datetime", "value")
# Every item is listed on its own and inside its parents, so the output grows with
# the square of the nesting. Real markup stays under ten levels; past the limit an
# item is still listed, just not repeated inside its parent.
_MAX_NESTING = 12


def _schema_name(token: str, bare_allowed: bool) -> str:
    """``schema:Offer`` / ``https://schema.org/Offer`` -> ``Offer``; other vocabularies -> ``""``."""
    match = _SCHEMA_NAME.fullmatch(token)
    return match[2] if match and (match[1] or bare_allowed) else ""


def _schema_names(text: str, bare_allowed: bool) -> list[str]:
    names = (_schema_name(token, bare_allowed) for token in text.split())
    return [name for name in names if name]


def _in_schema_vocab(tag: Tag) -> bool:
    owner = tag if tag.has_attr("vocab") else tag.find_parent(attrs={"vocab": True})
    return isinstance(owner, Tag) and "schema.org" in _attr(owner, "vocab").lower()


@dataclass(frozen=True)
class _Syntax:
    scope_attr: str
    prop_attr: str
    id_attrs: tuple[str, ...]
    types: Callable[[Tag], list[str]]
    props: Callable[[Tag], list[str]]


_MICRODATA = _Syntax(
    scope_attr="itemscope",
    prop_attr="itemprop",
    id_attrs=("itemid", "href"),
    types=lambda tag: _schema_names(_attr(tag, "itemtype"), bare_allowed=False),
    props=lambda tag: _schema_names(_attr(tag, "itemprop"), bare_allowed=True),
)
_RDFA = _Syntax(
    scope_attr="typeof",
    prop_attr="property",
    id_attrs=("about", "resource", "href", "src"),
    types=lambda tag: _schema_names(_attr(tag, "typeof"), _in_schema_vocab(tag)),
    props=lambda tag: _schema_names(_attr(tag, "property"), _in_schema_vocab(tag)),
)


def _first_url(tag: Tag, names: Iterable[str], base_url: str) -> str:
    raw = next((_attr(tag, name) for name in names if _attr(tag, name).strip()), "")
    return resolve_url(base_url, raw) if raw else ""


def _new_item(tag: Tag, syntax: _Syntax, base_url: str) -> Item:
    types = syntax.types(tag)
    item: Item = {"@type": types[0] if len(types) == 1 else types} if types else {}
    item_id = _first_url(tag, syntax.id_attrs, base_url)
    return {**item, "@id": item_id} if item_id else item


def _plain_value(tag: Tag, base_url: str) -> str:
    if tag.has_attr("content"):
        return _attr(tag, "content").strip()
    text = next((_attr(tag, name).strip() for name in _TEXT_ATTRS if tag.has_attr(name)), "")
    return _first_url(tag, _URL_ATTRS, base_url) or text or normalize_text(tag.get_text())


def _add_value(item: Item, name: str, value: Any) -> None:
    """A repeated property becomes a list, as in JSON-LD."""
    if name not in item:
        item[name] = value
        return
    current = item[name]
    item[name] = [*current, value] if isinstance(current, list) else [current, value]


def _attachable_scopes(scopes: list[Tag], syntax: _Syntax) -> set[int]:
    """Ids of the scopes that may appear inside their parent item."""
    levels: dict[int, int] = {}
    for tag in scopes:  # document order: a parent is always seen before its children
        owner = tag.find_parent(attrs={syntax.scope_attr: True})
        level = levels.get(id(owner), 0) + 1
        levels[id(tag)] = level if level <= _MAX_NESTING else 1
    return {tag_id for tag_id, level in levels.items() if level > 1}


def _read_items(soup: BeautifulSoup, page_url: str, syntax: _Syntax) -> list[Item]:
    scopes = [tag for tag in soup.find_all(attrs={syntax.scope_attr: True}) if isinstance(tag, Tag)]
    if not scopes:
        return []
    base_url = document_base(page_url, soup)
    items = {id(tag): _new_item(tag, syntax, base_url) for tag in scopes}
    attachable = _attachable_scopes(scopes, syntax)
    for tag in soup.find_all(attrs={syntax.prop_attr: True}):
        owner = tag.find_parent(attrs={syntax.scope_attr: True})
        if owner is None or (id(tag) in items and id(tag) not in attachable):
            continue
        value = items[id(tag)] if id(tag) in items else _plain_value(tag, base_url)
        for name in syntax.props(tag):
            _add_value(items[id(owner)], name, value)
    return [item for item in items.values() if "@type" in item]


def microdata_items(soup: BeautifulSoup, page_url: str) -> list[Item]:
    return _read_items(soup, page_url, _MICRODATA)


def rdfa_items(soup: BeautifulSoup, page_url: str) -> list[Item]:
    return _read_items(soup, page_url, _RDFA)


__all__ = ["microdata_items", "rdfa_items"]
