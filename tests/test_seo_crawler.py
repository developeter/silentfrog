import asyncio
import dataclasses
import functools
import types
import warnings
from pathlib import Path

import aiohttp  # type: ignore[reportMissingImports]
import pytest
from aiohttp import web  # type: ignore[reportMissingImports]

from silentfrog import render_pool as render_pool_module  # type: ignore[reportMissingImports]
from silentfrog import seo_crawler as crawler  # type: ignore[reportMissingImports]
from silentfrog import site_crawler  # type: ignore[reportMissingImports]
from silentfrog.crawl_options import CrawlOptions  # type: ignore[reportMissingImports]
from silentfrog.image_diagnostics import (  # type: ignore[reportMissingImports]
    CACHE_COL,
    DECLARED_HEIGHT_COL,
    DECLARED_WIDTH_COL,
    RESPONSIVE_COL,
    SIZES_COL,
)
from silentfrog.robots_simulator import parse_robots  # type: ignore[reportMissingImports]
from silentfrog.seo_crawler import analyse, analyse_images  # type: ignore[reportMissingImports]
from silentfrog.transport import allow_private_network  # type: ignore[reportMissingImports]

# ------------------------------------------------------------------
# Silence third-party warning inside pyRdfa only
# ------------------------------------------------------------------
warnings.filterwarnings(
    "ignore",
    message=r"datetime\.datetime\.utcnow\(\) is deprecated",
    category=DeprecationWarning,
    module=r"pyRdfa\.options",
)

# Silence pyRdfa's deprecated datetime.utcnow() once for this module
pytestmark = pytest.mark.filterwarnings("ignore:datetime\\.datetime\\.utcnow\\(\\) is deprecated:DeprecationWarning")

FIXTURES = Path(__file__).resolve().parents[1] / "docs" / "tests" / "fixtures"
HTML = (FIXTURES / "example_page.html").read_text(encoding="utf-8")
ROBOTS_TEXT = (FIXTURES / "robots.txt").read_text(encoding="utf-8")

PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\x0cIDATx\x9cc``\x00"
    b"\x00\x00\x04\x00\x01\x0b\xe7\x02\xb5\x00\x00\x00\x00IEND\xaeB`\x82"
)
CSS_BYTES = b"body{color:#333;background:#fff;margin:0;}\n"
JS_BYTES = b"console.log('fixture');"
FONT_BYTES = b"wOFF2fixture-font-data"


@pytest.fixture(autouse=True)
async def _allow_loopback_test_servers():
    """Every test here audits a loopback aiohttp test server, which the H7 SSRF
    guard blocks by default; opt the whole module into private-network access."""
    with allow_private_network():
        yield


@pytest.fixture
async def local_server(aiohttp_server):
    """Spin up a minimal aiohttp server that serves the static HTML page."""

    async def _html(_):
        return web.Response(text=HTML, content_type="text/html")

    async def _png(_):
        return web.Response(body=PNG_BYTES, content_type="image/png")

    async def _ico(_):
        return web.Response(body=PNG_BYTES, content_type="image/x-icon")

    async def _robots(_):
        return web.Response(text=ROBOTS_TEXT, content_type="text/plain")

    async def _css(_):
        return web.Response(body=CSS_BYTES, content_type="text/css")

    async def _js(_):
        return web.Response(body=JS_BYTES, content_type="application/javascript")

    async def _font(_):
        return web.Response(body=FONT_BYTES, content_type="font/woff2")

    app = web.Application()
    app.router.add_route("GET", "/", _html)
    app.router.add_route("HEAD", "/", _html)
    app.router.add_get("/logo.png", _png)
    app.router.add_get("/favicon.ico", _ico)
    app.router.add_get("/robots.txt", _robots)
    app.router.add_get("/styles.css", _css)
    app.router.add_get("/app.js", _js)
    app.router.add_get("/font.woff2", _font)

    server = await aiohttp_server(app)
    return str(server.make_url("/"))


