from __future__ import annotations

import pytest
from bs4 import BeautifulSoup

from silentfrog.parsers_meta import _extract_links
from silentfrog.web_hosts import public_suffix, registrable_domain, site_label, site_root


@pytest.mark.parametrize(
    ("url", "domain", "suffix", "label"),
    [
        ("https://www.example.co.uk/a", "example.co.uk", "co.uk", "Example"),
        ("https://blog.example.com:8080/", "example.com", "com", "Example"),
        ("http://127.0.0.1:8765/", "", "", "127.0.0.1"),
        ("http://localhost/", "", "", "localhost"),
        ("http://[broken/", "", "", ""),
        ("", "", "", ""),
    ],
)
def test_host_parts(url: str, domain: str, suffix: str, label: str) -> None:
    assert (registrable_domain(url), public_suffix(url), site_label(url)) == (domain, suffix, label)


def test_site_root_falls_back_to_the_host() -> None:
    assert site_root("http://127.0.0.1:1/") == "127.0.0.1"
    assert site_root("https://a.example.org/") == "example.org"


def test_links_to_the_www_twin_are_internal() -> None:
    soup = BeautifulSoup(
        '<a href="https://www.example.com/a">a</a><a href="https://shop.example.com/">b</a>', "html.parser"
    )
    rows = _extract_links("https://example.com/", soup)
    assert [row[2] for row in rows] == ["Internal", "External"]
