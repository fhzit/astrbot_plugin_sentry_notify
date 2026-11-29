"""载荷解析：覆盖 Sentry 的四套 Webhook 形状。"""

import pytest

from astrbot_plugin_sentry_notify.lib.payload import NEW_ACTIONS, PayloadError, parse_alert


def issue_payload(action="created", count="7", users=2):
    """内部集成 issue webhook。"""
    return {
        "action": action,
        "installation": {"uuid": "abc"},
        "data": {
            "issue": {
                "id": "4512345678",
                "shortId": "VOICEHUB-12",
                "title": "TypeError: 'NoneType' object is not subscriptable",
                "culprit": "app/api/voicehub.py in song_search",
                "level": "error",
                "status": "unresolved",
                "count": count,
                "userCount": users,
                "permalink": "https://sentry.io/organizations/fhz/issues/4512345678/",
                "metadata": {
                    "type": "TypeError",
                    "value": "'NoneType' object is not subscriptable",
                    "filename": "app/api/voicehub.py",
                    "function": "song_search",
                },
                "project": {
                    "id": "42",
                    "name": "VoiceHub Web",
                    "slug": "voicehub-web",
                    "platform": "python",
                },
            }
        },
    }


def test_parse_issue_webhook():
    alert = parse_alert(issue_payload())

    assert alert.action == "created"
    assert alert.kind == "issue"
    assert alert.title.startswith("TypeError")
    assert alert.level == "error"
    assert alert.project == "voicehub-web"
    assert "42" in alert.project_keys
    assert "VoiceHub Web" in alert.project_keys
    assert alert.issue_id == "4512345678"
    assert alert.event_count == 7
    assert alert.user_count == 2
    assert alert.location == "app/api/voicehub.py in song_search"
    assert alert.url.endswith("/issues/4512345678/")
    assert alert.dedup_key == "issue:4512345678"


def test_parse_event_alert_uses_event_id_for_dedup():
    payload = {
        "action": "triggered",
        "data": {
            "event": {
                "event_id": "c0ffee1234567890",
                "title": "ValueError: invalid literal",
                "culprit": "app/song.py in parse",
                "level": "warning",
                "web_url": "https://sentry.io/events/1/",
                "tags": [["environment", "production"], ["release", "v1.2.3"]],
            }
        },
    }

    alert = parse_alert(payload)

    assert alert.action == "triggered"
    assert alert.kind == "event"
    assert alert.location == "app/song.py in parse"
    assert alert.url == "https://sentry.io/events/1/"
    assert alert.environment == "production"
    assert alert.tags["release"] == "v1.2.3"
    assert alert.dedup_key == "event:c0ffee1234567890"


def test_parse_metric_alert():
    payload = {
        "action": "critical",
        "data": {
            "description_title": "API 5xx 比例过高",
            "description_text": "过去 5 分钟 5xx 比例 12%，阈值 5%",
            "web_url": "https://sentry.io/alerts/9/",
            "metric_alert": {"id": "9", "title": "API 5xx"},
        },
    }

    alert = parse_alert(payload)

    assert alert.action == "critical"
    assert alert.kind == "metric_alert"
    assert alert.title == "API 5xx 比例过高"
    assert "12%" in alert.description
    assert alert.level == "error"
    assert alert.dedup_key == "issue:9"


def test_parse_legacy_project_webhook():
    payload = {
        "project_name": "voicehub-web",
        "message": "TypeError raised in song_search",
        "id": "1234567890",
        "level": "fatal",
        "culprit": "app/api/voicehub.py in song_search",
        "url": "https://sentry.io/issues/1234567890/",
        "event": {
            "event_id": "abcdef123456",
            "title": "TypeError: boom",
            "tags": [["environment", "staging"]],
        },
    }

    alert = parse_alert(payload)

    assert alert.kind == "legacy"
    assert alert.title == "TypeError: boom"
    assert alert.level == "fatal"
    assert alert.project == "voicehub-web"
    assert alert.environment == "staging"
    assert alert.issue_id == "1234567890"


def test_tag_shapes_are_normalized():
    payload = issue_payload()
    payload["data"]["issue"]["tags"] = {"browser": "Chrome 120", "os": "Windows"}
    assert parse_alert(payload).tags["browser"] == "Chrome 120"

    payload["data"]["issue"]["tags"] = [{"key": "os", "value": "macOS"}]
    assert parse_alert(payload).tags["os"] == "macOS"


def test_unknown_payload_is_rejected():
    with pytest.raises(PayloadError):
        parse_alert({"hello": "world"})

    with pytest.raises(PayloadError):
        parse_alert([])


def test_new_actions_set_matches_sentry_alert_actions():
    # unresolved 也属于「需要推送」：已解决的问题重新出现（regressed）。
    assert {"created", "triggered", "critical", "warning", "unresolved"} == set(NEW_ACTIONS)
