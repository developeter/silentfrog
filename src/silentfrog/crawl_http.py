from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable, Iterable, Iterator
from contextlib import asynccontextmanager, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urldefrag, urljoin, urlparse

import aiohttp  # type: ignore[import]  # aiohttp lacks complete stubs in our environment
from aiohttp import ClientSession, ClientTimeout  # type: ignore[import]  # aiohttp stubs missing

from .crawl_constants import _ACCEPT_DEFAULT, _ACCEPT_LANGUAGE_DEFAULT
from .crawl_options import CrawlOptions
from .http_client import fetch_text
from .image_diagnostics import LOAD_FAILURE_PREFIX
from .robots_simulator import RobotsRules, parse_robots
from .transport import allow_private_network, insecure_tls, open_crawl_session

_HOST_LIMITERS: dict[str, tuple[int, asyncio.Semaphore]] = {}
_HOST_LIMITER_LOCK = asyncio.Lock()
_HOST_DELAYS: dict[str, float] = {}
# Per-host "next allowed request" clock (mirrors site_crawler._PolitenessGate)
# so the configured Crawl-delay paces actual elapsed time between requests to
# a host instead of being re-applied in full before every sub-request.
_HOST_NEXT_ALLOWED: dict[str, float] = {}
_HOST_DELAY_LOCK = asyncio.Lock()
_BACKOFF_STATUSES = {403, 429}
_PROBE_GET_FALLBACK_STATUSES = {0, 403, 405, 429}
_BACKOFF_DELAY = 1.5


@dataclass(frozen=True)
class _ProbeResponse:
    status: int
    headers: dict[str, str]
    error: str = ""


def _host_key(url: str) -> str:
    parsed = urlparse(url)
    host = parsed.netloc or parsed.path or url
    return host.lower()


async def _get_host_semaphore(host: str, limit: int) -> asyncio.Semaphore:
    async with _HOST_LIMITER_LOCK:
        cached = _HOST_LIMITERS.get(host)
        if cached and cached[0] == limit:
            return cached[1]
        semaphore = asyncio.Semaphore(limit)
        _HOST_LIMITERS[host] = (limit, semaphore)
        return semaphore


@asynccontextmanager
async def _throttle_host(host: str, options: CrawlOptions):
    if not options.gentle_mode:
        yield
        return
    semaphore = await _get_host_semaphore(host, max(1, options.max_concurrent_per_host))
    async with semaphore:
        yield


@contextmanager
def crawl_posture(options: CrawlOptions) -> Iterator[None]:
    """Enter the TLS / SSRF scopes ``options`` opted into (H7), for callers that
    fetch outside ``analyse`` (robots tester, image analysis)."""
    with (
        insecure_tls(enabled=options.allow_insecure_tls),
        allow_private_network(enabled=options.allow_private_network),
    ):
        yield


def _base_headers(options: CrawlOptions) -> dict[str, str]:
    """Identification headers that are safe to send to any host."""
    return {
        "User-Agent": options.user_agent,
        "Accept": _ACCEPT_DEFAULT,
        "Accept-Language": _ACCEPT_LANGUAGE_DEFAULT,
    }


_DEFAULT_PORTS = {"http": 80, "https": 443}


def _origin_of(url: str) -> str:
    """Canonical ``scheme://host:port`` of ``url`` ("" when unparseable).

    Same-origin is deliberately exact: a sibling subdomain, a different port
    or an http/https switch is a *different* origin, so the user's Cookie /
    Authorization / custom headers are not forwarded to it (D1)."""
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        scheme = parsed.scheme.lower()
        port = parsed.port or _DEFAULT_PORTS.get(scheme, 0)
    except ValueError:
        return ""
    if not scheme or not host:
        return ""
    return f"{scheme}://{host}:{port}"


def _scoped_extra_headers(options: CrawlOptions, origin: str, target: str) -> dict[str, str]:
    """The user's custom headers / Cookie, but only for ``target`` on the
    audited ``origin``. Fails closed: an empty or foreign origin gets none."""
    target_origin = _origin_of(target)
    if not options.extra_headers or not target_origin or target_origin != _origin_of(origin):
        return {}
    return dict(options.extra_headers)


