from __future__ import annotations

import dataclasses

import pytest
from aiohttp import web  # type: ignore[reportMissingImports]

from silentfrog import site_crawler  # type: ignore[reportMissingImports]
from silentfrog.crawl_mode import CrawlMode  # type: ignore[reportMissingImports]
from silentfrog.crawl_options import AuditProfile, CrawlOptions  # type: ignore[reportMissingImports]
from silentfrog.crawl_types import CrawlPayload  # type: ignore[reportMissingImports]
from silentfrog.site_crawl_types import SiteCrawlConfig, SpiderConfig  # type: ignore[reportMissingImports]
from silentfrog.transport import allow_private_network, open_crawl_session  # type: ignore[reportMissingImports]


def _payload(url: str, title: str = "Example Title") -> CrawlPayload:
    return CrawlPayload.from_raw(
        {
            "meta": [["title", title, str(len(title))], ["description", "A useful page description.", "26"]],
            "headers": [["h1", title]],
            "images": [],
            "links": [],
            "schema": {"summary": {"total": 1, "by_type": {"WebPage": 1}}, "blocks": [], "issues": []},
            "canonical": {"target": url, "self": True, "multiple": False, "status": "200"},
            "redirect": {"chain": [url], "hops": 0, "final_status": "200", "final_url": url, "loop": False},
            "robots": {"*": [["Allow", "/"]]},
            "meta_robots": "index, follow",
            "hreflang": [],
            "ai_crawl": [],
            "serp": {
                "title": title,
                "description": "",
                "url": url,
                "site_name": "",
                "breadcrumb": "",
                "favicon": "",
            },
            "serp_audit": {},
            "keywords": [],
            "content_quality": {},
            "ai_visibility": {
                "summary": {
                    "verdict": "Needs work",
                    "good_count": 1,
                    "warning_count": 1,
                    "critical_count": 0,
                },
                "checks": [],
            },
            "performance": {"summary": {"verdict": "Good"}},
            "social": {},
        }
    )


def test_site_crawl_result_uses_fetch_status_before_redirect_probe_status() -> None:
    url = "https://example.com/page"
    payload = CrawlPayload.from_raw(
        {
            **_payload(url).to_mapping(),
            "redirect": {"chain": [url], "hops": 0, "final_status": "403", "loop": False},
            "performance": {"status": 200, "summary": {"verdict": "Good"}},
        }
    )

    result = site_crawler.SiteCrawlResult.from_payload(url, payload)

    assert result.status == "200"
    assert result.redirect_status == "403"
    assert result.row()[1:4] == ["200", "403", url]


def test_from_text_threads_limit_into_spider_max_urls_for_cli_callers() -> None:
    # Regression: the CLI's default/primary crawl (base URL only -> HYBRID
    # mode, via _crawl_cmd) never passed spider=, so --limit only bounded the
    # one-shot seed list (_filter_urls) and not spider.max_urls, the actual
    # crawl-time admission cap used by the frontier/work-source
    # (site_crawler._build_frontier / _make_work_source). That left every
    # scheduled HYBRID crawl bounded by SpiderConfig's undocumented 100_000
    # default instead of the user's --limit. The GUI is unaffected: it always
    # passes spider=self._spider_from_ui() explicitly.
    config = SiteCrawlConfig.from_text(base_url="https://example.com", limit=3)

    assert config.spider.mode is CrawlMode.HYBRID  # the CLI's default path
    assert config.spider.max_urls == 3
    assert config.limit == 3


def test_from_text_defaults_to_standard_profile_for_cli_callers() -> None:
    # Regression: callers that don't pass crawl_options= (the CLI/scheduled
    # path, cli.py _crawl_cmd) fell through CrawlOptions.from_ui's base=
    # CrawlOptions.default(), whose profile is DEEP. The GUI's sole from_text
    # call always passes crawl_options=CrawlOptions.from_ui(...,
    # profile=AuditProfile.STANDARD) explicitly (site_crawl_gui.py, H4: site
    # crawls default to STANDARD), so "the same" crawl command was silently
    # far more expensive from the CLI than from the GUI. from_text's own
    # implicit default must match the GUI's documented STANDARD default.
    config = SiteCrawlConfig.from_text(base_url="https://example.com")

    assert config.crawl_options.profile is AuditProfile.STANDARD


