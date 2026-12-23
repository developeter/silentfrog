from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

from silentfrog.content_quality import _text_fingerprint
from silentfrog.crawl_types import CrawlPayload
from silentfrog.issue_model import AuditIssue
from silentfrog.site_crawl_types import SITEMAP_SOURCE, SiteCrawlResult
from silentfrog.site_issues import SiteIssueCollector

_SITE = "https://e.com"


def _page(
    path: str,
    *,
    title: str = "",
    links: Sequence[str] = (),
    canonical: str = "",
    hreflang: Sequence[str] = (),
    robots: str = "",
    fingerprint: str = "",
    source: str = "",
) -> SiteCrawlResult:
    url = _SITE + path
    payload = CrawlPayload.from_raw(
        {
            **dict.fromkeys(("ai_crawl", "headers", "images", "keywords"), []),
            **dict.fromkeys(("robots", "schema", "serp", "serp_audit"), {}),
            "meta": [["title", title or path, "0"], ["description", "", "0"]],
            "links": [[_SITE + target, "a", "Internal", "follow", "200", "", "", "", "com"] for target in links],
            "canonical": {"target": canonical and _SITE + canonical, "self": not canonical},
            "redirect": {"chain": [url], "hops": 0, "final_status": "200"},
            "meta_robots": robots,
            "hreflang": [[target[1:], _SITE + target, "200", "Yes", "No"] for target in hreflang],
            "content_quality": {"text_fingerprint": fingerprint},
        }
    )
    return replace(SiteCrawlResult.from_payload(url, payload), discovered_from=source)


def _findings(*pages: SiteCrawlResult) -> dict[str, list[AuditIssue]]:
    collector = SiteIssueCollector()
    for page in pages:
        collector.observe(page)
    found: dict[str, list[AuditIssue]] = {}
    for issue in collector.issues():
        found.setdefault(issue.issue_id, []).append(issue)
    return found


def _paths(issues: list[AuditIssue]) -> list[str]:
    return [issue.url.removeprefix(_SITE) for issue in issues]


def test_unrelated_pages_produce_nothing() -> None:
    assert _findings(_page("/", links=["/a"]), _page("/a", links=["/"])) == {}


def test_duplicates_are_reported_on_every_indexable_page_that_shares_them() -> None:
    found = _findings(
        _page("/a", title="Shoes", fingerprint="f1"),
        _page("/b", title=" shoes ", fingerprint="f1"),
        _page("/c", title="Shoes", robots="noindex", fingerprint="f1"),
        _page("/d", title="Shoes", canonical="/a", fingerprint="f1"),
        _page("/e", title="Boots", fingerprint="f2"),
    )
    assert set(found) == {"meta.title_duplicate", "content.duplicate_text"}
    assert _paths(found["meta.title_duplicate"]) == ["/a", "/b"]
    assert [item.value for item in found["meta.title_duplicate"][0].evidence] == [_SITE + "/b"]
    assert _paths(found["content.duplicate_text"]) == ["/a", "/b"]


def test_pages_of_one_list_may_share_a_title_but_not_their_text() -> None:
    pages = [_page(path, title="Blog", fingerprint="f1") for path in ("/blog", "/blog/2", "/blog/3")]
    assert set(_findings(*pages)) == {"content.duplicate_text"}
    assert _paths(_findings(*pages, _page("/news", title="Blog"))["meta.title_duplicate"]) == ["/blog", "/news"]


def test_canonical_to_a_page_that_cannot_be_indexed() -> None:
    broken = replace(_page("/gone"), status="404")
    found = _findings(
        broken,
        _page("/hidden", robots="noindex"),
        _page("/a", canonical="/gone"),
        _page("/b", canonical="/hidden"),
        _page("/c", canonical="/never-crawled"),
    )
    assert _paths(found["canonical.target_not_indexable"]) == ["/a", "/b"]
    assert "HTTP 404" in found["canonical.target_not_indexable"][0].reason


def test_hreflang_needs_a_link_back_from_every_crawled_alternate() -> None:
    found = _findings(
        _page("/en", hreflang=["/en", "/it", "/de", "/not-crawled"]),
        _page("/it", hreflang=["/en", "/it"]),
        _page("/de"),
    )
    (issue,) = found["hreflang.return_tag_missing"]
    assert issue.url == _SITE + "/en"
    assert [item.value for item in issue.evidence] == [_SITE + "/de"]


def test_sitemap_urls_must_be_indexable_and_linked() -> None:
    found = _findings(
        _page("/", links=["/linked"]),
        _page("/linked", source=SITEMAP_SOURCE),
        _page("/orphan", links=["/orphan"], source=SITEMAP_SOURCE),  # its own link does not count
        _page("/hidden", robots="noindex", source=SITEMAP_SOURCE),
        replace(SiteCrawlResult.skipped(_SITE + "/file.pdf", "Not HTML"), discovered_from=SITEMAP_SOURCE),
    )
    assert _paths(found["links.orphan_page"]) == ["/orphan"]
    assert _paths(found["indexability.in_sitemap"]) == ["/hidden"]


def test_a_partial_crawl_does_not_guess_at_orphans() -> None:
    beyond_the_limit = [f"/{n}" for n in range(20)]
    found = _findings(_page("/", links=beyond_the_limit), _page("/a", source=SITEMAP_SOURCE))
    assert "links.orphan_page" not in found


def test_only_pages_with_enough_text_are_compared() -> None:
    text = "lorem ipsum " * 40
    assert _text_fingerprint("Loading...", 1) == ""
    assert _text_fingerprint(text, 80) == _text_fingerprint(text.upper().replace(" ", "\n"), 80) != ""
