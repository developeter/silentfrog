from __future__ import annotations

import asyncio
import re
from base64 import b64encode
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import bs4
from aiohttp import ClientTimeout  # type: ignore[import]  # aiohttp stubs missing
from bs4 import BeautifulSoup

from .crawl_http import _base_headers, _probe_following_redirects, affordable_probes
from .crawl_options import CrawlOptions
from .crawler_utils import _attr, document_base, normalize_text, resolve_url, safe_attr
from .heading_outline import HEADING_TAGS, heading_text
from .hreflang_codes import is_supported_hreflang
from .image_diagnostics import INFERRED_SIZES_PREFIX, MISSING_ALT_NOTE, format_hint_for_mime, responsive_label
from .link_status import link_status_note
from .page_decoding import header_value
from .robots_simulator import RobotsRules
from .serp_width import DESCRIPTION_SLOT, TITLE_SLOT, cut_to_slot, snippet_width
from .transport import open_crawl_session
from .web_hosts import is_same_site_host, public_suffix, site_label

Tag = bs4.element.Tag
NavigableString = bs4.element.NavigableString
_ALLOWED_TWITTER_CARDS = {"summary", "summary_large_image", "app", "player"}


@dataclass(slots=True)
class ImageInfo:
    src: str
    alt: str
    title: str
    mime: str
    actual_width: str
    actual_height: str
    size: str
    cache: str
    loading: str
    fetchpriority: str
    declared_width: str
    declared_height: str
    responsive: str
    sizes: str
    format_hint: str
    diagnostic: str

    def to_row(self) -> list[str]:
        return [
            self.src,
            self.alt,
            self.title,
            self.mime,
            self.actual_width,
            self.actual_height,
            self.size,
            self.cache,
            self.loading,
            self.fetchpriority,
            self.declared_width,
            self.declared_height,
            self.responsive,
            self.sizes,
            self.format_hint,
            self.diagnostic,
        ]


@dataclass(slots=True)
class LinkInfo:
    href: str
    anchor: str
    kind: str
    rel_display: str
    status: str
    status_note: str
    section: str
    heading: str
    tld: str

    def to_row(self) -> list[str]:
        return [
            self.href,
            self.anchor,
            self.kind,
            self.rel_display,
            self.status,
            self.status_note,
            self.section,
            self.heading,
            self.tld,
        ]


def _guess_image_mime(url: str) -> str:
    if not url:
        return "-"
    if url.startswith("data:image/"):
        prefix = url.split(",", 1)[0]
        return prefix[5:]
    parsed = urlparse(url)
    ext = parsed.path.lower().rsplit(".", 1)[-1] if "." in parsed.path else ""
    mapping = {
        "jpg": "image/jpeg",
        "jpeg": "image/jpeg",
        "png": "image/png",
        "gif": "image/gif",
        "webp": "image/webp",
        "svg": "image/svg+xml",
        "avif": "image/avif",
        "bmp": "image/bmp",
        "ico": "image/x-icon",
        "heic": "image/heic",
        "heif": "image/heif",
    }
    return mapping.get(ext, "-") if ext else "-"


def _normalize_fetchpriority(value: str) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    lowered = text.lower()
    mapping = {"high": "High", "low": "Low", "auto": "Auto"}
    if lowered in mapping:
        return mapping[lowered]
    truthy = {"true", "1", "yes"}
    falsy = {"false", "0", "no"}
    if lowered in truthy:
        return "True"
    if lowered in falsy:
        return "False"
    return text


def _normalize_loading(value: str) -> str:
    text = (value or "").strip().lower()
    mapping = {"lazy": "Lazy", "eager": "Eager", "auto": "Auto"}
    if not text:
        return ""
    return mapping.get(text, value.strip().title())


def _parse_dimension(value: str | None) -> int:
    text = (value or "").strip()
    return int(text) if text.isdigit() else 0


def _non_empty_attr(tag: Tag, *names: str) -> str:
    for name in names:
        value = (safe_attr(tag, name) or "").strip()
        if value:
            return value
    return ""


def _srcset_url(srcset: str, target_width: int = 0) -> str:
    candidates = _srcset_candidates(srcset)
    if not candidates:
        return ""
    if target_width:
        width_candidates = [candidate for candidate in candidates if candidate[1]]
        if width_candidates:
            return min(width_candidates, key=lambda item: abs(item[1] - target_width))[0]
    return candidates[-1][0]


# HTML spec: a candidate URL runs to the next whitespace, so commas inside it
# (image CDNs, data: URIs) do not separate candidates.
_SRCSET_CANDIDATE = re.compile(r"[\s,]*(\S*[^\s,])(?:,|\s+([^,]*)|$)")