@pytest.mark.asyncio
async def test_build_seeds_sitemap_mode_parses_sitemap_index_filters_and_caps(aiohttp_server):
    # Regression target moved from the deleted resolve_site_urls (dead code,
    # zero production callers) to _build_seeds — the seed builder crawl_site
    # actually calls. SITEMAP mode runs the same sitemap fetch/filter/cap
    # logic the old sitemap_url branch did (via _seed_from_sitemap); it does
    # not also seed config.url_list, which that branch prepended — irrelevant
    # here (no url_list is set), and this keeps the coverage on the real path.
    async def index(_):
        body = f"""<?xml version="1.0"?>
        <sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
            <sitemap><loc>{server.make_url("/sitemap-products.xml")}</loc></sitemap>
        </sitemapindex>"""
        return web.Response(text=body, content_type="application/xml")

    async def sitemap(_):
        base = str(server.make_url("/"))
        body = f"""<?xml version="1.0"?>
        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
            <url><loc>{base}design/table/</loc><image:image xmlns:image="http://www.google.com/schemas/sitemap-image/1.1"><image:loc>{base}asset.jpg</image:loc></image:image></url>
            <url><loc>{base}design/private/</loc></url>
            <url><loc>{base}news/story/</loc></url>
        </urlset>"""
        return web.Response(text=body, content_type="application/xml")

    app = web.Application()
    app.router.add_get("/sitemap.xml", index)
    app.router.add_get("/sitemap-products.xml", sitemap)
    server = await aiohttp_server(app)

    config = SiteCrawlConfig.from_text(
        base_url=str(server.make_url("/")),
        sitemap_url=str(server.make_url("/sitemap.xml")),
        include_text="/design/",
        exclude_text="private",
        limit=1,
        spider=SpiderConfig(mode=CrawlMode.SITEMAP),
    )

    # The sitemap is served from a loopback test server; opt past the SSRF guard.
    with allow_private_network():
        urls = await site_crawler._build_seeds(config, timeout=5)

    assert urls == [str(server.make_url("/design/table/"))]


@pytest.mark.asyncio
async def test_build_seeds_sitemap_mode_discovers_sitemap_from_robots(aiohttp_server):
    async def robots(_):
        return web.Response(text=f"Sitemap: {server.make_url('/branch-sitemap.xml')}\n")

    async def sitemap(_):
        body = f"""<?xml version="1.0"?>
        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
            <url><loc>{server.make_url("/design/table/")}</loc></url>
            <url><loc>{server.make_url("/news/story/")}</loc></url>
        </urlset>"""
        return web.Response(text=body, content_type="application/xml")

    app = web.Application()
    app.router.add_get("/robots.txt", robots)
    app.router.add_get("/branch-sitemap.xml", sitemap)
    server = await aiohttp_server(app)

    config = SiteCrawlConfig.from_text(
        base_url=str(server.make_url("/")),
        include_text="/design/",
        spider=SpiderConfig(mode=CrawlMode.SITEMAP),
    )

    with allow_private_network():
        urls = await site_crawler._build_seeds(config, timeout=5)

    assert urls == [str(server.make_url("/design/table/"))]


@pytest.mark.asyncio
async def test_nested_sitemaps_are_read_in_order_once_each(monkeypatch) -> None:
    tree = {
        "https://e.com/index.xml": ([], ["https://e.com/a.xml", "https://e.com/b.xml", "https://e.com/index.xml"]),
        "https://e.com/a.xml": (["https://e.com/a1", "https://e.com/a2"], []),
        "https://e.com/b.xml": (["https://e.com/b1"], ["https://e.com/a.xml"]),
    }
    read: list[str] = []

    async def fetch(url: str, _config: object, _timeout: int):
        read.append(url)
        pages, children = tree[url]
        return site_crawler._SitemapItems(urls=tuple(pages), sitemaps=tuple(children))

    monkeypatch.setattr(site_crawler, "_fetch_sitemap", fetch)
    config = SiteCrawlConfig.from_text(base_url="https://e.com/", sitemap_url="https://e.com/index.xml")
    pages = await site_crawler._read_sitemaps([config.sitemap_url], config, timeout=5)
    assert pages == ["https://e.com/a1", "https://e.com/a2", "https://e.com/b1"]
    assert sorted(read) == sorted(tree)


