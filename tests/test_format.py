"""文案渲染与冷却器行为。"""

from astrbot_plugin_sentry_notify.lib.config import SentryConfig
from astrbot_plugin_sentry_notify.lib.dedup import Cooldown
from astrbot_plugin_sentry_notify.lib.format import format_alert, format_test_message
from astrbot_plugin_sentry_notify.lib.payload import Alert


def make_alert(**overrides):
    base = dict(
        action="created",
        kind="issue",
        title="TypeError: 'NoneType' object is not subscriptable",
        location="app/api/voicehub.py in song_search",
        level="error",
        url="https://sentry.io/issues/1/",
        project="voicehub-web",
        issue_id="1",
        event_count=7,
        user_count=2,
        environment="production",
        tags={"browser": "Chrome 120", "level": "error", "release": "v1.2.3"},
    )
    base.update(overrides)
    return Alert(**base)


def test_message_contains_key_fields():
    text = format_alert(make_alert(), SentryConfig.from_mapping({"webhook_token": "s"}))

    assert text.startswith("🚨 Sentry 告警 · 新问题")
    assert "标题：TypeError" in text
    assert "项目：voicehub-web" in text
    assert "级别：🔴 错误" in text
    assert "位置：app/api/voicehub.py in song_search" in text
    assert "统计：累计 7 次 · 影响 2 人" in text
    assert "环境：production" in text
    assert "browser=Chrome 120" in text
    assert "release=v1.2.3" in text
    # level 是保留标签，不在标签行重复出现。
    assert "level=error" not in text
    assert "链接：https://sentry.io/issues/1/" in text


def test_message_respects_switches():
    config = SentryConfig.from_mapping(
        {
            "webhook_token": "s",
            "include_tags": False,
            "include_environment": False,
            "message_prefix": "",
        }
    )
    text = format_alert(make_alert(), config)

    assert text.startswith("🚨 新问题｜TypeError")
    assert "环境：" not in text
    assert "标签：" not in text


def test_message_is_truncated_to_limit():
    config = SentryConfig.from_mapping({"webhook_token": "s", "max_message_chars": 200})
    alert = make_alert(title="错" * 500, description="详" * 500)

    text = format_alert(alert, config)

    assert len(text) <= 200
    assert text.endswith("…")


def test_resolved_alert_uses_check_icon_and_sends_flag():
    alert = make_alert(action="resolved")
    text = format_alert(alert, SentryConfig.from_mapping({"webhook_token": "s"}))

    assert "已恢复" in text
    assert text.startswith("✅")


def test_test_message_mentions_endpoint():
    config = SentryConfig.from_mapping({"webhook_token": "s", "cooldown_seconds": 60})
    text = format_test_message(config, "http://127.0.0.1:6197/sentry/hook")

    assert "自检" in text
    assert "http://127.0.0.1:6197/sentry/hook" in text
    assert "冷却窗口：60 秒" in text


def test_cooldown_blocks_repeat_within_window():
    now = [1000.0]
    cooldown = Cooldown(300, clock=lambda: now[0])

    assert cooldown.allow("issue:1") is True
    now[0] += 10
    assert cooldown.allow("issue:1") is False
    now[0] += 300
    assert cooldown.allow("issue:1") is True
    assert cooldown.allow("issue:2") is True


def test_cooldown_disabled_and_release():
    cooldown = Cooldown(0)
    assert cooldown.allow("issue:1") is True
    assert cooldown.allow("issue:1") is True

    now = [10.0]
    cooldown = Cooldown(60, clock=lambda: now[0])
    assert cooldown.allow("issue:9") is True
    cooldown.release("issue:9")
    assert cooldown.allow("issue:9") is True


def test_cooldown_survives_pruning_pressure():
    now = [0.0]
    cooldown = Cooldown(10, max_entries=32, clock=lambda: now[0])
    for index in range(500):
        now[0] += 1
        cooldown.allow(f"issue:{index}")

    assert len(cooldown) <= 32