@pytest.mark.asyncio
async def test_analyse(local_server):
    payload = await analyse(local_server, timeout=5)

    # Meta tab: description + robots row, meta robots string
    assert any(row[0] == "description" for row in payload.meta)
    assert any(row[0] == "robots" and "index" in row[1].lower() for row in payload.meta)
    assert payload.meta_robots.lower() == "index, follow"

    # Headers tab: one H1 with expected content
    assert any(row[0] == "h1" and "Titolo" in row[1] for row in payload.headers)

    # Images tab: absolute URL, alt preserved
    assert payload.images[0][0].endswith("/logo.png")
    assert payload.images[0][1] == "logo"
    assert payload.images[0][DECLARED_WIDTH_COL] == ""
    assert payload.images[0][DECLARED_HEIGHT_COL] == ""
    assert payload.images[0][CACHE_COL] == ""
    assert payload.images[0][RESPONSIVE_COL] == ""
    assert payload.images[0][SIZES_COL] == ""

    # Links tab: rel + status populated with context
    rel_value = payload.links[0][3].lower()
    assert "follow" in rel_value or "nofollow" in rel_value
    assert payload.links[0][4].isdigit()
    assert payload.links[0][6]  # section label

    # Schema tab: at least one entry contains @context
    schema_report = payload.schema
    assert schema_report.summary.total >= 1
    assert schema_report.blocks, "expected at least one structured data block"
    first = schema_report.blocks[0]
    assert isinstance(first, dict)
    assert "@context" in first
    assert schema_report.eligibility, "expected eligibility summary rows"
    assert any(row.schema_type == "BreadcrumbList" for row in schema_report.eligibility)

    # Canonical tab: self-referencing to requested URL
    canon = payload.canonical
    assert canon.is_self is True and canon.target.rstrip("/") == local_server.rstrip("/")

    # Redirect tab: no hops, final status reported, chain starts with URL
    redir = payload.redirect
    assert redir.hops == 0
    assert redir.final_status
    assert redir.chain[0].rstrip("/") == local_server.rstrip("/")

    # Robots tab: parsed robots.txt directives available
    robots_map = payload.robots
    assert "*" in robots_map
    assert ("Disallow", "/tmp") in robots_map["*"]
    assert ("Allow", "/") in robots_map["*"]

    # Hreflang tab: expected alternate link surfaced
    langs = [row[0] for row in payload.hreflang]
    assert "en" in langs
    target = next(row[1] for row in payload.hreflang if row[0] == "en")
    assert target.endswith("/en")

    # AI tab: GPTBot row shows allowed crawl with explicit audit columns
    assert payload.ai_crawl[0] == [
        "GPTBot",
        "gptbot",
        "Yes",
        "-",
        "-",
        "Allowed",
        "No explicit AI restrictions detected",
    ]

    # SERP tab: preview and audit payloads populated
    serp = payload.serp
    assert serp.title
    expected_crumb = serp.url.split("//", 1)[1].rstrip("/")
    assert serp.breadcrumb == expected_crumb or serp.breadcrumb.startswith(expected_crumb)
    assert serp.site_name == "TestSite"
    assert serp.favicon and serp.favicon.startswith("http")

    audit = payload.serp_audit
    assert {
        "too_long",
        "too_short",
        "px_over",
        "px_under",
        "equals_h1",
        "missing",
        "px_len",
        "char_len",
    } == set(audit.to_dict())
    assert audit.char_len.isdigit()
    assert audit.px_len.isdigit()
    assert audit.missing == "No"

    # Keywords tab: extracted tokens include hello (appears twice in body)
    assert any(entry.term == "hello" for entry in payload.keywords)

    quality = payload.content_quality
    assert quality.word_count >= 1
    assert quality.h1_count == 1
    assert quality.title_present is True
    assert quality.thin_content_risk in {"High", "Medium", "Low"}
    assert quality.verdict in {"Weak", "Needs work", "Strong"}

    ai_visibility = payload.ai_visibility
    assert ai_visibility.summary.verdict in {"Strong", "Needs work", "Weak"}
    assert ai_visibility.checks, "expected AI visibility checks to be populated"
    areas = {check.area for check in ai_visibility.checks}
    assert {"Access", "Topic clarity", "Answerability", "Citation readiness", "Entity clarity"} <= areas

    perf = payload.performance
    assert perf.transfer_size >= 0
    summary = perf.resource_summary
    assert summary["css"]["count"] >= 1
    assert summary["css"]["bytes"] >= len(CSS_BYTES)
    assert summary["js"]["count"] >= 1
    assert summary["js"]["bytes"] >= len(JS_BYTES)
    assert summary["img"]["bytes"] >= len(PNG_BYTES)
    assert summary["font"]["bytes"] >= len(FONT_BYTES)
    assert perf.scripts.blocking_count >= 0
    assert perf.scripts.async_count >= 0
    assert perf.scripts.blocking_bytes >= 0
    assert perf.scripts.async_bytes >= 0
    assert perf.summary.total_page_bytes >= perf.transfer_size
    assert perf.summary.total_resource_count >= 4
    assert perf.summary.verdict in {"Good", "Needs work", "High performance risk"}
    assert any(entry.resource_type == "html" for entry in perf.resource_breakdown)
    assert any(entry.resource_type == "js" for entry in perf.resource_breakdown)
    assert perf.top_offenders, "expected top offenders list to be populated"
    assert any(off.resource_type.upper() == "JS" for off in perf.top_offenders)
    assert all(off.bytes >= 0 for off in perf.top_offenders)
    assert isinstance(perf.issues, list)
    assert isinstance(perf.opportunity_details, list)


