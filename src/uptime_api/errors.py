"""Custom exceptions for uptime-api."""


class UptimeApiError(Exception):
    """Base exception for uptime-api."""


class ConfigError(UptimeApiError):
    """Invalid YAML configuration, missing env var, or broken reference."""


class AuthError(UptimeApiError):
    """Authentication or setup failure against Uptime Kuma."""


class DuplicateNameError(UptimeApiError):
    """Duplicate resource name detected on Uptime Kuma or in config."""


class KumaApiError(UptimeApiError):
    """Socket.IO transport or RPC error from Uptime Kuma."""
