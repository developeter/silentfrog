from __future__ import annotations

import ssl
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from time import perf_counter
from typing import Optional

import aiohttp  # type: ignore[import]  # aiohttp stubs missing
from aiohttp import ClientSession, ClientTimeout  # type: ignore[import]  # aiohttp stubs missing

from .crawl_options import DEFAULT_USER_AGENT
from .page_decoding import decode_body, has_textual_body
from .ssrf import SsrfBlockedError
from .transport import open_crawl_session


@dataclass
class HttpResponse:
    body: str
    status: int
    url: str
    headers: dict[str, str]
    ttfb_ms: float
    total_ms: float
    # Why a status-0 fetch failed, when it can be told: "ssrf" (private-network
    # guard) or "tls" (certificate). "" = unknown / not a failure.
    error_kind: str = ""


_TLS_ERRORS = (ssl.SSLError, ssl.CertificateError, aiohttp.ClientSSLError)


def _exception_chain(exc: BaseException) -> Iterator[BaseException]:
    """The exception plus everything it wraps: aiohttp hides the real cause in
    ``os_error`` / ``certificate_error`` / ``__cause__``. Bounded, cycle-safe."""
    pending: list[BaseException | None] = [exc]
    seen: list[BaseException] = []
    while pending and len(seen) < 8:
        current = pending.pop(0)
        if current is None or any(current is prior for prior in seen):
            continue
        seen.append(current)
        yield current
        pending.extend(
            [current.__cause__, current.__context__, getattr(current, "os_error", None)]
            + [getattr(current, "certificate_error", None)]
        )


def classify_fetch_error(exc: BaseException) -> str:
    """``"ssrf"``, ``"tls"`` or ``""`` for a failed fetch's exception."""
    for err in _exception_chain(exc):
        if isinstance(err, SsrfBlockedError):
            return "ssrf"
        if isinstance(err, _TLS_ERRORS):
            return "tls"
    return ""


def _merged_headers(headers: Mapping[str, str]) -> dict[str, str]:
    """Plain dict of the response headers. A header sent more than once (several
    ``X-Robots-Tag`` lines) keeps every value, newline-separated: a newline can
    never occur inside a value, so consumers can split it back losslessly."""
    merged: dict[str, str] = {}
    for name, value in headers.items():
        merged[name] = f"{merged[name]}\n{value}" if name in merged else value
    return merged


async def fetch(session: aiohttp.ClientSession, url: str, timeout: int) -> HttpResponse:
    try:
        start = perf_counter()
        async with session.get(
            url,
            timeout=ClientTimeout(total=timeout),
            allow_redirects=True,
        ) as response:
            ttfb = (perf_counter() - start) * 1000
            content_type = response.headers.get("Content-Type", "")
            raw = await response.read() if has_textual_body(content_type, str(response.url)) else b""
            total = (perf_counter() - start) * 1000
            return HttpResponse(
                body=decode_body(raw, content_type),
                status=response.status,
                url=str(response.url),
                headers=_merged_headers(response.headers),
                ttfb_ms=ttfb,
                total_ms=total,
            )
    except Exception as exc:
        return HttpResponse("", 0, url, {}, 0.0, 0.0, classify_fetch_error(exc))


async def fetch_page(url: str, timeout: int = 10, headers: Optional[dict[str, str]] = None) -> HttpResponse:
    base_headers = headers or {
        "User-Agent": DEFAULT_USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    async with open_crawl_session(headers=base_headers) as session:
        return await fetch(session, url, timeout)


async def fetch_bytes(session: aiohttp.ClientSession, url: str, timeout: int) -> bytes:
    async with session.get(url, timeout=ClientTimeout(total=timeout)) as response:
        return await response.read()


async def head_status(session: ClientSession, url: str, timeout: int) -> int:
    try:
        async with session.head(url, timeout=ClientTimeout(total=timeout)) as response:
            return response.status
    except Exception:
        return 0


async def fetch_text(url: str, timeout: int = 5, headers: Optional[dict[str, str]] = None) -> Optional[str]:
    try:
        async with open_crawl_session(headers=headers) as session:
            async with session.get(url, timeout=ClientTimeout(total=timeout)) as response:
                return decode_body(await response.read(), response.headers.get("Content-Type", ""))
    except Exception:
        return None