@pytest.mark.asyncio
async def test_analyse_uses_get_fallback_for_blocked_canonical_and_hreflang_head(aiohttp_server):
    async def page(_):
        body = f"""
        <html>
          <head>
            <title>Fallback Probe Test</title>
            <link rel="canonical" href="{server.make_url("/canonical")}">
            <link rel="alternate" hreflang="en" href="{server.make_url("/en")}">
          </head>
          <body><h1>Fallback Probe Test</h1></body>
        </html>
        """
        return web.Response(text=body, content_type="text/html")

    async def blocked_head(_):
        return web.Response(status=403)

    async def ok_get(_):
        return web.Response(text="ok", content_type="text/html")

    app = web.Application()
    app.router.add_get("/", page)
    app.router.add_route("HEAD", "/canonical", blocked_head)
    app.router.add_get("/canonical", ok_get, allow_head=False)
    app.router.add_route("HEAD", "/en", blocked_head)
    app.router.add_get("/en", ok_get, allow_head=False)
    server = await aiohttp_server(app)

    payload = await analyse(str(server.make_url("/")), timeout=5)

    assert payload.canonical.status == "200"
    assert payload.hreflang[0][2] == "200"


@pytest.mark.asyncio
async def test_analyse_images(local_server):
    input_rows = [["/logo.png", "", "", "-", "", "", "", "", "No", ""]]
    out = await analyse_images(local_server, input_rows, timeout=5)

    assert isinstance(out, list)
    assert len(out) == 1

    url, width, height, hr_size, content_type, cache_hint = out[0]
    assert url.endswith("/logo.png")
    assert isinstance(width, str) and width.isdigit()
    assert isinstance(height, str) and height.isdigit()
    assert isinstance(hr_size, str) and hr_size.endswith("B")
    assert content_type == "image/png"
    assert isinstance(cache_hint, str)


@pytest.mark.asyncio
async def test_host_throttle_limits_concurrency(aiohttp_server):
    crawler._HOST_DELAYS.clear()
    tracker = {"current": 0, "max": 0}

    async def head_handler(request):
        tracker["current"] += 1
        tracker["max"] = max(tracker["max"], tracker["current"])
        await asyncio.sleep(0.05)
        tracker["current"] -= 1
        return web.Response(status=200)

    app = web.Application()
    app.router.add_route("HEAD", "/", head_handler)
    server = await aiohttp_server(app)
    url = str(server.make_url("/"))
    options = CrawlOptions.from_ui(gentle_mode=True, max_parallel=2)
    connector = aiohttp.TCPConnector(ssl=False)
    async with aiohttp.ClientSession(connector=connector) as session:
        await asyncio.gather(*[crawler._link_status(session, url, 5, options) for _ in range(6)])
    assert tracker["max"] <= 2


