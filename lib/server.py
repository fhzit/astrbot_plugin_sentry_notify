"""入站 HTTP 服务：接收 Sentry / GlitchTip 的 Webhook 推送。

用插件自带的 aiohttp 监听，而不是注册到 AstrBot 面板的 Web API：面板的
``/api/plug/*`` 路由强制要求带面板登录 JWT，而 Sentry 的 Webhook 无法附加
自定义请求头，只能把令牌放在 URL 上。

鉴权顺序为「来源 IP 白名单 → 推送令牌 → 签名」，任一环节失败立即拒绝，
避免把伪造告警送进群里。
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
from typing import Any, Optional

from aiohttp import web

from .config import SentryConfig
from .service import STATUS_FAILED, SentryNotifier

MAX_BODY_BYTES = 128 * 1024
MAX_TOKEN_LENGTH = 256

SIGNATURE_HEADER = "Sentry-Hook-Signature"
TOKEN_HEADER = "X-Sentry-Token"


def verify_signature(secret: str, body: bytes, signature: Optional[str]) -> bool:
    """校验 Sentry 的 HMAC-SHA256 签名。

    Sentry 内部集成会用 Client Secret 对原始请求体做 HMAC-SHA256，并把十六进制
    结果放在 ``Sentry-Hook-Signature``。未配置 secret 时不做校验（仍要求令牌）。

    Args:
        secret: 集成配置里的 Client Secret。
        body: 原始请求体字节。
        signature: 请求头中的签名值。

    Returns:
        校验通过为 True。
    """
    if not secret:
        return True
    provided = (signature or "").strip().lower()
    if not provided:
        return False
    expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, provided)


class SentryHttpServer:
    """基于 aiohttp 的轻量入站接口。"""

    def __init__(self, config: SentryConfig, notifier: SentryNotifier, logger: Any):
        self.config = config
        self.notifier = notifier
        self.logger = logger
        self._runner: Any = None
        self._site: Any = None
        self._tasks: set = set()

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """启动监听；端口占用等异常向上抛出，由插件记录并跳过。"""
        app = web.Application(client_max_size=MAX_BODY_BYTES)
        app.router.add_post(self.config.hook_path, self.handle_hook)
        app.router.add_post(f"{self.config.hook_path}/{{token}}", self.handle_hook)
        app.router.add_get(self.config.health_path, self.handle_health)

        runner = web.AppRunner(app)
        try:
            await runner.setup()
            site = web.TCPSite(runner, self.config.listen_host, self.config.listen_port)
            await site.start()
        except BaseException:
            await runner.cleanup()
            raise
        self._runner = runner
        self._site = site
        self.logger.info(f"[Sentry] Webhook 接口已启动：{self.config.display_endpoint}")

    async def stop(self) -> None:
        """停止监听并释放端口。"""
        if self._runner:
            await self.drain(timeout=5.0)
            await self._runner.cleanup()
            self._runner = None
            self._site = None
            self.logger.info("[Sentry] Webhook 接口已停止。")

    @property
    def running(self) -> bool:
        """监听是否处于活动状态。"""
        return self._site is not None

    @property
    def port(self) -> int:
        """实际监听端口；测试里传入 0 时可取到系统分配的端口。"""
        if self._site is None or self._site._server is None:
            return self.config.listen_port
        sockets = getattr(self._site._server, "sockets", None) or []
        if not sockets:
            return self.config.listen_port
        return int(sockets[0].getsockname()[1])

    # ------------------------------------------------------------------
    # 鉴权
    # ------------------------------------------------------------------

    def _guard(self, request: web.Request, path_token: str = "") -> Optional[web.Response]:
        """来源 IP / 令牌校验，返回拒绝响应或 None。"""
        if not self.config.ip_allowed(request.remote or ""):
            self.logger.warning(f"[Sentry] 拒绝来源 IP：{request.remote}")
            return web.json_response(
                {"status": "forbidden", "reason": "来源 IP 不在白名单"}, status=403
            )

        supplied = (
            path_token
            or request.query.get("token", "")
            or request.headers.get(TOKEN_HEADER, "")
        ).strip()
        if len(supplied) > MAX_TOKEN_LENGTH:
            supplied = ""
        if not supplied or not hmac.compare_digest(supplied, self.config.webhook_token):
            return web.json_response({"status": "unauthorized"}, status=401)
        return None

    # ------------------------------------------------------------------
    # 路由
    # ------------------------------------------------------------------

    async def handle_health(self, request: web.Request) -> web.Response:
        """健康检查：确认监听、目标与统计状态。"""
        denied = self._guard(request)
        if denied:
            return denied

        stats = self.notifier.stats
        return web.json_response(
            {
                "status": "ok",
                "service": "astrbot_plugin_sentry_notify",
                "targets": len(self.notifier.config.group_umos),
                "route_rules": len(self.notifier.config.route_rules),
                "min_level": self.notifier.config.min_level,
                "signature_required": bool(self.config.client_secret),
                "stats": {
                    "received": stats["received"],
                    "sent": stats["sent"],
                    "ignored": stats["ignored"],
                    "deduped": stats["deduped"],
                    "failed": stats["failed"],
                },
            }
        )

    async def handle_hook(self, request: web.Request) -> web.Response:
        """接收一条 Webhook 推送。

        返回 ``202`` 表示已处理（含「已忽略」），避免 Sentry 因为业务层过滤
        而反复重投；只有签名错误、令牌错误、请求体非法才返回 4xx。
        """
        denied = self._guard(request, request.match_info.get("token", ""))
        if denied:
            return denied

        raw = await request.read()
        if not verify_signature(
            self.config.client_secret, raw, request.headers.get(SIGNATURE_HEADER)
        ):
            self.logger.warning("[Sentry] 签名校验失败，已拒绝该请求。")
            return web.json_response(
                {"status": "forbidden", "reason": "签名校验失败"}, status=403
            )

        try:
            payload = await request.json()
        except Exception:  # noqa: BLE001 - 非法请求体统一按 400 处理
            return web.json_response(
                {"status": "error", "reason": "请求体必须是合法 JSON"}, status=400
            )
        if not isinstance(payload, dict):
            return web.json_response(
                {"status": "error", "reason": "请求体必须是 JSON 对象"}, status=400
            )

        # Sentry 要求 1 秒内响应；判定在内存里完成，平台投递放后台任务，
        # 避免 QQ 侧网络延迟把 Sentry 的请求拖成超时并触发重投。
        outcome, text = self.notifier.evaluate(payload)
        if text:
            task = asyncio.create_task(self.notifier.deliver(outcome, text))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        return web.json_response(outcome.to_response(), status=202)

    async def drain(self, timeout: float = 10.0) -> None:
        """等待后台投递任务结束（停止服务与测试使用）。"""
        if not self._tasks:
            return
        await asyncio.wait(list(self._tasks), timeout=timeout)
