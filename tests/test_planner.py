"""Unit tests for diff planner, auto-adoption, prune safety, and duplicate detection."""

import pytest

from uptime_api.client import KumaState
from uptime_api.config import DEFAULT_MANAGED_TAG, DesiredConfig
from uptime_api.errors import DuplicateNameError
from uptime_api.planner import build_plan


def test_plan_creates_all_when_empty() -> None:
    cfg = DesiredConfig(
        tags=[{"name": "prod", "color": "#111111"}],
        notifications=[{"name": "tg", "type": "telegram", "telegramBotToken": "secret"}],
        groups=[{"name": "Nodes"}],
        monitors=[
            {
                "name": "node-01",
                "type": "ping",
                "hostname": "10.66.0.1",
                "group": "Nodes",
                "tags": ["prod"],
                "notifications": ["tg"],
            }
        ],
    )
    plan = build_plan(cfg, KumaState())
    assert plan.has_changes
    assert plan.summary_counts() == {"create": 5, "update": 0, "delete": 0}


def test_plan_idempotent_when_state_matches() -> None:
    cfg = DesiredConfig(
        tags=[{"name": "prod", "color": "#111111"}],
        notifications=[{"name": "tg", "type": "telegram", "telegramBotToken": "secret"}],
        groups=[{"name": "Nodes"}],
        monitors=[
            {
                "name": "node-01",
                "type": "ping",
                "hostname": "10.66.0.1",
                "interval": 60,
                "group": "Nodes",
                "tags": ["prod"],
                "notifications": ["tg"],
            }
        ],
    )
    state = KumaState(
        tags=[
            {"id": 1, "name": "prod", "color": "#111111"},
            {"id": 2, "name": DEFAULT_MANAGED_TAG, "color": "#2563eb"},
        ],
        notifications=[
            {
                "id": 10,
                "name": "tg",
                "isDefault": False,
                "applyExisting": False,
                "config": '{"type":"telegram","telegramBotToken":"secret"}',
            }
        ],
        monitors={
            100: {"id": 100, "name": "Nodes", "type": "group", "active": 1, "description": ""},
            101: {
                "id": 101,
                "name": "node-01",
                "type": "ping",
                "hostname": "10.66.0.1",
                "interval": 60,
                "active": 1,
                "parent": 100,
                "notificationIDList": {"10": True},
                "tags": [
                    {"tag_id": 1, "name": "prod", "value": ""},
                    {"tag_id": 2, "name": DEFAULT_MANAGED_TAG, "value": ""},
                ],
            },
        },
    )
    plan = build_plan(cfg, state, prune=True)
    assert not plan.has_changes


def test_plan_adopts_manual_monitor_and_never_prunes_unmanaged() -> None:
    cfg = DesiredConfig(
        monitors=[{"name": "node-01", "type": "ping", "hostname": "10.66.0.1"}]
    )
    state = KumaState(
        tags=[{"id": 2, "name": DEFAULT_MANAGED_TAG, "color": "#2563eb"}],
        monitors={
            101: {
                "id": 101,
                "name": "node-01",
                "type": "ping",
                "hostname": "10.66.0.1",
                "active": True,
                "tags": [],
            },
            102: {
                "id": 102,
                "name": "manual-only",
                "type": "ping",
                "hostname": "1.1.1.1",
                "active": True,
                "tags": [],
            },
            103: {
                "id": 103,
                "name": "old-managed",
                "type": "ping",
                "hostname": "8.8.8.8",
                "active": True,
                "tags": [{"tag_id": 2, "name": DEFAULT_MANAGED_TAG, "value": ""}],
            },
        },
    )
    plan = build_plan(cfg, state, prune=True)
    actions = {(a.action, a.name) for a in plan.actions}
    assert ("update", "node-01") in actions
    assert ("delete", "old-managed") in actions
    assert ("delete", "manual-only") not in actions


def test_duplicate_monitor_name_on_kuma_raises() -> None:
    cfg = DesiredConfig()
    state = KumaState(
        monitors={
            1: {"id": 1, "name": "dup", "type": "ping"},
            2: {"id": 2, "name": "dup", "type": "ping"},
        }
    )
    with pytest.raises(DuplicateNameError, match="dup"):
        build_plan(cfg, state)
