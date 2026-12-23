"""XML sitemap generated from a crawl, and the menu / CLI flag that expose it."""

from __future__ import annotations

from pathlib import Path
from xml.etree import ElementTree

import pytest
from qtpy import QtWidgets

from silentfrog import cli
from silentfrog.exporters import sitemap_xml
from silentfrog.exporters.sitemap_xml import export_sitemap_xml
from silentfrog.site_crawl_gui import SiteCrawlWindow
from silentfrog.site_crawl_types import SiteCrawlReport, SiteCrawlResult

from .test_llms_txt_export_unit import _report, _result, _stub_crawl_fn

_LOC = "{http://www.sitemaps.org/schemas/sitemap/0.9}loc"


def _locs(path: Path) -> list[str]:
    return [node.text or "" for node in ElementTree.parse(path).iter(_LOC)]


def test_only_indexable_pages_of_the_site_are_listed(tmp_path: Path) -> None:
    report = _report(
        [
            _result("https://example.com/b"),
            _result("https://www.example.com/a"),
            _result("https://other.example/x"),
            _result("https://example.com/noindex", meta_robots="noindex"),
            _result("https://example.com/redirected", hops=1),
            SiteCrawlResult.failed("https://example.com/broken", "boom"),
            SiteCrawlResult.skipped("https://example.com/skipped", "limit reached"),
        ]
    )

    written = export_sitemap_xml(report, tmp_path / "sitemap.xml")

    assert written == [tmp_path / "sitemap.xml"]
    assert _locs(written[0]) == ["https://example.com/b", "https://www.example.com/a"]


def test_addresses_are_xml_escaped_and_percent_encoded(tmp_path: Path) -> None:
    report = _report([_result("https://example.com/caffè%20nero?a=1&b=<2>")])

    (path,) = export_sitemap_xml(report, tmp_path / "sitemap.xml")

    assert "&amp;b=" in path.read_text(encoding="utf-8")
    assert _locs(path) == ["https://example.com/caff%C3%A8%20nero?a=1&b=%3C2%3E"]


def test_no_file_when_nothing_is_indexable(tmp_path: Path) -> None:
    report = _report([SiteCrawlResult.failed("https://example.com/", "boom")])

    assert export_sitemap_xml(report, tmp_path / "sitemap.xml") == []
    assert not (tmp_path / "sitemap.xml").exists()


def test_past_the_url_cap_an_index_points_to_numbered_files(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(sitemap_xml, "MAX_URLS_PER_FILE", 2)
    pages = [f"https://example.com/p{number}" for number in range(5)]

    index, *parts = export_sitemap_xml(_report([_result(url) for url in pages]), tmp_path / "sitemap.xml")

    assert _locs(index) == [f"https://example.com/sitemap-{number}.xml" for number in (1, 2, 3)]
    assert [url for part in parts for url in _locs(part)] == pages


def test_menu_entry_writes_the_sitemap(monkeypatch, qtbot, tmp_path: Path) -> None:
    messages: list[str] = []
    monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName", lambda *a, **k: (str(tmp_path / "map"), ""))
    monkeypatch.setattr(QtWidgets.QMessageBox, "information", lambda *a, **k: messages.append(a[2]))
    win = SiteCrawlWindow()
    qtbot.addWidget(win)
    assert win.act_sitemap.isEnabled() is False

    win._latest_report = _report([_result("https://example.com/page")])
    win._set_running(False)
    win.act_sitemap.trigger()

    assert _locs(tmp_path / "map.xml") == ["https://example.com/page"]
    assert "map.xml" in messages[0]


def test_results_actions_fit_a_laptop_screen(qtbot) -> None:
    win = SiteCrawlWindow()
    qtbot.addWidget(win)

    assert win.minimumSizeHint().width() <= 1280


@pytest.mark.asyncio
async def test_cli_flag_writes_the_sitemap(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SILENTFROG_DATA_DIR", str(tmp_path))
    out = tmp_path / "sitemap.xml"
    args = cli._build_parser().parse_args(["crawl", "https://example.com/", "--out-sitemap", str(out)])

    assert await cli._crawl_cmd(args, crawl_fn=_stub_crawl_fn) == 0
    assert _locs(out) == ["https://example.com/"]


def test_report_without_base_url_keeps_every_host(tmp_path: Path) -> None:
    results = [_result("https://a.example/1"), _result("https://b.example/2")]
    report = SiteCrawlReport.from_results(results, discovered_count=2)

    (path,) = export_sitemap_xml(report, tmp_path / "sitemap.xml")

    assert len(_locs(path)) == 2
