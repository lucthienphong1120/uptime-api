"""Authentication layer for Uptime Kuma 1.23.x and 2.x Socket.IO API.

Uptime Kuma 3.x replaced these events with cookie and API key auth and is not supported.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

import socketio

from .errors import AuthError


@dataclass(frozen=True)
class AuthConfig:
    """Connection and authentication settings."""

    url: str
    username: str | None = None
    password: str | None = None
    token: str | None = None
    totp_token: str | None = None
    timeout: float = 15.0

    @classmethod
    def from_env_and_args(
        cls,
        url: str | None = None,
        username: str | None = None,
        password: str | None = None,
        token: str | None = None,
        totp_token: str | None = None,
        timeout: float = 15.0,
    ) -> AuthConfig:
        """Build AuthConfig from CLI overrides falling back to environment variables."""
        resolved_url = (url or os.environ.get("UPTIME_KUMA_URL") or "").strip().rstrip("/")
        if not resolved_url:
            raise AuthError("Missing Uptime Kuma URL (--url or UPTIME_KUMA_URL).")

        return cls(
            url=resolved_url,
            username=username if username is not None else os.environ.get("UPTIME_KUMA_USERNAME"),
            password=password if password is not None else os.environ.get("UPTIME_KUMA_PASSWORD"),
            token=token if token is not None else os.environ.get("UPTIME_KUMA_TOKEN"),
            totp_token=(
                totp_token if totp_token is not None else os.environ.get("UPTIME_KUMA_2FA_TOKEN")
            ),
            timeout=timeout,
        )


def _call(sio: socketio.Client, event: str, data: Any, timeout: float) -> dict[str, Any]:
    try:
        return sio.call(event, data, timeout=timeout) or {}
    except socketio.exceptions.SocketIOError as exc:
        reason = str(exc) or type(exc).__name__
        raise AuthError(f"Socket.IO call '{event}' failed: {reason}") from exc


def authenticate_v2(sio: socketio.Client, auth: AuthConfig) -> str | None:
    """Authenticate an already-connected Socket.IO client against Uptime Kuma 1.23.x and 2.x.

    Returns the JWT token when login succeeds with username/password, or None when
    logged in via an existing JWT token.
    """
    if auth.token:
        resp: dict[str, Any] = _call(sio, "loginByToken", auth.token, auth.timeout)
        if not resp or not resp.get("ok"):
            msg = (resp or {}).get("msg", "loginByToken failed")
            raise AuthError(f"Token authentication failed: {msg}")
        return auth.token

    if not auth.username or not auth.password:
        raise AuthError(
            "Missing credentials: provide --token / UPTIME_KUMA_TOKEN "
            "or --username + --password (UPTIME_KUMA_USERNAME / UPTIME_KUMA_PASSWORD)."
        )

    payload: dict[str, Any] = {
        "username": auth.username,
        "password": auth.password,
    }
    if auth.totp_token:
        payload["token"] = auth.totp_token

    resp = _call(sio, "login", payload, auth.timeout)
    if not resp or not resp.get("ok"):
        if resp and resp.get("tokenRequired"):
            raise AuthError("2FA token required (--2fa-token or UPTIME_KUMA_2FA_TOKEN).")
        msg = (resp or {}).get("msg", "login failed")
        raise AuthError(f"Login failed: {msg}")
    return resp.get("token")


def setup_admin_v2(sio: socketio.Client, username: str, password: str, timeout: float = 15.0) -> None:
    """Create the initial admin account on a fresh Uptime Kuma 1.23.x and 2.x instance."""
    resp: dict[str, Any] = _call(sio, "setup", (username, password), timeout)
    if not resp or not resp.get("ok"):
        msg = (resp or {}).get("msg", "setup failed")
        raise AuthError(f"Initial admin setup failed: {msg}")