@pytest.mark.asyncio
async def test_build_seeds_sitemap_mode_prefers_robots_sitemap_over_common_paths(aiohttp_server):
    # Regression: _discover_sitemap_urls used to always probe the 3 hardcoded
    # common paths and union whatever they returned with the robots-declared
    # sitemap, even when robots.txt was already authoritative. An unrelated
    # sitemap sitting at /sitemap.xml would then silently scope-creep into
    # the crawl. robots.txt naming a Sitemap: must short-circuit the common
    # path probes entirely. SITEMAP mode (unlike HYBRID) seeds ONLY from the
    # sitemap, so the result is exactly the robots-declared page, not
    # base_url + sitemap.
    common_path_requested = {"hit": False}

    async def robots(_):
        return web.Response(text=f"Sitemap: {server.make_url('/branch-sitemap.xml')}\n")

    async def branch_sitemap(_):
        body = f"""<?xml version="1.0"?>
        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
            <url><loc>{server.make_url("/only-in-robots.html")}</loc></url>
        </urlset>"""
        return web.Response(text=body, content_type="application/xml")

    async def common_sitemap(_):
        common_path_requested["hit"] = True
        body = f"""<?xml version="1.0"?>
        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
            <url><loc>{server.make_url("/only-in-default.html")}</loc></url>
        </urlset>"""
        return web.Response(text=body, content_type="application/xml")

    app = web.Application()
    app.router.add_get("/robots.txt", robots)
    app.router.add_get("/branch-sitemap.xml", branch_sitemap)
    app.router.add_get("/sitemap.xml", common_sitemap)
    server = await aiohttp_server(app)

    config = SiteCrawlConfig.from_text(base_url=str(server.make_url("/")), spider=SpiderConfig(mode=CrawlMode.SITEMAP))

    with allow_private_network():
        discovered = await site_crawler._discover_sitemap_urls(config, timeout=5)
        urls = await site_crawler._build_seeds(config, timeout=5)

    assert str(server.make_url("/sitemap.xml")) not in discovered
    assert common_path_requested["hit"] is False
    assert urls == [str(server.make_url("/only-in-robots.html"))]


@pytest.mark.asyncio
async def test_build_seeds_sitemap_mode_discovers_common_sitemap_path(aiohttp_server):
    async def sitemap(_):
        body = f"""<?xml version="1.0"?>
        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
            <url><loc>{server.make_url("/page-one/")}</loc></url>
        </urlset>"""
        return web.Response(text=body, content_type="application/xml")

    app = web.Application()
    app.router.add_get("/sitemap.xml", sitemap)
    server = await aiohttp_server(app)
    config = SiteCrawlConfig.from_text(base_url=str(server.make_url("/")), spider=SpiderConfig(mode=CrawlMode.SITEMAP))

    with allow_private_network():
        urls = await site_crawler._build_seeds(config, timeout=5)

    assert urls == [str(server.make_url("/page-one/"))]


@pytest.mark.asyncio
async def test_crawl_site_sitemap_mode_with_nothing_discovered_warns(aiohttp_server):
    # Defect repro: the user explicitly picks Sitemap-only mode (no
    # sitemap_url given), robots.txt has no Sitemap: line, and no sitemap
    # exists at the common paths -> _build_seeds returns []. The crawl must
    # not silently "succeed" with discovered 0 / crawled 0 and an empty
    # warning; it must explain what happened and how to fix it. HYBRID (the
    # default mode) is unaffected -- it always seeds config.base_url too.
    async def robots(_):
        return web.Response(text="User-agent: *\nAllow: /\n")

    app = web.Application()
    app.router.add_get("/robots.txt", robots)
    server = await aiohttp_server(app)

    config = SiteCrawlConfig.from_text(
        base_url=str(server.make_url("/")),
        spider=SpiderConfig(mode=CrawlMode.SITEMAP),
    )

    with allow_private_network():
        report = await site_crawler.crawl_site(config, timeout=5)

    assert report.discovered_count == 0
    assert report.results == ()
    assert config.base_url in report.warning
    assert "No URLs were found in any sitemap" in report.warning


@pytest.mark.asyncio
async def test_build_seeds_hybrid_mode_falls_back_to_base_url_when_sitemap_detection_finds_nothing(monkeypatch):
    # HYBRID is the CLI/default mode (test_from_text_threads_limit_into_spider_max_urls_for_cli_callers).
    # _build_seeds must still seed the crawl from base_url when sitemap
    # discovery finds nothing — this is the real base-URL fallback crawl_site
    # depends on, previously covered only by the dead resolve_site_urls.
    async def no_sitemaps(*_args, **_kwargs):
        return []

    monkeypatch.setattr(site_crawler, "_discover_sitemap_urls", no_sitemaps)
    config = SiteCrawlConfig.from_text(base_url="https://example.com")
    assert config.spider.mode is CrawlMode.HYBRID

    urls = await site_crawler._build_seeds(config, timeout=5)

    assert urls == ["https://example.com/"]


