from __future__ import annotations

import gzip

import pytest

from silentfrog.page_decoding import decode_body, has_textual_body, header_value, is_html


@pytest.mark.parametrize(
    ("raw", "content_type"),
    [
        ("Perché più".encode("latin-1"), "text/html; charset=ISO-8859-1"),
        ('<meta charset="windows-1252">Perché più'.encode("cp1252"), "text/html"),
        ("Perché più".encode("cp1252"), "text/html"),
        ("Perché più".encode(), "text/html"),
        ("Perché più".encode("utf-8-sig"), ""),
    ],
)
def test_accents_survive_every_way_of_declaring_an_encoding(raw: bytes, content_type: str) -> None:
    assert decode_body(raw, content_type).endswith("Perché più")


def test_gzipped_body_is_unpacked_and_a_broken_one_does_not_raise() -> None:
    assert decode_body(gzip.compress(b"<urlset/>"), "application/x-gzip") == "<urlset/>"
    assert decode_body(gzip.compress(b"<a/>") + gzip.compress(b"<b/>")) == "<a/><b/>"
    assert isinstance(decode_body(b"\x1f\x8bnot really gzip"), str)


def test_only_html_is_auditable_and_only_text_is_downloaded() -> None:
    assert is_html("text/html; charset=utf-8") and is_html("application/xhtml+xml") and is_html("")
    assert not is_html("application/pdf") and not is_html("text/plain")
    assert has_textual_body("application/xml", "https://e.com/s")
    assert has_textual_body("application/octet-stream", "https://e.com/sitemap.xml.gz?v=2")
    assert has_textual_body("application/gzip", "https://e.com/sitemap_products.gz")
    assert not has_textual_body("video/mp4", "https://e.com/movie")
    assert not has_textual_body("application/gzip", "https://e.com/backup.tar.gz")
    word = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    assert not has_textual_body(word, "https://e.com/cv.docx")


def test_a_repeated_content_type_is_still_html() -> None:
    assert is_html("text/html\ntext/html; charset=utf-8")


def test_header_lookup_ignores_case_and_keeps_repeated_values() -> None:
    assert header_value({"x-robots-tag": "noindex"}, "X-Robots-Tag") == "noindex"
    assert header_value({"X-A": "1", "x-a": "2"}, "x-a") == "1\n2"
    assert header_value({}, "X-A") == ""
