from __future__ import annotations

import json
from pathlib import Path

import pytest

from silentfrog.ai_visibility import (  # type: ignore[reportMissingImports]
    _ENTITY_SCHEMA_TYPES,
    _RICH_SCHEMA_TYPES,
)
from silentfrog.schema_extractor import (  # type: ignore[reportMissingImports]  # type: ignore[reportMissingImports]
    _classify_schema_nesting,
    _extract_schema_all,
    _find_json_objects,
    _schema_primary_type,
)
from silentfrog.schema_rules import _breadcrumb_errors, audited_type, recommendations, required_errors

FIXTURES = Path(__file__).resolve().parents[1] / "docs" / "tests" / "fixtures"


def _load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _wrap_jsonld(obj: dict) -> str:
    return f'<html><head><script type="application/ld+json">{json.dumps(obj)}</script></head><body></body></html>'


def _wrap_graph(*entries: dict) -> str:
    payload = {"@context": "https://schema.org", "@graph": list(entries)}
    return _wrap_jsonld(payload)


def test_schema_primary_type_parses_hash_and_slash() -> None:
    # Primary type extraction should strip context fragments from strings and lists.
    assert _schema_primary_type("https://schema.org/Product") == "Product"
    assert _schema_primary_type("https://schema.org/#Article") == "Article"
    assert _schema_primary_type(["LocalBusiness", "Organization"]) == "LocalBusiness"
    assert _schema_primary_type(None) == ""


def test_schema_extract_handles_invalid_jsonld() -> None:
    # Invalid JSON-LD should surface as raw block with an error noted in issues.
    html = """
    <html><head>
      <script type="application/ld+json">{invalid json</script>
    </head><body></body></html>
    """
    result = _extract_schema_all(html, "https://example.com")
    assert result["summary"]["total"] == 0
    assert result["blocks"], "Expected a raw block for invalid JSON-LD"
    assert any("Unparseable JSON-LD" in issue for issue in result["issues"])


@pytest.mark.parametrize(
    ("script", "expected"),
    [
        ('a = {"x": {"y": 1}}; b = {"z": 2}', ['{"x": {"y": 1}}', '{"z": 2}']),
        (r'a = {"name": "19\" monitor {new}"}; b = {"z": 2}', [r'{"name": "19\" monitor {new}"}', '{"z": 2}']),
        ('} ; b = {"z": 2}', ['{"z": 2}']),
        ("{ never closed", []),
    ],
)
def test_json_objects_are_found_inside_scripts(script: str, expected: list[str]) -> None:
    assert _find_json_objects(script) == expected


def test_schema_extract_empty_document_returns_no_blocks() -> None:
    # Empty documents should not invent schema blocks.
    html = "<html><body>No schema here</body></html>"
    result = _extract_schema_all(html, "https://example.com")
    assert result["summary"]["total"] == 0
    assert result["blocks"] == []


def test_schema_validator_breadcrumb_errors() -> None:
    # Breadcrumb validator flags missing entries and required fields.
    errors = required_errors({"@type": "BreadcrumbList"})
    assert "missing itemListElement" in errors
    item = {"itemListElement": [{"name": "", "position": 1}, {"name": "Page", "position": 2}]}
    errors = _breadcrumb_errors(item)
    assert any("missing item url" in e for e in errors)
    assert any("missing name" in e for e in errors)


def test_schema_validator_breadcrumb_nested_item_name_is_valid() -> None:
    # Regression: Google's recommended nested form puts the name INSIDE the
    # item object. This is valid (Google Rich Results + schema.org both pass
    # it) and must NOT be flagged as "missing name".
    valid_nested = {
        "itemListElement": [
            {"@type": "ListItem", "position": 1, "item": {"@id": "https://e.com/", "name": "Home"}},
            {"@type": "ListItem", "position": 2, "item": {"@id": "https://e.com/cat", "name": "Category"}},
        ]
    }
    assert _breadcrumb_errors(valid_nested) == []


def test_schema_validator_breadcrumb_nested_item_missing_name_still_errors() -> None:
    # The nested form WITHOUT a name is genuinely incomplete -> still flagged.
    missing = {"itemListElement": [{"@type": "ListItem", "position": 1, "item": {"@id": "https://e.com/"}}]}
    errors = _breadcrumb_errors(missing)
    assert any("missing name" in e for e in errors)
    assert not any("missing item url" in e for e in errors)  # @id present