def _srcset_entries(srcset: str) -> list[tuple[str, str]]:
    return [(match[1], (match[2] or "").strip().lower()) for match in _SRCSET_CANDIDATE.finditer(srcset)]


def _srcset_candidates(srcset: str) -> list[tuple[str, int]]:
    return [
        (url, int(descriptor[:-1]) if descriptor.endswith("w") and descriptor[:-1].isdigit() else 0)
        for url, descriptor in _srcset_entries(srcset)
    ]


def _srcset_descriptors(srcset: str) -> list[str]:
    return [descriptor for _url, descriptor in _srcset_entries(srcset) if descriptor]


def _picture_source_url(img: Tag, target_width: int) -> str:
    parent = img.parent
    if not isinstance(parent, Tag) or parent.name.lower() != "picture":
        return ""
    sources = [source for source in parent.find_all("source", recursive=False) if isinstance(source, Tag)]
    ordered = [source for source in sources if not _non_empty_attr(source, "media")]
    ordered.extend(source for source in sources if _non_empty_attr(source, "media"))
    for source in ordered:
        raw = _non_empty_attr(source, "srcset", "src", "data-srcset", "data-src")
        resolved = _srcset_url(raw, target_width)
        if resolved:
            return resolved
    return ""


def _picture_sources(img: Tag) -> list[Tag]:
    parent = img.parent
    if not isinstance(parent, Tag) or parent.name.lower() != "picture":
        return []
    return [source for source in parent.find_all("source", recursive=False) if isinstance(source, Tag)]


def _responsive_candidates(img: Tag) -> int:
    seen: set[str] = set()
    raw_values = [
        _non_empty_attr(img, "srcset"),
        _non_empty_attr(img, "data-srcset"),
    ]
    raw_values.extend(_non_empty_attr(source, "srcset", "data-srcset") for source in _picture_sources(img))
    for raw in raw_values:
        for candidate, _ in _srcset_candidates(raw):
            if candidate:
                seen.add(candidate)
    return len(seen)


def _image_sizes(img: Tag) -> str:
    sizes = _non_empty_attr(img, "sizes")
    if sizes:
        return sizes
    sources = _picture_sources(img)
    for source in sources:
        sizes = _non_empty_attr(source, "sizes")
        if sizes:
            return sizes
    media_values = [_non_empty_attr(source, "media") for source in sources]
    media_values = [value for value in media_values if value]
    if media_values:
        preview = "; ".join(media_values[:2])
        suffix = "; ..." if len(media_values) > 2 else ""
        return f"{INFERRED_SIZES_PREFIX}picture media ({preview}{suffix})"
    descriptor_values: list[str] = []
    raw_values = [
        _non_empty_attr(img, "srcset"),
        _non_empty_attr(img, "data-srcset"),
    ]
    raw_values.extend(_non_empty_attr(source, "srcset", "data-srcset") for source in sources)
    for raw in raw_values:
        descriptor_values.extend(_srcset_descriptors(raw))
    unique_descriptors = list(dict.fromkeys(descriptor_values))
    width_descriptors = [descriptor for descriptor in unique_descriptors if descriptor.endswith("w")]
    density_descriptors = [descriptor for descriptor in unique_descriptors if descriptor.endswith("x")]
    if width_descriptors:
        preview = ", ".join(width_descriptors[:3])
        suffix = ", ..." if len(width_descriptors) > 3 else ""
        return f"{INFERRED_SIZES_PREFIX}srcset widths ({preview}{suffix})"
    if density_descriptors:
        preview = ", ".join(density_descriptors[:3])
        suffix = ", ..." if len(density_descriptors) > 3 else ""
        return f"{INFERRED_SIZES_PREFIX}srcset densities ({preview}{suffix})"
    if _responsive_candidates(img) > 1:
        return f"{INFERRED_SIZES_PREFIX}multiple responsive candidates"
    return ""


def _image_src(base: str, img: Tag) -> str:
    """The real file behind an <img>. Lazy loaders put a tiny ``data:`` placeholder in
    ``src``; an image that only exists inline has no address to audit."""
    target_width = _parse_dimension(safe_attr(img, "width"))
    candidates = (
        *(_non_empty_attr(img, name) for name in ("src", "data-src", "data-original", "data-lazy-src")),
        _srcset_url(_non_empty_attr(img, "data-srcset"), target_width),
        _srcset_url(_non_empty_attr(img, "srcset"), target_width),
        _picture_source_url(img, target_width),
    )
    return next((resolve_url(base, url) for url in candidates if url and not url.startswith("data:")), "")


