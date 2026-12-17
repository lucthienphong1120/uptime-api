"""YAML configuration loader, env substitution, and validation."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .errors import ConfigError
from .fields import GROUP_KEYS, INT_FIELDS, MONITOR_KEYS

DEFAULT_MANAGED_TAG = "managed-by:uptime-api"
DEFAULT_MANAGED_TAG_COLOR = "#2563eb"
_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
_ALLOWED_TOP_KEYS = {"version", "managed_tag", "tags", "notifications", "groups", "monitors"}


@dataclass
class DesiredConfig:
    """Validated declarative configuration."""

    managed_tag: str = DEFAULT_MANAGED_TAG
    tags: list[dict[str, Any]] = field(default_factory=list)
    notifications: list[dict[str, Any]] = field(default_factory=list)
    groups: list[dict[str, Any]] = field(default_factory=list)
    monitors: list[dict[str, Any]] = field(default_factory=list)


def load_config(path: str | Path) -> DesiredConfig:
    """Load and validate YAML config from a file or directory of *.yml/*.yaml files."""
    target = Path(path)
    if not target.exists():
        raise ConfigError(f"Config path does not exist: {target}")

    files = _collect_yaml_files(target)
    if not files:
        raise ConfigError(f"No YAML files found in: {target}")

    merged: dict[str, Any] = {
        "managed_tag": DEFAULT_MANAGED_TAG,
        "tags": [],
        "notifications": [],
        "groups": [],
        "monitors": [],
    }
    managed_tag_set = False

    for file_path in files:
        raw = _read_yaml_file(file_path)
        if not raw:
            continue
        unknown = set(raw.keys()) - _ALLOWED_TOP_KEYS
        if unknown:
            raise ConfigError(f"Unknown top-level keys {sorted(unknown)} in {file_path}")

        if "managed_tag" in raw:
            tag_val = str(raw["managed_tag"]).strip()
            if managed_tag_set and tag_val != merged["managed_tag"]:
                raise ConfigError(f"Conflicting 'managed_tag' in {file_path}")
            merged["managed_tag"] = tag_val
            managed_tag_set = True

        for section in ("tags", "notifications", "groups", "monitors"):
            items = raw.get(section)
            if items is None:
                continue
            if not isinstance(items, list):
                raise ConfigError(f"Section '{section}' must be a list in {file_path}")
            merged[section].extend(items)

    resolved = _substitute_env(merged)
    config = DesiredConfig(
        managed_tag=resolved["managed_tag"],
        tags=resolved["tags"],
        notifications=resolved["notifications"],
        groups=resolved["groups"],
        monitors=resolved["monitors"],
    )
    validate_config(config)
    return config


def validate_config(config: DesiredConfig) -> None:
    """Validate uniqueness and cross-references within DesiredConfig."""
    if not config.managed_tag:
        raise ConfigError("'managed_tag' must not be empty.")

    tag_names = _index_unique(config.tags, "tags", required_fields=("name",))
    for tag in config.tags:
        tag.setdefault("color", "#4b5563")

    notif_names = _index_unique(config.notifications, "notifications", required_fields=("name", "type"))
    group_names = _index_unique(config.groups, "groups", required_fields=("name",))
    _index_unique(config.monitors, "monitors", required_fields=("name", "type"))

    for group in config.groups:
        _reject_unknown_keys(group, GROUP_KEYS, "Group")
        parent = group.get("parent")
        if parent and parent not in group_names:
            raise ConfigError(f"Group '{group['name']}' references unknown parent '{parent}'.")
        if parent == group["name"]:
            raise ConfigError(f"Group '{group['name']}' cannot be its own parent.")
    _reject_group_cycles(config.groups)

    for monitor in config.monitors:
        name = monitor["name"]
        _reject_unknown_keys(monitor, MONITOR_KEYS, "Monitor")
        for key in INT_FIELDS & monitor.keys():
            # ${ENV_VAR} always yields a string; Kuma stores these as numbers.
            if isinstance(monitor[key], str) and monitor[key].isdigit():
                monitor[key] = int(monitor[key])
        codes = monitor.get("accepted_statuscodes")
        if codes is not None and not isinstance(codes, list):
            raise ConfigError(f"Monitor '{name}': 'accepted_statuscodes' must be a list.")
        if monitor["type"] == "group":
            raise ConfigError(
                f"Monitor '{name}' has type 'group'; define groups in the 'groups' section instead."
            )
        group = monitor.get("group")
        if group and group not in group_names:
            raise ConfigError(f"Monitor '{name}' references unknown group '{group}'.")

        for notif_name in monitor.get("notifications") or []:
            if notif_name not in notif_names:
                raise ConfigError(
                    f"Monitor '{name}' references unknown notification '{notif_name}'."
                )

        for tag_ref in monitor.get("tags") or []:
            tag_name = tag_ref["name"] if isinstance(tag_ref, dict) else str(tag_ref)
            if tag_name != config.managed_tag and tag_name not in tag_names:
                raise ConfigError(f"Monitor '{name}' references unknown tag '{tag_name}'.")


def _reject_unknown_keys(item: dict[str, Any], allowed: frozenset[str], kind: str) -> None:
    unknown = sorted(str(k) for k in item.keys() - allowed)
    if unknown:
        raise ConfigError(f"{kind} '{item['name']}' has unknown field(s): {', '.join(unknown)}.")


def _reject_group_cycles(groups: list[dict[str, Any]]) -> None:
    parents = {g["name"]: g.get("parent") for g in groups}
    for name, parent in parents.items():
        seen = {name}
        current = parent
        while current:
            if current in seen:
                raise ConfigError(f"Group '{name}' is part of a parent cycle.")
            seen.add(current)
            current = parents[current]


def _collect_yaml_files(target: Path) -> list[Path]:
    if target.is_file():
        return [target]
    files = sorted(
        p for p in target.iterdir() if p.is_file() and p.suffix.lower() in {".yml", ".yaml"}
    )
    return files


def _read_yaml_file(file_path: Path) -> dict[str, Any]:
    try:
        text = file_path.read_text(encoding="utf-8")
        data = yaml.safe_load(text)
    except Exception as exc:
        raise ConfigError(f"Failed to parse YAML {file_path}: {exc}") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError(f"Top-level YAML in {file_path} must be a mapping.")
    return data


def _substitute_env(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _substitute_env(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_substitute_env(item) for item in obj]
    if isinstance(obj, str):
        def _replace(match: re.Match[str]) -> str:
            var_name, default = match.group(1), match.group(2)
            if var_name in os.environ:
                return os.environ[var_name]
            if default is not None:
                return default
            raise ConfigError(f"Environment variable '${{{var_name}}}' is not set.")

        return _ENV_PATTERN.sub(_replace, obj)
    return obj


def _index_unique(
    items: list[dict[str, Any]], section: str, required_fields: tuple[str, ...]
) -> set[str]:
    seen: set[str] = set()
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise ConfigError(f"Item #{idx} in '{section}' must be a mapping.")
        for req in required_fields:
            if not item.get(req):
                raise ConfigError(f"Item #{idx} in '{section}' is missing required field '{req}'.")
        name = item["name"]
        if not isinstance(name, str):
            raise ConfigError(f"Name {name!r} in '{section}' must be a string; quote it.")
        if name in seen:
            raise ConfigError(f"Duplicate name '{name}' in '{section}'.")
        seen.add(name)
    return seen
