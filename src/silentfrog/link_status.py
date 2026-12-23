"""What the HTTP status of a checked link says about the link."""

from __future__ import annotations

# Login walls, bot protection and rate limits (503 is common, 999 is LinkedIn's): the
# server turned the crawler away, which says nothing about what a visitor gets.
_REFUSED = frozenset({401, 403, 429, 503, 999})
_NOTES = {2: "OK", 3: "Redirect", 4: "Client error", 5: "Server error"}


def status_code(value: object) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return 0


def is_refused_link_status(value: object) -> bool:
    return status_code(value) in _REFUSED


def is_broken_link_status(value: object) -> bool:
    """A blank status means the link was never probed (Lightweight profile, probe
    cap, ``mailto:``), which says nothing about whether it works."""
    if not str(value or "").strip():
        return False
    status = status_code(value)
    return status == 0 or (status >= 400 and status not in _REFUSED)


def link_status_note(code: int) -> str:
    if code <= 0:
        return "Fetch error"
    if code in _REFUSED:
        return "Refused automated check"
    return _NOTES.get(code // 100, "Unknown")


__all__ = ["is_broken_link_status", "is_refused_link_status", "link_status_note", "status_code"]