@pytest.mark.asyncio
async def test_crawl_delay_respected(monkeypatch, aiohttp_server):
    crawler._HOST_DELAYS.clear()
    crawler.crawl_http._HOST_NEXT_ALLOWED.clear()
    sleep_calls: list[float] = []
    # Drive the pacer's clock explicitly: real fetch time must not decide
    # whether a follow-up probe lands inside the 2 s window (that made the
    # test flaky under load). Time stands still except when the pacer sleeps.
    clock = [1000.0]

    async def fake_sleep(duration: float):
        sleep_calls.append(duration)
        clock[0] += duration

    monkeypatch.setattr(crawler.crawl_http, "time", types.SimpleNamespace(monotonic=lambda: clock[0]))

    async def fake_parse(url: str, timeout: int = 5, options=None):
        # Keyed on the product token "SilentFrog", not the full UA string — the
        # delay must still apply via prefix selection (the H3 crawl-delay fix;
        # the old exact full-UA lookup never matched and silently skipped it).
        return parse_robots("User-agent: SilentFrog\nCrawl-delay: 2\n")

    monkeypatch.setattr(crawler, "_parse_robots", fake_parse)
    monkeypatch.setattr(crawler.asyncio, "sleep", fake_sleep)

    async def html_handler(request):
        return web.Response(text='<html><body><a href="/next">Next</a></body></html>', content_type="text/html")

    app = web.Application()
    app.router.add_get("/", html_handler)
    server = await aiohttp_server(app)
    url = str(server.make_url("/"))

    options = CrawlOptions.from_ui(gentle_mode=True, max_parallel=2)
    await crawler.analyse(url, timeout=5, options=options)

    # The pacer (crawl_http._apply_host_delay) records a "next allowed" time
    # for the host whenever a crawl-delay is configured, regardless of how
    # much real fetch/probe time already elapsed -- unlike a real elapsed-time
    # assertion below, this is deterministic and proves the delay engaged.
    assert crawler._host_key(url) in crawler.crawl_http._HOST_NEXT_ALLOWED
    # The clock is frozen between sleeps, so every follow-up probe lands inside
    # the 2s window and the pacer must wait at least once -- an empty sleep
    # list would mean the delay never engaged for any request.
    assert sleep_calls, "expected the crawl-delay to pace a follow-up request to the host"
    # Paced against elapsed time, not a flat re-sleep per sub-request: any
    # recorded wait is credited for time already spent on the prior
    # fetch/probe, so it never exceeds the configured delay.
    assert all(0 < value <= 2.0 for value in sleep_calls)


@pytest.mark.asyncio
@pytest.mark.parametrize(("gentle", "status"), [(True, ""), (False, "404")])
async def test_a_gentle_audit_leaves_robots_closed_links_alone(aiohttp_server, gentle: bool, status: str):
    async def handler(request):
        pages = {
            "/": ('<a href="/trap">Trap</a><a href="/open">Open</a>', "text/html"),
            "/robots.txt": ("User-agent: *\nDisallow: /trap\n", "text/plain"),
        }
        text, kind = pages.get(request.path, ("", "text/html"))
        return web.Response(text=text, content_type=kind, status=200 if request.path in pages else 404)

    app = web.Application()
    app.router.add_get("/{tail:.*}", handler)
    server = await aiohttp_server(app)
    options = CrawlOptions.from_ui(gentle_mode=gentle, max_parallel=2)
    payload = await crawler.analyse(str(server.make_url("/")), timeout=5, options=options)
    assert {row[1]: row[4] for row in payload.links} == {"Trap": status, "Open": "404"}


@pytest.mark.asyncio
async def test_backoff_retries_on_429(monkeypatch, aiohttp_server):
    crawler._HOST_DELAYS.clear()
    call_count = {"value": 0}

    async def handler(request):
        call_count["value"] += 1
        status = 429 if call_count["value"] == 1 else 200
        html = "<html><head><title>X</title></head><body></body></html>"
        return web.Response(status=status, text=html, content_type="text/html")

    app = web.Application()
    app.router.add_get("/", handler)
    server = await aiohttp_server(app)
    url = str(server.make_url("/"))

    sleep_durations: list[float] = []

    async def fake_sleep(duration: float):
        sleep_durations.append(duration)

    monkeypatch.setattr(crawler, "_BACKOFF_DELAY", 0.01)
    monkeypatch.setattr(crawler.asyncio, "sleep", fake_sleep)

    options = CrawlOptions.from_ui(gentle_mode=True, max_parallel=1, respect_crawl_delay=False)
    payload = await crawler.analyse(url, timeout=5, options=options)

    assert payload.meta, "expected crawl to succeed after retry"
    assert call_count["value"] >= 2
    assert sleep_durations and pytest.approx(0.01, rel=0.1) == sleep_durations[0]


