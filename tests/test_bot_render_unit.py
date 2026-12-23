"""Unit tests for v2.0 V10 per-bot SSR rendering (fake pool — no Chromium)."""

from __future__ import annotations

import pytest

from silentfrog.bot_render import (
    BOT_USER_AGENTS,
    build_bot_render_check,
    render_for_bots,
)
from silentfrog.models.bot_matrix import COL_SSR, build_bot_rows
from silentfrog.parsers_meta import _AI_AGENTS
from silentfrog.render_diff import RenderResult

_BASELINE = "<html><body><h1>Title</h1><p>Server content.</p></body></html>"


class _FakePool:
    """Records the UA per render and serves canned HTML per token marker."""

    def __init__(self, html_for=None, error_for=()) -> None:
        self.user_agents: list[str] = []
        self._html_for = html_for or (lambda ua: _BASELINE)
        self._error_for = set(error_for)

    async def render(self, url: str, timeout: int = 15, user_agent: str = "") -> RenderResult:
        self.user_agents.append(user_agent)
        for marker in self._error_for:
            if marker in user_agent:
                return RenderResult(url=url, rendered_html="", error="HTTP 403")
        return RenderResult(url=url, rendered_html=self._html_for(user_agent))


def test_ua_registry_covers_exactly_the_19_audited_bots() -> None:
    assert set(BOT_USER_AGENTS) == {agent.token for agent in _AI_AGENTS}
    assert len(BOT_USER_AGENTS) == 19
    # Every UA names its bot so server logs stay attributable.
    for token, user_agent in BOT_USER_AGENTS.items():
        assert user_agent.strip(), token


@pytest.mark.asyncio
async def test_render_for_bots_produces_one_entry_per_bot_with_its_ua() -> None:
    pool = _FakePool()
    payload = await render_for_bots("https://e.com/p", _BASELINE, pool=pool)
    assert payload["measured"] is True
    assert set(payload["bots"]) == set(BOT_USER_AGENTS)
    assert sorted(pool.user_agents) == sorted(BOT_USER_AGENTS.values())
    # Identical DOMs -> every bot reads good; values stay JSON-native.
    for entry in payload["bots"].values():
        assert entry["status"] == "good"
        assert isinstance(entry["missing_headings"], list)


@pytest.mark.asyncio
async def test_blocked_bot_reports_render_failure_as_warning() -> None:
    pool = _FakePool(error_for=("GPTBot",))
    payload = await render_for_bots("https://e.com/p", _BASELINE, pool=pool, tokens=["gptbot", "googlebot"])
    assert payload["bots"]["gptbot"]["status"] == "warning"
    assert payload["bots"]["gptbot"]["reason"].startswith("Render failed")
    assert payload["bots"]["googlebot"]["status"] == "good"


@pytest.mark.asyncio
async def test_divergent_bot_render_detected_via_diff() -> None:
    richer = _BASELINE.replace("</body>", "<h2>Only for Googlebot</h2>" + "x" * 600 + "</body>")

    def html_for(user_agent: str) -> str:
        return richer if "Googlebot" in user_agent else _BASELINE

    pool = _FakePool(html_for=html_for)
    payload = await render_for_bots("https://e.com/p", _BASELINE, pool=pool, tokens=["gptbot", "googlebot"])
    # Missing heading + >500 chars crosses render_diff's critical threshold.
    assert payload["bots"]["googlebot"]["status"] == "critical"
    assert payload["bots"]["gptbot"]["status"] == "good"


def test_check_not_emitted_when_unmeasured() -> None:
    assert build_bot_render_check(None) is None
    assert build_bot_render_check({}) is None
    assert build_bot_render_check({"measured": False, "reason": "Playwright not installed", "bots": {}}) is None


def test_check_good_when_all_bots_uniform() -> None:
    payload = {
        "measured": True,
        "reason": "",
        "bots": {token: {"status": "good", "reason": ""} for token in ("gptbot", "googlebot", "claudebot")},
    }
    check = build_bot_render_check(payload)
    assert check is not None
    assert check.key == "access_bot_render"
    assert check.status == "good"


def test_check_warns_and_names_the_divergent_bots() -> None:
    payload = {
        "measured": True,
        "reason": "",
        "bots": {
            "gptbot": {"status": "warning", "reason": "Render failed: HTTP 403"},
            "googlebot": {"status": "good", "reason": ""},
            "claudebot": {"status": "good", "reason": ""},
        },
    }
    check = build_bot_render_check(payload)
    assert check is not None
    assert check.status == "warning"
    assert "GPTBot" in check.details


