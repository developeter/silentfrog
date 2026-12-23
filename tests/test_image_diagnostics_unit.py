from __future__ import annotations

import pytest
from qtpy.QtCore import Qt

from silentfrog.crawler_utils import _hr_size
from silentfrog.image_diagnostics import (
    ACTUAL_HEIGHT_COL,
    ACTUAL_WIDTH_COL,
    ALT_COL,
    CACHE_COL,
    DECLARED_HEIGHT_COL,
    DECLARED_WIDTH_COL,
    DIAGNOSTIC_COL,
    FORMAT_HINT_COL,
    MISSING_ALT_NOTE,
    RESPONSIVE_COL,
    SIZES_COL,
    merge_image_row,
    normalize_image_row,
    size_in_bytes,
)


def test_normalize_image_row_maps_legacy_shape() -> None:
    row = normalize_image_row(
        ["https://example.com/hero.png", "Hero", "", "image/png", "640", "360", "", "", "Lazy", "High"]
    )

    assert row[DECLARED_WIDTH_COL] == "640"
    assert row[DECLARED_HEIGHT_COL] == "360"
    assert row[ACTUAL_WIDTH_COL] == ""
    assert row[ACTUAL_HEIGHT_COL] == ""
    assert row[FORMAT_HINT_COL] == "Consider WebP or AVIF"
    assert "Missing width/height attributes" not in row[DIAGNOSTIC_COL]


from silentfrog.models.images import ImagesModel


@pytest.mark.parametrize(
    ("text", "expected"),
    [("300.0 KiB", 307200), ("1,5 MB", 1572864), ("12 B", 12), ("2048", 2048), ("", -1), ("-", -1)],
)
def test_size_in_bytes(text: str, expected: int) -> None:
    assert size_in_bytes(text) == expected


def test_measured_size_matches_what_the_crawler_writes() -> None:
    assert size_in_bytes(_hr_size(307200)) == 307200


@pytest.mark.parametrize(("actual", "flagged"), [("200", False), ("201", True)])
def test_a_double_density_image_is_not_oversized(actual: str, flagged: bool) -> None:
    current = normalize_image_row(["/logo.png", "Logo", *[""] * 8, "100", "50", *[""] * 4])
    merged = merge_image_row(current, ["/logo.png", actual, "100", "40.0 KiB", "image/png", "3600"])
    assert ("Source much larger" in merged[DIAGNOSTIC_COL]) is flagged


def test_only_a_missing_alt_is_highlighted() -> None:
    decorative = ["/line.png", *[""] * 15]
    model = ImagesModel([decorative, [*decorative[:-1], MISSING_ALT_NOTE]])
    colours = [model.data(model.index(row, ALT_COL), Qt.ItemDataRole.BackgroundRole) for row in (0, 1)]
    assert colours[0] is None
    assert colours[1] is not None


def test_a_tiny_image_gets_no_format_advice() -> None:
    current = normalize_image_row(["/icon.png", "Icon", *[""] * 8, "16", "16", *[""] * 4])
    merged = merge_image_row(current, ["/icon.png", "16", "16", "900 B", "image/png", "3600"])
    assert merged[DIAGNOSTIC_COL] == "OK"
    assert normalize_image_row(merged) == merged


def test_merge_image_row_adds_analysis_diagnostics() -> None:
    current = normalize_image_row(
        [
            "https://example.com/hero.jpg",
            "Hero",
            "",
            "image/jpeg",
            "",
            "",
            "",
            "",
            "Lazy",
            "High",
            "640",
            "360",
            "3 candidates",
            "",
            "",
            "",
        ]
    )

    merged = merge_image_row(current, ["https://example.com/hero.jpg", "1600", "900", "420 KB", "image/jpeg", ""])

    assert merged[ACTUAL_WIDTH_COL] == "1600"
    assert merged[ACTUAL_HEIGHT_COL] == "900"
    assert merged[CACHE_COL] == ""
    assert "Source much larger than declared slot" in merged[DIAGNOSTIC_COL]
    assert "No cache TTL exposed" in merged[DIAGNOSTIC_COL]
    assert "Responsive candidates without sizes" in merged[DIAGNOSTIC_COL]


def test_normalize_image_row_preserves_sizes_and_next_gen_state() -> None:
    row = normalize_image_row(
        [
            "https://example.com/hero.webp",
            "Hero",
            "",
            "image/webp",
            "",
            "",
            "",
            "",
            "Lazy",
            "Auto",
            "640",
            "360",
            "2",
            "(min-width: 1024px) 50vw, 100vw",
            "",
            "",
        ]
    )

    assert row[RESPONSIVE_COL] == "2 candidates"
    assert row[SIZES_COL] == "(min-width: 1024px) 50vw, 100vw"
    assert row[FORMAT_HINT_COL] == "Next-gen format"
    assert row[DIAGNOSTIC_COL] == "OK"


def test_inferred_sizes_still_flags_missing_explicit_sizes() -> None:
    row = normalize_image_row(
        [
            "https://example.com/hero.jpg",
            "Hero",
            "",
            "image/jpeg",
            "",
            "",
            "",
            "",
            "Lazy",
            "High",
            "640",
            "360",
            "2 candidates",
            "Inferred: srcset widths (640w, 1280w)",
            "",
            "",
        ]
    )

    assert "Responsive candidates without sizes" in row[DIAGNOSTIC_COL]