@pytest.mark.asyncio
async def test_crawl_site_posture_wraps_discovery(monkeypatch):
    # H7 follow-up: the crawl's TLS/SSRF opt-ins must wrap the whole
    # orchestration, so seed / robots / sitemap discovery runs under the
    # configured posture — not only analyse(). Spy the posture the seam would
    # apply at the very first discovery step (_build_seeds).
    seen: dict[str, object] = {}

    async def spy_build_seeds(config, timeout):
        async with open_crawl_session() as session:
            seen["allow_private"] = session.connector._allow_private
            seen["tls_verified"] = session.connector._ssl is not False
        return []  # no seeds -> the crawl ends immediately

    monkeypatch.setattr(site_crawler, "_build_seeds", spy_build_seeds)

    # Secure defaults: discovery vets SSRF and verifies TLS.
    await site_crawler.crawl_site(SiteCrawlConfig.from_text(base_url="https://example.com"))
    assert seen == {"allow_private": False, "tls_verified": True}

    # Explicit opt-ins reach discovery, not only the per-URL analyse().
    opts = dataclasses.replace(CrawlOptions.default(), allow_insecure_tls=True, allow_private_network=True)
    await site_crawler.crawl_site(SiteCrawlConfig.from_text(base_url="https://example.com", crawl_options=opts))
    assert seen == {"allow_private": True, "tls_verified": False}


@pytest.mark.asyncio
async def test_crawl_site_returns_cached_payloads_and_failed_rows(monkeypatch):
    ok_url = "https://example.com/ok"
    fail_url = "https://example.com/fail"
    events: list[dict] = []

    async def fake_analyse(url: str, timeout: int, options=None):
        if url == fail_url:
            raise RuntimeError("boom")
        return _payload(url, title="OK")

    monkeypatch.setattr(site_crawler, "analyse", fake_analyse)
    config = SiteCrawlConfig.from_text(
        base_url="https://example.com",
        url_list_text=f"{ok_url}\n{fail_url}",
        limit=10,
    )

    report = await site_crawler.crawl_site(config, timeout=5, on_event=events.append)

    assert report.discovered_count == 2
    assert report.failed_count == 1
    assert report.results[0].payload is not None
    assert report.results[1].error == "boom"
    assert any(event["event"] == "discovered" for event in events)
    assert sum(1 for event in events if event["event"] == "row") == 2


@pytest.mark.asyncio
async def test_finalizing_emitted_before_report_build(monkeypatch):
    # item 5: the GUI shows a "Finalizing crawl…" phase while the report is built
    # (store finish + summaries). That only works if the 'finalizing' event is
    # emitted BEFORE _build_report runs — not after crawl_site returns. Reproducing
    # the old defect (emit after the build) makes finalizing_before_build False.
    async def fake_analyse(url: str, timeout: int, options=None):
        return _payload(url)

    monkeypatch.setattr(site_crawler, "analyse", fake_analyse)
    events: list[str] = []
    seen: dict[str, bool] = {}
    real_build = site_crawler._build_report

    def spy_build(*args, **kwargs):
        seen["finalizing_before_build"] = "finalizing" in events
        return real_build(*args, **kwargs)

    monkeypatch.setattr(site_crawler, "_build_report", spy_build)
    config = SiteCrawlConfig.from_text(base_url="https://example.com", url_list_text="https://example.com/ok", limit=10)

    await site_crawler.crawl_site(config, timeout=5, on_event=lambda event: events.append(event["event"]))

    assert "finalizing" in events
    assert seen["finalizing_before_build"] is True


@pytest.mark.asyncio
async def test_crawl_site_cancelled_before_start_processes_nothing(monkeypatch):
    # PR-9 cooperative cancellation: a crawl cancelled before any URL is claimed
    # stops cleanly with NO rows processed (the old behavior marked every pending
    # URL "skipped"). A regression that ignores cancel would analyse a + b and
    # produce two rows, failing this guard.
    cancel = __import__("threading").Event()
    cancel.set()
    analysed: list[str] = []

    async def fake_analyse(url: str, timeout: int, options=None):
        analysed.append(url)
        return _payload(url)

    monkeypatch.setattr(site_crawler, "analyse", fake_analyse)
    config = SiteCrawlConfig.from_text(
        base_url="https://example.com",
        url_list_text="https://example.com/a\nhttps://example.com/b",
    )

    report = await site_crawler.crawl_site(config, cancel_event=cancel)

    assert report.results == ()
    assert analysed == []