def _extract_meta(soup: BeautifulSoup) -> list[list[str]]:
    out: list[list[str]] = []
    if soup.title is not None:
        title_text = _page_title(soup)
        out.append(["title", title_text, str(len(title_text))])

    for raw_tag in soup.find_all("meta"):
        tag = raw_tag
        name = next((value for key in ("name", "property", "http-equiv", "itemprop") if (value := _attr(tag, key))), "")
        content_str = str(_attr(tag, "content"))
        if not name:
            charset = safe_attr(tag, "charset")
            if charset:
                name = "charset"
                content_str = charset
        out.append([name, content_str, str(len(content_str))])
    return out


def _extract_headers(soup: BeautifulSoup) -> list[list[str]]:
    out: list[list[str]] = []
    for tag in soup.find_all(HEADING_TAGS):
        out.append([tag.name, heading_text(tag)])
    return out


def _extract_images(page_url: str, soup: BeautifulSoup) -> list[list[str]]:
    rows: list[list[str]] = []
    base = document_base(page_url, soup)
    for tag in soup.find_all("img"):
        img = tag
        src = _image_src(base, img)
        if not src:
            continue
        mime = _guess_image_mime(src)
        info = ImageInfo(
            src=src,
            alt=safe_attr(img, "alt") or "",
            title=safe_attr(img, "title") or "",
            mime=mime,
            actual_width="",
            actual_height="",
            size="",
            cache="",
            loading=_normalize_loading(safe_attr(img, "loading") or ""),
            fetchpriority=_normalize_fetchpriority(safe_attr(img, "fetchpriority") or ""),
            declared_width=safe_attr(img, "width") or "",
            declared_height=safe_attr(img, "height") or "",
            responsive=responsive_label(_responsive_candidates(img)),
            sizes=_image_sizes(img),
            format_hint=format_hint_for_mime(mime),
            diagnostic="" if img.has_attr("alt") else MISSING_ALT_NOTE,
        )
        rows.append(info.to_row())
    return rows


def _link_section(tag: Tag) -> str:
    role_labels = {"navigation": "Navigation"}
    name_labels = {"nav": "Navigation", "header": "Header", "footer": "Footer", "aside": "Aside"}
    for ancestor in tag.parents:
        if not isinstance(ancestor, Tag):
            continue
        name = ancestor.name.lower()
        role = str(ancestor.get("role") or "").lower()
        label = role_labels.get(role) or name_labels.get(name)
        if label:
            return label
    return "Body"


def _links_with_heading(soup: BeautifulSoup) -> Iterator[tuple[Tag, str]]:
    """Every link with the text of the heading before it. One walk of the page:
    searching backwards from each link takes seconds on pages with thousands."""
    heading = ""
    for tag in soup.find_all([*HEADING_TAGS, "a"]):
        if tag.name != "a":
            heading = tag.get_text(" ", strip=True)
            continue
        if tag.has_attr("href"):
            yield tag, heading


def _content_type(headers: Any) -> str:
    return str(headers.get("Content-Type") or "").split(";", 1)[0].lower()


def _image_data_uri(raw: bytes, content_type: str) -> str:
    if not raw or len(raw) > 200_000 or not content_type.startswith("image/"):
        return ""
    return f"data:{content_type};base64,{b64encode(raw).decode()}"


def _decode_image_size(raw: bytes, content_type: str) -> tuple[int, int, str]:
    try:
        from io import BytesIO

        from PIL import Image  # type: ignore

        with Image.open(BytesIO(raw)) as image:
            width, height = image.size
            if content_type or not image.format:
                return int(width or 0), int(height or 0), content_type
            return int(width or 0), int(height or 0), f"image/{image.format.lower()}"
    except Exception:
        return 0, 0, content_type


async def _download_image(url: str, timeout: int) -> tuple[bytes, str]:
    async with open_crawl_session() as session:
        async with session.get(url, timeout=ClientTimeout(total=timeout)) as response:
            raw = await response.read()
            return raw, _content_type(response.headers)


async def _fetch_image_details(url: str, timeout: int = 5) -> tuple[int, int, int, str, str]:
    if not url:
        return 0, 0, 0, "-", ""
    try:
        raw, content_type = await _download_image(url, timeout)
        width, height, mime = _decode_image_size(raw, content_type)
        size_b = int(len(raw) or 0)
        return width, height, size_b, mime or "-", _image_data_uri(raw, mime or content_type)
    except Exception:
        return 0, 0, 0, "-", ""