@pytest.mark.asyncio
async def test_custom_header_forwarded(aiohttp_server):
    crawler._HOST_DELAYS.clear()
    seen: list[str | None] = []

    async def handler(request):
        seen.append(request.headers.get("Authorization"))
        return web.Response(text="<html><head><title>X</title></head><body></body></html>", content_type="text/html")

    app = web.Application()
    app.router.add_get("/", handler)
    server = await aiohttp_server(app)
    url = str(server.make_url("/"))

    options = CrawlOptions.from_ui(
        gentle_mode=False,
        max_parallel=4,
        header_text="Authorization: Token 123",
    )
    payload = await crawler.analyse(url, timeout=5, options=options)
    assert payload.meta
    assert "Token 123" in seen


@pytest.mark.asyncio
async def test_gentle_mode_toggles_backoff_behavior(monkeypatch, aiohttp_server):
    crawler._HOST_DELAYS.clear()
    call_log: list[str] = []

    async def handler(request):
        call_log.append(request.headers.get("User-Agent", ""))
        status = 429 if len(call_log) == 1 else 200
        html = "<html><head><title>X</title></head><body></body></html>"
        return web.Response(status=status, text=html, content_type="text/html")

    app = web.Application()
    app.router.add_get("/", handler)
    server = await aiohttp_server(app)
    url = str(server.make_url("/"))

    sleep_calls: list[float] = []

    async def fake_sleep(duration: float):
        sleep_calls.append(duration)

    monkeypatch.setattr(crawler, "_BACKOFF_DELAY", 0.01)
    monkeypatch.setattr(crawler.asyncio, "sleep", fake_sleep)

    options = CrawlOptions.from_ui(gentle_mode=True, max_parallel=1)
    await crawler.analyse(url, timeout=5, options=options)
    assert len(sleep_calls) >= 1
    call_log.clear()
    sleep_calls.clear()

    fast_options = CrawlOptions.from_ui(gentle_mode=False, max_parallel=4)
    await crawler.analyse(url, timeout=5, options=fast_options)
    assert not sleep_calls  # no backoff when gentle mode is off


@pytest.mark.asyncio
async def test_fetch_analysis_response_raises_helpful_error_on_fetch_failure(monkeypatch):
    # v2.0 V1: the fetch now flows through the fetcher strategy
    # (_strategy_fetch). A status-0 / empty-body result must still raise
    # the helpful error.
    from silentfrog.http_client import HttpResponse

    async def fake_strategy_fetch(url, timeout, headers, crawl_options):
        return HttpResponse(body="", status=0, url=url, headers={}, ttfb_ms=0.0, total_ms=0.0)

    monkeypatch.setattr(crawler, "_strategy_fetch", fake_strategy_fetch)

    with pytest.raises(RuntimeError, match="Unable to fetch https://example.com"):
        await crawler._fetch_analysis_response(
            "https://example.com",
            timeout=5,
            crawl_options=CrawlOptions.default(),
        )


# --- render-pool track: thread the shared RenderPool through a site crawl ---
# render_js / ssr_parity used to call render_with_playwright directly, one
# fresh Chromium launch per crawled page. site_crawler now activates a
# render_pool.render_pool_scope_async() around the whole crawl, sized to the
# crawl's own concurrency, so pages reuse a shared pool of browsers instead of
# one launch per page; a single-page analyse() call (outside a crawl) has no
# active scope and keeps using the direct per-call render unchanged.


class _CountingFakePage:
    def goto(self, url: str, timeout: int = 0, wait_until: str = "") -> None:
        pass

    def content(self) -> str:
        return "<html><body>rendered</body></html>"

    def close(self) -> None:
        pass


class _CountingFakeBrowser:
    def __init__(self) -> None:
        self.pages_created = 0

    def new_page(self, user_agent: str = "", **kwargs: object) -> _CountingFakePage:
        self.pages_created += 1
        return _CountingFakePage()

    def close(self) -> None:
        pass


class _CountingFakeManager:
    def __init__(self) -> None:
        self.launch_count = 0
        self.stopped = False
        self.browsers: list[_CountingFakeBrowser] = []

    def launch(self) -> _CountingFakeBrowser:
        self.launch_count += 1
        browser = _CountingFakeBrowser()
        self.browsers.append(browser)
        return browser

    def stop(self) -> None:
        self.stopped = True


