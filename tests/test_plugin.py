"""插件生命周期、指令与 README 文档契约。"""

import asyncio
import json
import re
import types
from pathlib import Path

from conftest import FakeEvent
from test_payload import issue_payload

ROOT = Path(__file__).resolve().parents[1]


def collect(agen):
    """把异步生成器收成药丸列表。"""

    async def run():
        return [item async for item in agen]

    return asyncio.run(run())


def make_plugin(plugin, raw):
    return plugin.SentryNotifyPlugin(types.SimpleNamespace(), raw)


def test_initialize_without_token_skips_server(plugin):
    async def run():
        instance = make_plugin(plugin, {})
        await instance.initialize()
        assert instance.http_server is None
        await instance.terminate()

    asyncio.run(run())


def test_initialize_starts_and_stops_listener(plugin):
    async def run():
        instance = make_plugin(
            plugin,
            {
                "webhook_token": "secret",
                "listen_host": "127.0.0.1",
                "listen_port": 0,
                "group_umos": "aiocqhttp:GroupMessage:111",
            },
        )
        await instance.initialize()
        assert instance.http_server is not None
        assert instance.http_server.running is True

        await instance.terminate()
        assert instance.http_server is None

    asyncio.run(run())


def test_port_conflict_is_reported_without_raising(plugin):
    async def run():
        first = make_plugin(
            plugin,
            {"webhook_token": "secret", "listen_host": "127.0.0.1", "listen_port": 0},
        )
        await first.initialize()
        port = first.http_server.port
        try:
            second = make_plugin(
                plugin,
                {
                    "webhook_token": "secret",
                    "listen_host": "127.0.0.1",
                    "listen_port": port,
                },
            )
            await second.initialize()
            assert second.http_server is None
        finally:
            await first.terminate()

    asyncio.run(run())


def test_status_command_reports_runtime_state(plugin):
    async def run():
        instance = make_plugin(
            plugin,
            {
                "webhook_token": "secret",
                "listen_host": "127.0.0.1",
                "listen_port": 0,
                "group_umos": "aiocqhttp:GroupMessage:111",
                "route_rules": "web=aiocqhttp:GroupMessage:222",
            },
        )
        await instance.initialize()
        try:
            result = [item async for item in instance.sentry_status(FakeEvent(group="room", admin=True))]
        finally:
            await instance.terminate()

        text = result[0]
        assert "Sentry 告警推送状态" in text
        assert "运行中" in text
        assert "默认群聊：1 个；路由规则：1 条" in text
        assert "签名校验：关" in text

    asyncio.run(run())


def test_status_command_rejects_group_non_admin(plugin):
    result = collect(make_plugin(plugin, {}).sentry_status(FakeEvent(group="room")))
    assert "仅限管理员" in result[0]


def test_target_command_returns_current_umo(plugin):
    instance = make_plugin(plugin, {})
    result = collect(instance.sentry_target(FakeEvent(group="room", admin=True)))
    assert "aiocqhttp:GroupMessage:room" in result[0]


def test_target_command_allows_private_chat(plugin):
    instance = make_plugin(plugin, {})
    result = collect(instance.sentry_target(FakeEvent()))
    assert "aiocqhttp:FriendMessage:user1" in result[0]


def test_test_command_reports_success(plugin):
    async def run():
        instance = make_plugin(plugin, {"webhook_token": "secret"})
        sent = []

        async def fake_send(umos, text):
            sent.append((umos, text))
            return types.SimpleNamespace(sent=len(umos), failed=[], status="sent", reason="")

        instance.notifier.send_test = fake_send
        result = [item async for item in instance.sentry_test(FakeEvent())]
        assert sent and sent[0][0] == ["aiocqhttp:FriendMessage:user1"]
        assert "自检" in sent[0][1]
        assert "已发送" in result[0]

    asyncio.run(run())


def test_test_command_reports_failure(plugin):
    async def run():
        instance = make_plugin(plugin, {"webhook_token": "secret"})

        async def fake_send(umos, text):
            return types.SimpleNamespace(
                sent=0,
                failed=[{"umo": umos[0], "reason": "未找到匹配的平台适配器"}],
                status="failed",
                reason="",
            )

        instance.notifier.send_test = fake_send
        result = [item async for item in instance.sentry_test(FakeEvent())]
        assert "发送失败" in result[0]
        assert "未找到匹配的平台适配器" in result[0]

    asyncio.run(run())


def test_schema_covers_every_config_key_used_by_code(plugin):
    schema = json.loads((ROOT / "_conf_schema.json").read_text(encoding="utf-8"))
    config = plugin.SentryConfig.from_mapping(
        {key: value.get("default") for key, value in schema.items()}
    )
    assert config.listen_port == 6197
    assert config.http_server_enabled is False

    for required in ("webhook_token", "listen_port", "group_umos", "route_rules"):
        assert required in schema


def test_readme_json_examples_and_commands():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")

    for block in re.findall(r"```json\n(.*?)```", readme, re.S):
        json.loads(block)

    for command in ("/sentry状态", "/sentry测试", "/sentry目标"):
        assert command in readme

    # 文档里的接收路径必须与代码常量一致。
    assert "/sentry/hook" in readme
    assert plugin_hook_path() == "/sentry/hook"
    assert "#sentry" not in readme.lower()


def plugin_hook_path():
    from astrbot_plugin_sentry_notify.lib.config import SentryConfig

    return SentryConfig.from_mapping({}).hook_path