def _request_headers(options: CrawlOptions, *, origin: str, target: str) -> dict[str, str]:
    """Full header set for one request to ``target``: identification headers
    plus the custom ones only when ``target`` is on the audited ``origin``."""
    return {**_base_headers(options), **_scoped_extra_headers(options, origin, target)}


def _headers_from_options(options: CrawlOptions) -> dict[str, str]:
    """Base + custom headers for fetching the audited page itself. Never use
    this for a session that probes arbitrary link targets; use
    :func:`_base_headers` plus :func:`_scoped_extra_headers` per request."""
    return {**_base_headers(options), **options.extra_headers}


async def _image_info(
    session: aiohttp.ClientSession,
    url: str,
    timeout: int,
    headers: dict[str, str] | None = None,
) -> tuple[str, int, int, int, str, str]:
    try:
        async with session.get(url, timeout=ClientTimeout(total=timeout), headers=headers) as r:
            raw = await r.read()

        if r.status >= 400:
            return url, 0, 0, 0, f"{LOAD_FAILURE_PREFIX}HTTP {r.status}", ""

        size_b = len(raw)
        content_type = (r.headers.get("Content-Type") or "").split(";", 1)[0].lower()
        cache_hint = _cache_hint(r.headers)
        try:
            from io import BytesIO

            from PIL import Image  # type: ignore

            with Image.open(BytesIO(raw)) as im:
                w, h = im.size
                if not content_type and im.format:
                    content_type = f"image/{im.format.lower()}"
        except Exception:
            w, h = 0, 0

        return url, w, h, size_b, content_type or "-", cache_hint
    except Exception:
        return url, 0, 0, 0, f"{LOAD_FAILURE_PREFIX}no response", ""


def _cache_hint(headers: Any) -> str:
    cache_control = str(headers.get("Cache-Control", "") or "")
    match = re.search(r"max-age\s*=\s*(\d+)", cache_control, re.I)
    if match:
        return _human_duration(int(match.group(1)))

    expires = headers.get("Expires")
    if expires:
        try:
            dt = parsedate_to_datetime(str(expires))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            remaining = int((dt - datetime.now(UTC)).total_seconds())
            if remaining > 0:
                return _human_duration(remaining)
        except Exception:
            return ""
    return ""


def _human_duration(seconds: int) -> str:
    if seconds <= 0:
        return ""
    parts = []
    units = [("d", 86400), ("h", 3600), ("m", 60)]
    remaining = seconds
    for suffix, span in units:
        if remaining >= span:
            value = remaining // span
            remaining %= span
            parts.append(f"{value}{suffix}")
        if len(parts) == 2:
            break
    if not parts:
        return f"{remaining}s"
    return " ".join(parts)


_PROBE_CACHE_CAP = 50_000
# Apps started from the macOS Finder may open only 256 files, sockets included.
_MAX_CONCURRENT_PROBES = 100


