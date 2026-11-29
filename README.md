# Sentry 告警推送（astrbot_plugin_sentry_notify）

把 Sentry / GlitchTip 的 Webhook 告警转发到 AstrBot 的指定群聊或私聊。

插件在 AstrBot 进程内起一个轻量 HTTP 接口，接收 Sentry 推送的告警，按项目把消息
路由到配置好的会话，并用纯文本（无 Markdown）渲染，QQ、微信等平台都能正常显示。

## 功能

- 支持 Sentry 的四种推送形状：内部集成 issue webhook、告警规则事件 webhook、项目旧版 Webhook、指标告警 webhook；GlitchTip 的 issue 推送同样可用。
- 收到请求后立即返回 `202`（满足 Sentry 1 秒响应要求），平台投递放到后台任务，避免 QQ 侧延迟导致 Sentry 判超时重投。
- 按项目路由：slug / 名称 / 数字 ID 都能匹配，支持 `*` 兜底与全局默认群聊。
- 推送令牌鉴权 + 可选 HMAC-SHA256 签名校验 + 来源 IP 白名单。
- 同一 issue 的冷却去重，避免错误爆发时刷屏；整批投递失败会释放冷却，便于重试。
- 级别阈值过滤，可关闭「已恢复」通知，可控制是否展示标签与环境。
- 三条管理指令：查看状态、发送测试消息、取当前会话标识。

## 安装

1. 把仓库放进 AstrBot 的 `data/plugins/` 目录，或使用面板的「插件市场 / 上传安装」。
2. 插件依赖 `aiohttp`，AstrBot 已自带；如需单独安装：`pip install aiohttp>=3.11`。
3. 在面板的插件配置里填写 `webhook_token` 与推送目标，然后重载插件。
4. 若 AstrBot 跑在 Docker 里，记得把下面配置的监听端口映射到宿主机，否则 Sentry 访问不到。

## 配置

在 AstrBot 面板 → 插件 → Sentry 告警推送 → 配置 中填写：

| 字段 | 说明 |
| --- | --- |
| `webhook_token` | **必填**。随机令牌，拼进 Sentry 的 Webhook 地址；留空则插件不启动接口。 |
| `listen_host` / `listen_port` | 监听地址与端口，默认 `0.0.0.0:6197`。 |
| `public_base_url` | 可选，仅用于指令回显拼接，例如 `https://bot.example.com:6197`。 |
| `allowed_ips` | 可选，逗号/换行分隔，支持 CIDR，如 `172.18.0.0/16`。 |
| `group_umos` | 默认群聊会话，每行一个 UMO，没命中路由规则时使用。 |
| `route_rules` | 项目路由规则，每行 `项目=会话1,会话2`，`*` 为兜底。 |
| `client_secret` | 可选，Sentry 内部集成的 Client Secret；填写后校验签名。 |
| `min_level` | 最低推送级别：`debug` / `info` / `warning` / `error` / `fatal`，默认 `warning`。 |
| `include_tags` / `include_environment` | 是否展示标签与环境。 |
| `message_prefix` | 首行前缀，默认 `Sentry 告警`；状态图标自动加在最前面。 |
| `format_style` | 消息风格：`markdown`（加粗标题、行内代码、可点击链接）或 `plain`（纯文本）。默认 `markdown`。 |
| `cooldown_seconds` | 同一 issue 冷却秒数，默认 `300`，`0` 表示不去重。 |
| `max_message_chars` | 单条消息最大长度，默认 `1200`，超出截断。 |
| `send_resolved` | 是否推送「已恢复」通知。 |

会话标识（UMO）形如 `平台实例ID:消息类型:会话ID`。最省事的取法：
把机器人拉进目标群，在群里发 **/sentry目标**，机器人会把当前会话标识发回来。

一份完整的配置示例：

```json
{
  "webhook_token": "change-me-8f3c1d",
  "listen_host": "0.0.0.0",
  "listen_port": 6197,
  "public_base_url": "",
  "allowed_ips": "172.18.0.0/16",
  "group_umos": "aiocqhttp:GroupMessage:123456789",
  "route_rules": "voicehub-web=aiocqhttp:GroupMessage:123456789\n*=aiocqhttp:GroupMessage:987654321",
  "client_secret": "",
  "min_level": "warning",
  "include_tags": true,
  "include_environment": true,
  "message_prefix": "Sentry 告警",
  "cooldown_seconds": 300,
  "max_message_chars": 1200,
  "send_resolved": true
}
```

## 在 Sentry 里配置 Webhook

### 集成权限（Permissions）

Internal Integration 创建页面里，三处权限按下面勾：

- **Issue & Event: Read** —— 必勾，订阅所需。
- **Webhooks** —— 必勾（就是这一页的订阅列表）。
- **Alert Rule Action** —— 想收「告警规则触发」的推送就勾；不勾的话，Issue Alert 里选不到这个集成。

### Webhook 订阅（就是「问题点 / 已创建 / 已解决…」那一屏）

只勾需要的，每多勾一类就多一份推送量：