def test_breadcrumb_last_item_needs_no_url() -> None:
    # Google uses the page's own URL for the last item.
    trail = [{"position": 1, "name": "Home", "item": "https://e.com/"}, {"position": 2, "name": "This page"}]
    assert _breadcrumb_errors({"itemListElement": trail}) == []


@pytest.mark.parametrize(
    ("product", "expected"),
    [
        ({}, ["missing name", "missing offers, review or aggregateRating"]),
        ({"name": "Chair", "aggregateRating": {"ratingValue": 4}}, []),
        ({"name": "Chair", "offers": [{"@type": "Offer"}]}, ["missing offers.price"]),
        ({"name": "Chair", "offers": {"price": 0, "priceCurrency": "EUR"}}, []),  # a free product
        ({"name": "Chair", "offers": {"priceSpecification": {"price": "29.99"}}}, []),
        ({"name": "Chair", "offers": {"lowPrice": 10, "priceCurrency": "EUR"}}, []),
        ({"name": "Chair", "offers": {"@id": "#offer"}}, []),  # described in another block
    ],
)
def test_product_requirements(product: dict, expected: list[str]) -> None:
    assert required_errors({"@type": "Product", **product}) == expected


_PLACE = {"@type": "Place", "address": "Via Roma 1, Milano"}


@pytest.mark.parametrize(
    ("block", "expected"),
    [
        ({"@type": "Recipe", "name": "Risotto"}, ["missing image"]),
        ({"@type": "MusicEvent", "name": "Live", "startDate": "2027-01-10", "location": _PLACE}, []),
        ({"@type": "Event", "name": "Live", "startDate": "2027-01-10"}, ["missing location"]),
        (
            {"@type": "Event", "name": "Live", "startDate": "2027-01-10", "location": "Milano"},
            ["missing location.address"],
        ),
        (
            {"@type": "Event", "name": "Webinar", "startDate": "2027-01-10", "location": {"@type": "VirtualLocation"}},
            [],
        ),
        ({"@type": "VideoObject", "name": "Demo", "thumbnailUrl": "/t.jpg"}, ["missing uploadDate"]),
        ({"@type": "WebApplication", "name": "App", "offers": {"price": 0}, "aggregateRating": {"ratingValue": 4}}, []),
        (
            {"@type": "SoftwareApplication", "name": "App", "offers": {"price": 0}},
            ["missing aggregateRating or review"],
        ),
    ],
)
def test_requirements_of_the_other_rich_result_types(block: dict, expected: list[str]) -> None:
    assert required_errors(block) == expected


def test_remote_job_needs_no_office_address() -> None:
    job = {
        "@type": "JobPosting",
        "title": "Editor",
        "description": "Edit articles.",
        "datePosted": "2026-12-01",
        "hiringOrganization": {"name": "Acme"},
    }
    assert required_errors({**job, "applicantLocationRequirements": {"@type": "Country", "name": "Italy"}}) == []
    assert required_errors(job) == ["missing jobLocation (or applicantLocationRequirements for remote jobs)"]


def test_a_product_named_in_a_review_is_not_an_incomplete_product() -> None:
    review = {"@type": "Review", "author": {"@type": "Person"}, "itemReviewed": {"@type": "Product", "name": "Chair"}}
    result = _extract_schema_all(_wrap_graph(review), "https://e.com/")
    rows = {row["type"]: row for row in result["eligibility"]}
    assert rows["Product"]["detected"] is False
    assert not any("Product" in issue for issue in result["issues"])
    assert any("missing name" in issue for issue in result["issues"])  # the review's author does need one


@pytest.mark.parametrize("schema_type", ["Article", "NewsArticle", "BlogPosting", "Organization", "OnlineStore"])
def test_types_without_required_fields_only_get_recommendations(schema_type: str) -> None:
    assert required_errors({"@type": schema_type}) == []
    assert recommendations({"@type": schema_type})[0].startswith("Recommended: ")