def test_check_names_the_divergent_bots_even_when_they_are_the_majority() -> None:
    # Regression: majority-vote naming used to list the healthy bots once
    # divergence passed 50%.
    payload = {
        "measured": True,
        "reason": "",
        "bots": {
            "gptbot": {"status": "critical", "reason": ""},
            "claudebot": {"status": "critical", "reason": ""},
            "bytespider": {"status": "critical", "reason": ""},
            "googlebot": {"status": "good", "reason": ""},
            "duckassistbot": {"status": "good", "reason": ""},
        },
    }
    check = build_bot_render_check(payload)
    assert check is not None
    assert check.status == "warning"
    for divergent in ("GPTBot", "ClaudeBot", "Bytespider"):
        assert divergent in check.details
    assert "Googlebot" not in check.details


def test_one_blocked_bot_does_not_make_the_others_look_different() -> None:
    # Every page needs JavaScript here: the bots that got in all saw the same view.
    js_page = {"status": "critical", "reason": ""}
    blocked = {"status": "warning", "reason": "Bot received HTTP 403 (blocked or challenged), not the page."}
    payload = {"measured": True, "bots": {"googlebot": js_page, "claudebot": js_page, "oai-searchbot": blocked}}
    check = build_bot_render_check(payload)
    assert check is not None and check.status == "warning"
    assert check.details == "Blocked or failed to render for 1 of 3 bots: OAI-SearchBot."


def test_check_good_when_bots_uniformly_gain_content_from_js() -> None:
    # Uniform non-good statuses = every bot sees the same thing (a site-wide
    # SSR parity concern, not per-bot divergence).
    payload = {
        "measured": True,
        "reason": "",
        "bots": {token: {"status": "warning", "reason": ""} for token in ("gptbot", "googlebot")},
    }
    check = build_bot_render_check(payload)
    assert check is not None
    assert check.status == "good"


def test_bot_matrix_ssr_column_uses_per_bot_diff_with_site_wide_fallback() -> None:
    ai_rows = [
        ["GPTBot", "gptbot", "Yes", "-", "-", "Allowed", "-"],
        ["Googlebot", "googlebot", "Yes", "-", "-", "Allowed", "-"],
        ["ClaudeBot", "claudebot", "Yes", "-", "-", "Allowed", "-"],
    ]
    site_render = {"status": "good", "reason": ""}
    bot_render = {
        "measured": True,
        "reason": "",
        # claudebot intentionally absent -> falls back to the site-wide cell.
        "bots": {
            "gptbot": {"status": "critical", "reason": "Render failed: HTTP 403"},
            "googlebot": {"status": "good", "reason": ""},
        },
    }
    rows = build_bot_rows(ai_rows, discovery=None, render=site_render, bot_render=bot_render)
    ssr_by_label = {row.label: row.statuses[COL_SSR - 1] for row in rows}
    assert ssr_by_label == {"GPTBot": "critical", "Googlebot": "good", "ClaudeBot": "good"}
    tips_by_label = {row.label: row.tooltips[COL_SSR - 1] for row in rows}
    assert "Per-bot render" in tips_by_label["GPTBot"]
    assert "site-wide" in tips_by_label["ClaudeBot"].lower() or "match" in tips_by_label["ClaudeBot"].lower()


def test_bot_matrix_ignores_unmeasured_bot_render() -> None:
    ai_rows = [["GPTBot", "gptbot", "Yes", "-", "-", "Allowed", "-"]]
    rows = build_bot_rows(
        ai_rows,
        discovery=None,
        render=None,
        bot_render={"measured": False, "reason": "off", "bots": {"gptbot": {"status": "critical"}}},
    )
    # Feature off -> per-bot data ignored, grey site-wide fallback.
    assert rows[0].statuses[COL_SSR - 1] == "info"


@pytest.mark.asyncio
async def test_render_for_bots_unknown_token_gets_synthetic_ua() -> None:
    pool = _FakePool()
    await render_for_bots("https://e.com/p", _BASELINE, pool=pool, tokens=["somebot-x"])
    assert pool.user_agents == ["Mozilla/5.0 (compatible; somebot-x)"]


# --- PR-G2: RND-1 (HTTP status, two-sided diff) and RND-4 (active pool) ------