@pytest.mark.asyncio
async def test_single_page_audit_falls_back_to_direct_render_without_a_pool(monkeypatch, local_server):
    from silentfrog.render_diff import RenderResult
    from silentfrog.render_pool import active_render_pool

    calls: list[str] = []

    def fake_render_with_playwright(url, timeout_seconds=15, collect_vitals=False):
        calls.append(url)
        # No crawl_site() is running, so no render_pool_scope is active —
        # _render_page must fall back to the direct call, never a pool.
        assert active_render_pool() is None
        return RenderResult(url=url, rendered_html="<html><body>rendered</body></html>")

    monkeypatch.setattr(crawler, "render_with_playwright", fake_render_with_playwright)
    opts = dataclasses.replace(CrawlOptions.default(), ssr_parity_check=True)

    payload = await analyse(local_server, timeout=5, options=opts)

    assert calls == [local_server]
    assert payload.render.get("status") in {"good", "warning", "critical"}


@pytest.mark.asyncio
async def test_stock_site_crawl_makes_zero_renders(monkeypatch, local_server):
    # H4/M8/M4 invariant: render_js and ssr_parity_check both default False,
    # so a stock crawl must never touch the (pooled or direct) render path —
    # unchanged by threading the pool through the crawl.
    from silentfrog.site_crawl_types import SiteCrawlConfig

    render_calls: list[str] = []

    async def fake_render_page(url, timeout, collect_vitals):
        render_calls.append(url)
        return None

    monkeypatch.setattr(crawler, "_render_page", fake_render_page)

    config = SiteCrawlConfig.from_text(
        base_url=local_server,
        url_list_text=f"{local_server}?a=1\n{local_server}?b=2",
        crawl_options=CrawlOptions.default(),
        limit=5,
    )
    report = await site_crawler.crawl_site(config, timeout=5)

    assert report.failed_count == 0
    assert render_calls == []


@pytest.mark.asyncio
async def test_site_crawl_reuses_one_render_pool_across_pages_and_closes_it(monkeypatch, local_server):
    from silentfrog.crawl_mode import CrawlMode
    from silentfrog.site_crawl_types import SiteCrawlConfig, SpiderConfig

    manager = _CountingFakeManager()
    monkeypatch.setattr(
        site_crawler,
        "render_pool_scope_async",
        functools.partial(render_pool_module.render_pool_scope_async, browser_factory=lambda: manager),
    )
    # Playwright itself is never installed in CI; the pool path is gated on
    # render_pool.playwright_available() so it's stubbed here the same way
    # bot_render's tests stub its own availability gate.
    monkeypatch.setattr(crawler, "playwright_available", lambda: True)

    opts = dataclasses.replace(CrawlOptions.default(), render_js=True)
    config = SiteCrawlConfig.from_text(
        base_url=local_server,
        url_list_text=f"{local_server}?a=1\n{local_server}?b=2",
        crawl_options=opts,
        limit=5,
        # Pinned to 1 so the pool (sized to this crawl's own concurrency,
        # render-pool repair) launches exactly one browser — the property
        # this test is about is browser REUSE across pages, not sizing
        # (covered separately below).
        spider=SpiderConfig(mode=CrawlMode.LIST, max_urls=5, crawl_concurrency=1),
    )

    report = await site_crawler.crawl_site(config, timeout=5)

    assert report.failed_count == 0
    # Both pages rendered through ONE launched browser — the shared pool —
    # instead of one fresh Chromium per page.
    assert manager.launch_count == 1
    assert sum(browser.pages_created for browser in manager.browsers) == 2
    # The crawl-scoped pool is torn down when the crawl ends.
    assert manager.stopped is True