def _social_issues(card: dict[str, Any], kind: str) -> list[str]:
    issues: list[str] = []
    if kind == "twitter":
        # X falls back to Open Graph: a missing title or image is already listed there.
        card_type = str(card.get("card") or "").lower()
        if card_type and card_type not in _ALLOWED_TWITTER_CARDS:
            issues.append(f"Unsupported twitter:card '{card_type}'")
    else:
        issues.extend(f"Missing {kind} {key}" for key in ("title", "description", "image") if not card.get(key))

    img_bytes = int(card.get("image_bytes") or 0)
    if img_bytes > 5 * 1024 * 1024:
        issues.append(f"{kind.title()} image over 5MB")
    width = int(card.get("image_width") or 0)
    height = int(card.get("image_height") or 0)
    if (width and width < 120) or (height and height < 120):
        issues.append(f"{kind.title()} image very small")
    return issues


async def _extract_social_cards(
    page_url: str, soup: BeautifulSoup, timeout: int = 5, *, download_images: bool = True
) -> dict[str, dict[str, Any]]:
    # OG/Twitter tags are parsed locally in every profile (H4); ``download_images``
    # gates only the extra HTTP requests that size the card images.
    def _tag_value(names: tuple[str, ...]) -> str:
        for tag in soup.find_all("meta"):
            prop = _attr(tag, "property").lower()
            name = _attr(tag, "name").lower()
            if prop in names or name in names:
                content = _attr(tag, "content").strip()
                if content:
                    return content
        return ""

    base = document_base(page_url, soup)
    og_image = _tag_value(("og:image",))
    tw_image = _tag_value(("twitter:image", "twitter:image:src"))

    og = {
        "title": _tag_value(("og:title",)),
        "description": _tag_value(("og:description",)),
        "image": resolve_url(base, og_image) if og_image else "",
        "site_name": _tag_value(("og:site_name",)),
        "url": _tag_value(("og:url",)) or page_url,
    }
    twitter = {
        "title": _tag_value(("twitter:title",)) or og["title"],
        "description": _tag_value(("twitter:description",)) or og["description"],
        "image": resolve_url(base, tw_image) if tw_image else og["image"],
        "site_name": _tag_value(("twitter:site", "twitter:creator")),
        "card": _tag_value(("twitter:card",)),
        "url": page_url,
    }

    async def _enrich(card: dict[str, Any]) -> None:
        if not card.get("image"):
            card.update({"image_width": 0, "image_height": 0, "image_bytes": 0, "image_type": "-"})
            return
        w, h, size_b, ctype, data_uri = await _fetch_image_details(card["image"], timeout=timeout)
        card.update(
            {
                "image_width": w,
                "image_height": h,
                "image_bytes": size_b,
                "image_type": ctype,
                "image_data": data_uri,
            }
        )

    if download_images and og["image"] == twitter["image"]:
        await _enrich(og)
        twitter.update({key: value for key, value in og.items() if key.startswith("image_")})
    elif download_images:
        await asyncio.gather(_enrich(og), _enrich(twitter))
    else:
        for card in (og, twitter):
            card.update({"image_width": 0, "image_height": 0, "image_bytes": 0, "image_type": "-"})
    og["issues"] = _social_issues(og, "open graph")
    twitter["issues"] = _social_issues(twitter, "twitter")
    return {"open_graph": og, "twitter": twitter}


def _link_kind(href: str, page_host: str) -> str:
    parsed = urlparse(href)
    if parsed.scheme not in {"http", "https"}:
        return "Other"  # mailto:, tel:, javascript:
    return "Internal" if is_same_site_host(parsed.netloc, page_host) else "External"


def _anchor_text(link: Tag, href: str) -> str:
    """What the link says; for a linked image that is the image's alt text."""
    text = normalize_text(" ".join(link.stripped_strings))
    if text:
        return text
    alts = normalize_text(" ".join(safe_attr(img, "alt") or "" for img in link.find_all("img")))
    return alts or _non_empty_attr(link, "aria-label", "title") or href


def _rel_display(link: Tag) -> str:
    raw: Any = link.get("rel")
    tokens = [str(token).lower() for token in raw if token] if isinstance(raw, list) else []
    if "nofollow" not in tokens and "follow" not in tokens:
        tokens.append("follow")
    return ", ".join(tokens)


def _extract_links(page_url: str, soup: BeautifulSoup) -> list[list[str]]:
    out: list[list[str]] = []
    base = document_base(page_url, soup)
    page_host = urlparse(page_url).netloc
    for link, heading in _links_with_heading(soup):
        href = resolve_url(base, safe_attr(link, "href") or "")
        if not href:
            continue
        info = LinkInfo(
            href=href,
            anchor=_anchor_text(link, href),
            kind=_link_kind(href, page_host),
            rel_display=_rel_display(link),
            status="",
            status_note="",
            section=_link_section(link),
            heading=heading,
            tld=public_suffix(href),
        )
        out.append(info.to_row())
    return out


