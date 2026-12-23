"""One stable, plain-English title per issue type.

An ``AuditIssue.reason`` describes a single page ("Word count: 12; ..."). When
findings are grouped across a crawl that text is wrong for every other page in
the group, so grouped views take their title from here. Looking it up by
``issue_id`` (rather than storing it) also covers crawls saved before titles
existed. An issue type missing here has a ``reason`` that already reads the
same on every page.
"""

from __future__ import annotations

import re

_TITLES = {
    "accessibility.color-contrast": "Text has too little contrast with its background",
    "canonical.target_not_indexable": "Canonical points to a page that is not indexable",
    "content.duplicate_text": "Page has the same text as another page",
    "content.quality_weak": "Main content is thin or poorly structured",
    "content.text_glitches": "Copy contains repeated words or stray punctuation",
    "crawl.fetch_error": "Page could not be loaded",
    "crawl.http_error": "Page returns an HTTP error",
    "hreflang.return_tag_missing": "Hreflang alternates do not link back",
    "images.broken": "Images do not load",
    "images.diagnostic": "Images could be lighter or better declared",
    "images.missing_alt": "Images without an alt attribute",
    "indexability.blocked_by_robots.txt": "Page is blocked by robots.txt",
    "indexability.canonicalized_elsewhere": "Canonical points to a different URL",
    "indexability.in_sitemap": "Sitemap lists a URL that is not indexable",
    "indexability.indexable_with_warnings": "Page is indexable, but its canonical has problems",
    "indexability.noindex": "Page is set to noindex",
    "indexability.not_indexable": "Page cannot be indexed",
    "indexability.redirected": "URL redirects to another page",
    "links.bad_status": "Page has broken links",
    "links.internal_redirect": "Internal links go through a redirect",
    "links.orphan_page": "Page is in the sitemap, but no crawled page links to it",
    "links.uncrawlable": "Page has links that crawlers cannot follow",
    "links.unverified": "Links could not be checked automatically",
    "meta.description_duplicate": "Meta description is shared with other pages",
    "meta.description_long": "Meta description is cut off in search results",
    "meta.title_duplicate": "Title is shared with other pages",
    "meta.title_long": "Title is cut off in search results",
    "meta.title_short": "Title is very short",
    "meta.viewport_missing": "Page is not set up for phones",
    "performance.blocking_js": "Scripts delay the first render",
    "performance.css_weight": "Page loads a lot of CSS",
    "performance.html_weight": "HTML file is very large",
    "performance.image_weight": "Images are heavy",
    "performance.js_weight": "Page loads a lot of JavaScript",
    "performance.page_weight": "Page is heavy",
    "performance.request_count": "Page requests many files",
    "performance.third_party_weight": "Page depends on many third parties",
    "structured_data.error": "Structured data has errors",
    "structured_data.eligibility_incomplete": "Structured data is incomplete for rich results",
}

