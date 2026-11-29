"""告警文案构造。

提供两种渲染风格：

- ``markdown``：标题加粗、字段用行内代码与短行分层，适合 Telegram / 飞书 / Discord
  等能渲染 Markdown 的客户端（QQ 会显示原始符号，可切换为 plain）。
- ``plain``：纯文本，字段用 ``·`` 分隔，所有平台都能读。

两种风格共享同一套字段裁剪与长度上限，避免超长消息被平台截断。
"""

from __future__ import annotations

from typing import List, Optional

from .config import SentryConfig
from .payload import Alert

ACTION_LABELS = {
    "created": "新问题",
    "triggered": "告警触发",
    "critical": "指标告警",
    "warning": "指标预警",
    "resolved": "已恢复",
    "resolved_in_release": "版本内已恢复",
    "unresolved": "重新出现",
    "ignored": "已忽略",
    "assigned": "已指派",
}

LEVEL_LABELS = {
    "debug": "🐞 调试",
    "info": "ℹ️ 信息",
    "warning": "⚠️ 警告",
    "error": "🔴 错误",
    "fatal": "💀 致命",
}

# 不进入正文的标签：已由固定字段展示，重复打印只会挤占长度。
_RESERVED_TAGS = frozenset(
    {"level", "environment", "event_id", "handled", "mechanism", "runtime"}
)
MAX_TAGS = 4
TITLE_LIMIT = 120
LOCATION_LIMIT = 110

STYLE_MARKDOWN = "markdown"
STYLE_PLAIN = "plain"


def _clip(value: str, limit: int) -> str:
    """按字符数截断，超出时补省略号。"""
    text = (value or "").strip()
    if limit <= 0 or len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…"


def level_label(level: str) -> str:
    """返回级别展示文案；未知级别原样返回。"""
    key = (level or "").strip().lower()
    return LEVEL_LABELS.get(key, level or "未知")


def action_label(action: str) -> str:
    """返回 action 展示文案；未知 action 原样返回。"""
    key = (action or "").strip().lower()
    return ACTION_LABELS.get(key, action or "告警")


def _tag_items(alert: Alert, limit: int = MAX_TAGS) -> List[str]:
    """取最值得展示的若干标签，按排查常用度排序。"""
    priority = [
        "url",
        "browser",
        "os",
        "device",
        "release",
        "server_name",
        "transaction",
        "http.status_code",
    ]
    items = [
        (key, value) for key, value in alert.tags.items() if key not in _RESERVED_TAGS
    ]
    items.sort(
        key=lambda pair: (
            priority.index(pair[0]) if pair[0] in priority else len(priority),
            pair[0],
        )
    )
    return [f"{key}={_clip(value, 36)}" for key, value in items[:limit] if value]


def format_tags(alert: Alert, limit: int = MAX_TAGS) -> str:
    """把标签拼成 ``k=v, k=v`` 串（纯文本风格使用）。"""
    return ", ".join(_tag_items(alert, limit))


def format_counts(alert: Alert) -> str:
    """返回「发生次数 · 影响用户数」描述；无数据时返回空串。"""
    parts: List[str] = []
    if alert.event_count is not None:
        parts.append(f"累计 {alert.event_count} 次")
    if alert.user_count is not None:
        parts.append(f"影响 {alert.user_count} 人")
    return " · ".join(parts)


def _headline(alert: Alert, config: SentryConfig) -> str:
    """第一行：状态图标 + 前缀/动作（纯文本风格）。"""
    icon = "✅" if alert.is_resolved else "🚨"
    action = action_label(alert.action)
    if config.message_prefix:
        return f"{icon} {config.message_prefix} · {action}"
    return f"{icon} {action}"


def _detail_line(alert: Alert) -> str:
    """补充说明行：指标告警的描述，或与标题不同的正文摘要。"""
    description = (alert.description or "").strip()
    if not description or description == alert.title:
        return ""
    return _clip(description, 160)


