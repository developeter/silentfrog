"""End-to-end crawl over a local site whose responses are awkward but common:
legacy encodings, gzipped sitemaps, linked files, lowercase headers."""

from __future__ import annotations

import asyncio
import gzip
import logging
import sqlite3
from collections import Counter

import pytest
from aiohttp import web  # type: ignore[reportMissingImports]
from bs4 import BeautifulSoup

from silentfrog import crawl_http
from silentfrog.audit_issues import issues_for_payload, issues_for_site_report
from silentfrog.bot_challenge import is_bot_challenge
from silentfrog.crawl_mode import CrawlMode
from silentfrog.crawl_options import AuditProfile, CrawlOptions
from silentfrog.crawl_store import CrawlStore
from silentfrog.parsers_meta import _extract_hreflang, _meta_robots_value
from silentfrog.seo_crawler import BotChallengeError, NotHtmlError, analyse
from silentfrog.site_crawl_types import (
    SITEMAP_SOURCE,
    SiteCrawlConfig,
    SiteCrawlReport,
    SpiderConfig,
    with_default_scheme,
)
from silentfrog.site_crawler import _build_frontier, _filter_urls, _parse_sitemap, crawl_site
from silentfrog.transport import allow_private_network, open_crawl_session, shared_connections

_NAV = '<a href="/latin">l</a><a href="/file.pdf">pdf</a><a href="/hidden">h</a><a href="mailto:a@e.com">m</a>'


def _html(title: str, body: str = "") -> str:
    return f"<html><head><title>{title}</title></head><body><h1>{title}</h1>{_NAV}{body}</body></html>"


@pytest.fixture
async def site(aiohttp_server):
    hits: Counter[tuple[str, str]] = Counter()

    async def handle(request: web.Request) -> web.Response:
        hits[(request.method, request.path)] += 1
        origin = f"http://{request.host}"
        if request.path == "/latin":
            body = _html("Perché la città è più bella").encode("latin-1")
            return web.Response(body=body, headers={"Content-Type": "text/html; charset=ISO-8859-1"})
        if request.path == "/hidden":
            return web.Response(text=_html("Hidden"), content_type="text/html", headers={"x-robots-tag": "noindex"})
        if request.path == "/file.pdf":
            return web.Response(body=b"%PDF-1.4", content_type="application/pdf")
        if request.path == "/guarded":
            screen = '<title>Client Challenge</title><script src="/_fs-ch-1T1w/script.js"></script>'
            return web.Response(text=screen, content_type="text/html")
        if request.path == "/robots.txt":
            return web.Response(text=f"User-agent: *\nSitemap: {origin}/map.xml.gz\n")
        if request.path == "/map.xml.gz":
            xml = f"<urlset><url><loc>{origin}/only-in-sitemap</loc></url></urlset>"
            return web.Response(body=gzip.compress(xml.encode()), content_type="application/x-gzip")
        if request.path in {"/", "/only-in-sitemap"}:
            return web.Response(text=_html(request.path), content_type="text/html")
        return web.Response(status=404)

    app = web.Application()
    app.router.add_get("/{tail:.*}", handle)
    server = await aiohttp_server(app)
    return str(server.make_url("/")), hits


def _options(profile: AuditProfile = AuditProfile.STANDARD) -> CrawlOptions:
    return CrawlOptions.from_ui(gentle_mode=False, max_parallel=4, profile=profile, allow_private_network=True)


async def _crawl(base: str, **kwargs) -> SiteCrawlReport:
    spider = SpiderConfig(mode=CrawlMode.HYBRID, politeness_delay_ms=0, max_urls=50)
    return await crawl_site(SiteCrawlConfig.from_text(base_url=base, spider=spider, **kwargs))