def _update_link_statuses(rows: list[list[str]], statuses: Any) -> None:
    for row, status in zip(rows, statuses, strict=False):
        code = status if isinstance(status, int) else 0
        row[4] = str(code)
        row[5] = link_status_note(code)


# v3 G14: pseudo-links a crawler cannot follow — invisible to `_extract_links`
# (which only sees `<a href>`), same blind spot `structure_signals._link_counts`
# papers over by silently skipping "#"/"javascript:" hrefs. Sample descriptors
# are capped short; this is a cheap always-on local parse (H4), no heuristics
# beyond the five kinds below.
_PSEUDO_LINK_MAX_SAMPLES = 5
_PSEUDO_LINK_SAMPLE_TEXT_LEN = 40

_ANCHOR_PSEUDO_TRIGGERS: dict[str, Any] = {
    "anchor_no_href": lambda tag: "no href",
    "anchor_hash": lambda tag: 'href="#"',
    "anchor_javascript": lambda tag: f'href="{safe_attr(tag, "href") or ""}"',
}


def _classify_anchor_pseudo_link(tag: Tag) -> str | None:
    if not tag.has_attr("href"):
        # <a id="top"> / <a name="top"> is a jump target, not a link.
        return None if tag.has_attr("id") or tag.has_attr("name") else "anchor_no_href"
    href = (safe_attr(tag, "href") or "").strip()
    if href == "#":
        return "anchor_hash"
    if href.lower().startswith("javascript:"):
        return "anchor_javascript"
    return None


def _pseudo_link_descriptor(tag: Tag, trigger: str) -> str:
    text = normalize_text(" ".join(tag.stripped_strings))[:_PSEUDO_LINK_SAMPLE_TEXT_LEN]
    return f'{tag.name} {trigger} "{text}"' if text else f"{tag.name} {trigger}"


def _anchor_pseudo_links(soup: BeautifulSoup) -> list[tuple[str, str]]:
    findings: list[tuple[str, str]] = []
    for tag in soup.find_all("a"):
        if not isinstance(tag, Tag):
            continue
        kind = _classify_anchor_pseudo_link(tag)
        if kind is None:
            continue
        trigger = _ANCHOR_PSEUDO_TRIGGERS[kind](tag)
        findings.append((kind, _pseudo_link_descriptor(tag, trigger)))
    return findings


# A click handler on these is normal; it is a disguised link only when it navigates.
_CONTROL_TAGS = {
    "body",
    "button",
    "details",
    "form",
    "html",
    "input",
    "label",
    "option",
    "select",
    "summary",
    "textarea",
}
_NAVIGATION_RE = re.compile(r"\blocation\b|window\.open")


def _acts_as_link(tag: Tag) -> bool:
    return tag.name not in _CONTROL_TAGS or bool(_NAVIGATION_RE.search(_attr(tag, "onclick")))


def _onclick_pseudo_links(soup: BeautifulSoup) -> list[tuple[str, str]]:
    findings: list[tuple[str, str]] = []
    for tag in soup.find_all(True):
        if not isinstance(tag, Tag) or tag.name == "a" or not tag.has_attr("onclick") or not _acts_as_link(tag):
            continue
        findings.append(("onclick_element", _pseudo_link_descriptor(tag, "onclick")))
    return findings


def _role_link_pseudo_links(soup: BeautifulSoup) -> list[tuple[str, str]]:
    findings: list[tuple[str, str]] = []
    for tag in soup.find_all(True):
        if not isinstance(tag, Tag) or tag.name == "a":
            continue
        if (safe_attr(tag, "role") or "").strip().lower() != "link":
            continue
        if tag.find_parent("a") is not None:
            continue
        findings.append(("role_link", _pseudo_link_descriptor(tag, 'role="link"')))
    return findings


def extract_pseudo_links(soup: BeautifulSoup) -> dict[str, Any]:
    """Pure parse-time scan for links a crawler cannot follow (SF v24).

    Kinds: ``anchor_no_href``, ``anchor_hash``, ``anchor_javascript`` (all
    `<a>` variants invisible to href-based link extraction), plus
    ``onclick_element`` / ``role_link`` (non-`<a>` elements acting as links).
    Shape: ``{"counts": {kind: int}, "samples": {kind: [str, ...]}, "total": int}``.
    """
    findings = [*_anchor_pseudo_links(soup), *_onclick_pseudo_links(soup), *_role_link_pseudo_links(soup)]
    counts: dict[str, int] = {}
    samples: dict[str, list[str]] = {}
    for kind, descriptor in findings:
        counts[kind] = counts.get(kind, 0) + 1
        bucket = samples.setdefault(kind, [])
        if len(bucket) < _PSEUDO_LINK_MAX_SAMPLES:
            bucket.append(descriptor)
    return {"counts": counts, "samples": samples, "total": len(findings)}


