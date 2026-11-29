"""Sentry / GlitchTip Webhook 载荷解析。

上游有多套互不相同的载荷形状，这里统一收敛为 :class:`Alert`：

1. 内部集成（Internal Integration）的 issue webhook：
   ``{"action": "created", "data": {"issue": {...}}}``
2. 告警规则（Issue Alert）触发的事件 webhook：
   ``{"action": "triggered", "data": {"event": {...}}}``
3. 项目自带的旧版 Webhook 服务：
   ``{"project_name": ..., "message": ..., "level": ..., "event": {...}}``
4. 指标告警（Metric Alert）：
   ``{"action": "critical", "data": {"metric_alert": {...}, "description_text": ...}}``

GlitchTip 的 issue 推送与第 1 种形状兼容，因此同一套解析即可覆盖。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

# 允许触发的 action：created/triggered 是新告警，unresolved 是已解决问题重新出现，
# critical/warning 是指标告警；resolved 用于「已恢复」通知（由配置开关决定是否推送）。
NEW_ACTIONS = frozenset({"created", "triggered", "critical", "warning", "unresolved"})
RESOLVED_ACTIONS = frozenset({"resolved"})


class PayloadError(ValueError):
    """载荷无法识别时抛出，调用方据此返回 200 + ignored 而不让 Sentry 重试。"""


@dataclass
class Alert:
    """归一化后的告警。"""

    action: str = "created"
    kind: str = "issue"
    title: str = ""
    location: str = ""
    level: str = "error"
    url: str = ""
    project: str = ""
    project_keys: Tuple[str, ...] = ()
    issue_id: str = ""
    short_id: str = ""
    event_count: Optional[int] = None
    user_count: Optional[int] = None
    environment: str = ""
    tags: Dict[str, str] = field(default_factory=dict)
    description: str = ""
    platform: str = ""

    @property
    def dedup_key(self) -> str:
        """冷却去重用的键：优先 issue，其次事件，最后退化为标题指纹。"""
        if self.issue_id:
            return f"issue:{self.issue_id}"
        event_id = self.tags.get("event_id", "")
        if event_id:
            return f"event:{event_id}"
        return f"title:{self.project}:{self.title}"

    @property
    def is_resolved(self) -> bool:
        """是否属于「已恢复」类通知。"""
        return self.action in RESOLVED_ACTIONS


def _text(value: Any) -> str:
    """安全取字符串：None 与非字符串一律转为空串。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    return str(value).strip()


def _int_or_none(value: Any) -> Optional[int]:
    try:
        if value is None or value == "":
            return None
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _normalize_tags(value: Any) -> Dict[str, str]:
    """把多种标签形状归一为字典。

    Sentry 会给出 ``[["key", "value"]]``、``{"key": "value"}`` 或
    ``[{"key": ..., "value": ...}]`` 三种形状。

    Args:
        value: 原始标签字段。

    Returns:
        键值均为字符串的标签字典，忽略空项。
    """
    result: Dict[str, str] = {}
    if isinstance(value, Mapping):
        items: Iterable[Any] = value.items()
        for key, val in items:
            key_text, val_text = _text(key), _text(val)
            if key_text:
                result[key_text] = val_text
        return result

    if isinstance(value, (list, tuple)):
        for item in value:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                key_text, val_text = _text(item[0]), _text(item[1])
                if key_text:
                    result[key_text] = val_text
            elif isinstance(item, Mapping):
                key_text = _text(item.get("key"))
                val_text = _text(item.get("value"))
                if key_text:
                    result[key_text] = val_text
    return result


def _project_identifiers(project: Mapping[str, Any]) -> Tuple[str, ...]:
    """收集可用于路由匹配的项目标识（slug / 名称 / 数字 ID）。"""
    keys: List[str] = []
    for candidate in (
        project.get("slug"),
        project.get("name"),
        project.get("id"),
        project.get("platform"),
    ):
        text = _text(candidate)
        if text and text not in keys:
            keys.append(text)
    return tuple(keys)


def _location_from_metadata(metadata: Mapping[str, Any]) -> Tuple[str, str]:
    """从 issue metadata 中提取位置描述与平台信息。"""
    filename = _text(metadata.get("filename"))
    function = _text(metadata.get("function"))
    value = _text(metadata.get("value"))
    location = ""
    if filename and function:
        location = f"{filename} in {function}"
    elif filename:
        location = filename
    elif function:
        location = function
    elif value:
        location = value
    return location, _text(metadata.get("type"))


def parse_alert(payload: Mapping[str, Any]) -> Alert:
    """把 Webhook 载荷解析为告警对象。

    Args:
        payload: 已解析的 JSON 对象。

    Returns:
        归一化后的告警。

    Raises:
        PayloadError: 载荷不属于已知的 Sentry / GlitchTip 推送形状。
    """
    if not isinstance(payload, Mapping):
        raise PayloadError("请求体必须是 JSON 对象")

    data = payload.get("data") if isinstance(payload.get("data"), Mapping) else {}
    action = _text(payload.get("action")).lower()

    issue = data.get("issue") if isinstance(data.get("issue"), Mapping) else None
    if issue is not None:
        alert = _parse_issue(action, issue, data, payload)
        return alert

    event = data.get("event") if isinstance(data.get("event"), Mapping) else None
    if event is not None:
        return _parse_event_alert(action, event, data, payload)

    metric = data.get("metric_alert") if isinstance(data.get("metric_alert"), Mapping) else None
    if metric is not None:
        return _parse_metric_alert(action, metric, data, payload)

    if "event" in payload and isinstance(payload.get("event"), Mapping):
        return _parse_legacy(payload)

    if payload.get("project_name") or payload.get("message"):
        return _parse_legacy(payload)

    raise PayloadError("无法识别的 Sentry 推送载荷：缺少 issue / event / metric_alert 字段")