_AI_CHECK_TITLES = {
    "access_agents": "Some AI or search crawlers cannot access the page",
    "access_bot_render": "Page renders differently for some AI crawlers",
    "access_controls": "Snippet or AI-reuse restrictions are set",
    "access_llms_full_txt": "llms-full.txt has problems",
    "access_llms_txt": "llms.txt has problems",
    "access_llms_txt_conformance": "llms.txt is malformed",
    "access_missing": "AI crawler access could not be evaluated",
    "access_sitemap": "Sitemap has problems",
    "access_ssr_parity": "Content is missing without JavaScript",
    "access_well_known_ai_json": "ai.json has problems",
    "ai_citations_brave": "Page is not indexed by Brave Search",
    "ai_citations_common_crawl": "Page is not in Common Crawl",
    "answer_chunking": "Content is not split into easily quotable sections",
    "answer_intro": "Page does not open with a clear summary",
    "brand_mentions_trend": "Brand mentions are declining",
    "brand_mentions_visibility": "Brand has few web mentions",
    "citation_authoritative_tone": "Copy relies on vague or hedging wording",
    "citation_definition_patterns": "Key terms are not defined",
    "citation_images_alt": "Images lack descriptive alt text",
    "citation_no_keyword_stuffing": "One keyword is repeated too often",
    "citation_question_headings": "No question-style headings",
    "citation_quotations": "No quotations from sources",
    "citation_readability": "Text is hard to read",
    "citation_schema": "No structured data suited to citations",
    "citation_social": "Open Graph or Twitter card data is incomplete",
    "citation_stability": "Canonical, redirect or robots signals are not clean",
    "citation_stats_density": "Few statistics or concrete figures",
    "citation_vocabulary_diversity": "Vocabulary is repetitive",
    "eeat_author_bio": "No author bio link",
    "eeat_author_byline": "No visible author",
    "eeat_external_citations": "Few links to external sources",
    "eeat_publish_date": "No publish date",
    "eeat_update_freshness": "Content has no recent update date",
    "entity_naming": "Brand or entity name is used inconsistently",
    "entity_schema": "No Organization, Person or similar entity schema",
    "ga4_bounce_below_threshold": "High bounce rate (GA4)",
    "ga4_engagement_above_median": "Low engagement (GA4)",
    "gsc_ctr_above_average": "Low click-through rate (Search Console)",
    "gsc_impressions_present": "No impressions (Search Console)",
    "gsc_position_in_top_10": "Average position is outside the top 10 (Search Console)",
    "gsc_query_count": "Page ranks for few queries (Search Console)",
    "hreflang_cluster_consistent": "Hreflang set has duplicate or malformed codes",
    "hreflang_return_tag_complete": "Hreflang set does not include the page itself",
    "hreflang_x_default_present": "No x-default hreflang",
    "lighthouse_a11y_above_90": "Lighthouse accessibility score is below 90",
    "lighthouse_freshness": "Lighthouse results are out of date",
    "lighthouse_perf_above_90": "Lighthouse performance score is below 90",
    "lighthouse_seo_above_90": "Lighthouse SEO score is below 90",
    "perf_cls": "Layout shifts while loading (CLS, lab)",
    "perf_crux_cls": "Layout shifts for real users (CLS, field)",
    "perf_crux_inp": "Slow response to input for real users (INP, field)",
    "perf_crux_lcp": "Main content loads slowly for real users (LCP, field)",
    "perf_fcp": "First content appears late (FCP, lab)",
    "perf_inp": "Slow response to input (INP, lab)",
    "perf_lcp": "Main content loads slowly (LCP, lab)",
    "perf_speed_index": "Page fills in slowly (Speed Index, lab)",
    "perf_tbt": "Scripts block the main thread (TBT, lab)",
    "rich_results_eligible": "Page is not eligible for rich results",
    "rich_results_warning_count": "Rich result markup has warnings",
    "semrush_backlinks_above_threshold": "Few backlinks (Semrush)",
    "semrush_domain_authority_above_30": "Low domain authority (Semrush)",
    "semrush_organic_keywords_present": "Few organic keywords (Semrush)",
    "semrush_organic_traffic_above_threshold": "Low organic traffic (Semrush)",
    "semrush_paid_signal_present": "No paid search presence (Semrush)",
    "semrush_referring_domains_diverse": "Few referring domains (Semrush)",
    "seo_descriptive_url": "URL is not descriptive",
    "seo_viewport_mobile": "No mobile viewport",
    "sov_gemini": "Brand is rarely mentioned by Gemini",
    "sov_openai": "Brand is rarely mentioned by ChatGPT",
    "sov_perplexity": "Brand is rarely mentioned by Perplexity",
    "sov_share": "Low AI share of voice",
    "structure_internal_links": "Few internal links",
    "structure_semantic_html": "Page lacks semantic HTML landmarks",
    "topic_alignment": "Title and H1 do not state one clear topic",
    "topic_depth": "Content is too short to answer a question",
    "topic_embedding_coherence": "Body text drifts away from the title's topic",
    "topic_language": "Page language is not declared or detected",
}

_ELEMENT_COUNT = re.compile(r"\s*\(\d+ element\(s\) affected\)\.?$")


def issue_title(issue_id: str, reason: str) -> str:
    """Title for a group of ``issue_id`` findings; ``reason`` is the wording of
    one of them, used when it is already page-independent."""
    area, _, key = issue_id.partition(".")
    title = _TITLES.get(issue_id) or (_AI_CHECK_TITLES.get(key) if area == "ai_geo" else None)
    return title or _ELEMENT_COUNT.sub("", reason).rstrip(".")


__all__ = ["issue_title"]