class _ProbeCache:
    """Crawl-wide single-flight cache of HEAD/GET probes. Navigation and footer
    links repeat on every page, so without it a site crawl re-requests the same
    few hundred URLs once per page.

    A result that may be transient (unreachable, throttled, 5xx) is probed once
    more on its next use and then kept, so one hiccup is not reported site-wide
    and a dead host does not cost a timeout per page.

    ``slots`` bounds probes in flight across the crawl. Waiting for one happens
    before the request's timeout starts, so a queue never fails a healthy link."""

    def __init__(self) -> None:
        self.slots = asyncio.Semaphore(_MAX_CONCURRENT_PROBES)
        self._by_target: dict[tuple[str, bool], asyncio.Future[_ProbeResponse]] = {}
        self._retried: set[tuple[str, bool]] = set()

    async def get(self, key: tuple[str, bool], probe: Callable[[], Awaitable[_ProbeResponse]]) -> _ProbeResponse:
        pending = self._by_target.get(key)
        if pending is not None:
            return await asyncio.shield(pending)
        future: asyncio.Future[_ProbeResponse] = asyncio.get_running_loop().create_future()
        self._remember(key, future)
        response = _ProbeResponse(0, {}, "error cancelled")
        try:
            response = await probe()
        finally:
            # Also reached when this caller is cancelled: waiters must resolve.
            future.set_result(response)
            self._forget_if_transient(key, response)
        return response

    def knows(self, key: tuple[str, bool]) -> bool:
        return key in self._by_target

    def put(self, key: tuple[str, bool], response: _ProbeResponse) -> None:
        """Record an answer obtained without probing."""
        if key in self._by_target:
            return
        future: asyncio.Future[_ProbeResponse] = asyncio.get_running_loop().create_future()
        future.set_result(response)
        self._remember(key, future)
        self._forget_if_transient(key, response)

    def _remember(self, key: tuple[str, bool], future: asyncio.Future[_ProbeResponse]) -> None:
        if len(self._by_target) >= _PROBE_CACHE_CAP:
            self._by_target.pop(next(iter(self._by_target)))
        self._by_target[key] = future

    def _forget_if_transient(self, key: tuple[str, bool], response: _ProbeResponse) -> None:
        settled = 0 < response.status < 500 and response.status not in _BACKOFF_STATUSES
        if settled or key in self._retried:
            return
        self._retried.add(key)
        self._by_target.pop(key, None)


_active_probe_cache: ContextVar[_ProbeCache | None] = ContextVar("silentfrog_probe_cache", default=None)


@contextmanager
def probe_cache_scope() -> Iterator[None]:
    """Share probe results across the enclosed crawl or single-page audit. An
    audit running inside a crawl joins the crawl's cache."""
    if _active_probe_cache.get() is not None:
        yield
        return
    token = _active_probe_cache.set(_ProbeCache())
    try:
        yield
    finally:
        _active_probe_cache.reset(token)


def _probe_key(url: str, options: CrawlOptions, origin: str) -> tuple[str, bool]:
    target = urldefrag(url).url
    return target, bool(_scoped_extra_headers(options, origin, target))


def remember_page_fetch(url: str, status: int, options: CrawlOptions, *, origin: str) -> None:
    """The GET that loaded a page already answers any probe of that address
    (its canonical, its redirect trace, links to it), so no HEAD is needed."""
    cache = _active_probe_cache.get()
    if cache is not None:
        cache.put(_probe_key(url, options, origin), _ProbeResponse(status, {}))


# A Crawl-delay of 15 s would turn the 50 link checks of one page into 12 minutes.
_PACED_PROBE_BUDGET_S = 30.0


def affordable_probes(urls: Iterable[str], options: CrawlOptions, *, origin: str = "") -> list[str]:
    """``urls`` minus those that would wait past the time budget because their
    host sets a Crawl-delay. Repeated addresses and cached answers cost nothing."""
    if not options.gentle_mode or not options.respect_crawl_delay:
        return list(urls)
    cache = _active_probe_cache.get()
    waited: dict[str, float] = {}
    paid: set[tuple[str, bool]] = set()
    kept: list[str] = []
    for url in urls:
        host = _host_key(url)
        key = _probe_key(url, options, origin)
        free = key in paid or (cache is not None and cache.knows(key))
        total = waited.get(host, 0.0) + (0.0 if free else _HOST_DELAYS.get(host, 0.0))
        if total > _PACED_PROBE_BUDGET_S:
            continue
        waited[host] = total
        paid.add(key)
        kept.append(url)
    return kept


async def _link_status(
    session: ClientSession, url: str, timeout: int, options: CrawlOptions, *, origin: str = ""
) -> int:
    response = await _polite_probe_response(
        session,
        url,
        timeout,
        options,
        allow_redirects=False,
        origin=origin,
    )
    return response.status