async def test_crawl_reports_what_the_site_really_serves(site, caplog) -> None:
    base, hits = site
    with caplog.at_level(logging.WARNING, logger="silentfrog.transport"):
        report = await _crawl(base, crawl_options=_options())
    pages = {result.url.removeprefix(base): result for result in report.results}

    assert set(pages) == {"", "latin", "hidden", "file.pdf", "only-in-sitemap"}
    assert pages["latin"].title == "Perché la città è più bella"
    assert pages["hidden"].indexability == "Noindex"
    assert (pages["file.pdf"].status, report.skipped_count) == ("skipped", 1)
    assert "application/pdf" in pages["file.pdf"].issue_summary()
    assert pages["only-in-sitemap"].discovered_from == SITEMAP_SOURCE
    assert pages["latin"].discovered_from == base
    orphans = [issue.url for issue in issues_for_site_report(report) if issue.issue_id == "links.orphan_page"]
    assert orphans == [base + "only-in-sitemap"]
    assert [result.link_issue_count for result in report.results] == [0] * 5  # mailto: is not a broken link
    # Four pages share the same navigation, yet no target is probed twice, and
    # a page that was already downloaded is never probed for its own status.
    assert max(count for (method, _path), count in hits.items() if method == "HEAD") == 1
    assert hits[("HEAD", "/only-in-sitemap")] == 0
    assert len(caplog.records) == 1


@pytest.mark.parametrize("stored", [True, False])
async def test_a_crawl_cut_by_the_url_limit_says_so(site, tmp_path, stored: bool) -> None:
    base, _hits = site

    async def warning_for(limit: int) -> str:
        store = CrawlStore(tmp_path / f"{limit}.db") if stored else None
        spider = SpiderConfig(politeness_delay_ms=0, max_urls=limit)
        config = SiteCrawlConfig.from_text(base_url=base, spider=spider, crawl_options=_options())
        report = await crawl_site(config, store=store)
        if store is not None:
            store.close()
        return report.warning

    assert "stopped at the limit of 3 URLs" in await warning_for(3)
    assert await warning_for(5) == ""  # exactly the size of the site


async def test_a_crawl_that_cannot_save_stops_with_the_error(site, tmp_path, monkeypatch) -> None:
    def disk_full(*_args) -> None:
        raise sqlite3.OperationalError("database or disk is full")

    base, _hits = site
    store = CrawlStore(tmp_path / "crawl.db")
    monkeypatch.setattr(store, "save_audit", disk_full)
    config = SiteCrawlConfig.from_text(base_url=base, crawl_options=_options())
    with pytest.raises(sqlite3.OperationalError, match="disk is full"):
        await asyncio.wait_for(crawl_site(config, store=store), timeout=10)
    store.close()


async def test_queueing_for_a_probe_slot_does_not_break_healthy_links(aiohttp_server, monkeypatch) -> None:
    async def slow(_request: web.Request) -> web.Response:
        await asyncio.sleep(0.1)
        return web.Response()

    app = web.Application()
    app.router.add_get("/{tail:.*}", slow)
    base = str((await aiohttp_server(app)).make_url("/"))
    monkeypatch.setattr(crawl_http, "_MAX_CONCURRENT_PROBES", 2)
    with allow_private_network(), crawl_http.probe_cache_scope():
        async with shared_connections(), open_crawl_session() as session:
            # aiohttp counts its own queue against the timeout, so it must not have one.
            assert session.connector.limit == 0
            # Two at a time, the last pair starts long after one timeout has passed.
            probes = [crawl_http._link_status(session, f"{base}{n}", 0.4, _options()) for n in range(24)]
            statuses = await asyncio.gather(*probes)
    assert Counter(statuses) == {200: 24}


async def test_hreflang_codes_are_judged_as_written() -> None:
    page = "https://e.com/en"
    codes = {
        "en-US": page,
        "zh-Hant-TW": "https://e.com/tw",
        "x-default": "https://e.com/",
        "english": "https://e.com/x",
    }
    tags = "".join(f'<link rel="alternate" hreflang="{code}" href="{href}">' for code, href in codes.items())
    duplicate = '<link rel="alternate" hreflang="en-US" href="https://e.com/us">'
    rows = await _extract_hreflang(page, BeautifulSoup(tags + duplicate, "html.parser"), probe=False)
    assert rows == [
        ["en-US", page, "-", "Yes", "Yes"],
        ["zh-Hant-TW", "https://e.com/tw", "-", "Yes", "No"],
        ["x-default", "https://e.com/", "-", "Yes", "No"],
        ["english", "https://e.com/x", "-", "No", "No"],
        ["en-US", "https://e.com/us", "-", "Yes", "No"],
    ]


