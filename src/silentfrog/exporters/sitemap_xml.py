"""XML sitemap generator (sitemaps.org protocol) from a completed Site Crawl.

Lists the canonical address of every page search engines can index. ``lastmod``,
``priority`` and ``changefreq`` are left out: a crawl cannot know when a page
last changed in substance, and Google ignores the other two.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from itertools import batched
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit
from xml.sax.saxutils import escape

from ..crawl_run_repository import stream_report_results
from ..site_crawl_types import SiteCrawlReport, SiteCrawlResult
from ..web_hosts import is_same_site_host

MAX_URLS_PER_FILE = 50_000
_NAMESPACE = "http://www.sitemaps.org/schemas/sitemap/0.9"
_INDEXABLE_PREFIX = "Indexable"
_URL_SAFE = "/%:@!$&'()*+,;=~?"


def sitemap_urls(base_url: str, results: Iterable[SiteCrawlResult]) -> list[str]:
    """Sorted, unique addresses that belong in the sitemap of ``base_url``."""
    host = urlsplit(base_url).netloc
    urls = {_page_address(result) for result in results if result.indexability.startswith(_INDEXABLE_PREFIX)}
    return sorted(_percent_encoded(url) for url in urls if not host or is_same_site_host(urlsplit(url).netloc, host))


def export_sitemap_xml(report: SiteCrawlReport, file_path: Path) -> list[Path]:
    """Write the sitemap and return the files written, none when no page is indexable.

    Past the protocol's 50,000-URL cap, ``file_path`` becomes a sitemap index
    and the pages go to numbered files next to it.
    """
    urls = sitemap_urls(report.base_url, stream_report_results(report))
    if not urls:
        return []
    file_path.parent.mkdir(parents=True, exist_ok=True)
    if len(urls) <= MAX_URLS_PER_FILE:
        return [_write(file_path, "urlset", "url", urls)]
    parts = [
        _write(file_path.with_stem(f"{file_path.stem}-{number}"), "urlset", "url", chunk)
        for number, chunk in enumerate(batched(urls, MAX_URLS_PER_FILE), start=1)
    ]
    origin = urlunsplit((*urlsplit(report.base_url or urls[0])[:2], "", "", ""))
    index = _write(file_path, "sitemapindex", "sitemap", [f"{origin}/{quote(part.name)}" for part in parts])
    return [index, *parts]


def _page_address(result: SiteCrawlResult) -> str:
    canonical = result.payload.canonical if result.payload else None
    if canonical and canonical.is_self and canonical.target:
        return canonical.target
    return result.url


def _percent_encoded(url: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, quote(parts.path, _URL_SAFE), quote(parts.query, _URL_SAFE), ""))


def _write(path: Path, root: str, entry: str, urls: Sequence[str]) -> Path:
    rows = "".join(f"  <{entry}><loc>{escape(url)}</loc></{entry}>\n" for url in urls)
    path.write_text(
        f'<?xml version="1.0" encoding="UTF-8"?>\n<{root} xmlns="{_NAMESPACE}">\n{rows}</{root}>\n',
        encoding="utf-8",
    )
    return path


__all__ = ["MAX_URLS_PER_FILE", "export_sitemap_xml", "sitemap_urls"]
