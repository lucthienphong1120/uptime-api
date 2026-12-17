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
            100: {"id": 100, "name": "Nodes", "type": "group", "active": 1, "description": "",
                  "tags": [{"tag_id": 2, "name": DEFAULT_MANAGED_TAG, "value": ""}]},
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


MANAGED = [{"tag_id": 2, "name": DEFAULT_MANAGED_TAG, "value": ""}]
MANAGED_TAG_ROW = {"id": 2, "name": DEFAULT_MANAGED_TAG, "color": "#2563eb"}


def _group(gid: int, name: str, parent: int | None = None, tags: list | None = None) -> dict:
    return {"id": gid, "name": name, "type": "group", "active": True, "parent": parent, "tags": tags or []}


def test_prune_never_deletes_manual_group() -> None:
    state = KumaState(tags=[MANAGED_TAG_ROW], monitors={1: _group(1, "manual empty group")})
    assert not build_plan(DesiredConfig(), state, prune=True).has_changes


def test_prune_nested_managed_groups_children_first() -> None:
    state = KumaState(
        tags=[MANAGED_TAG_ROW],
        monitors={1: _group(1, "a-parent", tags=MANAGED), 2: _group(2, "b-child", 1, MANAGED)},
    )
    plan = build_plan(DesiredConfig(), state, prune=True)
    assert [a.name for a in plan.actions] == ["b-child", "a-parent"]


def test_prune_keeps_managed_group_holding_manual_monitor() -> None:
    manual = {"id": 2, "name": "manual", "type": "ping", "active": True, "parent": 1, "tags": []}
    state = KumaState(tags=[MANAGED_TAG_ROW], monitors={1: _group(1, "g", tags=MANAGED), 2: manual})
    assert not build_plan(DesiredConfig(), state, prune=True).has_changes


def test_child_of_paused_group_is_not_reported_as_paused() -> None:
    group = {**_group(1, "g", tags=MANAGED), "active": False}
    child = {
        "id": 2, "name": "m", "type": "ping", "parent": 1, "tags": MANAGED,
        "active": False, "forceInactive": True,
    }
    cfg = DesiredConfig(
        groups=[{"name": "g", "active": False}], monitors=[{"name": "m", "type": "ping", "group": "g"}]
    )
    assert not build_plan(cfg, KumaState(tags=[MANAGED_TAG_ROW], monitors={1: group, 2: child})).has_changes


def test_plan_output_redacts_secrets() -> None:
    cfg = DesiredConfig(
        notifications=[{"name": "n", "type": "slack", "slackwebhookURL": "https://hooks.example/new"}],
        monitors=[{"name": "m", "type": "mysql", "databaseConnectionString": "mysql://u:newpw@h/db"}],
    )
    state = KumaState(
        tags=[MANAGED_TAG_ROW],
        notifications=[
            {"id": 1, "name": "n", "config": '{"type":"slack","slackwebhookURL":"https://hooks.example/old"}'}
        ],
        monitors={
            1: {"id": 1, "name": "m", "type": "mysql", "active": True, "tags": MANAGED,
                "databaseConnectionString": "mysql://u:oldpw@h/db"}
        },
    )
    out = str(build_plan(cfg, state).to_dict())
    assert "***REDACTED***" in out
    assert not any(s in out for s in ("hooks.example", "newpw", "oldpw"))