def _meta_robots_value(headers: dict[str, str], soup: BeautifulSoup) -> str:
    """Every indexing directive Google applies to the page: search engines combine
    the ``X-Robots-Tag`` header(s) with ``robots`` / ``googlebot`` meta tags and
    honour the most restrictive, so none of them may hide the others."""
    directives = [
        directive
        for line in header_value(headers, "X-Robots-Tag").splitlines()
        for directive in _unscoped_directives(line)
    ]
    for meta in _extract_meta(soup):
        if (meta[0] or "").lower() in {"robots", "googlebot"}:
            directives.extend(part.strip() for part in meta[1].split(","))
    return ", ".join(dict.fromkeys(directive for directive in directives if directive))


_ROBOTS_USER_AGENT_PREFIX = re.compile(r"^\s*([\w\-/.]+)\s*:\s*(.*)$")
_VALUED_ROBOTS_DIRECTIVES = {"max-snippet", "max-image-preview", "max-video-preview", "unavailable_after"}


def _unscoped_directives(header_line: str) -> list[str]:
    """Directives of one ``X-Robots-Tag`` line that apply to Google, dropping the
    user-agent prefix: ``googlebot: noindex, otherbot: nofollow`` -> ``noindex``."""
    kept: list[str] = []
    applies = True
    for token in header_line.split(","):
        directive = token.strip()
        scoped = _ROBOTS_USER_AGENT_PREFIX.match(directive)
        if scoped and scoped.group(1).lower() not in _VALUED_ROBOTS_DIRECTIVES:
            applies = scoped.group(1).lower() == "googlebot"
            directive = scoped.group(2).strip()
        if applies:
            kept.append(directive)
    return kept


async def _check_canonical(
    page_url: str,
    soup: BeautifulSoup,
    timeout: int = 5,
    crawl_options: CrawlOptions | None = None,
    *,
    probe: bool = True,
    origin: str = "",
) -> tuple[str, bool, bool, str]:
    # The canonical tag is parsed locally in every profile (H4); ``probe`` gates
    # only the extra HTTP request that resolves the canonical target's status.
    links: list[str] = []
    for link_tag in soup.find_all("link", rel="canonical", href=True):
        href_val = _attr(link_tag, "href").strip()
        if href_val:
            links.append(href_val)
    has_multiple = len(links) > 1
    canonical_url = resolve_url(document_base(page_url, soup), links[0]) if links else ""
    is_self = canonical_url.rstrip("/") == page_url.rstrip("/")

    status = ""
    if canonical_url and probe:
        options = crawl_options or CrawlOptions.default()
        async with open_crawl_session(headers=_base_headers(options)) as sess:
            response = await _probe_following_redirects(sess, canonical_url, timeout, options, origin=origin)
            status = str(response.status)

    return canonical_url, is_self, has_multiple, status


async def _extract_hreflang(
    page_url: str,
    soup: BeautifulSoup,
    timeout: int = 5,
    crawl_options: CrawlOptions | None = None,
    *,
    probe: bool = True,
    origin: str = "",
) -> list[list[str]]:
    # hreflang tags are parsed locally in every profile (H4); ``probe`` gates the
    # per-alternate HTTP status check (parse-only profiles report status "-").
    alternates: list[tuple[str, str]] = []
    base = document_base(page_url, soup)
    for tag in soup.find_all("link", rel="alternate", hreflang=True, href=True):
        lang_val = _attr(tag, "hreflang").strip()
        href_val = _attr(tag, "href").strip()
        if not lang_val or not href_val:
            continue
        alternates.append((lang_val, resolve_url(base, href_val)))
    alternates = list(dict.fromkeys(alternates))

    statuses: dict[str, str] = {}
    if probe:
        statuses = await _probe_hreflang_statuses({href for _, href in alternates}, timeout, crawl_options, origin)
    return [
        [
            lang,
            href,
            statuses.get(href, "-"),
            "Yes" if is_supported_hreflang(lang) else "No",
            "Yes" if href.rstrip("/") == page_url.rstrip("/") else "No",
        ]
        for lang, href in alternates
    ]


