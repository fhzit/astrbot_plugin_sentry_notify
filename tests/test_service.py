"""处理主链路：过滤、路由、冷却与失败回退。"""

import asyncio
import logging
import types

from conftest import FakePush
from test_payload import issue_payload

from astrbot_plugin_sentry_notify.lib.config import SentryConfig
from astrbot_plugin_sentry_notify.lib.dedup import Cooldown
from astrbot_plugin_sentry_notify.lib.service import STATUS_IGNORED, STATUS_SENT, SentryNotifier

LOG = logging.getLogger("test")
GROUP_A = "aiocqhttp:GroupMessage:111"
GROUP_B = "aiocqhttp:GroupMessage:222"


def build(raw, cooldown_seconds=300):
    mapping = dict(raw)
    fail_for = mapping.pop("_fail_for", ())
    config = SentryConfig.from_mapping(mapping)
    push = FakePush(fail_for)
    notifier = SentryNotifier(config, push, LOG, cooldown=Cooldown(cooldown_seconds))
    return notifier, push, config


def test_pushes_to_default_group():
    notifier, push, _ = build({"webhook_token": "s", "group_umos": GROUP_A})

    outcome = asyncio.run(notifier.handle_payload(issue_payload()))

    assert outcome.status == STATUS_SENT
    assert outcome.sent == 1
    assert push.calls[0][0] == [GROUP_A]
    assert "voicehub-web" in push.calls[0][1]
    assert notifier.stats["sent"] == 1


def test_project_route_wins_over_default():
    notifier, push, _ = build(
        {
            "webhook_token": "s",
            "group_umos": GROUP_A,
            "route_rules": f"voicehub-web={GROUP_B}",
        }
    )

    asyncio.run(notifier.handle_payload(issue_payload()))

    assert push.calls[0][0] == [GROUP_B]


def test_route_matches_numeric_project_id_and_wildcard():
    notifier, push, _ = build(
        {"webhook_token": "s", "route_rules": f"42={GROUP_B}\n*={GROUP_A}"}
    )

    asyncio.run(notifier.handle_payload(issue_payload()))
    assert push.calls[0][0] == [GROUP_B]

    payload = issue_payload()
    payload["data"]["issue"]["project"] = {"id": "7", "slug": "other", "name": "Other"}
    notifier2, push2, _ = build(
        {"webhook_token": "s", "route_rules": f"42={GROUP_B}\n*={GROUP_A}"}
    )
    asyncio.run(notifier2.handle_payload(payload))
    assert push2.calls[0][0] == [GROUP_A]


def test_level_and_action_filters_do_not_push():
    notifier, push, _ = build(
        {"webhook_token": "s", "group_umos": GROUP_A, "min_level": "fatal"}
    )
    assert asyncio.run(notifier.handle_payload(issue_payload())).status == STATUS_IGNORED
    assert push.calls == []

    payload = issue_payload(action="assigned")
    notifier2, push2, _ = build({"webhook_token": "s", "group_umos": GROUP_A})
    outcome = asyncio.run(notifier2.handle_payload(payload))
    assert outcome.status == STATUS_IGNORED
    assert "assigned" in outcome.reason
    assert push2.calls == []


def test_resolved_obeys_switch():
    notifier, push, _ = build(
        {"webhook_token": "s", "group_umos": GROUP_A, "send_resolved": False}
    )
    outcome = asyncio.run(notifier.handle_payload(issue_payload(action="resolved")))
    assert outcome.status == STATUS_IGNORED
    assert push.calls == []

    notifier2, push2, _ = build({"webhook_token": "s", "group_umos": GROUP_A})
    outcome = asyncio.run(notifier2.handle_payload(issue_payload(action="resolved")))
    assert outcome.status == STATUS_SENT
    assert "已恢复" in push2.calls[0][1]


def test_second_identical_alert_is_deduped_then_allowed_after_window():
    notifier, push, _ = build(
        {"webhook_token": "s", "group_umos": GROUP_A}, cooldown_seconds=60
    )

    assert asyncio.run(notifier.handle_payload(issue_payload())).status == STATUS_SENT
    assert asyncio.run(notifier.handle_payload(issue_payload())).status == STATUS_IGNORED
    assert len(push.calls) == 1
    assert notifier.stats["deduped"] == 1

    notifier.cooldown._seen.clear()  # 模拟冷却窗口过期
    assert asyncio.run(notifier.handle_payload(issue_payload())).status == STATUS_SENT
    assert len(push.calls) == 2


def test_no_targets_is_ignored_with_reason():
    notifier, push, _ = build({"webhook_token": "s"})

    outcome = asyncio.run(notifier.handle_payload(issue_payload()))

    assert outcome.status == STATUS_IGNORED
    assert "推送目标" in outcome.reason
    assert push.calls == []


def test_failure_releases_cooldown_and_records_stats():
    notifier, push, _ = build(
        {"webhook_token": "s", "group_umos": GROUP_A, "_fail_for": (GROUP_A,)}
    )

    outcome = asyncio.run(notifier.handle_payload(issue_payload()))
    assert outcome.status == "failed"
    assert notifier.stats["failed"] == 1
    assert notifier.stats["last_error"] == "模拟失败"

    # 冷却记录已释放：下一次同样的告警仍会尝试投递。
    outcome = asyncio.run(notifier.handle_payload(issue_payload()))
    assert outcome.status == "failed"
    assert len(push.calls) == 2


def test_unknown_payload_returns_ignored_not_crash():
    notifier, push, _ = build({"webhook_token": "s", "group_umos": GROUP_A})

    outcome = asyncio.run(notifier.handle_payload({"foo": "bar"}))

    assert outcome.status == STATUS_IGNORED
    assert "无法识别" in outcome.reason
    assert push.calls == []


def test_response_body_hides_message_text():
    notifier, _, _ = build({"webhook_token": "s", "group_umos": GROUP_A})
    outcome = asyncio.run(notifier.handle_payload(issue_payload()))

    body = outcome.to_response()

    assert body["status"] == STATUS_SENT
    assert body["sent"] == 1
    assert "text" not in body