@pytest.mark.parametrize(
    ("raw_type", "expected"),
    [
        ("Restaurant", "localbusiness"),
        (["Hotel", "Organization"], "localbusiness"),
        ("https://schema.org/BlogPosting", "article"),
        (["Thing", "Product"], "product"),
        ("MusicEvent", "event"),
        ("Course", ""),
        (None, ""),
    ],
)
def test_subtypes_follow_the_rules_of_their_parent(raw_type: object, expected: str) -> None:
    assert audited_type(raw_type) == expected


def test_a_reference_to_another_block_is_not_an_incomplete_block() -> None:
    assert required_errors({"@type": "Person", "@id": "#ann", "_extracted_via": "json-ld"}) == []
    assert required_errors({"@type": "Person", "@id": "#ann", "jobTitle": "Editor"}) == ["missing name"]


def test_news_article_counts_as_eligible_article() -> None:
    html = _wrap_graph({"@type": "NewsArticle", "headline": "News"})
    rows = {row["type"]: row for row in _extract_schema_all(html, "https://e.com/")["eligibility"]}
    assert rows["Article"]["eligibility"] == "Eligible"
    assert rows["Article"]["warnings"] == ["Recommended: image, datePublished, author"]


def test_retired_rich_results_are_explained_not_flagged() -> None:
    faq = {"@type": "FAQPage", "mainEntity": [{"name": "Why?", "acceptedAnswer": {"text": "Because."}}]}
    rows = {row["type"]: row for row in _extract_schema_all(_wrap_graph(faq), "https://e.com/")["eligibility"]}
    assert rows["FAQPage"]["eligibility"] == "Eligible"
    assert "no longer shows a rich result" in rows["FAQPage"]["warnings"][0]


def test_schema_validator_faq_page_errors() -> None:
    errors = required_errors({"@type": "FAQPage"})
    assert "missing mainEntity" in errors

    faq = {"mainEntity": [{"name": "", "acceptedAnswer": {}}]}
    errors = required_errors({"@type": "FAQPage", **faq})
    assert any("missing name" in error for error in errors)
    assert any("missing acceptedAnswer.text" in error for error in errors)


def test_schema_extract_builds_eligibility_rows() -> None:
    html = """
    <html><head>
      <script type="application/ld+json">
      {
        "@context":"https://schema.org",
        "@graph":[
          {
            "@type":"BreadcrumbList",
            "itemListElement":[
              {"@type":"ListItem","position":1,"name":"Home","item":"https://example.com/"}
            ]
          },
          {
            "@type":"Product",
            "name":"Chair",
            "description":"Wooden chair",
            "image":"https://example.com/chair.jpg",
            "offers":[{"@type":"Offer"}]
          }
        ]
      }
      </script>
    </head><body></body></html>
    """
    result = _extract_schema_all(html, "https://example.com")
    eligibility = {row["type"]: row for row in result["eligibility"]}

    assert eligibility["BreadcrumbList"]["eligibility"] == "Eligible"
    assert eligibility["Product"]["eligibility"] == "Incomplete"
    assert "missing offers.price" in eligibility["Product"]["missing_fields"]


def test_schema_validator_person_valid_fixture_has_no_errors() -> None:
    person = _load_fixture("schema_person_valid.json")
    assert required_errors({"@type": "Person", **person}) == []


def test_schema_validator_person_missing_name_fixture() -> None:
    person = _load_fixture("schema_person_missing_name.json")
    assert required_errors({"@type": "Person", **person}) == ["missing name"]


def test_schema_extract_person_inside_graph_marks_eligible() -> None:
    person = _load_fixture("schema_person_valid.json")
    html = _wrap_graph(person)
    result = _extract_schema_all(html, "https://example.com/")
    eligibility = {row["type"]: row for row in result["eligibility"]}
    assert eligibility["Person"]["detected"] is True
    assert eligibility["Person"]["eligibility"] == "Eligible"
    assert eligibility["Person"]["missing_fields"] == []


def test_schema_validator_how_to_valid_fixture_has_no_errors() -> None:
    howto = _load_fixture("schema_howto_valid.json")
    assert required_errors({"@type": "HowTo", **howto}) == []


def test_schema_validator_how_to_missing_step_fixture() -> None:
    howto = _load_fixture("schema_howto_missing_step.json")
    assert required_errors({"@type": "HowTo", **howto}) == ["missing step"]


