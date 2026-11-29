"""消息链构造与投递。

只做「把一段文本发给一批会话」，不关心告警从哪来：入站 HTTP 与指令自检
共用这一层，单目标失败不影响其余目标。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, List

from astrbot.api.event import MessageChain


@dataclass
class PushResult:
    """一次批量投递的结果。"""

    sent: int = 0
    failed: List[dict] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """是否至少成功投递到一个会话。"""
        return self.sent > 0


class SentryPush:
    """把文本投递到 AstrBot 会话。"""

    def __init__(self, context: Any, logger: Any):
        self.context = context
        self.logger = logger

    def build_chain(self, text: str) -> MessageChain:
        """构造纯文本消息链。

        Args:
            text: 已渲染好的多行文本。

        Returns:
            可直接交给 AstrBot 发送的消息链。
        """
        return MessageChain().message(text)

    async def push_text(self, umos: List[str], text: str) -> PushResult:
        """向多个会话推送同一条文本。

        Args:
            umos: 目标会话列表。
            text: 消息正文。

        Returns:
            成功计数与失败目标明细；单个目标失败不中断整批。
        """
        result = PushResult()
        chain = self.build_chain(text)

        for umo in umos:
            try:
                ok = await self.context.send_message(umo, chain)
                if ok:
                    result.sent += 1
                else:
                    result.failed.append(
                        {"umo": umo, "reason": "未找到匹配的平台适配器"}
                    )
            except Exception as exc:  # noqa: BLE001 - 单目标失败不得中断整批推送
                self.logger.warning(f"[Sentry] 推送到 {umo} 失败: {exc}")
                result.failed.append({"umo": umo, "reason": str(exc) or type(exc).__name__})

        return result
