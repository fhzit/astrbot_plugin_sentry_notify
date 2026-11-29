"""插件配置读取与 UMO / 路由规则解析。

AstrBot 的插件配置来自 WebUI 生成的 ``_conf_schema.json``；WebUI 对 ``text``
类型字段一律以字符串保存，多行内容里也常出现中文逗号、多余空格。这里统一
做归一化，保证畸形取值不会进入推送链路，同时把「被丢弃的取值」暴露给调用方，
避免管理员以为配置已生效却收不到消息。
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Tuple

DEFAULT_PORT = 6197
DEFAULT_COOLDOWN_SECONDS = 300
DEFAULT_MAX_MESSAGE_CHARS = 1200
DEFAULT_MIN_LEVEL = "warning"
DEFAULT_PREFIX = "Sentry 告警"

# 与 astrbot.core.platform.message_type.MessageType 保持一致。
UMO_MESSAGE_TYPES = frozenset({"FriendMessage", "GroupMessage", "OtherMessage"})
MAX_UMO_LENGTH = 512

# 告警级别由低到高；用于 min_level 过滤。
LEVEL_ORDER = {
    "debug": 10,
    "info": 20,
    "warning": 30,
    "error": 40,
    "fatal": 50,
}


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "1", "yes", "on"}:
            return True
        if normalized in {"false", "0", "no", "off"}:
            return False
    return default


def _as_int(value: Any, default: int, minimum: Optional[int] = None) -> int:
    try:
        if value is None or value == "":
            return default
        result = int(value)
    except (TypeError, ValueError):
        return default
    if minimum is not None and result < minimum:
        return minimum
    return result


def _as_list(value: Any) -> List[str]:
    """把 WebUI 的 text 字段解析为去空、去重列表。

    Args:
        value: 配置原始取值，可能是字符串、列表或 None。

    Returns:
        去重后的非空字符串列表，保持出现顺序。
    """
    if isinstance(value, (list, tuple)):
        items = [str(item) for item in value]
    elif isinstance(value, str):
        items = value.replace("，", ",").replace("\n", ",").split(",")
    else:
        return []

    result: List[str] = []
    for item in items:
        stripped = item.strip()
        if stripped and stripped not in result:
            result.append(stripped)
    return result


def parse_umo(value: Any) -> Optional[Tuple[str, str, str]]:
    """把字符串解析为 ``(平台标识, 消息类型, 会话 ID)``。

    AstrBot 的 unified_msg_origin 形如 ``platform_id:MessageType:session_id``，
    其中 platform_id 是平台适配器实例 ID（不一定等于适配器名）。

    Args:
        value: 待解析的取值，通常来自配置或请求体。

    Returns:
        形状合法时返回三元组，否则返回 None。
    """
    if not isinstance(value, str):
        return None
    candidate = value.strip()
    if (
        not candidate
        or len(candidate) > MAX_UMO_LENGTH
        or any(ch.isspace() for ch in candidate)
    ):
        return None
    parts = candidate.split(":", 2)
    if len(parts) != 3 or not all(parts):
        return None
    platform_id, message_type, session_id = parts
    if message_type not in UMO_MESSAGE_TYPES:
        return None
    return platform_id, message_type, session_id


def umo_message_type(value: Any) -> str:
    """返回会话类型；形状非法时返回空字符串。"""
    parsed = parse_umo(value)
    return parsed[1] if parsed else ""


def dropped_umo_values(value: Any) -> List[str]:
    """返回配置中形状非法、因而会被丢弃的会话取值。

    Args:
        value: 配置中的原始取值（多行文本或多行列表）。

    Returns:
        非法取值列表，供启动日志提示管理员。
    """
    return [item for item in _as_list(value) if parse_umo(item) is None]


def parse_route_rules(value: Any) -> Tuple[Dict[str, List[str]], List[str]]:
    """解析「项目 → 会话」路由规则。

    每行一条规则，项目标识与目标会话之间用 ``=`` 或 ``->`` 分隔，目标会话之间
    用逗号或空白分隔。项目标识支持 Sentry 的项目 slug / 名称 / 数字 ID，
    ``*`` 表示兜底规则。``#`` 开头的行为注释。

    示例::

        voicehub-web=aiocqhttp:GroupMessage:123456789
        api -> aiocqhttp:GroupMessage:123456789, aiocqhttp:GroupMessage:987654321
        *=aiocqhttp:GroupMessage:123456789

    Args:
        value: 配置中的原始取值（多行文本）。

    Returns:
        ``(规则字典, 被丢弃的行列表)``；键统一小写。
    """
    if isinstance(value, (list, tuple)):
        text = "\n".join(str(item) for item in value)
    elif isinstance(value, str):
        text = value
    else:
        return {}, []

    text = text.replace("，", ",")

    rules: Dict[str, List[str]] = {}
    dropped: List[str] = []

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue

        if "->" in line:
            key, rest = line.split("->", 1)
        elif "=" in line:
            key, rest = line.split("=", 1)
        elif re.search(r"\s", line):
            key, rest = line.split(None, 1)
        else:
            dropped.append(raw_line.strip())
            continue

        key = key.strip().strip("\"'")
        if not key:
            dropped.append(raw_line.strip())
            continue

        umos = [item for item in re.split(r"[,\s]+", rest.strip()) if item]
        valid = [umo for umo in umos if parse_umo(umo)]
        if len(valid) != len(umos) or not valid:
            dropped.append(raw_line.strip())
        if not valid:
            continue

        bucket = rules.setdefault(key.lower(), [])
        for umo in valid:
            if umo not in bucket:
                bucket.append(umo)

    return rules, dropped


def _prefix_value(value: Any) -> str:
    """解析消息前缀；显式留空表示不要前缀，未配置时才用默认值。"""
    if value is None:
        return DEFAULT_PREFIX
    return str(value).strip()


def _format_style(value: Any) -> str:
    """解析消息风格，只接受 markdown / plain，非法值回落到 markdown。"""
    style = str(value or "").strip().lower()
    return style if style in {"markdown", "plain"} else "markdown"


def _as_networks(values: List[str]) -> List[Any]:
    """把 IP / CIDR 字符串解析为网段对象，非法项忽略。"""
    networks: List[Any] = []
    for item in values:
        candidate = item.strip()
        if not candidate:
            continue
        try:
            if "/" in candidate:
                networks.append(ipaddress.ip_network(candidate, strict=False))
            else:
                networks.append(ipaddress.ip_network(candidate + "/32" if ":" not in candidate else candidate + "/128", strict=False))
        except ValueError:
            continue
    return networks


@dataclass
class SentryConfig:
    """插件运行期配置。"""

    webhook_token: str = ""
    listen_host: str = "0.0.0.0"
    listen_port: int = DEFAULT_PORT
    public_base_url: str = ""
    allowed_ips: List[str] = field(default_factory=list)
    group_umos: List[str] = field(default_factory=list)
    route_rules: Dict[str, List[str]] = field(default_factory=dict)
    dropped_targets: List[str] = field(default_factory=list)
    dropped_rules: List[str] = field(default_factory=list)
    client_secret: str = ""
    min_level: str = DEFAULT_MIN_LEVEL
    include_tags: bool = True
    include_environment: bool = True
    message_prefix: str = DEFAULT_PREFIX
    format_style: str = "markdown"
    cooldown_seconds: int = DEFAULT_COOLDOWN_SECONDS
    max_message_chars: int = DEFAULT_MAX_MESSAGE_CHARS
    send_resolved: bool = True
    _networks: List[Any] = field(default_factory=list, repr=False)

    @classmethod
    def from_mapping(cls, raw: Any) -> "SentryConfig":
        """从 AstrBot 注入的配置字典构造配置对象。

        Args:
            raw: AstrBot 传入的插件配置（AstrBotConfig 或普通字典），可能为 None。

        Returns:
            归一化后的配置对象；非法取值回落到默认值。
        """
        mapping: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}

        token = str(mapping.get("webhook_token") or "").strip()
        client_secret = str(mapping.get("client_secret") or "").strip()
        min_level = str(mapping.get("min_level") or DEFAULT_MIN_LEVEL).strip().lower()
        if min_level not in LEVEL_ORDER:
            min_level = DEFAULT_MIN_LEVEL

        rules, dropped_rules = parse_route_rules(mapping.get("route_rules"))
        raw_groups = mapping.get("group_umos")
        group_umos = [umo for umo in _as_list(raw_groups) if parse_umo(umo)]

        raw_allowed = _as_list(mapping.get("allowed_ips"))
        allowed_ips = [
            item for item in raw_allowed if _as_networks([item])
        ]

        return cls(
            webhook_token=token,
            listen_host=str(mapping.get("listen_host") or "0.0.0.0").strip() or "0.0.0.0",
            listen_port=_as_int(mapping.get("listen_port"), DEFAULT_PORT, minimum=0),
            public_base_url=str(mapping.get("public_base_url") or "").strip().rstrip("/"),
            allowed_ips=allowed_ips,
            group_umos=group_umos,
            route_rules=rules,
            dropped_targets=dropped_umo_values(raw_groups),
            dropped_rules=dropped_rules,
            client_secret=client_secret,
            min_level=min_level,
            include_tags=_as_bool(mapping.get("include_tags"), True),
            include_environment=_as_bool(mapping.get("include_environment"), True),
            message_prefix=_prefix_value(mapping.get("message_prefix")),
            format_style=_format_style(mapping.get("format_style")),
            cooldown_seconds=_as_int(
                mapping.get("cooldown_seconds"), DEFAULT_COOLDOWN_SECONDS, minimum=0
            ),
            max_message_chars=_as_int(
                mapping.get("max_message_chars"),
                DEFAULT_MAX_MESSAGE_CHARS,
                minimum=200,
            ),
            send_resolved=_as_bool(mapping.get("send_resolved"), True),
            _networks=_as_networks(allowed_ips),
        )

    # ------------------------------------------------------------------
    # 派生属性
    # ------------------------------------------------------------------

    @property
    def http_server_enabled(self) -> bool:
        """是否具备启动入站 HTTP 服务的条件。

        没有令牌就对外暴露接口，等于任何人可以往群里推送伪造告警，
        因此令牌为空时直接拒绝启动并记录错误。
        """
        return bool(self.webhook_token)

    @property
    def hook_path(self) -> str:
        """Sentry Webhook 的提交路径。"""
        return "/sentry/hook"

    @property
    def health_path(self) -> str:
        """健康检查路径。"""
        return "/sentry/health"

    @property
    def display_endpoint(self) -> str:
        """给管理员看的对外访问地址。"""
        if self.public_base_url:
            return f"{self.public_base_url}{self.hook_path}"
        host = "127.0.0.1" if self.listen_host in {"0.0.0.0", "::"} else self.listen_host
        return f"http://{host}:{self.listen_port}{self.hook_path}"

    @property
    def has_targets(self) -> bool:
        """是否配置了至少一个推送目标。"""
        return bool(self.group_umos or any(self.route_rules.values()))

    def ip_allowed(self, remote: str) -> bool:
        """判断来源 IP 是否在白名单内。

        Args:
            remote: aiohttp 提供的 ``request.remote``，可能为空。

        Returns:
            未配置白名单时恒为 True；否则仅在网段内时为 True。
        """
        if not self._networks:
            return True
        if not remote:
            return False
        try:
            address = ipaddress.ip_address(remote)
        except ValueError:
            return False
        return any(address in network for network in self._networks)

    def level_passes(self, level: str) -> bool:
        """判断级别是否达到推送阈值。

        Args:
            level: Sentry 事件级别，未知级别按 warning 处理。

        Returns:
            达到 ``min_level`` 时为 True。
        """
        current = LEVEL_ORDER.get((level or "").strip().lower(), LEVEL_ORDER["warning"])
        return current >= LEVEL_ORDER.get(self.min_level, LEVEL_ORDER[DEFAULT_MIN_LEVEL])