async def _probe_hreflang_statuses(
    hrefs: set[str], timeout: int, crawl_options: CrawlOptions | None, origin: str
) -> dict[str, str]:
    options = crawl_options or CrawlOptions.default()
    targets = affordable_probes(sorted(hrefs), options, origin=origin)
    async with open_crawl_session(headers=_base_headers(options)) as sess:
        probes = (_probe_following_redirects(sess, href, timeout, options, origin=origin) for href in targets)
        responses = await asyncio.gather(*probes)
    return {href: str(response.status) for href, response in zip(targets, responses, strict=True)}


@dataclass(frozen=True, slots=True)
class AiAuditAgent:
    label: str
    token: str
    applies_google_search_controls: bool = False
    training_only: bool = False  # blocking it does not affect search or AI answers


_AI_AGENTS = (
    AiAuditAgent("GPTBot", "gptbot", training_only=True),
    AiAuditAgent("ChatGPT-User", "chatgpt-user"),
    AiAuditAgent("OAI-SearchBot", "oai-searchbot"),
    AiAuditAgent("ClaudeBot", "claudebot", training_only=True),
    AiAuditAgent("Claude-User", "claude-user"),
    AiAuditAgent("Claude-SearchBot", "claude-searchbot"),
    AiAuditAgent("PerplexityBot", "perplexitybot"),
    AiAuditAgent("Perplexity-User", "perplexity-user"),
    AiAuditAgent("MistralAI-Index", "mistralai-index"),
    AiAuditAgent("Googlebot", "googlebot", applies_google_search_controls=True),
    AiAuditAgent("Google-Extended", "google-extended", training_only=True),
    AiAuditAgent("Applebot-Extended", "applebot-extended", training_only=True),
    AiAuditAgent("Amazonbot", "amazonbot", training_only=True),
    AiAuditAgent("Bytespider", "bytespider", training_only=True),
    AiAuditAgent("CCBot", "ccbot", training_only=True),
    AiAuditAgent("Meta-ExternalAgent", "meta-externalagent", training_only=True),
    AiAuditAgent("Meta-WebIndexer", "meta-webindexer"),
    AiAuditAgent("DuckAssistBot", "duckassistbot"),
    AiAuditAgent("cohere-ai", "cohere-ai", training_only=True),
)

TRAINING_ONLY_AGENT_TOKENS = frozenset(agent.token for agent in _AI_AGENTS if agent.training_only)

_AI_NONSTANDARD_DIRECTIVES = {"noai", "noimageai"}
_GOOGLE_SEARCH_CONTROLS = {"noindex", "nosnippet"}


def _meta_directives(meta_robots: str) -> set[str]:
    return {directive.strip().lower() for directive in str(meta_robots or "").split(",") if directive.strip()}


def _robot_access(rules: RobotsRules, agent_token: str, page_url: str) -> tuple[bool, list[str]]:
    """Per-agent robots verdict via the single live engine (H3). Returns
    ``(allowed, [blocking pattern] | [])`` — the pattern feeds the Bot Matrix
    notes. RFC 9309 wildcards/anchors + longest-match now apply, where the
    v1.x prefix matcher silently missed ``*``/``$`` rules."""
    result = rules.evaluate(agent_token, page_url)
    if result.allowed:
        return True, []
    pattern = result.winning_rule.pattern if result.winning_rule else ""
    return False, ([pattern] if pattern else [])


def _ai_nonstandard_directives(directives: set[str]) -> list[str]:
    return [directive for directive in sorted(directives) if directive in _AI_NONSTANDARD_DIRECTIVES]


def _parse_max_snippet_limit(directive: str) -> int | None:
    key, _sep, value = directive.partition(":")
    if key != "max-snippet":
        return None
    normalized_value = value.strip()
    if normalized_value == "-1":
        return None
    return int(normalized_value) if normalized_value.lstrip("-").isdigit() else None


def _google_search_controls(directives: set[str]) -> list[str]:
    controls = [directive for directive in sorted(directives) if directive in _GOOGLE_SEARCH_CONTROLS]
    snippet_controls = [
        directive
        for directive in sorted(directives)
        if (limit := _parse_max_snippet_limit(directive)) is not None and limit >= 0
    ]
    if "none" in directives:
        controls.append("none")
    return list(dict.fromkeys(controls + snippet_controls))


def _ai_verdict(robots_ok: bool, controls: list[str]) -> str:
    if not robots_ok:
        return "Blocked"
    if controls:
        return "Limited"
    return "Allowed"