def format_markdown(alert: Alert, config: SentryConfig) -> str:
    """渲染为 Markdown 风格文案。

    Args:
        alert: 归一化后的告警。
        config: 插件配置。

    Returns:
        以空行分隔层次的多行 Markdown 文本。
    """
    icon = "✅" if alert.is_resolved else "🚨"
    action = action_label(alert.action)
    lines: List[str] = []

    if config.message_prefix:
        lines.append(f"{icon} **{config.message_prefix} · {action}**")
    else:
        lines.append(f"{icon} **{action}**")

    title = _clip(alert.title, TITLE_LIMIT)
    if title:
        lines.append(f"**{title}**")
    lines.append("")  # 标题与字段之间留一个空行，客户端里层次更清楚

    meta = [f"`{_clip(alert.project, 40)}`"] if alert.project else []
    meta.append(level_label(alert.level))
    if config.include_environment and alert.environment:
        meta.append(f"`{_clip(alert.environment, 24)}`")
    if meta:
        lines.append(" · ".join(meta))

    if alert.location:
        location = _clip(alert.location, LOCATION_LIMIT).replace("`", "'")
        lines.append(f"`{location}`")
    detail = _detail_line(alert)
    if detail:
        lines.append(detail)
    counts = format_counts(alert)
    if counts:
        lines.append(counts)
    if config.include_tags:
        tags = _tag_items(alert)
        if tags:
            lines.append(" · ".join(f"`{tag}`" for tag in tags))
    if alert.url:
        lines.append(f"[查看详情]({alert.url})")

    text = "\n".join(lines).strip()
    if len(text) > config.max_message_chars:
        text = _clip(text, config.max_message_chars)
    return text


def format_plain(alert: Alert, config: SentryConfig) -> str:
    """渲染为纯文本风格文案。

    Args:
        alert: 归一化后的告警。
        config: 插件配置。

    Returns:
        不依赖任何 Markdown 渲染的多行文本。
    """
    lines: List[str] = [_headline(alert, config)]
    title = _clip(alert.title, TITLE_LIMIT)
    if title:
        lines.append(title)

    meta = []
    if alert.project:
        meta.append(f"项目 {_clip(alert.project, 40)}")
    meta.append(f"级别 {level_label(alert.level)}")
    if config.include_environment and alert.environment:
        meta.append(f"环境 {_clip(alert.environment, 24)}")
    if meta:
        lines.append(" · ".join(meta))

    if alert.location:
        lines.append(f"位置 {_clip(alert.location, LOCATION_LIMIT)}")
    detail = _detail_line(alert)
    if detail:
        lines.append(detail)
    counts = format_counts(alert)
    if counts:
        lines.append(counts)
    if config.include_tags:
        tags = _tag_items(alert)
        if tags:
            lines.append("标签 " + " · ".join(tags))
    if alert.url:
        lines.append(f"链接 {alert.url}")

    text = "\n".join(lines)
    if len(text) > config.max_message_chars:
        text = _clip(text, config.max_message_chars)
    return text


def format_alert(alert: Alert, config: SentryConfig) -> str:
    """按配置选择风格渲染一条告警。

    Args:
        alert: 归一化后的告警。
        config: 插件配置，用于风格、前缀、标签开关与长度上限。

    Returns:
        可直接发送的多行文本，长度不超过 ``config.max_message_chars``。
    """
    if config.format_style == STYLE_PLAIN:
        return format_plain(alert, config)
    return format_markdown(alert, config)


def format_test_message(config: SentryConfig, endpoint: Optional[str] = None) -> str:
    """构造一条自检消息，供 ``/sentry测试`` 使用。"""
    if config.format_style == STYLE_PLAIN:
        lines = ["✅ Sentry 告警插件自检", "这是一条测试消息，收到即表示群聊推送链路正常。"]
        if endpoint:
            lines.append(f"接收地址 {endpoint}")
        lines.append(f"级别阈值 {config.min_level} · 冷却 {config.cooldown_seconds}s")
        return "\n".join(lines)

    lines = ["✅ **Sentry 告警插件自检**", "这是一条测试消息，收到即表示群聊推送链路正常。"]
    if endpoint:
        lines.append(f"`{endpoint}`")
    lines.append(f"级别阈值 `{config.min_level}` · 冷却 `{config.cooldown_seconds}s`")
    return "\n".join(lines)
