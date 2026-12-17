"""Thin Socket.IO client for Uptime Kuma 1.23.x and 2.x."""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from typing import Any

import socketio

from .auth import AuthConfig, authenticate_v2, setup_admin_v2
from .errors import KumaApiError


@dataclass
class KumaState:
    """Snapshot of resources on an Uptime Kuma instance."""

    monitors: dict[int, dict[str, Any]] = field(default_factory=dict)
    notifications: list[dict[str, Any]] = field(default_factory=list)
    tags: list[dict[str, Any]] = field(default_factory=list)
    info: dict[str, Any] = field(default_factory=dict)

    @property
    def server_major(self) -> int | None:
        """Major version of the server, or None when it is not known."""
        version = _parse_version(self.info.get("version"))
        return version[0] if version else None


class KumaClient:
    """Context-managed Socket.IO client for Uptime Kuma 1.23.x and 2.x."""

    def __init__(self, auth: AuthConfig) -> None:
        self.auth = auth
        self.token: str | None = None
        self._sio = socketio.Client(
            logger=False, engineio_logger=False, reconnection=False
        )
        self._state = KumaState()
        self._monitor_event = threading.Event()
        self._notify_event = threading.Event()
        self._ready_event = threading.Event()
        self._version_event = threading.Event()
        self._register_handlers()

    def _register_handlers(self) -> None:
        @self._sio.on("monitorList")
        def _on_monitor_list(data: dict[str, Any]) -> None:
            parsed: dict[int, dict[str, Any]] = {}
            for k, v in (data or {}).items():
                parsed[int(k)] = v
            self._state.monitors = parsed
            self._monitor_event.set()

        @self._sio.on("notificationList")
        def _on_notification_list(data: list[dict[str, Any]]) -> None:
            self._state.notifications = list(data or [])
            self._notify_event.set()

        @self._sio.on("info")
        def _on_info(data: dict[str, Any]) -> None:
            self._state.info = dict(data or {})
            self._ready_event.set()
            # The version is only sent after login.
            if self._state.info.get("version"):
                self._version_event.set()

    def __enter__(self) -> KumaClient:  # noqa: PYI034
        self.connect()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.disconnect()

    def connect(self, authenticate: bool = True) -> None:
        """Connect to Uptime Kuma and optionally authenticate."""
        try:
            self._sio.connect(
                self.auth.url,
                transports=["websocket", "polling"],
                wait_timeout=self.auth.timeout,
            )
        except Exception as exc:
            raise KumaApiError(f"Failed to connect to {self.auth.url}: {exc}") from exc

        try:
            # Kuma registers its event handlers only after sending "info"; anything emitted
            # earlier is dropped without a reply.
            self._wait(self._ready_event, "info")
            if authenticate:
                self.token = authenticate_v2(self._sio, self.auth)
                self._wait(self._monitor_event, "monitorList")
                self._wait(self._notify_event, "notificationList")
                self._wait(self._version_event, "info")
                _check_server_version(self._state.info["version"])
        except Exception:
            self.disconnect()
            raise

    def _wait(self, event: threading.Event, name: str) -> None:
        """Wait for a server push; never go on with a missing (empty) snapshot."""
        if not event.wait(timeout=self.auth.timeout):
            raise KumaApiError(f"Timed out waiting for '{name}' from Uptime Kuma.")

    def disconnect(self) -> None:
        """Disconnect if connected."""
        if self._sio.connected:
            self._sio.disconnect()

    def setup_admin(self, username: str, password: str) -> None:
        """Create initial admin account on a fresh Kuma instance."""
        setup_admin_v2(self._sio, username, password, timeout=self.auth.timeout)

    def _call(self, event: str, data: Any = None) -> dict[str, Any]:
        """Invoke a Socket.IO RPC event and validate `{ok: True}` response."""
        try:
            resp = (
                self._sio.call(event, timeout=self.auth.timeout)
                if data is None
                else self._sio.call(event, data, timeout=self.auth.timeout)
            )
        except Exception as exc:
            raise KumaApiError(f"Socket.IO call '{event}' failed: {exc}") from exc

        if not isinstance(resp, dict) or not resp.get("ok"):
            msg = resp.get("msg", resp) if isinstance(resp, dict) else resp
            raise KumaApiError(f"Uptime Kuma '{event}' error: {msg}")
        return resp

    def fetch_state(self) -> KumaState:
        """Return current monitors, notifications, tags, and server info."""
        self._monitor_event.clear()
        self._call("getMonitorList")
        self._wait(self._monitor_event, "monitorList")
        tags_resp = self._call("getTags")
        self._state.tags = list(tags_resp.get("tags") or [])
        return KumaState(
            monitors=dict(self._state.monitors),
            notifications=list(self._state.notifications),
            tags=list(self._state.tags),
            info=dict(self._state.info),
        )

    def get_monitor(self, monitor_id: int) -> dict[str, Any]:
        """Fetch full monitor object by ID."""
        resp = self._call("getMonitor", monitor_id)
        return dict(resp["monitor"])

    def add_monitor(self, payload: dict[str, Any]) -> int:
        """Create a monitor or group and return its new ID."""
        data = _normalize_monitor_payload(payload, self._state.server_major)
        resp = self._call("add", data)
        return int(resp["monitorID"])

    def edit_monitor(self, monitor_id: int, patch: dict[str, Any]) -> int:
        """Merge patch with existing monitor from getMonitor and call editMonitor."""
        current = self.get_monitor(monitor_id)
        merged = {**current, **patch, "id": monitor_id}
        data = _normalize_monitor_payload(merged, self._state.server_major)
        resp = self._call("editMonitor", data)
        return int(resp.get("monitorID", monitor_id))

    def delete_monitor(self, monitor_id: int) -> None:
        """Delete a monitor or group by ID."""
        self._call("deleteMonitor", monitor_id)

    def set_monitor_active(self, monitor_id: int, active: bool) -> None:
        """Pause or resume a monitor."""
        event = "resumeMonitor" if active else "pauseMonitor"
        self._call(event, monitor_id)

    def add_tag(self, name: str, color: str) -> dict[str, Any]:
        """Create a tag."""
        resp = self._call("addTag", {"name": name, "color": color})
        return dict(resp["tag"])

    def edit_tag(self, tag_id: int, name: str, color: str) -> dict[str, Any]:
        """Update a tag."""
        resp = self._call("editTag", {"id": tag_id, "name": name, "color": color})
        return dict(resp["tag"])

    def delete_tag(self, tag_id: int) -> None:
        """Delete a tag."""
        self._call("deleteTag", tag_id)

    def add_monitor_tag(self, tag_id: int, monitor_id: int, value: str = "") -> None:
        """Attach a tag to a monitor."""
        self._call("addMonitorTag", (tag_id, monitor_id, value))

    def delete_monitor_tag(self, tag_id: int, monitor_id: int, value: str = "") -> None:
        """Detach a tag from a monitor."""
        self._call("deleteMonitorTag", (tag_id, monitor_id, value))

    def save_notification(
        self, payload: dict[str, Any], notification_id: int | None = None
    ) -> int:
        """Create or update a notification (pass notification_id to update)."""
        data = {"applyExisting": False, **payload}
        resp = self._call("addNotification", (data, notification_id))
        return int(resp["id"])

    def delete_notification(self, notification_id: int) -> None:
        """Delete a notification by ID."""
        self._call("deleteNotification", notification_id)