def _ai_notes(
    robots_ok: bool,
    disallows: list[str],
    nonstandard_directives: list[str],
    controls: list[str],
) -> str:
    notes: list[str] = []
    if not robots_ok and disallows:
        notes.append(f"Blocked by robots.txt: {', '.join(disallows)}")
    if nonstandard_directives:
        notes.append(f"Nonstandard directives detected: {', '.join(nonstandard_directives)}")
    if controls:
        notes.append(f"Google search controls: {', '.join(controls)}")
    return "; ".join(notes) or "No explicit AI restrictions detected"


def _ai_crawl_matrix(rules: RobotsRules, meta_robots: str, page_url: str) -> list[list[str]]:
    directives = _meta_directives(meta_robots)
    nonstandard_directives = _ai_nonstandard_directives(directives)
    google_controls = _google_search_controls(directives)
    ai_directive_text = ", ".join(nonstandard_directives) or "-"
    out: list[list[str]] = []
    for agent in _AI_AGENTS:
        disallows: list[str]
        robots_ok, disallows = _robot_access(rules, agent.token, page_url)
        controls = google_controls if agent.applies_google_search_controls else []
        search_control_text = ", ".join(controls) or "-"
        verdict = _ai_verdict(robots_ok, controls)
        out.append(
            [
                agent.label,
                agent.token,
                "Yes" if robots_ok else "No",
                ai_directive_text,
                search_control_text,
                verdict,
                _ai_notes(robots_ok, disallows, nonstandard_directives, controls),
            ]
        )
    return out


def _page_title(soup: BeautifulSoup) -> str:
    return normalize_text(soup.title.get_text()) if isinstance(soup.title, Tag) else ""


async def _to_data_uri(img_url: str) -> str:
    try:
        async with open_crawl_session() as session:
            async with session.get(img_url, timeout=5) as response:
                if response.status != 200:
                    return img_url
                raw = await response.read()
                from io import BytesIO

                from PIL import Image, ImageDraw  # type: ignore[import]  # pillow stubs missing

                with Image.open(BytesIO(raw)).convert("RGBA") as image:
                    image = image.resize(
                        (16, 16), Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS
                    )
                    mask = Image.new("L", (16, 16), 0)
                    ImageDraw.Draw(mask).ellipse((0, 0, 16, 16), fill=255)
                    image.putalpha(mask)
                    buffer = BytesIO()
                    image.save(buffer, format="PNG")
                    raw = buffer.getvalue()
                return f"data:image/png;base64,{b64encode(raw).decode()}"
    except Exception:
        return img_url


async def _make_serp_snippet(soup: BeautifulSoup, page_url: str) -> dict[str, str]:
    parsed = urlparse(page_url)
    domain = parsed.netloc

    site_name = ""
    og_site = soup.find("meta", property="og:site_name")
    if isinstance(og_site, Tag):
        site_name = _attr(og_site, "content").strip()
    site_name = site_name or site_label(page_url)

    path_part = parsed.path.strip("/").replace("/", " • ")
    breadcrumb = f"{domain} • {path_part}" if path_part else domain

    desc_tag = soup.find("meta", attrs={"name": "description"}) or soup.find("meta", property="og:description")
    raw_desc = ""
    if isinstance(desc_tag, Tag):
        raw_desc = _attr(desc_tag, "content").strip()

    # Asking the site itself, not a third-party favicon service, keeps the list of
    # audited domains on this machine.
    favicon = resolve_url(page_url, "/favicon.ico")
    favicon_tag = soup.find("link", rel=lambda val: isinstance(val, str) and "icon" in val.lower())
    if isinstance(favicon_tag, Tag):
        href_val = _attr(favicon_tag, "href").strip()
        if href_val:
            favicon = resolve_url(document_base(page_url, soup), href_val)

    return {
        "title": cut_to_slot(_page_title(soup), TITLE_SLOT),
        "description": cut_to_slot(raw_desc, DESCRIPTION_SLOT),
        "url": page_url,
        "site_name": site_name,
        "favicon": await _to_data_uri(favicon),
        "breadcrumb": breadcrumb,
    }


def _title_audit(title: str, headers: list[list[str]]) -> dict[str, str]:
    h1_text = next((h[1] for h in headers if h and h[0].lower() == "h1"), "")
    length = len(title)
    pixels = snippet_width(title, TITLE_SLOT)
    return {
        "too_long": "Yes" if length > 60 else "No",
        "too_short": "Yes" if length < 30 else "No",
        "px_over": "Yes" if pixels > TITLE_SLOT.max_px else "No",
        "px_under": "Yes" if pixels < TITLE_SLOT.min_px else "No",
        "equals_h1": "Yes" if title.strip().lower() == h1_text.strip().lower() else "No",
        "missing": "Yes" if not title else "No",
        "px_len": str(pixels),
        "char_len": str(length),
    }