async def _polite_probe_response(
    session: ClientSession,
    url: str,
    timeout: int,
    options: CrawlOptions,
    *,
    allow_redirects: bool,
    origin: str = "",
) -> _ProbeResponse:
    """One polite probe. The session only carries identification headers; the
    user's custom headers are added here, per request, and only when ``url``
    is on the audited ``origin`` (D1)."""
    key = _probe_key(url, options, origin)
    target = key[0]
    host = _host_key(target)
    extra = _scoped_extra_headers(options, origin, target)
    cache = _active_probe_cache.get()

    async def probe() -> _ProbeResponse:
        async with _throttle_host(host, options):
            await _apply_host_delay(host, options)
            async with cache.slots if cache else nullcontext():
                return await _probe_response(
                    session, target, timeout, options, allow_redirects=allow_redirects, extra=extra
                )

    if cache is None or allow_redirects:
        return await probe()
    return await cache.get(key, probe)


async def _apply_host_delay(host: str, options: CrawlOptions) -> None:
    """Pace requests to ``host`` so the configured Crawl-delay is honoured
    against actual elapsed time since the last request, not re-applied in
    full before every sub-request (main fetch, canonical/redirect/link-status
    probes) that touches the same host during a page audit."""
    if not options.gentle_mode or not options.respect_crawl_delay:
        return
    delay = _HOST_DELAYS.get(host, 0.0)
    if delay <= 0:
        return
    async with _HOST_DELAY_LOCK:
        now = time.monotonic()
        next_at = max(now, _HOST_NEXT_ALLOWED.get(host, 0.0))
        _HOST_NEXT_ALLOWED[host] = next_at + delay
        wait_for = next_at - now
    if wait_for > 0:
        await asyncio.sleep(wait_for)


async def _probe_response(
    session: ClientSession,
    url: str,
    timeout: int,
    options: CrawlOptions,
    *,
    allow_redirects: bool,
    extra: dict[str, str],
) -> _ProbeResponse:
    attempts = 2 if options.gentle_mode else 1
    response = _ProbeResponse(0, {})
    for attempt in range(attempts):
        response = await _probe_attempt(session, url, timeout, allow_redirects=allow_redirects, extra=extra)
        should_retry = response.status in _BACKOFF_STATUSES and attempt < attempts - 1
        if not should_retry:
            break
        await asyncio.sleep(_BACKOFF_DELAY)
    return response


async def _probe_attempt(
    session: ClientSession,
    url: str,
    timeout: int,
    *,
    allow_redirects: bool,
    extra: dict[str, str],
) -> _ProbeResponse:
    response = await _request_probe_response(
        session,
        "HEAD",
        url,
        timeout,
        allow_redirects=allow_redirects,
        extra=extra,
    )
    if response.status not in _PROBE_GET_FALLBACK_STATUSES:
        return response
    fallback = await _request_probe_response(
        session,
        "GET",
        url,
        timeout,
        allow_redirects=allow_redirects,
        extra=extra,
    )
    if fallback.status:
        return fallback
    if response.status == 0 and not response.error:
        return fallback
    return response


async def _request_probe_response(
    session: ClientSession,
    method: str,
    url: str,
    timeout: int,
    *,
    allow_redirects: bool,
    extra: dict[str, str],
) -> _ProbeResponse:
    try:
        request = session.head if method == "HEAD" else session.get
        async with request(
            url,
            headers=extra or None,
            allow_redirects=allow_redirects,
            timeout=ClientTimeout(total=timeout),
        ) as response:
            return _ProbeResponse(int(response.status), {"Location": response.headers.get("Location", "")})
    except Exception as exc:
        return _ProbeResponse(0, {}, f"error {exc.__class__.__name__}")


async def _fetch_robots(url: str, timeout: int = 5, options: CrawlOptions | None = None) -> str | None:
    """Fetch the robots.txt of ``url``'s own origin with the configured UA and
    (same-origin) custom headers, so a cookie-gated robots.txt is seen."""
    parsed = urlparse(url)
    robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
    headers = _request_headers(options or CrawlOptions.default(), origin=url, target=robots_url)
    return await fetch_text(robots_url, timeout, headers=headers)


class _RobotsTextCache:
    """Per-origin single-flight cache for robots.txt fetches, mirroring
    ``discovery_files.DiscoveryCache`` (H4): concurrent pages of the same
    origin await the first fetch's future instead of each issuing their
    own GET."""

    def __init__(self) -> None:
        self._by_origin: dict[str, asyncio.Future[str | None]] = {}

    async def get(self, origin: str, fetch: Callable[[], Awaitable[str | None]]) -> str | None:
        future = self._by_origin.get(origin)
        if future is not None:
            return await future
        future = asyncio.get_running_loop().create_future()
        self._by_origin[origin] = future  # set before awaiting: no race on a single loop
        future.set_result(await fetch())
        return await future


