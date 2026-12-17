"""Unit tests for export and v1 JSON conversion."""

import json
from pathlib import Path

import pytest

from uptime_api.client import KumaState
from uptime_api.errors import ConfigError
from uptime_api.exporter import convert_v1_files, export_state_to_dict


def test_export_masks_secrets_by_default() -> None:
    state = KumaState(
        tags=[{"id": 1, "name": "prod", "color": "#111111"}],
        notifications=[
            {
                "id": 5,
                "name": "tg-alert",
                "isDefault": False,
                "applyExisting": False,
                "config": '{"type":"telegram","telegramBotToken":"real-token","telegramChatID":"-100999"}',
            }
        ],
        monitors={
            10: {"id": 10, "name": "Apps", "type": "group", "active": 1},
            11: {
                "id": 11,
                "name": "web",
                "type": "http",
                "url": "https://example.com",
                "active": 1,
                "parent": 10,
                "notificationIDList": {"5": True},
                "tags": [{"name": "prod", "value": ""}],
            },
        },
    )
    exported = export_state_to_dict(state)
    assert exported["notifications"][0]["telegramBotToken"] == "${KUMA_TG_ALERT_TELEGRAM_BOT_TOKEN}"
    assert exported["notifications"][0]["telegramChatID"] == "${KUMA_TG_ALERT_TELEGRAM_CHAT_ID}"
    assert exported["monitors"][0]["group"] == "Apps"
    assert exported["monitors"][0]["notifications"] == ["tg-alert"]

    revealed = export_state_to_dict(state, reveal_secrets=True)
    assert revealed["notifications"][0]["telegramBotToken"] == "real-token"


def test_convert_v1_json_files(tmp_path: Path) -> None:
    tags_p = tmp_path / "tags.json"
    notify_p = tmp_path / "notify.json"
    mon_p = tmp_path / "monitors.json"

    tags_p.write_text(json.dumps([{"id": 1, "name": "core", "color": "#000"}]), encoding="utf-8")
    notify_p.write_text(
        json.dumps([{"id": 2, "name": "tg", "config": '{"type":"telegram","telegramBotToken":"abc"}'}]),
        encoding="utf-8",
    )
    mon_p.write_text(
        json.dumps([{"id": 3, "name": "api", "type": "http", "url": "https://api.example.com", "notificationIDList": [2]}]),
        encoding="utf-8",
    )
    res = convert_v1_files(monitors_file=mon_p, tags_file=tags_p, notify_file=notify_p)
    assert res["monitors"][0]["notifications"] == ["tg"]
    assert res["notifications"][0]["telegramBotToken"] == "${KUMA_TG_TELEGRAM_BOT_TOKEN}"


def test_export_masks_each_secret_with_its_own_variable() -> None:
    state = KumaState(
        notifications=[
            {"id": 1, "name": "a", "config": '{"type":"gotify","gotifyapplicationToken":"s3cret-1"}'},
            {"id": 2, "name": "b", "config": '{"type":"discord","discordWebhookUrl":"https://d.example/s3cret-2"}'},
        ],
        monitors={
            3: {"id": 3, "name": "db", "type": "postgres", "active": True, "timeout": 48,
                "databaseConnectionString": "postgres://u:s3cret-3@db/x", "keyword": "ok"},
        },
    )
    exported = export_state_to_dict(state)
    assert "s3cret" not in str(exported)
    assert exported["notifications"][0]["gotifyapplicationToken"] != exported["notifications"][1]["discordWebhookUrl"]
    assert exported["monitors"][0]["keyword"] == "ok"
    assert "timeout" not in exported["monitors"][0]  # Kuma default


def test_convert_missing_file_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        convert_v1_files(monitors_file=tmp_path / "nope.json")
