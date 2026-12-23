"""Per-bot SSR rendering (v2.0 V10).

Renders the audited page once per AI/search bot user-agent through the
V4 :class:`~silentfrog.render_pool.RenderPool` and diffs each bot's
post-JS DOM against the server-rendered HTML. Divergence across bots
means the server varies content by user-agent (UA sniffing, WAF blocks,
bot-specific cloaking) — exactly what the Bot Matrix per-bot SSR column
surfaces.

Off by default (Crawl Settings checkbox), requires the ``geo-render``
extra, and only runs on profiles that render (H4: DEEP). The UA strings
below are Silentfrog's best-effort impersonation of each bot's
documented user-agent (H6: heuristic evidence — vendors change these);
robots-only tokens (Google-Extended, Applebot-Extended) never fetch in
the wild, so a synthetic ``compatible`` UA stands in for them.

The one shared pool keeps browser launches flat across pages: 19 UA
renders reuse a single Chromium, recycled every N pages by the pool.
"""

from __future__ import annotations

import atexit
import threading
from collections.abc import Mapping, Sequence
from typing import Any

from .bot_challenge import is_bot_challenge
from .crawl_types import AiVisibilityCheck
from .parsers_meta import _AI_AGENTS
from .render_diff import compute_render_diff

_CHROME_SUFFIX = "AppleWebKit/537.36 (KHTML, like Gecko)"

# token -> full user-agent string. Keys MUST stay in lockstep with
# ``parsers_meta._AI_AGENTS`` (guard test pins the parity).
BOT_USER_AGENTS: dict[str, str] = {
    "gptbot": f"Mozilla/5.0 {_CHROME_SUFFIX}; compatible; GPTBot/1.4; +https://openai.com/gptbot",
    "chatgpt-user": f"Mozilla/5.0 {_CHROME_SUFFIX}; compatible; ChatGPT-User/1.0; +https://openai.com/bot",
    "oai-searchbot": (
        f"Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) {_CHROME_SUFFIX} Chrome/131.0.0.0 Safari/537.36; "
        "compatible; OAI-SearchBot/1.4; +https://openai.com/searchbot"
    ),
    "claudebot": (
        "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; ClaudeBot/1.0; +claudebot@anthropic.com)"
    ),
    "claude-user": (
        "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; Claude-User/1.0; +Claude-User@anthropic.com)"
    ),
    "claude-searchbot": (
        "Mozilla/5.0 AppleWebKit/537.36 "
        "(KHTML, like Gecko; compatible; Claude-SearchBot/1.0; +Claude-SearchBot@anthropic.com)"
    ),
    "perplexitybot": "Mozilla/5.0 (compatible; PerplexityBot/1.0; +https://perplexity.ai/perplexitybot)",
    "perplexity-user": "Mozilla/5.0 (compatible; Perplexity-User/1.0; +https://perplexity.ai/perplexity-user)",
    "mistralai-index": (
        "Mozilla/5.0 AppleWebKit/537.36 "
        "(KHTML, like Gecko; compatible; MistralAI-Index/1.0; +https://docs.mistral.ai/robots)"
    ),
    "googlebot": (
        "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; Googlebot/2.1; "
        "+http://www.google.com/bot.html) Chrome/125.0.0.0 Safari/537.36"
    ),
    "google-extended": "Mozilla/5.0 (compatible; Google-Extended)",
    "applebot-extended": "Mozilla/5.0 (compatible; Applebot-Extended)",
    "amazonbot": (
        "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; Amazonbot/0.1) Chrome/125.0.0.0 Safari/537.36"
    ),
    "bytespider": (
        "Mozilla/5.0 (Linux; Android 5.0) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Mobile Safari/537.36 (compatible; Bytespider; spider-feedback@bytedance.com)"
    ),
    "ccbot": "CCBot/2.0 (https://commoncrawl.org/faq/)",
    "meta-externalagent": "meta-externalagent/1.1 (+https://developers.facebook.com/docs/sharing/webmasters/crawler)",
    "meta-webindexer": "meta-webindexer/1.1",
    "duckassistbot": "Mozilla/5.0 (compatible; DuckAssistBot/1.1; +http://duckduckgo.com/duckassistbot.html)",
    "cohere-ai": "Mozilla/5.0 (compatible; cohere-ai/1.0)",
}

