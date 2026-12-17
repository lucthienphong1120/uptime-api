"""Diff planner and idempotent apply engine for Uptime Kuma 2.5.x."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from .client import KumaClient, KumaState
from .config import DEFAULT_MANAGED_TAG_COLOR, DesiredConfig
from .errors import DuplicateNameError

_SECRET_KEYS = {
    "telegramBotToken",
    "password",
    "smtpPass",
    "discordWebhookUrl",
    "slackWebhookURL",
    "webhookURL",
    "pushToken",
    "apiKey",
    "token",
    "authPass",
    "basic_auth_pass",
    "tlsKey",
    "oauth_client_secret",
}
_BOOL_FIELDS = {
    "active",
    "ignoreTls",
    "expiryNotification",
    "upsideDown",
    "isDefault",
    "applyExisting",
    "dns_check",
    "http_body_encoding",
}


@dataclass
class PlanAction:
    """Single planned or executed change."""

    resource_type: str  # tag | notification | group | monitor
    action: str         # create | update | delete
    name: str
    changes: dict[str, tuple[Any, Any]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "resource_type": self.resource_type,
            "action": self.action,
            "name": self.name,
            "changes": {
                k: [ _redact(k, v[0]), _redact(k, v[1]) ]
                for k, v in self.changes.items()
            },
        }


@dataclass
class PlanResult:
    """Full diff or apply summary."""

    actions: list[PlanAction] = field(default_factory=list)

    @property
    def has_changes(self) -> bool:
        return len(self.actions) > 0

    def summary_counts(self) -> dict[str, int]:
        counts = {"create": 0, "update": 0, "delete": 0}
        for act in self.actions:
            counts[act.action] = counts.get(act.action, 0) + 1
        return counts

    def to_dict(self) -> dict[str, Any]:
        return {
            "has_changes": self.has_changes,
            "summary": self.summary_counts(),
            "actions": [a.to_dict() for a in self.actions],
        }


def build_plan(config: DesiredConfig, state: KumaState, prune: bool = False) -> PlanResult:
    """Compute idempotent diff between DesiredConfig and current KumaState."""
    tags_by_name = _index_by_name(state.tags, "tag")
    notifs_by_name = _index_by_name(state.notifications, "notification")
    groups_by_name = _index_by_name(
        [m for m in state.monitors.values() if m.get("type") == "group"], "group"
    )
    monitors_by_name = _index_by_name(
        [m for m in state.monitors.values() if m.get("type") != "group"], "monitor"
    )

    actions: list[PlanAction] = []

    # 1. Tags (including managed_tag)
    desired_tags = _desired_tags_with_managed(config)
    for tag in desired_tags:
        existing = tags_by_name.get(tag["name"])
        if existing is None:
            actions.append(PlanAction("tag", "create", tag["name"], {"color": (None, tag["color"])}))
        elif str(existing.get("color", "")).lower() != str(tag["color"]).lower():
            actions.append(
                PlanAction(
                    "tag",
                    "update",
                    tag["name"],
                    {"color": (existing.get("color"), tag["color"])},
                )
            )

    # 2. Notifications
    for notif in config.notifications:
        existing = notifs_by_name.get(notif["name"])
        if existing is None:
            actions.append(
                PlanAction("notification", "create", notif["name"], {"type": (None, notif["type"])})
            )
        else:
            existing_cfg = _parse_notification_config(existing)
            diff = _diff_fields(existing_cfg, notif, ignore_keys={"name"})
            if diff:
                actions.append(PlanAction("notification", "update", notif["name"], diff))

    # 3. Groups (topologically ordered)
    for group in _topo_sort_groups(config.groups):
        existing = groups_by_name.get(group["name"])
        desired_group = _group_compare_fields(group, groups_by_name)
        if existing is None:
            actions.append(PlanAction("group", "create", group["name"], {"type": (None, "group")}))
        else:
            existing_norm = {
                "active": bool(existing.get("active", True)),
                "description": existing.get("description") or "",
                "parent": _group_name_by_id(state.monitors, existing.get("parent")),
            }
            if "weight" in group:
                existing_norm["weight"] = existing.get("weight")
            diff = _diff_fields(existing_norm, desired_group)
            if diff:
                actions.append(PlanAction("group", "update", group["name"], diff))

    # 4. Monitors
    desired_monitor_names = {m["name"] for m in config.monitors}
    for monitor in config.monitors:
        existing = monitors_by_name.get(monitor["name"])
        desired_fields = _monitor_compare_fields(monitor, config.managed_tag)
        if existing is None:
            actions.append(
                PlanAction("monitor", "create", monitor["name"], {"type": (None, monitor["type"])})
            )
        else:
            existing_norm = _extract_existing_monitor_fields(existing, state.monitors, notifs_by_name, desired_fields)
            diff = _diff_fields(existing_norm, desired_fields)
            if diff:
                actions.append(PlanAction("monitor", "update", monitor["name"], diff))

    # 5. Prune managed monitors (and empty managed groups)
    if prune:
        pruned_monitor_ids: set[int] = set()
        for name, existing in sorted(monitors_by_name.items()):
            if name not in desired_monitor_names and _has_tag(existing, config.managed_tag):
                pruned_monitor_ids.add(int(existing["id"]))
                actions.append(PlanAction("monitor", "delete", name, {}))

        desired_group_names = {g["name"] for g in config.groups}
        for name, existing in sorted(groups_by_name.items()):
            if name not in desired_group_names:
                gid = int(existing["id"])
                has_remaining_children = any(
                    m.get("parent") == gid and int(m["id"]) not in pruned_monitor_ids
                    for m in state.monitors.values()
                )
                if not has_remaining_children:
                    actions.append(PlanAction("group", "delete", name, {}))

    return PlanResult(actions=actions)


def apply_plan(client: KumaClient, config: DesiredConfig, prune: bool = False) -> PlanResult:
    """Apply DesiredConfig idempotently to Uptime Kuma and return executed PlanResult."""
    state = client.fetch_state()
    plan = build_plan(config, state, prune=prune)
    if not plan.has_changes:
        return plan

    tags_by_name = _index_by_name(state.tags, "tag")
    notifs_by_name = _index_by_name(state.notifications, "notification")
    groups_by_name = _index_by_name(
        [m for m in state.monitors.values() if m.get("type") == "group"], "group"
    )
    monitors_by_name = _index_by_name(
        [m for m in state.monitors.values() if m.get("type") != "group"], "monitor"
    )

    # 1. Tags
    for tag in _desired_tags_with_managed(config):
        existing = tags_by_name.get(tag["name"])
        if existing is None:
            created = client.add_tag(tag["name"], tag["color"])
            tags_by_name[tag["name"]] = created
        elif str(existing.get("color", "")).lower() != str(tag["color"]).lower():
            updated = client.edit_tag(int(existing["id"]), tag["name"], tag["color"])
            tags_by_name[tag["name"]] = updated

    # 2. Notifications
    for notif in config.notifications:
        existing = notifs_by_name.get(notif["name"])
        payload = {"isDefault": False, "applyExisting": False, **notif}
        if existing is None:
            nid = client.save_notification(payload, notification_id=None)
            notifs_by_name[notif["name"]] = {"id": nid, **payload}
        else:
            existing_cfg = _parse_notification_config(existing)
            if _diff_fields(existing_cfg, notif, ignore_keys={"name"}):
                nid = int(existing["id"])
                client.save_notification(payload, notification_id=nid)

    # 3. Groups
    for group in _topo_sort_groups(config.groups):
        existing = groups_by_name.get(group["name"])
        parent_id = int(groups_by_name[group["parent"]]["id"]) if group.get("parent") else None
        payload: dict[str, Any] = {
            "type": "group",
            "name": group["name"],
            "description": group.get("description") or "",
            "parent": parent_id,
        }
        if "weight" in group:
            payload["weight"] = group["weight"]
        desired_active = bool(group.get("active", True))

        if existing is None:
            gid = client.add_monitor(payload)
            if not desired_active:
                client.set_monitor_active(gid, False)
            groups_by_name[group["name"]] = {"id": gid, **payload, "active": desired_active}
        else:
            gid = int(existing["id"])
            existing_norm = {
                "active": bool(existing.get("active", True)),
                "description": existing.get("description") or "",
                "parent": _group_name_by_id(state.monitors, existing.get("parent")),
            }
            if "weight" in group:
                existing_norm["weight"] = existing.get("weight")
            if _diff_fields(existing_norm, _group_compare_fields(group, groups_by_name)):
                client.edit_monitor(gid, payload)
                if bool(existing.get("active", True)) != desired_active:
                    client.set_monitor_active(gid, desired_active)

    # 4. Monitors
    for monitor in config.monitors:
        existing = monitors_by_name.get(monitor["name"])
        payload = _build_monitor_payload(monitor, groups_by_name, notifs_by_name)
        desired_active = bool(monitor.get("active", True))
        desired_tags = _desired_monitor_tags(monitor, config.managed_tag)

        if existing is None:
            mid = client.add_monitor(payload)
            if not desired_active:
                client.set_monitor_active(mid, False)
            for tag_name, tag_val in desired_tags.items():
                client.add_monitor_tag(int(tags_by_name[tag_name]["id"]), mid, tag_val)
        else:
            mid = int(existing["id"])
            desired_fields = _monitor_compare_fields(monitor, config.managed_tag)
            existing_norm = _extract_existing_monitor_fields(
                existing, state.monitors, notifs_by_name, desired_fields
            )
            diff = _diff_fields(existing_norm, desired_fields)
            if diff:
                non_tag_diff = {k: v for k, v in diff.items() if k != "tags"}
                if non_tag_diff:
                    client.edit_monitor(mid, payload)
                    if bool(existing.get("active", True)) != desired_active:
                        client.set_monitor_active(mid, desired_active)
                if "tags" in diff:
                    _sync_monitor_tags(client, mid, existing.get("tags") or [], desired_tags, tags_by_name)

    # 5. Prune
    if prune:
        for act in plan.actions:
            if act.action == "delete" and act.resource_type == "monitor":
                client.delete_monitor(int(monitors_by_name[act.name]["id"]))
        for act in plan.actions:
            if act.action == "delete" and act.resource_type == "group":
                client.delete_monitor(int(groups_by_name[act.name]["id"]))

    return plan


def _index_by_name(items: list[dict[str, Any]], kind: str) -> dict[str, dict[str, Any]]:
    indexed: dict[str, dict[str, Any]] = {}
    for item in items:
        name = str(item.get("name") or "")
        if not name:
            continue
        if name in indexed:
            raise DuplicateNameError(
                f"Duplicate {kind} name '{name}' found on Uptime Kuma; please resolve ambiguity."
            )
        indexed[name] = item
    return indexed


def _desired_tags_with_managed(config: DesiredConfig) -> list[dict[str, Any]]:
    tags = list(config.tags)
    if not any(t["name"] == config.managed_tag for t in tags):
        tags.append({"name": config.managed_tag, "color": DEFAULT_MANAGED_TAG_COLOR})
    return tags


def _parse_notification_config(existing: dict[str, Any]) -> dict[str, Any]:
    raw_cfg = existing.get("config")
    cfg: dict[str, Any] = {}
    if isinstance(raw_cfg, str):
        try:
            cfg = json.loads(raw_cfg)
        except json.JSONDecodeError:
            cfg = {}
    elif isinstance(raw_cfg, dict):
        cfg = dict(raw_cfg)
    return {
        **cfg,
        "name": existing.get("name"),
        "type": cfg.get("type") or existing.get("type"),
        "isDefault": bool(existing.get("isDefault", cfg.get("isDefault", False))),
        "applyExisting": bool(existing.get("applyExisting", cfg.get("applyExisting", False))),
    }


def _topo_sort_groups(groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    remaining = list(groups)
    ordered: list[dict[str, Any]] = []
    placed: set[str] = set()
    while remaining:
        progressed = False
        next_remaining: list[dict[str, Any]] = []
        for grp in remaining:
            parent = grp.get("parent")
            if not parent or parent in placed:
                ordered.append(grp)
                placed.add(grp["name"])
                progressed = True
            else:
                next_remaining.append(grp)
        if not progressed:
            ordered.extend(next_remaining)
            break
        remaining = next_remaining
    return ordered


def _group_name_by_id(monitors: dict[int, dict[str, Any]], parent_id: Any) -> str | None:
    if parent_id is None:
        return None
    parent = monitors.get(int(parent_id))
    return str(parent["name"]) if parent else None


def _group_compare_fields(group: dict[str, Any], _groups_by_name: dict[str, Any]) -> dict[str, Any]:
    data: dict[str, Any] = {
        "active": bool(group.get("active", True)),
        "description": group.get("description") or "",
        "parent": group.get("parent"),
    }
    if "weight" in group:
        data["weight"] = group["weight"]
    return data


def _desired_monitor_tags(monitor: dict[str, Any], managed_tag: str) -> dict[str, str]:
    tags: dict[str, str] = {managed_tag: ""}
    for ref in monitor.get("tags") or []:
        if isinstance(ref, dict):
            tags[str(ref["name"])] = str(ref.get("value") or "")
        else:
            tags[str(ref)] = ""
    return tags


def _monitor_compare_fields(monitor: dict[str, Any], managed_tag: str) -> dict[str, Any]:
    ignored = {"name", "group", "notifications", "tags"}
    fields: dict[str, Any] = {
        "type": monitor["type"],
        "active": bool(monitor.get("active", True)),
        "group": monitor.get("group"),
        "notifications": sorted(str(n) for n in (monitor.get("notifications") or [])),
        "tags": _desired_monitor_tags(monitor, managed_tag),
    }
    for k, v in monitor.items():
        if k in ignored or k in fields:
            continue
        fields[k] = _normalize_value(k, v)
    if "accepted_statuscodes" in fields:
        fields["accepted_statuscodes"] = [str(c) for c in fields["accepted_statuscodes"]]
    return fields


def _extract_existing_monitor_fields(
    existing: dict[str, Any],
    all_monitors: dict[int, dict[str, Any]],
    notifs_by_name: dict[str, dict[str, Any]],
    desired_fields: dict[str, Any],
) -> dict[str, Any]:
    id_to_notif = {str(v["id"]): k for k, v in notifs_by_name.items()}
    raw_notif_ids = existing.get("notificationIDList") or {}
    if isinstance(raw_notif_ids, list):
        active_notif_names = sorted(id_to_notif[str(i)] for i in raw_notif_ids if str(i) in id_to_notif)
    else:
        active_notif_names = sorted(
            id_to_notif[str(k)]
            for k, enabled in raw_notif_ids.items()
            if enabled and str(k) in id_to_notif
        )

    existing_tags = {
        str(t["name"]): str(t.get("value") or "")
        for t in (existing.get("tags") or [])
        if t.get("name")
    }

    extracted: dict[str, Any] = {
        "type": existing.get("type"),
        "active": bool(existing.get("active", True)),
        "group": _group_name_by_id(all_monitors, existing.get("parent")),
        "notifications": active_notif_names,
        "tags": existing_tags,
    }
    for k in desired_fields:
        if k in extracted:
            continue
        val = existing.get(k)
        if k == "accepted_statuscodes" and isinstance(val, list):
            extracted[k] = [str(c) for c in val]
        else:
            extracted[k] = _normalize_value(k, val)
    return extracted


def _build_monitor_payload(
    monitor: dict[str, Any],
    groups_by_name: dict[str, dict[str, Any]],
    notifs_by_name: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    ignored = {"group", "notifications", "tags", "active"}
    payload = {k: v for k, v in monitor.items() if k not in ignored}
    group_name = monitor.get("group")
    payload["parent"] = int(groups_by_name[group_name]["id"]) if group_name else None
    payload["notificationIDList"] = {
        str(notifs_by_name[n]["id"]): True for n in (monitor.get("notifications") or [])
    }
    return payload


def _sync_monitor_tags(
    client: KumaClient,
    monitor_id: int,
    existing_tags: list[dict[str, Any]],
    desired_tags: dict[str, str],
    tags_by_name: dict[str, dict[str, Any]],
) -> None:
    current = {str(t["name"]): t for t in existing_tags if t.get("name")}
    for name, val in desired_tags.items():
        cur = current.get(name)
        tag_id = int(tags_by_name[name]["id"])
        if cur is None:
            client.add_monitor_tag(tag_id, monitor_id, val)
        elif str(cur.get("value") or "") != val:
            client.delete_monitor_tag(tag_id, monitor_id, str(cur.get("value") or ""))
            client.add_monitor_tag(tag_id, monitor_id, val)

    for name, cur in current.items():
        if name not in desired_tags:
            tag_id = int(cur.get("tag_id") or tags_by_name[name]["id"])
            client.delete_monitor_tag(tag_id, monitor_id, str(cur.get("value") or ""))


def _has_tag(monitor: dict[str, Any], tag_name: str) -> bool:
    return any(str(t.get("name")) == tag_name for t in (monitor.get("tags") or []))


def _normalize_value(key: str, val: Any) -> Any:
    if key in _BOOL_FIELDS and val is not None:
        return bool(val)
    return val


def _diff_fields(
    current: dict[str, Any], desired: dict[str, Any], ignore_keys: set[str] | None = None
) -> dict[str, tuple[Any, Any]]:
    diff: dict[str, tuple[Any, Any]] = {}
    ignored = ignore_keys or set()
    for k, target_val in desired.items():
        if k in ignored:
            continue
        cur_val = _normalize_value(k, current.get(k))
        norm_target = _normalize_value(k, target_val)
        if cur_val != norm_target:
            diff[k] = (cur_val, norm_target)
    return diff


def _redact(key: str, val: Any) -> Any:
    if key in _SECRET_KEYS and val is not None:
        return "***REDACTED***"
    return val
