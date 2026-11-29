"""推送目标路由：把一条告警解析为具体会话列表。

规则优先级（高到低）：

1. ``route_rules`` 中项目标识精确命中的规则（slug / 名称 / 数字 ID，忽略大小写）；
2. ``route_rules`` 中的 ``*`` 兜底规则；
3. ``group_umos`` 全局默认目标。

同一条告警只会推送到「第一个命中的层级」，不会叠加，避免一次告警在多个群里刷屏。
"""

from __future__ import annotations

from typing import List

from .config import SentryConfig
from .payload import Alert


def resolve_targets(alert: Alert, config: SentryConfig) -> List[str]:
    """返回该告警应推送的会话列表。

    Args:
        alert: 归一化后的告警。
        config: 插件配置。

    Returns:
        去重后的 UMO 列表；没有任何匹配时返回空列表。
    """
    keys = [key.strip().lower() for key in alert.project_keys if key and key.strip()]
    if alert.project and alert.project.lower() not in keys:
        keys.append(alert.project.lower())

    for key in keys:
        targets = config.route_rules.get(key)
        if targets:
            return _unique(targets)

    fallback = config.route_rules.get("*")
    if fallback:
        return _unique(fallback)

    return _unique(config.group_umos)


def _unique(values: List[str]) -> List[str]:
    """保序去重。"""
    result: List[str] = []
    for value in values:
        if value and value not in result:
            result.append(value)
    return result