_RENDER_TIMEOUT_SECONDS = 15

# --- shared pool (one Chromium reused across pages and bots) ----------------

_pool_lock = threading.Lock()
_pool: Any = None


def _playwright_available() -> bool:
    try:
        from playwright.sync_api import sync_playwright  # noqa: F401

        return True
    except Exception:
        return False


def shared_render_pool() -> Any:
    """Lazily create the process-wide V4 pool used for per-bot renders."""
    global _pool
    with _pool_lock:
        if _pool is None:
            from .render_pool import RenderPool

            _pool = RenderPool()
            atexit.register(close_shared_render_pool)
        return _pool


def close_shared_render_pool() -> None:
    global _pool
    with _pool_lock:
        if _pool is not None:
            _pool.close()
            _pool = None


# --- payload production ------------------------------------------------------


# Reason prefixes that mark a bot as a problem on its own, even when every bot
# agrees (a site-wide WAF block is uniform, not "divergent").
_PROBLEM_REASON_PREFIXES = ("Render failed", "Bot received")
_STATUS_RANK = {"good": 0, "warning": 1, "critical": 2}


def _problem_entry(reason: str) -> dict[str, Any]:
    return {
        "status": "warning",
        "missing_headings": [],
        "missing_main_text_chars": 0,
        "missing_links": 0,
        "reason": reason,
    }


def _two_sided_diff(baseline_html: str, rendered_html: str) -> dict[str, Any]:
    """The bot's render vs the server HTML in both directions. Forward catches
    content only the render has (JS / bot-only content); backward catches a
    bot that was served *less* than the baseline (a stripped or block page),
    which the one-sided diff reported as clean (RND-1)."""
    forward = compute_render_diff(baseline_html, rendered_html)
    entry = {
        "status": forward.status,
        "missing_headings": list(forward.missing_headings),
        "missing_main_text_chars": forward.missing_main_text_chars,
        "missing_links": forward.missing_links,
        "reason": forward.reason,
    }
    if forward.status == "critical" or not (baseline_html or "").strip():
        return entry
    backward = compute_render_diff(rendered_html, baseline_html)
    if _STATUS_RANK.get(backward.status, 0) <= _STATUS_RANK.get(forward.status, 0):
        return entry
    entry["status"] = backward.status
    entry["reason"] = (
        f"Bot received less than the server HTML: {len(backward.missing_headings)} heading(s), "
        f"{backward.missing_main_text_chars} text chars and {backward.missing_links} link(s) missing."
    )
    return entry


def _diff_entry(baseline_html: str, rendered_html: str, error: str, http_status: int = 0) -> dict[str, Any]:
    if error:
        return _problem_entry(f"Render failed: {error}")
    if http_status >= 400:
        return _problem_entry(f"Bot received HTTP {http_status} (blocked or challenged), not the page.")
    if is_bot_challenge({}, rendered_html):
        return _problem_entry("Bot received an anti-bot page, not the page.")
    return _two_sided_diff(baseline_html, rendered_html)