def test_schema_extract_how_to_inside_graph_marks_incomplete_when_steps_missing() -> None:
    howto = _load_fixture("schema_howto_missing_step.json")
    html = _wrap_graph(howto)
    result = _extract_schema_all(html, "https://example.com/")
    eligibility = {row["type"]: row for row in result["eligibility"]}
    assert eligibility["HowTo"]["detected"] is True
    assert eligibility["HowTo"]["eligibility"] == "Incomplete"
    assert "missing step" in eligibility["HowTo"]["missing_fields"]


def test_schema_validator_website_valid_fixture_has_no_errors() -> None:
    website = _load_fixture("schema_website_valid.json")
    assert required_errors({"@type": "WebSite", **website}) == []


def test_website_without_url_is_a_suggestion_not_an_error() -> None:
    block = {"@type": "WebSite", "name": "Example"}
    assert required_errors(block) == []
    assert recommendations(block) == ["Recommended: url"]


def test_schema_extract_website_inside_graph_marks_eligible() -> None:
    website = _load_fixture("schema_website_valid.json")
    html = _wrap_graph(website)
    result = _extract_schema_all(html, "https://example.com/")
    eligibility = {row["type"]: row for row in result["eligibility"]}
    assert eligibility["WebSite"]["detected"] is True
    assert eligibility["WebSite"]["eligibility"] == "Eligible"


def test_person_counts_as_entity_and_howto_website_as_rich_citation() -> None:
    # Person is an entity-clarity schema; HowTo and WebSite are rich citation schemas.
    # Guards the M0 promise that the new types feed both AI Visibility consumers.
    assert "person" in _ENTITY_SCHEMA_TYPES
    assert "howto" in _RICH_SCHEMA_TYPES
    assert "website" in _RICH_SCHEMA_TYPES


_ORG = "https://example.com"
_BREADCRUMB = {
    "@type": "BreadcrumbList",
    "itemListElement": [
        {
            "@type": "ListItem",
            "item": {"@type": "WebPage", "@id": f"{_ORG}/docs", "name": "Docs"},
            "position": "1",
        },
        {"@type": "ListItem", "item": {"@type": "WebPage", "@id": f"{_ORG}/docs/a", "name": "A"}, "position": "2"},
    ],
}
_RDFA_BREADCRUMB = """
<ol vocab="https://schema.org/" typeof="BreadcrumbList">
  <li property="itemListElement" typeof="ListItem">
    <a property="item" typeof="WebPage" href="/docs"><span property="name">Docs</span></a>
    <meta property="position" content="1"></li>
  <li property="itemListElement" typeof="ListItem">
    <a property="item" typeof="WebPage" href="/docs/a"><span property="name">A</span></a>
    <meta property="position" content="2"></li>
</ol>"""
_PREFIXED_RDFA_BREADCRUMB = (
    _RDFA_BREADCRUMB.replace('vocab="https://schema.org/" ', "")
    .replace('typeof="', 'typeof="schema:')
    .replace('property="', 'property="schema:')
)
_MICRODATA_BREADCRUMB = """
<ol itemscope itemtype="https://schema.org/BreadcrumbList">
  <li itemprop="itemListElement" itemscope itemtype="https://schema.org/ListItem">
    <a itemprop="item" itemscope itemtype="https://schema.org/WebPage" itemid="/docs" href="/docs">
      <span itemprop="name">Docs</span></a><meta itemprop="position" content="1"></li>
  <li itemprop="itemListElement" itemscope itemtype="https://schema.org/ListItem">
    <a itemprop="item" itemscope itemtype="https://schema.org/WebPage" href="/docs/a">
      <span itemprop="name">A</span></a><meta itemprop="position" content="2"></li>
</ol>"""


def _primary_blocks(html: str) -> list[dict]:
    blocks = _extract_schema_all(f"<html><body>{html}</body></html>", f"{_ORG}/docs/a")["blocks"]
    return [
        {key: value for key, value in block.items() if not key.startswith("_")}
        for block in blocks
        if block["_schema_role"] == "primary"
    ]