def _parse_issue(
    action: str,
    issue: Mapping[str, Any],
    data: Mapping[str, Any],
    payload: Mapping[str, Any],
) -> Alert:
    """解析内部集成的 issue webhook。"""
    project = issue.get("project") if isinstance(issue.get("project"), Mapping) else {}
    metadata = issue.get("metadata") if isinstance(issue.get("metadata"), Mapping) else {}
    location, platform = _location_from_metadata(metadata)

    tags = _normalize_tags(issue.get("tags"))
    environment = _text(issue.get("environment")) or tags.get("environment", "")

    title = (
        _text(issue.get("title"))
        or _text(metadata.get("value"))
        or _text(issue.get("shortId"))
        or "Sentry 问题"
    )
    url = (
        _text(issue.get("permalink"))
        or _text(issue.get("web_url"))
        or _text(issue.get("url"))
    )

    return Alert(
        action=action or "created",
        kind="issue",
        title=title,
        location=location or _text(issue.get("culprit")),
        level=_text(issue.get("level")) or "error",
        url=url,
        project=_text(project.get("slug")) or _text(project.get("name")),
        project_keys=_project_identifiers(project),
        issue_id=_text(issue.get("id")),
        short_id=_text(issue.get("shortId")),
        event_count=_int_or_none(issue.get("count")),
        user_count=_int_or_none(issue.get("userCount")),
        environment=environment,
        tags=tags,
        description=_text(metadata.get("value")),
        platform=platform or _text(project.get("platform")),
    )


def _parse_event_alert(
    action: str,
    event: Mapping[str, Any],
    data: Mapping[str, Any],
    payload: Mapping[str, Any],
) -> Alert:
    """解析告警规则触发的事件 webhook。"""
    tags = _normalize_tags(event.get("tags"))
    project = event.get("project") if isinstance(event.get("project"), Mapping) else {}
    project_keys = list(_project_identifiers(project))
    for extra in (_text(event.get("project_name")), _text(payload.get("project_name"))):
        if extra and extra not in project_keys:
            project_keys.append(extra)

    issue_id = ""
    if isinstance(payload.get("issue"), Mapping):
        issue_id = _text(payload["issue"].get("id"))
    issue_id = issue_id or _text(event.get("issue_id"))

    title = _text(event.get("title")) or _text(event.get("message")) or "Sentry 告警"
    level = _text(event.get("level")) or tags.get("level", "") or "error"

    event_id = _text(event.get("event_id"))
    if event_id:
        tags.setdefault("event_id", event_id)

    return Alert(
        action=action or "triggered",
        kind="event",
        title=title,
        location=_text(event.get("culprit")) or _text(event.get("transaction")),
        level=level,
        url=_text(event.get("web_url")) or _text(event.get("url")) or _text(data.get("url")),
        project=_text(project.get("slug")) or _text(event.get("project_name")) or _text(payload.get("project_name")),
        project_keys=tuple(project_keys),
        issue_id=issue_id,
        event_count=None,
        user_count=None,
        environment=_text(event.get("environment")) or tags.get("environment", ""),
        tags=tags,
        description=_text(event.get("message")),
        platform=_text(project.get("platform")),
    )


def _parse_metric_alert(
    action: str,
    metric: Mapping[str, Any],
    data: Mapping[str, Any],
    payload: Mapping[str, Any],
) -> Alert:
    """解析指标告警 webhook。"""
    title = (
        _text(data.get("description_title"))
        or _text(metric.get("title"))
        or _text(metric.get("name"))
        or "Sentry 指标告警"
    )
    description = _text(data.get("description_text")) or _text(metric.get("message"))
    project = metric.get("project") if isinstance(metric.get("project"), Mapping) else {}

    return Alert(
        action=action or "critical",
        kind="metric_alert",
        title=title,
        location=_text(metric.get("aggregate")) or _text(metric.get("query")),
        level="error" if action == "critical" else "warning",
        url=_text(data.get("web_url")) or _text(metric.get("web_url")) or _text(payload.get("web_url")),
        project=_text(project.get("slug")) or _text(project.get("name")),
        project_keys=_project_identifiers(project),
        issue_id=_text(metric.get("id")),
        description=description,
        environment=_text(metric.get("environment")),
    )


def _parse_legacy(payload: Mapping[str, Any]) -> Alert:
    """解析旧版项目 Webhook 服务的载荷。"""
    event = payload.get("event") if isinstance(payload.get("event"), Mapping) else {}
    tags = _normalize_tags(event.get("tags"))
    level = _text(payload.get("level")) or _text(event.get("level")) or tags.get("level", "") or "error"

    event_id = _text(event.get("event_id"))
    if event_id:
        tags.setdefault("event_id", event_id)

    project_name = _text(payload.get("project_name")) or _text(payload.get("project"))
    title = (
        _text(event.get("title"))
        or _text(payload.get("message"))
        or _text(payload.get("culprit"))
        or "Sentry 告警"
    )

    return Alert(
        action=_text(payload.get("action")).lower() or "created",
        kind="legacy",
        title=title,
        location=_text(payload.get("culprit")),
        level=level,
        url=_text(payload.get("url")) or _text(event.get("web_url")),
        project=project_name,
        project_keys=(project_name,) if project_name else (),
        issue_id=_text(payload.get("id")),
        event_count=None,
        user_count=None,
        environment=tags.get("environment", ""),
        tags=tags,
        description=_text(payload.get("message")),
    )
