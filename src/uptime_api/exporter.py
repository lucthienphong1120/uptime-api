"""Export live Uptime Kuma state or convert v1 JSON exports to v2 YAML."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from .client import KumaState
from .config import DEFAULT_MANAGED_TAG

_SECRET_ENV_HINTS = {
    "telegramBotToken": "${TELEGRAM_BOT_TOKEN}",
    "telegramChatID": "${TELEGRAM_CHAT_ID}",
    "password": "${MONITOR_PASSWORD}",
    "smtpPass": "${SMTP_PASSWORD}",
    "discordWebhookUrl": "${DISCORD_WEBHOOK_URL}",
    "slackWebhookURL": "${SLACK_WEBHOOK_URL}",
    "webhookURL": "${WEBHOOK_URL}",
    "pushToken": "${PUSH_TOKEN}",
    "apiKey": "${API_KEY}",
    "token": "${TOKEN}",
    "authPass": "${AUTH_PASSWORD}",
    "basic_auth_pass": "${BASIC_AUTH_PASSWORD}",
    "tlsKey": "${TLS_KEY}",
    "oauth_client_secret": "${OAUTH_CLIENT_SECRET}",
}

_MONITOR_EXPORT_FIELDS = (
    "type",
    "active",
    "url",
    "hostname",
    "port",
    "method",
    "interval",
    "retryInterval",
    "resendInterval",
    "maxretries",
    "timeout",
    "ignoreTls",
    "expiryNotification",
    "upsideDown",
    "accepted_statuscodes",
    "keyword",
    "dns_resolve_type",
    "dns_resolve_server",
    "description",
    "basic_auth_user",
    "basic_auth_pass",
    "headers",
    "body",
)


def export_state_to_dict(
    state: KumaState,
    reveal_secrets: bool = False,
    managed_tag: str = DEFAULT_MANAGED_TAG,
) -> dict[str, Any]:
    """Convert a KumaState snapshot into a v2 YAML-compatible dict."""
    tags_out = [
        {"name": t["name"], "color": t.get("color", "#4b5563")}
        for t in sorted(state.tags, key=lambda x: str(x.get("name", "")))
        if t.get("name")
    ]

    notif_id_to_name: dict[str, str] = {}
    notifications_out: list[dict[str, Any]] = []
    for n in sorted(state.notifications, key=lambda x: str(x.get("name", ""))):
        nid = str(n.get("id", ""))
        name = str(n.get("name", ""))
        if nid and name:
            notif_id_to_name[nid] = name
        cfg = _parse_notif_cfg(n)
        entry: dict[str, Any] = {
            "name": name,
            "type": cfg.get("type") or n.get("type") or "",
            "isDefault": bool(n.get("isDefault", cfg.get("isDefault", False))),
            "applyExisting": bool(n.get("applyExisting", cfg.get("applyExisting", False))),
        }
        for k, v in cfg.items():
            if k in {"name", "type", "isDefault", "applyExisting"}:
                continue
            entry[k] = v if reveal_secrets else _mask_secret(k, v)
        notifications_out.append(entry)

    group_id_to_name = {
        int(m["id"]): str(m["name"])
        for m in state.monitors.values()
        if m.get("type") == "group" and m.get("name")
    }
    groups_out: list[dict[str, Any]] = []
    monitors_out: list[dict[str, Any]] = []

    for m in sorted(state.monitors.values(), key=lambda x: str(x.get("name", ""))):
        if m.get("type") == "group":
            grp: dict[str, Any] = {
                "name": m["name"],
                "active": bool(m.get("active", True)),
            }
            if m.get("description"):
                grp["description"] = m["description"]
            if m.get("parent") is not None and int(m["parent"]) in group_id_to_name:
                grp["parent"] = group_id_to_name[int(m["parent"])]
            groups_out.append(grp)
        else:
            monitors_out.append(
                _export_monitor(m, group_id_to_name, notif_id_to_name, reveal_secrets, managed_tag)
            )

    return {
        "version": 2,
        "managed_tag": managed_tag,
        "tags": tags_out,
        "notifications": notifications_out,
        "groups": groups_out,
        "monitors": monitors_out,
    }


def dump_yaml(data: dict[str, Any]) -> str:
    """Serialize exported dict as clean YAML."""
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, default_flow_style=False)


def convert_v1_files(
    monitors_file: str | Path | None = None,
    tags_file: str | Path | None = None,
    notify_file: str | Path | None = None,
    reveal_secrets: bool = False,
) -> dict[str, Any]:
    """Convert v1 JSON export files into a v2 YAML-compatible dict."""
    tags_raw = _load_json_list(tags_file)
    notifs_raw = _load_json_list(notify_file)
    monitors_raw = _load_json_list(monitors_file)

    state = KumaState(
        tags=tags_raw,
        notifications=notifs_raw,
        monitors={int(m["id"]): m for m in monitors_raw if "id" in m},
    )
    return export_state_to_dict(state, reveal_secrets=reveal_secrets)


def _export_monitor(
    m: dict[str, Any],
    group_id_to_name: dict[int, str],
    notif_id_to_name: dict[str, str],
    reveal_secrets: bool,
    managed_tag: str,
) -> dict[str, Any]:
    item: dict[str, Any] = {"name": m["name"]}
    for key in _MONITOR_EXPORT_FIELDS:
        val = m.get(key)
        if val is None or val == "":
            continue
        if key == "active" or key in {"ignoreTls", "expiryNotification", "upsideDown"}:
            item[key] = bool(val)
        elif key == "accepted_statuscodes" and isinstance(val, list):
            item[key] = [str(c) for c in val]
        else:
            item[key] = val if reveal_secrets else _mask_secret(key, val)

    parent_id = m.get("parent")
    if parent_id is not None and int(parent_id) in group_id_to_name:
        item["group"] = group_id_to_name[int(parent_id)]

    notif_list = m.get("notificationIDList") or {}
    if isinstance(notif_list, list):
        notif_names = [notif_id_to_name[str(i)] for i in notif_list if str(i) in notif_id_to_name]
    else:
        notif_names = [
            notif_id_to_name[str(k)]
            for k, enabled in notif_list.items()
            if enabled and str(k) in notif_id_to_name
        ]
    if notif_names:
        item["notifications"] = sorted(notif_names)

    tag_entries = []
    for t in m.get("tags") or []:
        tname = t.get("name")
        if not tname or tname == managed_tag:
            continue
        tval = t.get("value")
        tag_entries.append({"name": tname, "value": tval} if tval else tname)
    if tag_entries:
        item["tags"] = tag_entries

    return item


def _parse_notif_cfg(n: dict[str, Any]) -> dict[str, Any]:
    raw = n.get("config")
    if isinstance(raw, str):
        try:
            return dict(json.loads(raw))
        except json.JSONDecodeError:
            return {}
    if isinstance(raw, dict):
        return dict(raw)
    return {k: v for k, v in n.items() if k not in {"id", "userId"}}


def _mask_secret(key: str, val: Any) -> Any:
    if key in _SECRET_ENV_HINTS and val not in (None, ""):
        return _SECRET_ENV_HINTS[key]
    return val


def _load_json_list(path: str | Path | None) -> list[dict[str, Any]]:
    if not path:
        return []
    p = Path(path)
    if not p.exists():
        return []
    data = json.loads(p.read_text(encoding="utf-8"))
    return list(data) if isinstance(data, list) else []