@pytest.mark.asyncio
async def test_site_crawl_sizes_the_render_pool_to_its_own_concurrency(monkeypatch, local_server):
    # render-pool repair (MAJOR): one worker thread serialised every render
    # regardless of the crawl's concurrency, making a render-enabled crawl
    # SLOWER than the pre-pool direct-call path at concurrency > 1. The pool
    # must actually put N browsers to work for an N-concurrency crawl.
    from silentfrog.crawl_mode import CrawlMode
    from silentfrog.site_crawl_types import SiteCrawlConfig, SpiderConfig

    manager = _CountingFakeManager()
    monkeypatch.setattr(
        site_crawler,
        "render_pool_scope_async",
        functools.partial(render_pool_module.render_pool_scope_async, browser_factory=lambda: manager),
    )
    monkeypatch.setattr(crawler, "playwright_available", lambda: True)

    opts = dataclasses.replace(CrawlOptions.default(), render_js=True)
    config = SiteCrawlConfig.from_text(
        base_url=local_server,
        url_list_text=f"{local_server}?a=1\n{local_server}?b=2\n{local_server}?c=3",
        crawl_options=opts,
        limit=5,
        spider=SpiderConfig(mode=CrawlMode.LIST, max_urls=5, crawl_concurrency=3),
    )

    report = await site_crawler.crawl_site(config, timeout=5)

    assert report.failed_count == 0
    # 3-way crawl concurrency -> 3 worker threads, each launching its own
    # browser off the SAME shared manager. This guards the SIZING only
    # (forcing workers=1 anywhere on the path fails it); it does not prove the
    # renders overlapped, since every worker launches eagerly whether or not
    # it ends up dequeuing a job.
    assert manager.launch_count == 3
    assert sum(browser.pages_created for browser in manager.browsers) == 3
    assert manager.stopped is True


# --- v2.0 gap fix: _semrush_enabled / _semrush_max_calls env-vs-config ---
# A Settings-dialog opt-in used to have no effect on a crawl because these
# read only the env var; now they fall back to the persisted SemrushConfig,
# with env still winning so headless/CI behaviour is unchanged.


def test_semrush_enabled_env_wins_over_config(monkeypatch, tmp_path):
    from silentfrog.integrations.semrush.config import SemrushConfig, save_config

    monkeypatch.setenv("SILENTFROG_DATA_DIR", str(tmp_path))
    save_config(SemrushConfig(enabled=False))
    monkeypatch.setenv("SILENTFROG_SEMRUSH_ENABLE", "1")

    assert crawler._semrush_enabled() is True


def test_semrush_enabled_falls_back_to_config_when_env_unset(monkeypatch, tmp_path):
    from silentfrog.integrations.semrush.config import SemrushConfig, save_config

    monkeypatch.delenv("SILENTFROG_SEMRUSH_ENABLE", raising=False)
    monkeypatch.setenv("SILENTFROG_DATA_DIR", str(tmp_path))
    save_config(SemrushConfig(enabled=True))

    assert crawler._semrush_enabled() is True


def test_semrush_enabled_false_when_neither_env_nor_config_set(monkeypatch, tmp_path):
    monkeypatch.delenv("SILENTFROG_SEMRUSH_ENABLE", raising=False)
    monkeypatch.setenv("SILENTFROG_DATA_DIR", str(tmp_path))

    assert crawler._semrush_enabled() is False


def test_semrush_max_calls_env_wins_over_config(monkeypatch, tmp_path):
    from silentfrog.integrations.semrush.config import SemrushConfig, save_config

    monkeypatch.setenv("SILENTFROG_DATA_DIR", str(tmp_path))
    save_config(SemrushConfig(max_calls=5))
    monkeypatch.setenv("SILENTFROG_SEMRUSH_MAX_CALLS", "42")

    assert crawler._semrush_max_calls() == 42


def test_semrush_max_calls_falls_back_to_config_when_env_unset(monkeypatch, tmp_path):
    from silentfrog.integrations.semrush.config import SemrushConfig, save_config

    monkeypatch.delenv("SILENTFROG_SEMRUSH_MAX_CALLS", raising=False)
    monkeypatch.setenv("SILENTFROG_DATA_DIR", str(tmp_path))
    save_config(SemrushConfig(max_calls=17))

    assert crawler._semrush_max_calls() == 17


def test_semrush_max_calls_defaults_to_100_when_neither_set(monkeypatch, tmp_path):
    monkeypatch.delenv("SILENTFROG_SEMRUSH_MAX_CALLS", raising=False)
    monkeypatch.setenv("SILENTFROG_DATA_DIR", str(tmp_path))

    assert crawler._semrush_max_calls() == 100
