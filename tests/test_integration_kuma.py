"""Integration tests against a real Uptime Kuma 2.5.13 instance.

Skipped unless UPTIME_KUMA_TEST_URL is set (used in GitHub Actions CI).
"""

import os

import pytest

from uptime_api.auth import AuthConfig
from uptime_api.client import KumaClient
from uptime_api.config import DesiredConfig
from uptime_api.exporter import export_state_to_dict
from uptime_api.planner import apply_plan, build_plan

KUMA_URL = os.environ.get("UPTIME_KUMA_TEST_URL")
pytestmark = pytest.mark.skipif(not KUMA_URL, reason="UPTIME_KUMA_TEST_URL not set")


def test_full_lifecycle_against_real_kuma() -> None:
    username = os.environ.get("UPTIME_KUMA_TEST_USER", "admin")
    password = os.environ.get("UPTIME_KUMA_TEST_PASS", "AdminPass123!")

    # 1. Setup admin if fresh instance
    setup_auth = AuthConfig(url=KUMA_URL)
    client = KumaClient(setup_auth)
    client.connect(authenticate=False)
    try:
        client.setup_admin(username, password)
    except Exception as exc:  # noqa: BLE001
        assert "already" in str(exc).lower() or "setup" in str(exc).lower()
    finally:
        client.disconnect()

    auth = AuthConfig(url=KUMA_URL, username=username, password=password)

    # 2. Create a manual monitor to verify auto-adopt & prune safety
    with KumaClient(auth) as client:
        client.add_monitor({"type": "ping", "name": "manual-keep", "hostname": "127.0.0.1"})
        client.add_monitor({"type": "ping", "name": "manual-adopt", "hostname": "127.0.0.1"})

    cfg = DesiredConfig(
        tags=[{"name": "ci", "color": "#16a34a"}],
        notifications=[
            {
                "name": "ci-webhook",
                "type": "webhook",
                "webhookURL": "http://127.0.0.1:9999/hook",
                "webhookContentType": "json",
            }
        ],
        groups=[{"name": "CI-Group", "description": "Managed group"}],
        monitors=[
            {
                "name": "ci-http",
                "type": "http",
                "url": "http://127.0.0.1:3001",
                "interval": 60,
                "group": "CI-Group",
                "tags": ["ci"],
                "notifications": ["ci-webhook"],
            },
            {
                "name": "manual-adopt",
                "type": "ping",
                "hostname": "127.0.0.1",
                "interval": 60,
            },
        ],
    )

    # 3. First apply
    with KumaClient(auth) as client:
        res1 = apply_plan(client, cfg, prune=False)
        assert res1.has_changes

    # 4. Second plan/apply must be 0 changes (idempotent!)
    with KumaClient(auth) as client:
        plan2 = build_plan(cfg, client.fetch_state(), prune=True)
        assert not plan2.has_changes, f"Expected 0 changes, got: {plan2.to_dict()}"

    # 5. Remove ci-http and run apply --prune -> deletes ci-http, keeps manual-keep
    cfg_pruned = DesiredConfig(
        tags=cfg.tags,
        notifications=cfg.notifications,
        groups=cfg.groups,
        monitors=[cfg.monitors[1]],
    )
    with KumaClient(auth) as client:
        res3 = apply_plan(client, cfg_pruned, prune=True)
        assert any(a.action == "delete" and a.name == "ci-http" for a in res3.actions)
        state = client.fetch_state()
        names = {m["name"] for m in state.monitors.values()}
        assert "manual-keep" in names
        assert "ci-http" not in names

        exported = export_state_to_dict(state)
        assert any(m["name"] == "manual-adopt" for m in exported["monitors"])
