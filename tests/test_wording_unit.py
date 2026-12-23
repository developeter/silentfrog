from __future__ import annotations

import pytest
from bs4 import BeautifulSoup

from silentfrog.citation_advanced import AdvancedCitationPayload, build_advanced_citation_checks
from silentfrog.content_quality import extract_content_quality
from silentfrog.parsers_meta import _extract_headers
from silentfrog.seo_crawler import _top_keyword
from silentfrog.wording import count_words, wording_overlap


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ("The frog's state-of-the-art pond, 42 metres – wide", 6),
        ("L'acqua è fredda", 3),
        ("朝日新聞社のニュースサイトです", 8),  # 15 characters, about two per word
        ("हिन्दी में लिखा गया लेख", 5),  # vowel signs do not split a word
        ("iPhone の価格", 3),
        ("", 0),
    ],
)
def test_words_are_counted_in_any_script(text: str, words: int) -> None:
    assert count_words(text) == words


def test_wording_overlap_compares_languages_without_spaces() -> None:
    assert wording_overlap("朝日新聞デジタル：ニュースサイト", "朝日新聞デジタル") == 1.0
    assert wording_overlap("朝日新聞デジタル", "天気予報の一覧") == 0.0
    assert wording_overlap("Oak tables, handmade", "Handmade oak chairs") == pytest.approx(2 / 3)
    assert wording_overlap("", "Oak") == 0.0


def test_a_long_japanese_article_is_not_thin() -> None:
    paragraph = "政治、経済、社会、国際、スポーツ、文化、科学などの速報ニュースに加え、教育や医療の話題も伝えます。" * 5
    page = f"<html lang='ja'><title>速報ニュース</title><body><h1>速報ニュース一覧</h1>{f'<p>{paragraph}</p>' * 4}</body></html>"
    quality = extract_content_quality(BeautifulSoup(page, "html.parser"))
    assert quality["thin_content_risk"] == "Low"
    assert (quality["intro_paragraph"], quality["title_h1_alignment"]) == ("Present", "Aligned")


def test_a_logo_heading_is_read_through_its_alt_text() -> None:
    soup = BeautifulSoup('<h1><a href="/"><img src="l.svg" alt="Example Shop"></a></h1><h2>News</h2>', "html.parser")
    assert _extract_headers(soup) == [["h1", "Example Shop"], ["h2", "News"]]


def test_keyword_stuffing_names_the_word_and_ignores_the_site_name() -> None:
    keywords = [{"term": "debian", "density": 9.0}, {"term": "linux", "density": 4.5}]
    assert _top_keyword(keywords, "https://www.debian.org/") == ("linux", 4.5)
    assert _top_keyword([], "https://www.debian.org/") == ("", 0.0)
    raw = {"word_count": 300, "keyword_warning": True, "top_keyword": "linux", "top_keyword_density": 4.5}
    checks = {check.key: check for check in build_advanced_citation_checks(AdvancedCitationPayload.from_raw(raw))}
    assert checks["citation_no_keyword_stuffing"].details.startswith('"linux" is 4.5% of the words.')
