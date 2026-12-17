"""Diff planner and idempotent apply engine for Uptime Kuma."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from .client import KumaClient, KumaState
from .config import DEFAULT_MANAGED_TAG_COLOR, DesiredConfig
from .errors import ConfigError, DuplicateNameError
from .fields import KUMA_2_FIELDS, is_secret

# applyExisting is a one-time flag: Kuma acts on it and always stores it as false.
_NOTIFICATION_IGNORED = {"name", "applyExisting"}


@dataclass
class PlanAction:
    """Single planned or executed change."""

    resource_type: str  # tag | notification | group | monitor
    action: str         # create | update | delete
    name: str
    changes: dict[str, tuple[Any, Any]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        notification = self.resource_type == "notification"
        return {
            "resource_type": self.resource_type,
            "action": self.action,
            "name": self.name,
            "changes": {
                k: [_redact(k, old, notification), _redact(k, new, notification)]
                for k, (old, new) in self.changes.items()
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


@dataclass
class _Index:
    """Live resources by name."""

    tags: dict[str, dict[str, Any]]
    notifications: dict[str, dict[str, Any]]
    groups: dict[str, dict[str, Any]]
    monitors: dict[str, dict[str, Any]]

    @classmethod
    def from_state(cls, state: KumaState) -> _Index:
        live = list(state.monitors.values())
        return cls(
            tags=_index_by_name(state.tags, "tag"),
            notifications=_index_by_name(state.notifications, "notification"),
            groups=_index_by_name([m for m in live if m.get("type") == "group"], "group"),
            monitors=_index_by_name([m for m in live if m.get("type") != "group"], "monitor"),
        )


def build_plan(config: DesiredConfig, state: KumaState, prune: bool = False) -> PlanResult:
    """Compute idempotent diff between DesiredConfig and current KumaState."""
    if state.server_major == 1:
        _reject_kuma_2_fields(config)
    index = _Index.from_state(state)
    actions: list[PlanAction] = []

    for tag in _desired_tags_with_managed(config):
        existing = index.tags.get(tag["name"])
        if existing is None:
            actions.append(PlanAction("tag", "create", tag["name"], {"color": (None, tag["color"])}))
        elif str(existing.get("color", "")).lower() != str(tag["color"]).lower():
            diff = {"color": (existing.get("color"), tag["color"])}
            actions.append(PlanAction("tag", "update", tag["name"], diff))

    for notif in config.notifications:
        existing = index.notifications.get(notif["name"])
        if existing is None:
            actions.append(
                PlanAction("notification", "create", notif["name"], {"type": (None, notif["type"])})
            )
            continue
        diff = _diff_fields(_parse_notification_config(existing), notif, _NOTIFICATION_IGNORED)
        if diff:
            actions.append(PlanAction("notification", "update", notif["name"], diff))

    for group in _topo_sort_groups(config.groups):
        existing = index.groups.get(group["name"])
        if existing is None:
            actions.append(PlanAction("group", "create", group["name"], {"type": (None, "group")}))
            continue
        diff = _group_diff(group, existing, state, config.managed_tag)
        if diff:
            actions.append(PlanAction("group", "update", group["name"], diff))

    for monitor in config.monitors:
        existing = index.monitors.get(monitor["name"])
        if existing is None:
            actions.append(
                PlanAction("monitor", "create", monitor["name"], {"type": (None, monitor["type"])})
            )
            continue
        diff = _monitor_diff(monitor, existing, state, index, config.managed_tag)
        if diff:
            actions.append(PlanAction("monitor", "update", monitor["name"], diff))

    if prune:
        actions.extend(_prune_actions(config, state, index))

    return PlanResult(actions=actions)


def _reject_kuma_2_fields(config: DesiredConfig) -> None:
    for monitor in config.monitors:
        unsupported = sorted(KUMA_2_FIELDS & monitor.keys())
        if unsupported:
            raise ConfigError(
                f"Monitor '{monitor['name']}' uses field(s) that need Uptime Kuma 2.x: "
                f"{', '.join(unsupported)}."
            )


def _prune_actions(config: DesiredConfig, state: KumaState, index: _Index) -> list[PlanAction]:
    """Delete tagged monitors and groups missing from the config, children before parents.

    Only resources carrying the managed tag are deleted. A tagged group that still holds
    something that is not being deleted or moved by this config is kept.
    """
    wanted_monitors = {m["name"] for m in config.monitors}
    wanted_groups = {g["name"] for g in config.groups}
    actions: list[PlanAction] = []
    gone: set[int] = set()

    for name, existing in sorted(index.monitors.items()):
        if name not in wanted_monitors and _has_tag(existing, config.managed_tag):
            gone.add(int(existing["id"]))
            actions.append(PlanAction("monitor", "delete", name))

    candidates = {
        name: existing
        for name, existing in sorted(index.groups.items())
        if name not in wanted_groups and _has_tag(existing, config.managed_tag)
    }

    def keeps_group(child: dict[str, Any], group_id: int) -> bool:
        if child.get("parent") != group_id or int(child["id"]) in gone:
            return False
        wanted = wanted_groups if child.get("type") == "group" else wanted_monitors
        return child["name"] not in wanted

    progressed = True
    while progressed:
        progressed = False
        for name, existing in list(candidates.items()):
            gid = int(existing["id"])
            if any(keeps_group(m, gid) for m in state.monitors.values()):
                continue
            gone.add(gid)
            del candidates[name]
            actions.append(PlanAction("group", "delete", name))
            progressed = True
    return actions


def apply_plan(client: KumaClient, config: DesiredConfig, prune: bool = False) -> PlanResult:
    """Apply DesiredConfig idempotently to Uptime Kuma and return executed PlanResult."""
    state = client.fetch_state()
    plan = build_plan(config, state, prune=prune)
    if not plan.has_changes:
        return plan

    index = _Index.from_state(state)
    planned = {(a.resource_type, a.name): a for a in plan.actions}

    for tag in _desired_tags_with_managed(config):
        act = planned.get(("tag", tag["name"]))
        if act is None:
            continue
        if act.action == "create":
            index.tags[tag["name"]] = client.add_tag(tag["name"], tag["color"])
        else:
            tag_id = int(index.tags[tag["name"]]["id"])
            index.tags[tag["name"]] = client.edit_tag(tag_id, tag["name"], tag["color"])

    for notif in config.notifications:
        act = planned.get(("notification", notif["name"]))
        if act is None:
            continue
        payload = {"isDefault": False, "applyExisting": False, **notif}
        if act.action == "create":
            nid = client.save_notification(payload)
            index.notifications[notif["name"]] = {"id": nid, **payload}
        else:
            nid = int(index.notifications[notif["name"]]["id"])
            client.save_notification(payload, notification_id=nid)

    group_tags = {config.managed_tag: ""}
    resumed_group = False
    for group in _topo_sort_groups(config.groups):
        act = planned.get(("group", group["name"]))
        if act is None:
            continue
        parent = group.get("parent")
        payload = {
            "type": "group",
            "name": group["name"],
            "description": group.get("description") or "",
            "parent": int(index.groups[parent]["id"]) if parent else None,
        }
        _write_monitor(
            client, act, payload, bool(group.get("active", True)), group_tags, index.groups, index
        )
        resumed_group = resumed_group or ("active" in act.changes and act.changes["active"][1])

    if resumed_group:
        # Kuma hides a child's own paused state while its group is paused.
        state = client.fetch_state()
        index.monitors = _Index.from_state(state).monitors

    for monitor in config.monitors:
        act = planned.get(("monitor", monitor["name"]))
        if resumed_group and (act is None or act.action == "update"):
            existing = index.monitors[monitor["name"]]
            diff = _monitor_diff(monitor, existing, state, index, config.managed_tag)
            if act is None and diff:
                act = PlanAction("monitor", "update", monitor["name"])
                plan.actions.append(act)
            if act is not None:
                act.changes = diff
        if act is None:
            continue
        _write_monitor(
            client,
            act,
            _build_monitor_payload(monitor, index),
            bool(monitor.get("active", True)),
            _desired_monitor_tags(monitor, config.managed_tag),
            index.monitors,
            index,
        )

    for act in plan.actions:
        if act.action == "delete":
            live = index.groups if act.resource_type == "group" else index.monitors
            client.delete_monitor(int(live[act.name]["id"]))

    return plan


def _write_monitor(
    client: KumaClient,
    act: PlanAction,
    payload: dict[str, Any],
    active: bool,
    tags: dict[str, str],
    live: dict[str, dict[str, Any]],
    index: _Index,
) -> None:
    """Create or update one monitor or group, then sync its tags."""
    if act.action == "create":
        # "active" goes in the payload so a paused monitor never runs a first check.
        monitor_id = client.add_monitor({**payload, "active": active})
        live[act.name] = {"id": monitor_id, **payload}
        _sync_monitor_tags(client, monitor_id, [], tags, index.tags)
        return

    existing = live[act.name]
    monitor_id = int(existing["id"])
    if act.changes.keys() - {"tags", "active"}:
        client.edit_monitor(monitor_id, payload)
    if "active" in act.changes:
        client.set_monitor_active(monitor_id, active)
    if "tags" in act.changes:
        _sync_monitor_tags(client, monitor_id, existing.get("tags") or [], tags, index.tags)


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


def _existing_active(existing: dict[str, Any], desired_active: bool) -> bool:
    """Own active state; unknown while the parent group is paused, so treat it as in sync."""
    if existing.get("forceInactive"):
        return desired_active
    return bool(existing.get("active", True))


def _existing_tags(existing: dict[str, Any]) -> dict[str, str]:
    return {
        str(t["name"]): str(t.get("value") or "")
        for t in (existing.get("tags") or [])
        if t.get("name")
    }


def _group_diff(
    group: dict[str, Any], existing: dict[str, Any], state: KumaState, managed_tag: str
) -> dict[str, tuple[Any, Any]]:
    active = bool(group.get("active", True))
    # Tags added to a group by hand are kept: only the managed tag is ours.
    current_tags = _existing_tags(existing)
    return _diff_fields(
        {
            "active": _existing_active(existing, active),
            "description": existing.get("description") or "",
            "parent": _group_name_by_id(state.monitors, existing.get("parent")),
            "tags": current_tags,
        },
        {
            "active": active,
            "description": group.get("description") or "",
            "parent": group.get("parent"),
            "tags": {**current_tags, managed_tag: ""},
        },
    )


def _desired_monitor_tags(monitor: dict[str, Any], managed_tag: str) -> dict[str, str]:
    tags: dict[str, str] = {managed_tag: ""}
    for ref in monitor.get("tags") or []:
        if isinstance(ref, dict):
            tags[str(ref["name"])] = str(ref.get("value") or "")
        else:
            tags[str(ref)] = ""
    return tags


def _monitor_diff(
    monitor: dict[str, Any],
    existing: dict[str, Any],
    state: KumaState,
    index: _Index,
    managed_tag: str,
) -> dict[str, tuple[Any, Any]]:
    active = bool(monitor.get("active", True))
    desired: dict[str, Any] = {
        **{k: v for k, v in monitor.items() if k != "name"},
        "active": active,
        "group": monitor.get("group"),
        "notifications": sorted(set(monitor.get("notifications") or [])),
        "tags": _desired_monitor_tags(monitor, managed_tag),
    }
    if desired.get("accepted_statuscodes"):
        desired["accepted_statuscodes"] = [str(c) for c in desired["accepted_statuscodes"]]
    else:
        desired.pop("accepted_statuscodes", None)

    names_by_id = {str(n["id"]): name for name, n in index.notifications.items()}
    raw_ids = existing.get("notificationIDList") or {}
    enabled = raw_ids if isinstance(raw_ids, list) else [k for k, on in raw_ids.items() if on]
    current = {
        **existing,
        "active": _existing_active(existing, active),
        "group": _group_name_by_id(state.monitors, existing.get("parent")),
        "notifications": sorted(names_by_id[str(i)] for i in enabled if str(i) in names_by_id),
        "tags": _existing_tags(existing),
    }
    return _diff_fields(current, desired)


def _build_monitor_payload(monitor: dict[str, Any], index: _Index) -> dict[str, Any]:
    ignored = {"group", "notifications", "tags", "active"}
    payload = {k: v for k, v in monitor.items() if k not in ignored}
    group = monitor.get("group")
    payload["parent"] = int(index.groups[group]["id"]) if group else None
    payload["notificationIDList"] = {
        str(index.notifications[n]["id"]): True for n in (monitor.get("notifications") or [])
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


def _diff_fields(
    current: dict[str, Any], desired: dict[str, Any], ignored: set[str] | None = None
) -> dict[str, tuple[Any, Any]]:
    return {
        k: (current.get(k), target)
        for k, target in desired.items()
        if k not in (ignored or set()) and current.get(k) != target
    }


def _redact(key: str, val: Any, notification: bool = False) -> Any:
    return "***REDACTED***" if is_secret(key, val, notification) else val