# Crawl-delay checks (the ``respect_crawl_delay`` default) re-fetch robots.txt
# once per page unless a crawl activates this scope; a site crawl does so
# alongside ``discovery_files.discovery_scope`` so robots.txt is fetched once
# per origin per crawl too, like every other discovery file (H4).
_active_robots_cache: ContextVar[_RobotsTextCache | None] = ContextVar("silentfrog_robots_cache", default=None)


@contextmanager
def robots_fetch_scope() -> Iterator[None]:
    """Activate per-origin robots.txt caching for the enclosed crawl."""
    token = _active_robots_cache.set(_RobotsTextCache())
    try:
        yield
    finally:
        _active_robots_cache.reset(token)


async def _parse_robots(url: str, timeout: int = 5, options: CrawlOptions | None = None) -> RobotsRules:
    """Fetch + parse robots.txt for ``url`` into the single live engine (H3).

    Replaces the v1.x line-loop parser (which reset the group on every
    ``User-agent`` line); grouping, allow/deny, crawl-delay, and sitemaps all
    come from ``robots_simulator.parse_robots`` now."""
    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    cache = _active_robots_cache.get()
    if cache is None:
        txt = await _fetch_robots(url, timeout, options)
    else:
        txt = await cache.get(origin, lambda: _fetch_robots(url, timeout, options))
    return parse_robots(txt or "")


def _redirect_hops_result(hop_urls: list[str], status: str, is_loop: bool) -> tuple[list[str], str, int, bool]:
    return hop_urls, status, len(hop_urls) - 1, is_loop


def _redirect_target(current_url: str, response: Any) -> str | None:
    if not 300 <= response.status < 400:
        return None
    location = response.headers.get("Location")
    if not location:
        return None
    return urljoin(current_url, location)


def _is_redirect_loop(hop_urls: list[str], next_url: str) -> bool:
    return next_url in hop_urls


_MAX_PROBE_REDIRECTS = 10


async def _probe_following_redirects(
    session: ClientSession,
    url: str,
    timeout: int,
    options: CrawlOptions,
    *,
    origin: str,
) -> _ProbeResponse:
    """Probe ``url`` and follow redirects one hop at a time so every hop is
    re-scoped: the user's headers go only to hops on the audited ``origin``
    and a redirect to a third party drops them (D1)."""
    current = url
    for _ in range(_MAX_PROBE_REDIRECTS + 1):
        response = await _polite_probe_response(
            session, current, timeout, options, allow_redirects=False, origin=origin
        )
        next_url = _redirect_target(current, response)
        if next_url is None:
            return response
        current = next_url
    return _ProbeResponse(0, {}, "error TooManyRedirects")


async def _trace_redirects(
    url: str,
    timeout: int = 8,
    options: CrawlOptions | None = None,
) -> tuple[list[str], str, int, bool]:
    max_hops = 6
    hop_urls: list[str] = [url]
    active_options = options or CrawlOptions.default()
    try:
        origin = _origin_of(url)
        async with open_crawl_session(headers=_base_headers(active_options)) as session:
            current_url = url
            for _ in range(max_hops):
                response = await _polite_probe_response(
                    session,
                    current_url,
                    timeout,
                    active_options,
                    allow_redirects=False,
                    origin=origin,
                )
                next_url = _redirect_target(current_url, response)
                if next_url is None:
                    status = response.error or str(response.status)
                    return _redirect_hops_result(hop_urls, status, False)
                hop_urls.append(next_url)
                if _is_redirect_loop(hop_urls[:-1], next_url):
                    return _redirect_hops_result(hop_urls, str(response.status), True)
                current_url = next_url
        return _redirect_hops_result(hop_urls, "max-hops", False)
    except Exception as exc:
        return _redirect_hops_result(hop_urls, f"error {exc.__class__.__name__}", False)
