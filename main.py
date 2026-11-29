"""Sentry / GlitchTip 告警推送插件。

插件定位是「入站网关」：接收 Sentry Webhook，把告警按项目路由到指定群聊或私聊，
不做告警存储、不做重试队列。所有上游信息都来自一次 HTTP 请求，进程内只保留
冷却记录与运行统计。
"""

from __future__ import annotations

from typing import List, Optional

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, register

from .lib.config import SentryConfig
from .lib.dedup import Cooldown
from .lib.format import format_test_message
from .lib.push import SentryPush
from .lib.server import SentryHttpServer
from .lib.service import SentryNotifier

PLUGIN_NAME = "astrbot_plugin_sentry_notify"


def _admin_only(event: AstrMessageEvent) -> bool:
    """判断发起者是否可执行管理类指令。

    Args:
        event: 消息事件。

    Returns:
        私聊恒为 True（只有本人能看到回执）；群聊要求 AstrBot 管理员身份。
    """
    if not event.get_group_id():
        return True
    try:
        return bool(event.is_admin())
    except Exception:  # noqa: BLE001 - 适配器实现差异不应导致指令异常
        return False


@register(
    PLUGIN_NAME,
    "fhzit",
    "接收 Sentry / GlitchTip Webhook 告警并推送到指定群聊",
    "1.0.0",
)
class SentryNotifyPlugin(Star):
    """Sentry 告警推送插件。"""

    def __init__(self, context: Context, config=None):
        super().__init__(context)
        self.raw_config = config
        self.plugin_config = SentryConfig.from_mapping(config)
        self.push = SentryPush(self.context, logger)
        self.notifier = SentryNotifier(
            self.plugin_config,
            self.push,
            logger,
            cooldown=Cooldown(self.plugin_config.cooldown_seconds),
        )
        self.http_server: Optional[SentryHttpServer] = None

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------

    async def initialize(self):
        """启动入站 Webhook 服务。

        未配置令牌时拒绝启动：无鉴权的推送接口等于允许任何人伪造告警刷群。
        """
        config = self.plugin_config
        if not config.http_server_enabled:
            logger.error(
                "[Sentry] 未配置推送令牌（webhook_token），已跳过启动 Webhook 接口。"
                "请在插件配置中填写令牌，并把它拼进 Sentry 的 Webhook 地址。"
            )
            return

        if config.dropped_targets:
            logger.warning(
                f"[Sentry] 以下默认群聊会话形状非法，已忽略：{config.dropped_targets}。"
                "正确格式示例：aiocqhttp:GroupMessage:123456789（可在群内发送 /sentry目标 取值）。"
            )
        if config.dropped_rules:
            logger.warning(
                f"[Sentry] 以下路由规则无法解析，已忽略：{config.dropped_rules}。"
                "格式示例：voicehub-web=aiocqhttp:GroupMessage:123456789"
            )
        if not config.has_targets:
            logger.warning(
                "[Sentry] 尚未配置任何推送目标（group_umos / route_rules），"
                "收到的告警会被忽略。"
            )

        self.http_server = SentryHttpServer(config, self.notifier, logger)
        try:
            await self.http_server.start()
        except Exception as exc:  # noqa: BLE001 - 端口占用等失败不得影响 AstrBot 主流程
            logger.error(f"[Sentry] Webhook 接口启动失败: {exc}")
            self.http_server = None

    async def terminate(self):
        """插件卸载/停用时关闭监听。"""
        if self.http_server:
            await self.http_server.stop()
            self.http_server = None

    # ------------------------------------------------------------------
    # 指令
    # ------------------------------------------------------------------

    @filter.command("sentry状态", alias={"sentry_status"})
    async def sentry_status(self, event: AstrMessageEvent):
        """查看 Webhook 接口与推送统计：/sentry状态"""
        if not _admin_only(event):
            yield event.plain_result("该指令仅限管理员在群内使用，或私聊机器人执行。")
            return

        config = self.plugin_config
        stats = self.notifier.stats
        endpoint = config.display_endpoint if config.http_server_enabled else "未启动（缺少令牌）"
        lines = [
            "Sentry 告警推送状态",
            f"接口：{endpoint}",
            f"监听：{config.listen_host}:{config.listen_port}"
            + ("（运行中）" if self.http_server and self.http_server.running else "（未运行）"),
            f"默认群聊：{len(config.group_umos)} 个；路由规则：{len(config.route_rules)} 条",
            f"级别阈值：{config.min_level}；冷却：{config.cooldown_seconds}s；"
            f"恢复通知：{'开' if config.send_resolved else '关'}",
            f"签名校验：{'开' if config.client_secret else '关'}",
            f"统计：收到 {stats['received']} · 推送 {stats['sent']} · 忽略 {stats['ignored']}"
            f" · 去重 {stats['deduped']} · 目标失败 {stats['failed']}",
        ]
        if stats["last_error"]:
            lines.append(f"最近失败原因：{stats['last_error']}")
        yield event.plain_result("\n".join(lines))

    @filter.command("sentry测试", alias={"sentry_test"})
    async def sentry_test(self, event: AstrMessageEvent):
        """向当前会话发送一条测试告警：/sentry测试"""
        if not _admin_only(event):
            yield event.plain_result("该指令仅限管理员在群内使用，或私聊机器人执行。")
            return

        endpoint = self.plugin_config.display_endpoint if self.plugin_config.http_server_enabled else ""
        text = format_test_message(self.plugin_config, endpoint)
        outcome = await self.notifier.send_test([event.unified_msg_origin], text)
        if outcome.sent:
            yield event.plain_result("测试告警已发送到当前会话，检查上面的消息即可。")
        else:
            reason = outcome.failed[0].get("reason") if outcome.failed else "未知原因"
            yield event.plain_result(f"测试告警发送失败：{reason}")

    @filter.command("sentry目标", alias={"sentry_target"})
    async def sentry_target(self, event: AstrMessageEvent):
        """返回当前会话的 UMO，便于填写配置：/sentry目标"""
        if not _admin_only(event):
            yield event.plain_result("该指令仅限管理员在群内使用，或私聊机器人执行。")
            return

        umo = event.unified_msg_origin
        lines = [
            "当前会话标识（复制到 group_umos 或 route_rules 中）：",
            umo,
        ]
        if event.get_group_id():
            lines.append("提示：群聊需要把机器人拉进群后再执行一次，确认会话 ID 正确。")
        yield event.plain_result("\n".join(lines))
