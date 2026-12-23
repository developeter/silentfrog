from __future__ import annotations

import pytest

from silentfrog.pagination import first_of_each_sequence

_E = "https://e.com"


@pytest.mark.parametrize(
    ("paths", "kept"),
    [
        (["/blog", "/blog/2", "/blog/10"], ["/blog"]),
        (["/blog/page/2/", "/blog/page/3/", "/blog/"], ["/blog/"]),
        (["/shop?cat=1&page=2", "/shop?cat=1", "/shop?cat=2"], ["/shop?cat=1", "/shop?cat=2"]),
        (["/product/12", "/product/13"], ["/product/12", "/product/13"]),  # ids, not pages of a list
        (["/p12", "/p13", "/?p=12", "/?p=13"], ["/p12", "/p13", "/?p=12", "/?p=13"]),
    ],
)
def test_a_paginated_list_counts_once(paths: list[str], kept: list[str]) -> None:
    assert first_of_each_sequence([_E + path for path in paths]) == [_E + path for path in kept]
