"""告警文案构造。

QQ / 微信等平台的纯文本渲染没有颜色，因此用 emoji + 固定字段顺序表达级别与状态；
不做 Markdown 加粗，避免部分适配器把 ``**`` 原样发出去。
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
MAX_TAGS = 6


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


def format_tags(alert: Alert, limit: int = MAX_TAGS) -> str:
    """把标签拼成 ``k=v`` 串，优先展示排查最常用的键。

    Args:
        alert: 归一化后的告警。
        limit: 最多展示的标签数量。

    Returns:
        以逗号分隔的标签串；没有可用标签时返回空串。
    """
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
    items = [(key, value) for key, value in alert.tags.items() if key not in _RESERVED_TAGS]
    items.sort(key=lambda pair: (priority.index(pair[0]) if pair[0] in priority else len(priority), pair[0]))
    rendered = [f"{key}={_clip(value, 40)}" for key, value in items[:limit] if value]
    return ", ".join(rendered)


def format_counts(alert: Alert) -> str:
    """返回「发生次数 / 影响用户数」描述；无数据时返回空串。"""
    parts: List[str] = []
    if alert.event_count is not None:
        parts.append(f"累计 {alert.event_count} 次")
    if alert.user_count is not None:
        parts.append(f"影响 {alert.user_count} 人")
    return " · ".join(parts)


def format_alert(alert: Alert, config: SentryConfig) -> str:
    """把告警渲染为一条可直接发送的纯文本消息。

    Args:
        alert: 归一化后的告警。
        config: 插件配置，用于前缀、标签开关与长度上限。

    Returns:
        以换行分隔的多行文本，长度不超过 ``config.max_message_chars``。
    """
    head_icon = "✅" if alert.is_resolved else "🚨"
    title_line = _clip(alert.title, 160)

    lines: List[str] = []
    if config.message_prefix:
        # 图标放在最前面，由状态决定；前缀只作为标签。
        lines.append(f"{head_icon} {config.message_prefix} · {action_label(alert.action)}")
        if title_line:
            lines.append(f"标题：{title_line}")
    else:
        heading = f"{head_icon} {action_label(alert.action)}"
        if title_line:
            heading = f"{heading}｜{title_line}"
        lines.append(heading)

    if alert.project:
        lines.append(f"项目：{_clip(alert.project, 60)}")
    lines.append(f"级别：{level_label(alert.level)}")
    if alert.location:
        lines.append(f"位置：{_clip(alert.location, 120)}")
    counts = format_counts(alert)
    if counts:
        lines.append(f"统计：{counts}")
    if config.include_environment and alert.environment:
        lines.append(f"环境：{_clip(alert.environment, 40)}")
    if alert.description and alert.description != alert.title:
        description = _clip(alert.description, 200)
        if description:
            lines.append(f"详情：{description}")
    if config.include_tags:
        tags = format_tags(alert)
        if tags:
            lines.append(f"标签：{tags}")
    if alert.url:
        lines.append(f"链接：{alert.url}")

    text = "\n".join(lines)

    # 逐行裁剪后再统一兜底，避免从中间截断 URL 之外的行到不可读。
    if len(text) > config.max_message_chars:
        text = _clip(text, config.max_message_chars)
    return text


def format_test_message(config: SentryConfig, endpoint: Optional[str] = None) -> str:
    """构造一条自检消息，供 ``/sentry测试`` 使用。"""
    lines = ["✅ Sentry 告警插件自检", "这是一条测试消息，收到即表示群聊推送链路正常。"]
    if endpoint:
        lines.append(f"接收地址：{endpoint}")
    lines.append(f"触发级别阈值：{config.min_level}")
    lines.append(f"冷却窗口：{config.cooldown_seconds} 秒")
    return "\n".join(lines)
