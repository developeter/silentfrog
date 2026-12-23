"""Tell an anti-bot page from the page that was asked for.

Such pages often answer 200, so auditing one would grade a "checking your
browser" screen as if it were the site.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from .page_decoding import header_value

# Documented by Cloudflare and AWS WAF as the way to recognise their challenge.
_CHALLENGE_HEADERS = {"cf-mitigated": {"challenge"}, "x-amzn-waf-action": {"challenge", "captcha"}}

# What only the interstitial of Fastly, DataDome, Imperva, HUMAN and AWS WAF contains.
# The tags these products add to ordinary pages look different.
_CHALLENGE_MARKUP = re.compile(
    r"""(src|href)=["']?/_fs-ch-|geo\.captcha-delivery\.com|<iframe[^>]+_Incapsula_Resource|id=["']px-captcha["']
    |AwsWafIntegration\.forceRefreshToken""",
    re.IGNORECASE | re.VERBOSE,
)
_MAX_INTERSTITIAL_CHARS = 60_000


def is_bot_challenge(headers: Mapping[str, str], body: str) -> bool:
    if any(header_value(headers, name).strip().lower() in values for name, values in _CHALLENGE_HEADERS.items()):
        return True
    return len(body) <= _MAX_INTERSTITIAL_CHARS and _CHALLENGE_MARKUP.search(body) is not None


__all__ = ["is_bot_challenge"]
