"""Unit tests for the crawler-controlled transport seam (v2.0 E1/H7)."""

from __future__ import annotations

import asyncio
import ssl
from pathlib import Path

import aiohttp  # type: ignore[reportMissingImports]
import pytest
from aiohttp import web  # type: ignore[reportMissingImports]

import silentfrog
from silentfrog.ssrf import SsrfBlockedError
from silentfrog.transport import (
    allow_private_network,
    count_requests,
    insecure_tls,
    open_crawl_session,
    secure_ssl_context,
    shared_connections,
)


@pytest.fixture
async def ok_server(aiohttp_server):
    """A localhost server that answers GET/HEAD on / with 200."""

    async def _ok(_request):
        return web.Response(text="ok")

    app = web.Application()
    app.router.add_get("/", _ok)  # allow_head=True also answers HEAD
    server = await aiohttp_server(app)
    return str(server.make_url("/"))


async def _hit(session, url: str) -> int:
    async with session.get(url) as response:
        await response.read()
        return response.status


@pytest.mark.asyncio
async def test_seam_counts_every_request_across_fanout(ok_server) -> None:
    # The per-page probes fan out with asyncio.gather; the counter must see
    # every request even though each runs in its own gathered task. The test
    # server is on loopback, so the fetches need the private-network opt-in.
    with count_requests() as counter, allow_private_network():
        async with open_crawl_session() as session:
            statuses = await asyncio.gather(*(_hit(session, ok_server) for _ in range(5)))
    assert statuses == [200, 200, 200, 200, 200]
    assert counter.count == 5


@pytest.mark.asyncio
async def test_seam_counts_only_within_its_scope(ok_server) -> None:
    with allow_private_network():
        async with open_crawl_session() as session:
            assert await _hit(session, ok_server) == 200  # no active counter -> not counted
        with count_requests() as counter:
            async with open_crawl_session() as session:
                await _hit(session, ok_server)
    assert counter.count == 1


def test_secure_ssl_context_verifies_against_certifi_at_seclevel_2() -> None:
    # F9/H7 (PR-16): the seam's default context must require + verify certs
    # (no ssl=False default) and load the certifi bundle.
    ctx = secure_ssl_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True
    assert ctx.get_ca_certs(), "certifi CA bundle must be loaded"


@pytest.mark.asyncio
async def test_seam_verifies_tls_by_default() -> None:
    # Reintroducing ssl=False as the seam default would flip _ssl to False.
    async with open_crawl_session() as session:
        ssl_param = session.connector._ssl
    assert isinstance(ssl_param, ssl.SSLContext)
    assert ssl_param.verify_mode == ssl.CERT_REQUIRED
    assert ssl_param.check_hostname is True


@pytest.mark.asyncio
async def test_insecure_tls_is_an_explicit_off_by_default_opt_in(ok_server) -> None:
    # Default posture: a verified context, never False.
    async with open_crawl_session() as default_session:
        assert default_session.connector._ssl is not False
    # Explicit opt-in scope: verification disabled, and fetches still work
    # (the loopback test server also needs the private-network opt-in).
    with count_requests() as counter, insecure_tls(), allow_private_network():
        async with open_crawl_session() as insecure_session:
            assert insecure_session.connector._ssl is False
            assert await _hit(insecure_session, ok_server) == 200
    assert counter.count == 1
    # Leaving the scope restores verification (the control fails closed).
    async with open_crawl_session() as restored_session:
        assert restored_session.connector._ssl is not False


@pytest.mark.asyncio
async def test_seam_blocks_private_targets_by_default(ok_server) -> None:
    # H7 (PR-17): the seam guards SSRF on every fetch by default. The loopback
    # test server is a private target, so a fetch with no opt-in must be refused
    # (the SsrfBlockedError surfaces as a client connector error). The explicit
    # opt-in lets the same fetch through.
    async with open_crawl_session() as session:
        with pytest.raises(aiohttp.ClientError) as excinfo:
            await _hit(session, ok_server)
    assert isinstance(excinfo.value.__cause__, SsrfBlockedError)
    with allow_private_network():
        async with open_crawl_session() as session:
            assert await _hit(session, ok_server) == 200


@pytest.mark.asyncio
async def test_allow_private_network_disabled_flag_is_a_noop(ok_server) -> None:
    # enabled=False lets a caller forward an opt-in flag without branching;
    # the guard stays on, so a loopback fetch is still refused.
    with allow_private_network(enabled=False):
        async with open_crawl_session() as session:
            with pytest.raises(aiohttp.ClientError):
                await _hit(session, ok_server)


@pytest.mark.asyncio
async def test_insecure_tls_disabled_flag_is_a_noop() -> None:
    # enabled=False lets a caller forward an opt-in flag without branching;
    # the crawl posture must stay verified.
    with insecure_tls(enabled=False):
        async with open_crawl_session() as session:
            assert session.connector._ssl is not False


def test_no_seclevel_1_downgrade_anywhere_in_crawler_source() -> None:
    # F9 regression guard: SECLEVEL=1 (the old http_client default) re-opens
    # the TLS downgrade hole. The seam pins SECLEVEL=2; nothing may pin it to 1.
    pkg_dir = Path(silentfrog.__file__).resolve().parent
    offenders = sorted(p.name for p in pkg_dir.rglob("*.py") if "SECLEVEL=1" in p.read_text(encoding="utf-8"))
    assert offenders == []
    assert "@SECLEVEL=2" in (pkg_dir / "transport.py").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_shared_connections_reuse_one_connector_per_posture() -> None:
    async with shared_connections():
        async with open_crawl_session() as first, open_crawl_session() as second:
            shared = first.connector
            assert second.connector is shared
        assert not shared.closed  # closing a session must not close the crawl's pool
        with allow_private_network():
            async with open_crawl_session() as relaxed:
                assert relaxed.connector is not shared  # never borrow across an SSRF posture
        async with shared_connections(), open_crawl_session() as nested:
            assert nested.connector is shared
    assert shared.closed


@pytest.mark.asyncio
async def test_shared_connections_are_not_used_from_another_event_loop() -> None:
    async def connector_id() -> int:
        async with open_crawl_session() as session:
            return id(session.connector)

    async with shared_connections():
        async with open_crawl_session() as session:
            own = id(session.connector)
            assert await asyncio.to_thread(asyncio.run, connector_id()) != own
