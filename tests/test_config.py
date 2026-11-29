"""配置解析：UMO 校验、路由规则、IP 白名单与级别阈值。"""

from astrbot_plugin_sentry_notify.lib.config import SentryConfig, parse_umo, parse_route_rules


def test_umo_shapes():
    assert parse_umo("aiocqhttp:GroupMessage:123456") == (
        "aiocqhttp",
        "GroupMessage",
        "123456",
    )
    assert parse_umo("  qq_official:FriendMessage:u1  ") == (
        "qq_official",
        "FriendMessage",
        "u1",
    )
    assert parse_umo("aiocqhttp:GroupMessage") is None
    assert parse_umo("aiocqhttp:RoomMessage:1") is None
    assert parse_umo("aiocqhttp:GroupMessage:123 456") is None
    assert parse_umo("") is None
    assert parse_umo(None) is None


def test_route_rules_accept_multiple_separators():
    rules, dropped = parse_route_rules(
        "\n".join(
            [
                "# 注释行",
                "voicehub-web=aiocqhttp:GroupMessage:111",
                "api -> aiocqhttp:GroupMessage:222, aiocqhttp:GroupMessage:333",
                "*=aiocqhttp:GroupMessage:999",
            ]
        )
    )

    assert rules["voicehub-web"] == ["aiocqhttp:GroupMessage:111"]
    assert rules["api"] == ["aiocqhttp:GroupMessage:222", "aiocqhttp:GroupMessage:333"]
    assert rules["*"] == ["aiocqhttp:GroupMessage:999"]
    assert dropped == []


def test_route_rules_drop_malformed_lines_and_chinese_comma():
    rules, dropped = parse_route_rules(
        "web=aiocqhttp:GroupMessage:111，aiocqhttp:GroupMessage:222\n"
        "broken-line-without-separator\n"
        "bad=not-a-umo\n"
    )

    assert rules["web"] == ["aiocqhttp:GroupMessage:111", "aiocqhttp:GroupMessage:222"]
    assert "broken-line-without-separator" in dropped
    assert "bad=not-a-umo" in dropped


def test_config_requires_token_and_reports_bad_targets():
    config = SentryConfig.from_mapping({})
    assert config.http_server_enabled is False
    assert config.has_targets is False
    assert config.listen_port == 6197

    config = SentryConfig.from_mapping(
        {
            "webhook_token": "  secret  ",
            "group_umos": "aiocqhttp:GroupMessage:123\nnot-a-umo",
            "route_rules": "web=aiocqhttp:GroupMessage:456",
        }
    )
    assert config.http_server_enabled is True
    assert config.has_targets is True
    assert config.group_umos == ["aiocqhttp:GroupMessage:123"]
    assert config.dropped_targets == ["not-a-umo"]


def test_allowed_ips_supports_cidr_and_rejects_garbage():
    config = SentryConfig.from_mapping(
        {
            "webhook_token": "secret",
            "allowed_ips": "172.18.0.0/16, 127.0.0.1, 2001:db8::/32, nonsense",
        }
    )

    assert config.ip_allowed("172.18.5.9") is True
    assert config.ip_allowed("127.0.0.1") is True
    assert config.ip_allowed("2001:db8::1") is True
    assert config.ip_allowed("8.8.8.8") is False
    assert config.ip_allowed("") is False

    open_config = SentryConfig.from_mapping({"webhook_token": "secret"})
    assert open_config.ip_allowed("8.8.8.8") is True


def test_level_threshold():
    config = SentryConfig.from_mapping({"webhook_token": "secret", "min_level": "error"})

    assert config.level_passes("fatal") is True
    assert config.level_passes("error") is True
    assert config.level_passes("warning") is False
    assert config.level_passes("debug") is False
    # 未知级别按 warning 处理：低于 error 阈值，应被过滤。
    assert config.level_passes("") is False


def test_numeric_fields_clamp_to_sane_values():
    config = SentryConfig.from_mapping(
        {
            "webhook_token": "secret",
            "listen_port": "0",
            "cooldown_seconds": "-30",
            "max_message_chars": "10",
            "min_level": "LOUD",
        }
    )

    assert config.listen_port == 0
    assert config.cooldown_seconds == 0
    assert config.max_message_chars == 200
    assert config.min_level == "warning"


def test_display_endpoint_uses_public_base_url():
    config = SentryConfig.from_mapping(
        {"webhook_token": "secret", "public_base_url": "https://bot.example.com/hook/"}
    )
    assert config.display_endpoint == "https://bot.example.com/hook/sentry/hook"

    config = SentryConfig.from_mapping(
        {"webhook_token": "secret", "listen_host": "127.0.0.1", "listen_port": 7000}
    )
    assert config.display_endpoint == "http://127.0.0.1:7000/sentry/hook"
