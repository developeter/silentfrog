"""Which site a host belongs to, using the Public Suffix List.

Counting labels is not enough: ``shop.example.co.uk`` and ``ads.other.co.uk``
share their last two labels yet belong to different owners.
"""

from __future__ import annotations

from functools import lru_cache
from typing import TYPE_CHECKING
from urllib.parse import urlparse

if TYPE_CHECKING:
    from tldextract import TLDExtract
    from tldextract.tldextract import ExtractResult


@lru_cache(maxsize=1)
def _extractor() -> TLDExtract:
    import tldextract

    # The list bundled with the package: the default would download a newer one.
    return tldextract.TLDExtract(suffix_list_urls=(), cache_dir=None)


@lru_cache(maxsize=4096)
def _extract(host: str) -> ExtractResult:
    return _extractor()(host)


def _host(url: str) -> str:
    try:
        return (urlparse(url or "").hostname or "").lower()
    except ValueError:  # malformed IPv6 literal in a crawled href
        return ""


def registrable_domain(url: str) -> str:
    """``https://shop.example.co.uk/x`` -> ``example.co.uk``; "" for IPs and local names."""
    return str(_extract(_host(url)).top_domain_under_public_suffix)


def public_suffix(url: str) -> str:
    """``https://shop.example.co.uk/x`` -> ``co.uk``; "" for IPs and local names."""
    return str(_extract(_host(url)).suffix)


def site_label(url: str) -> str:
    """Readable site name for a page that declares none: ``example.co.uk`` -> ``Example``."""
    return registrable_domain(url).split(".")[0].capitalize() or _host(url)


def site_root(url: str) -> str:
    """Registrable domain, or the bare host when there is none (IPs, ``localhost``)."""
    return registrable_domain(url) or _host(url)


def is_same_site_host(host: str, base_host: str) -> bool:
    """``www.example.com`` and ``example.com`` are one site: most sites redirect one
    to the other, so the address the user typed must not exclude the real one."""
    return host.lower().removeprefix("www.") == base_host.lower().removeprefix("www.")


__all__ = ["is_same_site_host", "public_suffix", "registrable_domain", "site_label", "site_root"]
