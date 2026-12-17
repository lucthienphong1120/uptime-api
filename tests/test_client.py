"""Unit tests for server version handling."""

import pytest

from uptime_api.client import KumaState, _check_server_version, _normalize_monitor_payload
from uptime_api.config import DesiredConfig
from uptime_api.errors import ConfigError, KumaApiError
from uptime_api.planner import build_plan


@pytest.mark.parametrize("version", ["1.23.0", "1.23.17", "2.0.0", "2.5.13"])
def test_supported_versions(version: str) -> None:
    _check_server_version(version)


@pytest.mark.parametrize("version", ["1.22.1", "3.0.0-beta.4", "", None])
def test_unsupported_versions(version: str | None) -> None:
    with pytest.raises(KumaApiError, match="Unsupported"):
        _check_server_version(version)


def test_conditions_only_sent_to_kuma_2() -> None:
    assert "conditions" not in _normalize_monitor_payload({"type": "group"}, 1)
    assert _normalize_monitor_payload({"type": "group"}, 2)["conditions"] == []


def test_kuma_2_fields_rejected_on_kuma_1() -> None:
    cfg = DesiredConfig(monitors=[{"name": "a", "type": "ping", "ping_count": 2}])
    with pytest.raises(ConfigError, match="ping_count"):
        build_plan(cfg, KumaState(info={"version": "1.23.17"}))
    assert build_plan(cfg, KumaState(info={"version": "2.5.13"})).has_changes
