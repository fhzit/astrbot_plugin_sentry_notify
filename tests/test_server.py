"""入站 HTTP 契约：真实回环请求，覆盖鉴权、签名与投递。"""

import asyncio
import hashlib
import hmac
import json
import logging

import aiohttp

from conftest import FakePush
from test_payload import issue_payload

from astrbot_plugin_sentry_notify.lib.config import SentryConfig
from astrbot_plugin_sentry_notify.lib.dedup import Cooldown
from astrbot_plugin_sentry_notify.lib.server import SentryHttpServer, verify_signature
from astrbot_plugin_sentry_notify.lib.service import SentryNotifier

LOG = logging.getLogger("test")
GROUP = "aiocqhttp:GroupMessage:111"
TOKEN = "s3cret-token"


def start(raw=None, push=None):
    """启动一个回环监听的服务器，返回 (server, notifier, push)。"""
    mapping = {"webhook_token": TOKEN, "listen_host": "127.0.0.1", "listen_port": 0}
    mapping.update(raw or {})
    config = SentryConfig.from_mapping(mapping)
    push = push or FakePush()
    notifier = SentryNotifier(config, push, LOG, cooldown=Cooldown(config.cooldown_seconds))
    server = SentryHttpServer(config, notifier, LOG)
    return server, notifier, push


def test_hook_delivers_alert_and_reports_202():
    async def run():
        server, notifier, push = start({"group_umos": GROUP})
        await server.start()
        try:
            url = f"http://127.0.0.1:{server.port}/sentry/hook?token={TOKEN}"
            async with aiohttp.ClientSession() as session:
                async with session.post(url, json=issue_payload()) as response:
                    assert response.status == 202
                    body = await response.json()
                # 同一 issue 再次推送被冷却拦截，仍然返回 202（避免 Sentry 重投）。
                async with session.post(url, json=issue_payload()) as response:
                    assert response.status == 202
                    again = await response.json()
        finally:
            await server.stop()

        assert body["status"] == "accepted"
        assert body["targets"] == 1
        assert again["status"] == "ignored"
        assert "冷却" in again["reason"]
        await server.drain()
        assert len(push.calls) == 1
        assert push.calls[0][0] == [GROUP]
        assert notifier.stats["received"] == 2
        assert notifier.stats["sent"] == 1

    asyncio.run(run())


def test_token_may_come_from_path_or_header():
    async def run():
        server, _, push = start({"group_umos": GROUP})
        await server.start()
        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    f"http://127.0.0.1:{server.port}/sentry/hook/{TOKEN}",
                    json=issue_payload(),
                ) as response:
                    assert response.status == 202

                payload = issue_payload()
                payload["data"]["issue"]["id"] = "999"
                async with session.post(
                    f"http://127.0.0.1:{server.port}/sentry/hook",
                    json=payload,
                    headers={"X-Sentry-Token": TOKEN},
                ) as response:
                    assert response.status == 202
        finally:
            await server.stop()
        assert len(push.calls) == 2

    asyncio.run(run())


def test_missing_or_wrong_token_is_401():
    async def run():
        server, _, push = start({"group_umos": GROUP})
        await server.start()
        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    f"http://127.0.0.1:{server.port}/sentry/hook", json=issue_payload()
                ) as response:
                    assert response.status == 401
                async with session.post(
                    f"http://127.0.0.1:{server.port}/sentry/hook?token=wrong",
                    json=issue_payload(),
                ) as response:
                    assert response.status == 401
                async with session.get(
                    f"http://127.0.0.1:{server.port}/sentry/health?token=wrong"
                ) as response:
                    assert response.status == 401
        finally:
            await server.stop()
        assert push.calls == []

    asyncio.run(run())


def test_ip_allowlist_blocks_other_sources():
    async def run():
        server, _, push = start({"group_umos": GROUP, "allowed_ips": "10.1.2.3"})
        await server.start()
        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    f"http://127.0.0.1:{server.port}/sentry/hook?token={TOKEN}",
                    json=issue_payload(),
                ) as response:
                    assert response.status == 403
        finally:
            await server.stop()
        assert push.calls == []

    asyncio.run(run())


def test_signature_mismatch_is_403():
    async def run():
        server, _, push = start({"group_umos": GROUP, "client_secret": "client-secret"})
        await server.start()
        try:
            body = json.dumps(issue_payload()).encode()
            url = f"http://127.0.0.1:{server.port}/sentry/hook?token={TOKEN}"
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    url,
                    data=body,
                    headers={"Content-Type": "application/json", "Sentry-Hook-Signature": "deadbeef"},
                ) as response:
                    assert response.status == 403
        finally:
            await server.stop()
        assert push.calls == []

    asyncio.run(run())


def test_valid_signature_is_accepted():
    async def run():
        secret = "client-secret"
        server, _, push = start({"group_umos": GROUP, "client_secret": secret})
        await server.start()
        try:
            body = json.dumps(issue_payload()).encode()
            signature = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    f"http://127.0.0.1:{server.port}/sentry/hook?token={TOKEN}",
                    data=body,
                    headers={
                        "Content-Type": "application/json",
                        "Sentry-Hook-Signature": signature,
                    },
                ) as response:
                    assert response.status == 202
        finally:
            await server.stop()
        assert len(push.calls) == 1

    asyncio.run(run())


def test_invalid_json_is_400():
    async def run():
        server, _, _ = start({"group_umos": GROUP})
        await server.start()
        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    f"http://127.0.0.1:{server.port}/sentry/hook?token={TOKEN}",
                    data=b"not-json",
                    headers={"Content-Type": "application/json"},
                ) as response:
                    assert response.status == 400
                    body = await response.json()
                    assert "JSON" in body["reason"]
        finally:
            await server.stop()

    asyncio.run(run())


def test_health_reports_state():
    async def run():
        server, notifier, _ = start(
            {"group_umos": GROUP, "route_rules": f"web={GROUP}"}
        )
        await server.start()
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    f"http://127.0.0.1:{server.port}/sentry/health?token={TOKEN}"
                ) as response:
                    assert response.status == 200
                    body = await response.json()
        finally:
            await server.stop()

        assert body["status"] == "ok"
        assert body["targets"] == 1
        assert body["route_rules"] == 1
        assert body["signature_required"] is False
        assert body["stats"]["received"] == 0

    asyncio.run(run())


def test_start_stop_is_idempotent_on_port_reuse():
    async def run():
        server, _, _ = start({"group_umos": GROUP})
        await server.start()
        port = server.port
        await server.stop()
        assert server.running is False

        server2, _, _ = start({"group_umos": GROUP, "listen_port": port})
        await server2.start()
        try:
            assert server2.running is True
            assert server2.port == port
        finally:
            await server2.stop()

    asyncio.run(run())


def test_verify_signature_helper():
    body = b'{"a":1}'
    signature = hmac.new(b"k", body, hashlib.sha256).hexdigest()

    assert verify_signature("", body, None) is True
    assert verify_signature("k", body, signature) is True
    assert verify_signature("k", body, signature.upper()) is True
    assert verify_signature("k", body, "nope") is False
    assert verify_signature("k", body, None) is False
