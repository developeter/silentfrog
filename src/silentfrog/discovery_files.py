"""Discovery files used by AI engines and standard crawlers.

Probes the three "AI discovery" files (llms.txt, llms-full.txt,
.well-known/ai.json) plus the standard sitemap.xml. All four feed
positive INFO signals into the AI Visibility check list: absent =>
"info" (mapped to "good"), present => "good". Per Google's AI
Optimization Guide, none of these are required for Google AI surfaces,
so warnings/criticals are never emitted from this module.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlparse

import aiohttp
from aiohttp import ClientTimeout

from .crawl_http import _base_headers, _scoped_extra_headers
from .crawl_options import CrawlOptions
from .crawl_types import AiVisibilityCheck
from .transport import open_crawl_session

_BODY_EXCERPT_LIMIT = 400
_DEFAULT_TIMEOUT = 8


# v2.0 H4: site-wide discovery (robots/sitemap/llms.txt/ai.json) is fetched ONCE
# per origin per crawl, in every profile. A crawl activates ``discovery_scope``;
# concurrent pages of one origin then share a single in-flight fetch.
_active_discovery_cache: ContextVar[DiscoveryCache | None] = ContextVar("silentfrog_discovery_cache", default=None)


class DiscoveryCache:
    """Per-origin single-flight cache for ``fetch_discovery_files``. Concurrent
    pages of the same origin await the first fetch's future instead of each
    issuing their own discovery requests."""

    def __init__(self) -> None:
        self._by_origin: dict[str, asyncio.Future[DiscoveryPayload]] = {}

    async def get(self, origin: str, fetch: Callable[[], Awaitable[DiscoveryPayload]]) -> DiscoveryPayload:
        future = self._by_origin.get(origin)
        if future is not None:
            return await future
        future = asyncio.get_running_loop().create_future()
        self._by_origin[origin] = future  # set before awaiting: no race on a single loop
        try:
            future.set_result(await fetch())
        except Exception:  # noqa: BLE001 — degrade to empty; never poison the origin or crash the crawl
            future.set_result(DiscoveryPayload.empty())
        return await future

    @property
    def origin_count(self) -> int:
        return len(self._by_origin)


@contextmanager
def discovery_scope() -> Iterator[DiscoveryCache]:
    """Activate per-origin discovery caching for the enclosed crawl."""
    cache = DiscoveryCache()
    token = _active_discovery_cache.set(cache)
    try:
        yield cache
    finally:
        _active_discovery_cache.reset(token)


@dataclass(frozen=True)
class DiscoveryEntry:
    """One discovery file: where we looked, what came back."""

    url: str
    status: int
    present: bool
    body_excerpt: str
    parsed: Mapping[str, Any] = field(default_factory=dict)
    source: str = ""  # "fetch", "robots-sitemap", "root-sitemap"


def _empty_entry(url: str = "") -> DiscoveryEntry:
    return DiscoveryEntry(url=url, status=0, present=False, body_excerpt="", parsed={}, source="")


@dataclass(frozen=True)
class DiscoveryPayload:
    llms_txt: DiscoveryEntry = field(default_factory=_empty_entry)
    llms_full_txt: DiscoveryEntry = field(default_factory=_empty_entry)
    well_known_ai_json: DiscoveryEntry = field(default_factory=_empty_entry)
    sitemap: DiscoveryEntry = field(default_factory=_empty_entry)

    @classmethod
    def empty(cls) -> DiscoveryPayload:
        return cls()

    def to_dict(self) -> dict[str, Any]:
        return {
            "llms_txt": _entry_to_dict(self.llms_txt),
            "llms_full_txt": _entry_to_dict(self.llms_full_txt),
            "well_known_ai_json": _entry_to_dict(self.well_known_ai_json),
            "sitemap": _entry_to_dict(self.sitemap),
        }

    @classmethod
    def from_raw(cls, value: Any) -> DiscoveryPayload:
        if not isinstance(value, Mapping):
            return cls.empty()
        return cls(
            llms_txt=_entry_from_raw(value.get("llms_txt")),
            llms_full_txt=_entry_from_raw(value.get("llms_full_txt")),
            well_known_ai_json=_entry_from_raw(value.get("well_known_ai_json")),
            sitemap=_entry_from_raw(value.get("sitemap")),
        )


def _entry_to_dict(entry: DiscoveryEntry) -> dict[str, Any]:
    return {
        "url": entry.url,
        "status": entry.status,
        "present": entry.present,
        "body_excerpt": entry.body_excerpt,
        "parsed": dict(entry.parsed),
        "source": entry.source,
    }


def _entry_from_raw(value: Any) -> DiscoveryEntry:
    if not isinstance(value, Mapping):
        return _empty_entry()
    parsed = value.get("parsed")
    return DiscoveryEntry(
        url=str(value.get("url", "")),
        status=int(value.get("status", 0) or 0),
        present=bool(value.get("present", False)),
        body_excerpt=str(value.get("body_excerpt", "")),
        parsed=dict(parsed) if isinstance(parsed, Mapping) else {},
        source=str(value.get("source", "")),
    )


def _site_root(base_url: str) -> str:
    parsed = urlparse(base_url)
    if not parsed.scheme or not parsed.netloc:
        return ""
    return f"{parsed.scheme}://{parsed.netloc}/"


def _discovery_urls(site_root: str) -> dict[str, str]:
    return {
        "llms_txt": urljoin(site_root, "/llms.txt"),
        "llms_full_txt": urljoin(site_root, "/llms-full.txt"),
        "well_known_ai_json": urljoin(site_root, "/.well-known/ai.json"),
    }


def _sitemap_urls_from_robots(robots_map: Mapping[str, Any]) -> list[str]:
    found: list[str] = []
    for directives in robots_map.values():
        if not isinstance(directives, (list, tuple)):
            continue
        for pair in directives:
            if not isinstance(pair, (list, tuple)) or len(pair) < 2:
                continue
            key, value = str(pair[0]).strip().lower(), str(pair[1]).strip()
            if key == "sitemap" and value:
                found.append(value)
    # dedupe preserving order
    return list(dict.fromkeys(found))


def _is_html_page(body: str) -> bool:
    """None of the discovery files is HTML: a site that answers 200 with its
    home or "not found" page for any path does not have the file."""
    return body[:200].lstrip("\ufeff \t\r\n").lower().startswith(("<!doctype html", "<html"))


async def _probe(
    session: aiohttp.ClientSession,
    url: str,
    timeout: int,
    parser: str,
    extra: Mapping[str, str] | None = None,
) -> DiscoveryEntry:
    if not url:
        return _empty_entry()
    try:
        async with session.get(
            url, headers=extra or None, timeout=ClientTimeout(total=timeout), allow_redirects=True
        ) as response:
            status = int(response.status)
            text = await response.text("utf-8", errors="ignore")
    except Exception:
        return DiscoveryEntry(url=url, status=0, present=False, body_excerpt="", parsed={}, source="fetch")
    body = text.strip()
    present = 200 <= status < 300 and bool(body) and not _is_html_page(body)
    excerpt = body[:_BODY_EXCERPT_LIMIT]
    parsed = _parse_body(text, parser) if present else {}
    return DiscoveryEntry(url=url, status=status, present=present, body_excerpt=excerpt, parsed=parsed, source="fetch")


def _parse_body(text: str, parser: str) -> Mapping[str, Any]:
    if parser == "json":
        try:
            value = json.loads(text)
        except Exception:
            return {}
        return value if isinstance(value, Mapping) else {}
    if parser == "llms-txt":
        return _parse_llms_txt(text)
    return {}


@dataclass
class _LlmsTxtParseState:
    """Mutable accumulator for :func:`_parse_llms_txt`'s single line-by-line
    pass — kept as a small dataclass so the per-line dispatcher can use plain
    guard clauses instead of nesting the section-bookkeeping inside the
    heading branch (code-shape nesting cap)."""

    title: str = ""
    headings: list[str] = field(default_factory=list)
    summary_present: bool = False
    section_link_counts: list[int] = field(default_factory=list)
    malformed_bullets: int = 0
    in_section: bool = False
    current_links: int = 0


_LINK_BULLET_RE = re.compile(r"\[[^\]]+\]\([^)\s]+\)|https?://|: /")


def _looks_like_link_bullet(bullet: str) -> bool:
    """The ``- [Label](URL)`` link of the convention, or a bare ``- Label: URL``."""
    return bool(_LINK_BULLET_RE.search(bullet))


def _start_llms_txt_section(state: _LlmsTxtParseState, heading: str) -> None:
    if state.in_section:
        state.section_link_counts.append(state.current_links)
    state.headings.append(heading)
    state.in_section = True
    state.current_links = 0


def _consume_llms_txt_bullet(state: _LlmsTxtParseState, bullet: str) -> None:
    if _looks_like_link_bullet(bullet):
        state.current_links += 1
        return
    state.malformed_bullets += 1


def _consume_llms_txt_line(state: _LlmsTxtParseState, stripped: str) -> None:
    if stripped.startswith("# ") and not state.title:
        state.title = stripped[2:].strip()
        return
    if stripped.startswith("## "):
        _start_llms_txt_section(state, stripped[3:].strip())
        return
    if stripped.startswith(">") and not state.in_section:
        state.summary_present = True
        return
    if stripped.startswith(("- ", "* ")) and state.in_section:
        _consume_llms_txt_bullet(state, stripped)


def _parse_llms_txt(text: str) -> Mapping[str, Any]:
    """Light-touch llms.txt parser: title, headings, plus llmstxt.org
    conformance signals (add-only: ``summary_present``, per-section
    ``section_link_counts``, ``malformed_bullets``).

    The current llms.txt spec is an unofficial Markdown convention. We do
    not attempt full parsing — only enough to confirm the file is genuine
    content (not an HTML 404 page returned with 200) and to gauge whether
    it follows the llmstxt.org shape: an H1 title, a blockquote summary
    before the first H2, and H2 sections whose bullet lines are link
    entries (``- [Label](URL): description``).
    """
    state = _LlmsTxtParseState()
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped:
            continue
        _consume_llms_txt_line(state, stripped)
    if state.in_section:
        state.section_link_counts.append(state.current_links)
    return {
        "title": state.title,
        "headings": state.headings[:10],
        "summary_present": state.summary_present,
        "section_link_counts": state.section_link_counts,
        "malformed_bullets": state.malformed_bullets,
    }


async def fetch_discovery_files(
    base_url: str,
    robots_map: Mapping[str, Any] | None = None,
    timeout: int = _DEFAULT_TIMEOUT,
    crawl_options: CrawlOptions | None = None,
    origin: str = "",
) -> DiscoveryPayload:
    """Probe the four discovery files in parallel.

    Returns an empty payload when ``base_url`` is unparseable; never
    raises. All four checks treat absence as INFO (positive when present,
    neutral when missing) — see §1.5 of docs/geo_roadmap.md.

    ``origin`` is the audited origin allowed to receive the user's custom
    headers / Cookie (defaults to ``base_url``'s own origin); a robots.txt
    ``Sitemap:`` on any other origin is fetched without them (D1).
    """
    site_root = _site_root(base_url)
    if not site_root:
        return DiscoveryPayload.empty()
    cache = _active_discovery_cache.get()
    if cache is None:
        return await _fetch_discovery_uncached(site_root, robots_map, timeout, crawl_options, origin)
    # Keyed by origin (site_root): fetched once per origin within a crawl scope.
    return await cache.get(
        site_root,
        lambda: _fetch_discovery_uncached(site_root, robots_map, timeout, crawl_options, origin),
    )


async def _fetch_discovery_uncached(
    site_root: str,
    robots_map: Mapping[str, Any] | None,
    timeout: int,
    crawl_options: CrawlOptions | None,
    origin: str = "",
) -> DiscoveryPayload:
    urls = _discovery_urls(site_root)
    options = crawl_options or CrawlOptions.default()
    origin = origin or site_root

    def extra(target: str) -> dict[str, str]:
        return _scoped_extra_headers(options, origin, target)

    sitemap_candidates = _sitemap_urls_from_robots(robots_map or {})
    sitemap_target, sitemap_source = _resolve_sitemap_target(site_root, sitemap_candidates)

    # Module contract: never raises. The individual probes are exception-safe, but
    # session/connector construction is not — degrade the whole origin to empty so
    # a discovery failure never crashes a page audit (and never poisons the cache).
    try:
        async with open_crawl_session(headers=_base_headers(options)) as session:
            llms, llms_full, well_known, sitemap_entry = await asyncio.gather(
                _probe(session, urls["llms_txt"], timeout, "llms-txt", extra(urls["llms_txt"])),
                _probe(session, urls["llms_full_txt"], timeout, "llms-txt", extra(urls["llms_full_txt"])),
                _probe(session, urls["well_known_ai_json"], timeout, "json", extra(urls["well_known_ai_json"])),
                _sitemap_entry(
                    session, sitemap_target, sitemap_source, sitemap_candidates, timeout, extra(sitemap_target)
                ),
            )
    except Exception:  # noqa: BLE001 — discovery is best-effort; degrade to empty
        return DiscoveryPayload.empty()

    return DiscoveryPayload(
        llms_txt=llms,
        llms_full_txt=llms_full,
        well_known_ai_json=well_known,
        sitemap=sitemap_entry,
    )


def _resolve_sitemap_target(site_root: str, candidates: list[str]) -> tuple[str, str]:
    """Pick the URL to probe and remember where the hint came from."""
    if candidates:
        return candidates[0], "robots-sitemap"
    return urljoin(site_root, "/sitemap.xml"), "root-sitemap"


async def _sitemap_entry(
    session: aiohttp.ClientSession,
    target_url: str,
    source: str,
    robots_candidates: list[str],
    timeout: int,
    extra: Mapping[str, str],
) -> DiscoveryEntry:
    entry = await _probe(session, target_url, timeout, "", extra)
    parsed = {"robots_sitemap_count": len(robots_candidates), "robots_sitemap_urls": robots_candidates}
    return DiscoveryEntry(
        url=entry.url,
        status=entry.status,
        present=entry.present,
        body_excerpt=entry.body_excerpt,
        parsed=parsed,
        source=source,
    )


_CHECK_MESSAGES = {
    "access_llms_txt": (
        "llms.txt declares AI crawler entry points",
        "Publish an llms.txt with site policies and entry points; useful for Anthropic, "
        "Perplexity, and OpenAI surfaces. Not required by Google.",
    ),
    "access_llms_full_txt": (
        "llms-full.txt extends llms.txt with the structured content map",
        "Publish llms-full.txt as the long-form companion to llms.txt; useful for non-Google AI engines. "
        "Not required by Google.",
    ),
    "access_well_known_ai_json": (
        ".well-known/ai.json publishes a machine-readable AI access policy",
        "Publish /.well-known/ai.json if you want to expose an explicit AI access policy. Not required by Google.",
    ),
    "access_sitemap": (
        "A sitemap.xml is discoverable",
        "Publish a sitemap.xml and reference it from robots.txt for standard crawlability hygiene.",
    ),
}


def _info_or_good(present: bool) -> str:
    return "good" if present else "info"


def _llms_detail(entry: DiscoveryEntry) -> str:
    if not entry.present:
        return f"URL: {entry.url or '-'}; Status: {entry.status}; Present: No."
    title = entry.parsed.get("title") if isinstance(entry.parsed, Mapping) else ""
    return f"URL: {entry.url}; Status: {entry.status}; Present: Yes; Title: {title or '-'}."


def _ai_json_detail(entry: DiscoveryEntry) -> str:
    if not entry.present:
        return f"URL: {entry.url or '-'}; Status: {entry.status}; Present: No."
    keys = sorted(entry.parsed.keys()) if isinstance(entry.parsed, Mapping) else []
    keys_preview = ", ".join(keys[:6]) or "-"
    return f"URL: {entry.url}; Status: {entry.status}; Present: Yes; Top-level keys: {keys_preview}."


def _sitemap_detail(entry: DiscoveryEntry) -> str:
    parsed = entry.parsed if isinstance(entry.parsed, Mapping) else {}
    robots_count = int(parsed.get("robots_sitemap_count", 0) or 0)
    source_label = "robots.txt" if entry.source == "robots-sitemap" else "site root"
    return (
        f"Source: {source_label}; Robots sitemap directives: {robots_count}; "
        f"URL: {entry.url or '-'}; Status: {entry.status}; Present: {'Yes' if entry.present else 'No'}."
    )


def _check_for(key: str, entry: DiscoveryEntry, detail: str) -> AiVisibilityCheck:
    title, recommendation = _CHECK_MESSAGES[key]
    return AiVisibilityCheck(
        area="Access",
        check=title,
        status=_info_or_good(entry.present),
        details=detail,
        recommendation=recommendation,
        key=key,
    )


def build_discovery_checks(payload: DiscoveryPayload) -> list[AiVisibilityCheck]:
    """Build the AI Visibility rows for the discovery files: the four
    presence rows, plus an llms.txt conformance row when the file is
    present and was parsed by the widened parser (v3 G10)."""
    checks = [
        _check_for("access_llms_txt", payload.llms_txt, _llms_detail(payload.llms_txt)),
        _check_for("access_llms_full_txt", payload.llms_full_txt, _llms_detail(payload.llms_full_txt)),
        _check_for(
            "access_well_known_ai_json",
            payload.well_known_ai_json,
            _ai_json_detail(payload.well_known_ai_json),
        ),
        _check_for("access_sitemap", payload.sitemap, _sitemap_detail(payload.sitemap)),
    ]
    conformance = _llms_txt_conformance_check(payload.llms_txt)
    if conformance is not None:
        checks.append(conformance)
    return checks


_LLMS_TXT_CONFORMANCE_KEY = "access_llms_txt_conformance"


def _llms_txt_conformance_check(entry: DiscoveryEntry) -> AiVisibilityCheck | None:
    """llms.txt CONFORMANCE (not presence — see ``access_llms_txt``): emitted
    only when llms.txt is present AND its ``parsed`` dict carries the widened
    keys. A pre-widening blob (old crawl history) has no ``summary_present``
    key — its conformance is unknown, not "bad", so we skip emission rather
    than guess (§1.5-adjacent: don't invent a defect from missing data)."""
    if not entry.present:
        return None
    parsed = entry.parsed if isinstance(entry.parsed, Mapping) else {}
    if "summary_present" not in parsed:
        return None
    problems = _llms_txt_conformance_problems(parsed)
    return AiVisibilityCheck(
        area="Access",
        check="llms.txt follows the llmstxt.org conventions",
        status="warning" if problems else "good",
        details=_llms_txt_conformance_detail(parsed, problems),
        recommendation=_llms_txt_conformance_recommendation(problems),
        key=_LLMS_TXT_CONFORMANCE_KEY,
    )


def _llms_txt_conformance_problems(parsed: Mapping[str, Any]) -> list[str]:
    problems: list[str] = []
    if not str(parsed.get("title", "")).strip():
        problems.append("missing H1 title")
    if not parsed.get("summary_present"):
        problems.append("missing blockquote summary")
    counts = parsed.get("section_link_counts")
    empty_sections = sum(1 for count in counts if not count) if isinstance(counts, list) else 0
    if empty_sections:
        problems.append(f"{empty_sections} section(s) with no linked entries")
    return problems


def _llms_txt_conformance_detail(parsed: Mapping[str, Any], problems: list[str]) -> str:
    if problems:
        base = f"Conformance gaps: {'; '.join(problems)}."
    else:
        section_count = len(parsed.get("headings") or [])
        base = f"Title, summary, and {section_count} linked section(s) all conform."
    malformed = int(parsed.get("malformed_bullets", 0) or 0)
    if malformed:
        base += f" {malformed} bullet line(s) are not shaped as `- [Label](URL): description` links."
    return base


def _llms_txt_conformance_recommendation(problems: list[str]) -> str:
    if not problems:
        return "Keep following the llmstxt.org conventions as the site grows."
    return (
        "Follow the llmstxt.org conventions: an H1 title, a blockquote summary, and H2 sections "
        "whose bullet lines are `- [Label](URL): description` links."
    )


# v2.0 V11 — per-agent .well-known/ai.json policy parsing.
_ALLOW_WORDS = {"allow", "allowed", "yes", "true", "permit"}
_DENY_WORDS = {"disallow", "deny", "denied", "blocked", "no", "false", "forbid"}


def _normalize_agent_policy(value: Any) -> str:
    if isinstance(value, bool):
        return "allow" if value else "disallow"
    if isinstance(value, str):
        word = value.strip().lower()
        if word in _ALLOW_WORDS:
            return "allow"
        if word in _DENY_WORDS:
            return "disallow"
        return "unknown"
    if isinstance(value, Mapping):
        for key in ("policy", "access", "default"):
            if key in value:
                return _normalize_agent_policy(value[key])
        if value.get("disallow"):
            return "disallow"
        if value.get("allow"):
            return "allow"
    return "unknown"


def ai_json_agent_policies(discovery: Mapping[str, Any] | None) -> dict[str, str]:
    """Per-agent policies declared in .well-known/ai.json.

    Returns ``{bot_token_lowercased: "allow" | "disallow"}`` for the
    agents the file names explicitly. Tokens with an unknown/unparseable
    policy are omitted. ``discovery`` is the payload's ``discovery`` dict
    (``DiscoveryPayload.to_dict()``). Never raises.
    """
    if not isinstance(discovery, Mapping):
        return {}
    entry = discovery.get("well_known_ai_json")
    parsed = entry.get("parsed") if isinstance(entry, Mapping) else None
    agents = parsed.get("agents") if isinstance(parsed, Mapping) else None
    if not isinstance(agents, Mapping):
        return {}
    policies: dict[str, str] = {}
    for token, raw_policy in agents.items():
        policy = _normalize_agent_policy(raw_policy)
        if policy in {"allow", "disallow"}:
            policies[str(token).strip().lower()] = policy
    return policies


__all__ = [
    "DiscoveryCache",
    "DiscoveryEntry",
    "DiscoveryPayload",
    "ai_json_agent_policies",
    "build_discovery_checks",
    "discovery_scope",
    "fetch_discovery_files",
]