async def test_unprobed_links_and_canonicals_are_not_reported_as_broken(site) -> None:
    base, _hits = site
    payload = await analyse(base + "latin", options=_options(AuditProfile.LIGHTWEIGHT))
    assert "links.bad_status" not in {issue.issue_id for issue in issues_for_payload(base, payload)}


async def test_auditing_a_file_explains_why_there_is_nothing_to_audit(site) -> None:
    base, _hits = site
    with pytest.raises(NotHtmlError, match="served as application/pdf"):
        await analyse(base + "file.pdf", options=_options())


def test_sitemap_accepts_text_lists_boms_and_a_declared_encoding() -> None:
    assert _parse_sitemap("https://e.com/a\nnot a url\nhttps://e.com/b\n").urls == (
        "https://e.com/a",
        "https://e.com/b",
    )
    declared = (
        '\ufeff\n<?xml version="1.0" encoding="ISO-8859-1"?><urlset><url><loc>https://e.com/è</loc></url></urlset>'
    )
    assert _parse_sitemap(declared).urls == ("https://e.com/è",)


@pytest.mark.parametrize(
    ("header", "html", "expected"),
    [
        ("noindex", "", "noindex"),
        ("max-snippet:50", '<meta name="robots" content="noindex, follow">', "max-snippet:50, noindex, follow"),
        ("otherbot: noindex, nofollow", "", ""),
        ("otherbot: noindex\ngooglebot: nofollow", "", "nofollow"),
        ("", '<meta name="googlebot" content="noindex">', "noindex"),
    ],
)
def test_robots_directives_from_headers_and_meta_are_combined(header: str, html: str, expected: str) -> None:
    assert _meta_robots_value({"x-robots-tag": header}, BeautifulSoup(html, "html.parser")) == expected


@pytest.mark.parametrize("typed", ["https://example.com", "example.com", "https://www.example.com"])
def test_www_and_bare_domain_are_the_same_site(typed: str) -> None:
    config = SiteCrawlConfig.from_text(base_url=typed)
    frontier = _build_frontier(config)
    for url in ("https://example.com/a", "https://www.example.com/a"):
        assert frontier.in_scope(url, 1)
        assert _filter_urls([url], config) == [url]
    assert not frontier.in_scope("https://shop.example.com/a", 1)
    assert not frontier.in_scope("https://notexample.com/a", 1)


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        (" example.com/a ", "https://example.com/a"),
        ("localhost:8000", "http://localhost:8000"),
        ("http://e.com", "http://e.com"),
        ("not a url", "not a url"),
        ("", ""),
    ],
)
def test_default_scheme(typed: str, expected: str) -> None:
    assert with_default_scheme(typed) == expected


async def test_an_anti_bot_page_is_reported_instead_of_audited(site) -> None:
    base, _hits = site
    with pytest.raises(BotChallengeError, match="anti-bot page"):
        await analyse(base + "guarded", options=_options())


@pytest.mark.parametrize(
    ("headers", "body", "expected"),
    [
        ({"CF-Mitigated": "challenge"}, "", True),
        ({"x-amzn-waf-action": "captcha"}, "", True),
        ({}, '<iframe src="https://geo.captcha-delivery.com/captcha/?x=1"></iframe>', True),
        ({}, "<script>AwsWafIntegration.forceRefreshToken().then(reload)</script>", True),
        ({"server": "cloudflare", "cf-ray": "1"}, "<h1>Shop</h1>", False),
        ({}, '<h1>Shop</h1><script src="/_Incapsula_Resource?x=1"></script>', False),
    ],
)
def test_challenge_pages_are_told_from_protected_sites(headers: dict[str, str], body: str, expected: bool) -> None:
    assert is_bot_challenge(headers, body) is expected