async def render_for_bots(
    url: str,
    baseline_html: str,
    pool: Any = None,
    tokens: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Render *url* once per bot UA and diff each DOM against the SSR HTML.

    Returns a JSON-native payload: ``{"measured": bool, "reason": str,
    "bots": {token: {status, missing_headings, missing_main_text_chars,
    missing_links, reason}}}``. Never raises; when Playwright is absent
    the payload is unmeasured and the audit is unaffected.
    """
    if pool is None and not _playwright_available():
        return {"measured": False, "reason": "Playwright not installed", "bots": {}}
    active_pool = pool if pool is not None else shared_render_pool()
    bot_tokens = list(tokens) if tokens is not None else [agent.token for agent in _AI_AGENTS]
    bots: dict[str, Any] = {}
    for token in bot_tokens:
        user_agent = BOT_USER_AGENTS.get(token, f"Mozilla/5.0 (compatible; {token})")
        result = await active_pool.render(url, timeout=_RENDER_TIMEOUT_SECONDS, user_agent=user_agent)
        status = int(getattr(result, "http_status", 0) or 0)
        bots[token] = _diff_entry(baseline_html, result.rendered_html, result.error, status)
    return {"measured": True, "reason": "", "bots": bots}


# --- summary check ------------------------------------------------------------

_CHECK_TITLE = "AI bots receive the same rendered content"
_CHECK_RECOMMENDATION = (
    "Serve the same content to every crawler user-agent. UA-dependent responses (WAF "
    "blocks, cloaking, bot-specific templates) make AI engines see a different page "
    "than users do; the Bot Matrix SSR column shows the per-bot detail."
)


def _divergent_tokens(bots: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """Tokens whose render diverges when the bots disagree with each other.

    Uniform statuses (even uniformly non-good) mean every bot sees the same
    thing — that is site-wide SSR parity territory, not per-bot divergence.
    When statuses are mixed, the affected bots are the ones whose render does
    not cleanly match the baseline — never the majority-vote complement, which
    would name the healthy bots once divergence passes 50%.
    """
    statuses = {token: str(entry.get("status", "")) for token, entry in bots.items()}
    if len(set(statuses.values())) <= 1:
        return []
    return sorted(token for token, status in statuses.items() if status != "good")


_AGENT_LABELS = {agent.token: agent.label for agent in _AI_AGENTS}


def _labels(tokens: Sequence[str]) -> str:
    return ", ".join(_AGENT_LABELS.get(token, token) for token in tokens)


def _problem_details(failed: Sequence[str], divergent: Sequence[str], total: int) -> str:
    parts = [
        (failed, f"Blocked or failed to render for {len(failed)} of {total} bots: {_labels(failed)}."),
        (divergent, f"Different content for {len(divergent)} of {total} bots: {_labels(divergent)}."),
    ]
    return " ".join(text for tokens, text in parts if tokens)


def build_bot_render_check(payload: Mapping[str, Any] | None) -> AiVisibilityCheck | None:
    """Summary Access check — ``None`` (not emitted) when the feature is off."""
    if not isinstance(payload, Mapping) or not payload.get("measured"):
        return None
    bots = payload.get("bots")
    bots_map = bots if isinstance(bots, Mapping) else {}
    failed = sorted(
        token
        for token, entry in bots_map.items()
        if isinstance(entry, Mapping) and str(entry.get("reason", "")).startswith(_PROBLEM_REASON_PREFIXES)
    )
    # A blocked bot says nothing about what the others were served.
    divergent = _divergent_tokens({token: entry for token, entry in bots_map.items() if token not in failed})
    if failed or divergent:
        return AiVisibilityCheck(
            area="Access",
            check=_CHECK_TITLE,
            status="warning",
            details=_problem_details(failed, divergent, len(bots_map)),
            recommendation=_CHECK_RECOMMENDATION,
            key="access_bot_render",
        )
    return AiVisibilityCheck(
        area="Access",
        check=_CHECK_TITLE,
        status="good",
        details=f"All {len(bots_map)} audited bot user-agents received an equivalent rendered DOM.",
        recommendation=_CHECK_RECOMMENDATION,
        key="access_bot_render",
    )


__all__ = [
    "BOT_USER_AGENTS",
    "build_bot_render_check",
    "close_shared_render_pool",
    "render_for_bots",
    "shared_render_pool",
]
