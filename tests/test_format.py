"""文案渲染（markdown / plain 两种风格）与冷却器行为。"""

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


def cfg(**overrides):
    raw = {"webhook_token": "s"}
    raw.update(overrides)
    return SentryConfig.from_mapping(raw)


def test_markdown_layout_has_hierarchy():
    text = format_alert(make_alert(), cfg())

    lines = text.split("\n")
    assert lines[0] == "🚨 **Sentry 告警 · 新问题**"
    assert lines[1] == "**TypeError: 'NoneType' object is not subscriptable**"
    assert lines[2] == ""  # 标题后留空行
    assert "`voicehub-web`" in text
    assert "🔴 错误" in text
    assert "`production`" in text
    assert "`app/api/voicehub.py in song_search`" in text
    assert "累计 7 次 · 影响 2 人" in text
    assert "`browser=Chrome 120`" in text
    assert "[查看详情](https://sentry.io/issues/1/)" in text
    # level 是保留标签，不在标签行重复出现。
    assert "level=error" not in text


def test_plain_layout_has_no_markdown_symbols():
    text = format_alert(make_alert(), cfg(format_style="plain"))

    assert text.startswith("🚨 Sentry 告警 · 新问题")
    assert "TypeError: 'NoneType' object is not subscriptable" in text
    assert "项目 voicehub-web · 级别 🔴 错误 · 环境 production" in text
    assert "位置 app/api/voicehub.py in song_search" in text
    assert "累计 7 次 · 影响 2 人" in text
    assert "标签 browser=Chrome 120 · release=v1.2.3" in text
    assert "链接 https://sentry.io/issues/1/" in text
    for symbol in ("**", "`", "[查看详情]"):
        assert symbol not in text


def test_style_switch_and_switches():
    text = format_alert(
        make_alert(),
        cfg(
            format_style="plain",
            include_tags=False,
            include_environment=False,
            message_prefix="",
        ),
    )

    assert text.startswith("🚨 新问题")
    assert "环境" not in text
    assert "标签" not in text
    assert "`" not in text


def test_markdown_without_prefix():
    text = format_alert(make_alert(), cfg(message_prefix=""))
    assert text.startswith("🚨 **新问题**")


def test_invalid_style_falls_back_to_markdown():
    assert cfg(format_style="fancy").format_style == "markdown"
    assert cfg(format_style="PLAIN").format_style == "plain"


def test_message_is_truncated_to_limit():
    config = cfg(max_message_chars=200)
    alert = make_alert(title="错" * 500, description="详" * 500)

    text = format_alert(alert, config)

    assert len(text) <= 200
    assert text.endswith("…")


def test_resolved_alert_uses_check_icon():
    text = format_alert(make_alert(action="resolved"), cfg())

    assert "已恢复" in text
    assert text.startswith("✅")


def test_description_shown_only_when_different_from_title():
    alert = make_alert(description="5xx 比例 12%，阈值 5%")
    assert "5xx 比例 12%" in format_alert(alert, cfg())

    same = make_alert(description=make_alert().title)
    assert format_alert(same, cfg()).count(same.title) == 1


def test_test_message_mentions_endpoint():
    text = format_test_message(cfg(cooldown_seconds=60), "http://127.0.0.1:6197/sentry/hook")
    assert "自检" in text
    assert "http://127.0.0.1:6197/sentry/hook" in text
    assert "冷却 `60s`" in text

    plain = format_test_message(
        cfg(cooldown_seconds=60, format_style="plain"), "http://127.0.0.1:6197/sentry/hook"
    )
    assert "冷却 60s" in plain
    assert "`" not in plain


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