def _parse_version(raw: Any) -> tuple[int, int] | None:
    match = re.match(r"(\d+)\.(\d+)", str(raw or ""))
    return (int(match[1]), int(match[2])) if match else None


def _check_server_version(raw: Any) -> None:
    version = _parse_version(raw)
    if version is None or not (1, 23) <= version < (3, 0):
        raise KumaApiError(f"Unsupported Uptime Kuma version {raw}; supported: 1.23.x and 2.x.")


def _normalize_monitor_payload(payload: dict[str, Any], server_major: int | None) -> dict[str, Any]:
    """Ensure required fields have valid types before add/editMonitor."""
    data = dict(payload)
    data.setdefault("interval", 60)
    data.setdefault("retryInterval", 60)
    data.setdefault("resendInterval", 0)
    data.setdefault("maxretries", 0)
    data.setdefault("timeout", 48)
    # NOT NULL on Kuma 2.x, an unknown column on 1.x.
    if server_major != 1 and data.get("conditions") is None:
        data["conditions"] = []

    raw_codes = data.get("accepted_statuscodes")
    if not raw_codes:
        data["accepted_statuscodes"] = ["200-299"]
    else:
        data["accepted_statuscodes"] = [str(code) for code in raw_codes]

    notif = data.get("notificationIDList")
    if notif is None:
        data["notificationIDList"] = {}
    elif isinstance(notif, list):
        data["notificationIDList"] = {str(nid): True for nid in notif}
    elif isinstance(notif, dict):
        data["notificationIDList"] = {str(k): bool(v) for k, v in notif.items() if v}

    return data
