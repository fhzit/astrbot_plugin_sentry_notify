"""告警处理主链路：解析 → 过滤 → 去重 → 路由 → 渲染 → 投递。

HTTP 层只做鉴权与读包，业务判断全部集中在这里，便于测试与指令复用。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping

from .config import SentryConfig
from .dedup import Cooldown
from .format import format_alert
from .payload import NEW_ACTIONS, Alert, PayloadError, parse_alert
from .push import SentryPush
from .routing import resolve_targets

# 处理结果状态；HTTP 层据此决定状态码与响应体。
STATUS_SENT = "sent"
STATUS_ACCEPTED = "accepted"
STATUS_IGNORED = "ignored"
STATUS_FAILED = "failed"


@dataclass
class Outcome:
    """一次告警的处理结果。"""

    status: str
    reason: str = ""
    alert: Alert | None = None
    targets: List[str] = field(default_factory=list)
    sent: int = 0
    failed: List[dict] = field(default_factory=list)
    text: str = ""

    def to_response(self) -> Dict[str, Any]:
        """返回给 Sentry 的响应体（不含消息正文，避免回显敏感内容）。"""
        payload: Dict[str, Any] = {"status": self.status}
        if self.reason:
            payload["reason"] = self.reason
        if self.alert is not None:
            payload["issue"] = self.alert.issue_id
            payload["project"] = self.alert.project
            payload["action"] = self.alert.action
        payload["targets"] = len(self.targets)
        payload["sent"] = self.sent
        if self.failed:
            payload["failed"] = [item.get("umo") for item in self.failed]
        return payload


class SentryNotifier:
    """把 Webhook 载荷投递到聊天会话。"""

    def __init__(
        self,
        config: SentryConfig,
        push: SentryPush,
        logger: Any,
        cooldown: Cooldown | None = None,
    ):
        self.config = config
        self.push = push
        self.logger = logger
        self.cooldown = cooldown or Cooldown(config.cooldown_seconds)

        # 运行统计，供 /sentry状态 展示；进程重启后归零。
        self.stats = {
            "received": 0,
            "sent": 0,
            "ignored": 0,
            "deduped": 0,
            "failed": 0,
            "last_error": "",
            "last_alert_at": 0.0,
        }

    async def handle_payload(self, payload: Mapping[str, Any]) -> Outcome:
        """同步处理一条 Webhook 载荷（供测试与自检使用）。

        Args:
            payload: 已解析的 JSON 对象。

        Returns:
            处理结果；无需投递时返回忽略原因。
        """
        outcome, text = self.evaluate(payload)
        if not text:
            return outcome
        return await self.deliver(outcome, text)

    def evaluate(self, payload: Mapping[str, Any]) -> tuple[Outcome, str]:
        """快速判定：解析 → 过滤 → 去重 → 路由 → 渲染。

        Sentry 要求 Webhook 在 1 秒内响应，超过会被判超时并重投，因此把耗时的
        平台投递放到后台任务，这里只做纯内存计算（微秒级）。

        Args:
            payload: 已解析的 JSON 对象。

        Returns:
            ``(结果, 待发送文本)``；文本为空表示本次不需要投递。
        """
        self.stats["received"] += 1

        try:
            alert = parse_alert(payload)
        except PayloadError as exc:
            return self._ignored(str(exc)), ""

        action = (alert.action or "").lower()
        if action in NEW_ACTIONS:
            pass
        elif alert.is_resolved:
            if not self.config.send_resolved:
                return self._ignored("已关闭「恢复通知」推送", alert), ""
        else:
            return self._ignored(f"未订阅的 action: {alert.action or '空'}", alert), ""

        if not self.config.level_passes(alert.level):
            return (
                self._ignored(
                    f"级别 {alert.level or '未知'} 低于阈值 {self.config.min_level}", alert
                ),
                "",
            )

        targets = resolve_targets(alert, self.config)
        if not targets:
            return (
                self._ignored("没有匹配的推送目标（请检查路由规则/默认群聊）", alert),
                "",
            )

        if not self.cooldown.allow(alert.dedup_key):
            self.stats["deduped"] += 1
            return (
                Outcome(
                    status=STATUS_IGNORED,
                    reason=f"冷却窗口内重复告警（{self.config.cooldown_seconds}s）",
                    alert=alert,
                    targets=targets,
                ),
                "",
            )

        text = format_alert(alert, self.config)
        return Outcome(status=STATUS_ACCEPTED, alert=alert, targets=targets, text=text), text

    async def deliver(self, outcome: Outcome, text: str) -> Outcome:
        """执行平台投递并回填统计。

        Args:
            outcome: :meth:`evaluate` 返回的结果，携带目标与告警信息。
            text: 已渲染的消息正文。

        Returns:
            更新后的结果（``sent`` / ``failed``）。
        """
        alert = outcome.alert
        targets = outcome.targets
        result = await self.push.push_text(targets, text)

        if result.failed:
            self.stats["failed"] += len(result.failed)
            self.stats["last_error"] = result.failed[0].get("reason", "")
            for item in result.failed:
                self.logger.warning(
                    f"[Sentry] 投递失败 {item.get('umo')}: {item.get('reason')}"
                )

        if result.sent:
            self.stats["sent"] += 1
            self.stats["last_alert_at"] = time.time()
            project = (alert.project if alert else "") or "-"
            title = alert.title if alert else "-"
            action = alert.action if alert else "-"
            self.logger.info(
                f"[Sentry] 已推送 {action} 告警到 {result.sent} 个会话：{project} / {title}"
            )
            return Outcome(
                status=STATUS_SENT,
                alert=alert,
                targets=targets,
                sent=result.sent,
                failed=result.failed,
                text=text,
            )

        # 全部目标失败：释放冷却记录，允许 Sentry 重试后再次入群。
        if alert is not None:
            self.cooldown.release(alert.dedup_key)
        return Outcome(
            status=STATUS_FAILED,
            reason="全部目标投递失败",
            alert=alert,
            targets=targets,
            sent=0,
            failed=result.failed,
            text=text,
        )

    def _ignored(self, reason: str, alert: Alert | None = None) -> Outcome:
        """记录一条被忽略的载荷并返回结果。"""
        self.stats["ignored"] += 1
        self.logger.info(f"[Sentry] 已忽略：{reason}")
        return Outcome(status=STATUS_IGNORED, reason=reason, alert=alert)

    async def send_test(self, umos: List[str], text: str) -> Outcome:
        """向指定会话发送一条自检消息（不影响运行统计中的告警计数）。"""
        result = await self.push.push_text(umos, text)
        return Outcome(
            status=STATUS_SENT if result.sent else STATUS_FAILED,
            reason="" if result.sent else "全部目标投递失败",
            targets=list(umos),
            sent=result.sent,
            failed=result.failed,
            text=text,
        )