class _StatusPool(_FakePool):
    """Serves the same HTML to everyone but answers some UAs with an HTTP status."""

    def __init__(self, status_for, html_for=None) -> None:
        super().__init__(html_for=html_for)
        self._status_for = status_for

    async def render(self, url: str, timeout: int = 15, user_agent: str = "") -> RenderResult:
        result = await super().render(url, timeout, user_agent)
        return RenderResult(url=url, rendered_html=result.rendered_html, http_status=self._status_for(user_agent))


@pytest.mark.asyncio
async def test_bot_answered_403_is_not_good_even_with_identical_html() -> None:
    pool = _StatusPool(lambda ua: 403 if "GPTBot" in ua else 200)
    payload = await render_for_bots("https://e.com/p", _BASELINE, pool=pool, tokens=["gptbot", "googlebot"])
    assert payload["bots"]["gptbot"]["status"] != "good"
    assert payload["bots"]["gptbot"]["reason"].startswith("Bot received HTTP 403")
    assert payload["bots"]["googlebot"]["status"] == "good"
    check = build_bot_render_check(payload)
    assert check is not None and check.status == "warning" and "GPTBot" in check.details


@pytest.mark.asyncio
async def test_an_anti_bot_page_with_status_200_counts_as_a_block() -> None:
    screen = '<iframe src="https://geo.captcha-delivery.com/captcha/?x=1"></iframe>'
    pool = _FakePool(html_for=lambda ua: screen if "GPTBot" in ua else _BASELINE)
    payload = await render_for_bots("https://e.com/p", _BASELINE, pool=pool, tokens=["gptbot", "googlebot"])
    assert payload["bots"]["gptbot"]["reason"].startswith("Bot received an anti-bot page")


@pytest.mark.asyncio
async def test_site_wide_waf_block_is_flagged_although_every_bot_agrees() -> None:
    # Uniform statuses are not "divergence", so only the 403 reason can flag it.
    pool = _StatusPool(lambda ua: 403)
    payload = await render_for_bots("https://e.com/p", _BASELINE, pool=pool, tokens=["gptbot", "googlebot"])
    check = build_bot_render_check(payload)
    assert check is not None and check.status == "warning"
    assert "GPTBot" in check.details and "Googlebot" in check.details


@pytest.mark.asyncio
async def test_bot_served_less_than_the_server_html_is_flagged() -> None:
    richer = _BASELINE.replace("</body>", "<h2>Pricing</h2><p>" + "x" * 600 + "</p></body>")
    stripped = "<html><body><h1>Title</h1></body></html>"
    pool = _FakePool(html_for=lambda ua: stripped if "GPTBot" in ua else richer)
    payload = await render_for_bots("https://e.com/p", richer, pool=pool, tokens=["gptbot", "googlebot"])
    assert payload["bots"]["gptbot"]["status"] != "good"
    assert payload["bots"]["gptbot"]["reason"].startswith("Bot received less")
    assert payload["bots"]["googlebot"]["status"] == "good"


@pytest.mark.asyncio
async def test_bot_renders_reuse_the_active_crawl_pool(monkeypatch) -> None:
    from silentfrog import bot_render, seo_crawler
    from silentfrog.crawl_options import AuditProfile, CrawlOptions, ProfilePolicy

    crawl_pool = object()
    seen: dict[str, object] = {}

    async def fake_render_for_bots(url, body, pool=None, tokens=None):
        seen["pool"] = pool
        return {"measured": True, "reason": "", "bots": {}}

    monkeypatch.setattr(bot_render, "render_for_bots", fake_render_for_bots)
    monkeypatch.setattr(seo_crawler, "active_render_pool", lambda: crawl_pool)
    monkeypatch.setattr(seo_crawler, "playwright_available", lambda: True)
    opts = CrawlOptions.from_ui(gentle_mode=False, max_parallel=4, bot_render=True, profile=AuditProfile.DEEP)
    response = type("R", (), {"url": "https://e.com/p", "body": _BASELINE})()
    await seo_crawler._collect_bot_renders(response, opts, ProfilePolicy.for_profile(opts.profile))
    assert seen["pool"] is crawl_pool

    monkeypatch.setattr(seo_crawler, "playwright_available", lambda: False)
    await seo_crawler._collect_bot_renders(response, opts, ProfilePolicy.for_profile(opts.profile))
    assert seen["pool"] is None