@pytest.mark.parametrize("html", [_RDFA_BREADCRUMB, _PREFIXED_RDFA_BREADCRUMB, _MICRODATA_BREADCRUMB])
def test_nested_markup_reads_like_json_ld(html: str) -> None:
    # Nested items used to be flattened to text, so a valid breadcrumb was
    # reported as "itemListElement[1] is not an object".
    assert _primary_blocks(html) == [_BREADCRUMB]
    assert _extract_schema_all(html, _ORG)["issues"] == []


def test_microdata_values_come_from_the_element_that_carries_them() -> None:
    html = """
    <div itemscope itemtype="http://schema.org/Product">
      <h1 itemprop="name">Oak   <b>table</b></h1>
      <img itemprop="image" src="/a.jpg"><img itemprop="image" src="/b.jpg">
      <time itemprop="releaseDate" datetime="2026-01-02">2 Jan</time>
      <div itemprop="offers" itemscope itemtype="http://schema.org/Offer">
        <span itemprop="price" content="99.00">99 euro</span></div>
    </div>"""
    assert _primary_blocks(html) == [
        {
            "@type": "Product",
            "name": "Oak table",
            "image": [f"{_ORG}/a.jpg", f"{_ORG}/b.jpg"],
            "releaseDate": "2026-01-02",
            "offers": {"@type": "Offer", "price": "99.00"},
        }
    ]


def test_items_from_other_vocabularies_are_not_structured_data() -> None:
    html = """
    <figure typeof="mw:File/Thumb"><img src="/a.png"></figure>
    <div vocab="http://example.org/" typeof="Thing"><i property="name">x</i></div>
    <div itemscope itemtype="http://microformats.org/profile/hcard"><i itemprop="fn">x</i></div>"""
    assert _extract_schema_all(html, _ORG)["blocks"] == []


def test_classify_schema_nesting_marks_component_types() -> None:
    # PostalAddress inside LocalBusiness + ListItems inside a Breadcrumb are
    # surfaced but classified as nested components of their parent.
    blocks = [
        {
            "@type": "LocalBusiness",
            "name": "Acme",
            "address": {"@type": "PostalAddress", "streetAddress": "Via Roma 1", "addressLocality": "Milano"},
        },
        {"@type": "PostalAddress", "streetAddress": "Via Roma 1", "addressLocality": "Milano"},
        {"@type": "BreadcrumbList", "itemListElement": [{"@type": "ListItem", "position": 1, "name": "Home"}]},
        {"@type": "ListItem", "position": 1, "name": "Home"},
    ]
    _classify_schema_nesting(blocks)
    by_type = {b["@type"]: b for b in blocks}
    assert by_type["LocalBusiness"]["_schema_role"] == "primary"
    assert by_type["BreadcrumbList"]["_schema_role"] == "primary"
    assert by_type["PostalAddress"]["_schema_role"] == "nested"
    assert by_type["PostalAddress"]["_schema_nested_in"] == "LocalBusiness"
    assert by_type["ListItem"]["_schema_role"] == "nested"
    assert by_type["ListItem"]["_schema_nested_in"] == "BreadcrumbList"


def test_extract_schema_all_classifies_nested_components() -> None:
    html = (
        "<html><head>"
        '<script type="application/ld+json">'
        '{"@context":"https://schema.org","@type":"LocalBusiness","name":"Acme",'
        '"address":{"@type":"PostalAddress","streetAddress":"Via Roma 1","addressLocality":"Milano"}}'
        "</script></head><body>x</body></html>"
    )
    blocks = _extract_schema_all(html, "https://e.com/p")["blocks"]
    roles = {b.get("@type"): b.get("_schema_role") for b in blocks if isinstance(b, dict)}
    assert roles["LocalBusiness"] == "primary"
    assert roles["PostalAddress"] == "nested"


def test_deeply_nested_items_are_all_listed_without_growing_quadratically() -> None:
    depth = 200
    opening = "".join(
        f'<div itemprop="about" itemid="/{n}" itemscope itemtype="https://schema.org/Thing">' for n in range(depth)
    )
    schema = _extract_schema_all(opening + "</div>" * depth, "https://example.com/")
    assert schema["summary"]["total"] == depth
    # Every block repeats the items below it, so without a limit this is depth² / 2.
    assert sum(json.dumps(block).count('"@id"') for block in schema["blocks"]) <= depth * 12