| 分类 | 勾选 | 原因 |
| --- | --- | --- |
| 问题（Issues） | **已创建**、**已解决** | 新问题、问题恢复，插件都会推送。 |
| 问题（Issues） | 未解决（可选） | 已解决的问题重新出现（regressed），需要盯回归就勾。 |
| 问题（Issues） | 已指派、已存档 | 不用勾，插件不推这两类，只会白跑一条日志。 |
| 错误（Errors） | 不勾 | 这是「每一条错误事件」级别的推送，会刷屏；且需要 Business/Enterprise 套餐。 |
| 评论（Comments） | 不勾 | 插件不处理评论事件。 |
| 先知（Seer）/ 预制对象 / 大小分析 / 生成分发 | 不勾 | 插件不处理这些资源。 |

> 插件对不支持的资源（评论、Seer、错误等）会返回 `202 ignored`，不会报错，但也不会有消息。

### 方式一：内部集成（推荐，支持签名）

1. Sentry → Settings → Developer Settings → Custom Integrations → Create New Integration → **Internal Integration**。
2. Webhook URL 填：`http://<AstrBot 地址>:6197/sentry/hook?token=<webhook_token>`
3. 勾选 **Issue & Metric Alert**（或至少 Alert Rule Action），保存。
4. 把集成页面里的 **Client Secret** 填进插件的 `client_secret`，即可启用签名校验。
5. 在项目的 Alerts 里新建 Issue Alert，Action 选择 **Send a notification via an integration**，指向该集成。

### 方式二：项目自带 Webhook（简单，无签名）

1. Sentry → 项目 Settings → Legacy Integrations → **Webhook**，Enable。
2. URL 填同上；插件会自动识别旧版载荷（`project_name` / `message` / `event`）。
3. 这种方式没有签名头，请务必保留令牌并配置 `allowed_ips`。

### GlitchTip

GlitchTip 的 Webhook 与 Sentry 内部集成的 issue 载荷兼容，把 URL 指向
`http://<AstrBot>:6197/sentry/hook?token=<webhook_token>` 即可。

## 指令

| 指令 | 说明 |
| --- | --- |
| `/sentry状态` | 查看接口地址、监听状态、目标数量、运行统计。 |
| `/sentry测试` | 向当前会话发一条自检消息，验证群聊链路。 |
| `/sentry目标` | 返回当前会话的 UMO，便于填写配置。 |

三个指令在群聊里仅限 AstrBot 管理员使用，私聊任何人都可以执行。

## 消息示例

`format_style = markdown`（默认，Telegram / 飞书 / Discord 等渲染后层次清晰）：

```text
🚨 **Sentry 告警 · 新问题**
**TypeError: 'NoneType' object is not subscriptable**

`voicehub-backend` · 🔴 错误 · `production`
`app/api/voicehub.py in song_search`
累计 7 次 · 影响 2 人
`browser=Chrome 120` · `os=Windows` · `release=v1.2.3`
[查看详情](https://hellofhz.sentry.io/issues/4512345678/)
```

`format_style = plain`（QQ 等不渲染 Markdown 的客户端）：

```text
🚨 Sentry 告警 · 新问题
TypeError: 'NoneType' object is not subscriptable
项目 voicehub-backend · 级别 🔴 错误 · 环境 production
位置 app/api/voicehub.py in song_search
累计 7 次 · 影响 2 人
标签 browser=Chrome 120 · os=Windows · release=v1.2.3
链接 https://hellofhz.sentry.io/issues/4512345678/
```

## 提示：推送目标必须支持主动消息

插件通过 AstrBot 主动发消息，不依赖用户先说话，所以目标平台必须允许主动推送：

- ✅ NapCat / OneBot v11（`aiocqhttp`）、飞书、Telegram、企业微信机器人、钉钉等可以。
- ❌ QQ 官方机器人（`qq_official`）只能被动回复：适配器会打印
  `No cached msg_id for session ..., skip send_by_session` 并丢弃主动消息，
  而 `send_message` 仍返回 True，看起来像成功但群里没有消息。
- 目标会话取自 `/sentry目标`，配置里写 `平台实例ID:消息类型:会话ID`。

## 排障

- **Sentry 侧显示 401**：URL 里的 `token` 与配置不一致，或令牌被清空（令牌为空时插件不会启动接口）。
- **Sentry 侧超时 / 连接被拒绝**：端口没映射到宿主机、防火墙未放行，或 `listen_host` 写成了 `127.0.0.1` 而 Sentry 在别的机器上。
- **返回 202 但群里没消息**：先看 `/sentry状态` 的统计与「最近失败原因」；常见原因是 `group_umos` 里的 UMO 形状不对（日志会打印被丢弃的取值），或级别低于 `min_level`。
- **一直只收到第一条**：这是 `cooldown_seconds` 冷却在起作用；调小或设为 `0`。
- **403 且 reason 为「签名校验失败」**：`client_secret` 与 Sentry 集成里的 Client Secret 不一致。
- **403 且 reason 为「来源 IP 不在白名单」**：`allowed_ips` 未包含真实来源（Docker 场景通常是内网网段）。

## 开发

```sh
python3 -m venv .venv
.venv/bin/pip install pytest aiohttp
.venv/bin/python -m pytest tests/ -q
```

测试覆盖载荷解析、配置归一化、文案渲染、冷却去重、真实回环 HTTP 鉴权与投递、
插件生命周期与文档契约。

## 许可

MIT
