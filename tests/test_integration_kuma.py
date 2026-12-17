"""Integration tests against a real Uptime Kuma instance (1.23.x or 2.x).

Skipped unless UPTIME_KUMA_TEST_URL is set. They create and delete monitors: point them
at a throwaway instance only.
"""

import json
import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from uptime_api.auth import AuthConfig
from uptime_api.cli import main
from uptime_api.client import KumaClient
from uptime_api.errors import AuthError

KUMA_URL = os.environ.get("UPTIME_KUMA_TEST_URL", "")
USERNAME = os.environ.get("UPTIME_KUMA_TEST_USER", "admin")
PASSWORD = os.environ.get("UPTIME_KUMA_TEST_PASS", "AdminPass123!")
pytestmark = pytest.mark.skipif(not KUMA_URL, reason="UPTIME_KUMA_TEST_URL not set")

FULL = """
tags: [{name: ci, color: "#16a34a"}]
notifications:
  - {name: ci-webhook, type: webhook, webhookURL: "${CI_HOOK}", webhookContentType: json}
groups:
  - {name: CI, description: Top}
  - {name: CI child, parent: CI}
  - {name: CI paused, active: false}
monitors:
  - name: ci-http
    type: http
    url: http://127.0.0.1:3001
    group: CI child
    tags: [{name: ci, value: web}]
    notifications: [ci-webhook]
    expiryNotification: true
    accepted_statuscodes: [200-299, 302]
  - {name: ci-tcp, type: port, hostname: 127.0.0.1, port: 3001, interval: 120, active: false}
  - {name: ci-in-paused, type: ping, hostname: 127.0.0.1, group: CI paused}
  - {name: manual-adopt, type: ping, hostname: 127.0.0.1, interval: 90}
"""


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[KumaClient]:
    """Clean, logged-in instance; credentials exported for the CLI."""
    monkeypatch.setenv("UPTIME_KUMA_URL", KUMA_URL)
    monkeypatch.setenv("CI_HOOK", "http://127.0.0.1:9999/s3cret")

    setup = KumaClient(AuthConfig(url=KUMA_URL))
    setup.connect(authenticate=False)
    try:
        setup.setup_admin(USERNAME, PASSWORD)
    except AuthError as exc:
        assert "has been initialized" in str(exc)
    finally:
        setup.disconnect()

    with KumaClient(AuthConfig(url=KUMA_URL, username=USERNAME, password=PASSWORD)) as kuma:
        # Kuma allows 20 password logins a minute; the CLI calls below reuse this session's token.
        assert kuma.token
        monkeypatch.setenv("UPTIME_KUMA_TOKEN", kuma.token)
        state = kuma.fetch_state()
        for monitor_id in state.monitors:
            kuma.delete_monitor(monitor_id)
        for tag in state.tags:
            kuma.delete_tag(tag["id"])
        for notification in state.notifications:
            kuma.delete_notification(notification["id"])
        yield kuma


def _by_name(kuma: KumaClient) -> dict[str, dict]:
    return {m["name"]: m for m in kuma.fetch_state().monitors.values()}


def _run(capsys: pytest.CaptureFixture[str], command: str, path: Path) -> tuple[int, dict]:
    code = main([command, "-f", str(path), "--prune", "--detailed-exitcode", "--json"])
    return code, json.loads(capsys.readouterr().out)


def test_full_lifecycle(
    client: KumaClient, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    client.add_monitor({"type": "ping", "name": "manual-keep", "hostname": "127.0.0.1"})
    client.add_monitor({"type": "group", "name": "manual-group"})
    client.add_monitor(
        {"type": "ping", "name": "manual-adopt", "hostname": "127.0.0.1", "packetSize": 99}
    )
    path = tmp_path / "kuma.yml"
    path.write_text(FULL, encoding="utf-8")

    # plan changes nothing
    code, _ = _run(capsys, "plan", path)
    assert code == 2
    assert set(_by_name(client)) == {"manual-keep", "manual-group", "manual-adopt"}

    # apply, then plan and apply again: 0 changes
    code, _ = _run(capsys, "apply", path)
    assert code == 2
    for command in ("plan", "apply"):
        code, out = _run(capsys, command, path)
        assert (code, out["actions"]) == (0, [])

    live = _by_name(client)
    assert live["ci-http"]["parent"] == live["CI child"]["id"]
    assert live["CI child"]["parent"] == live["CI"]["id"]
    assert live["ci-http"]["accepted_statuscodes"] == ["200-299", "302"]
    assert len(live["ci-http"]["notificationIDList"]) == 1
    assert live["ci-tcp"]["active"] is False
    # adopted, updated, and the field absent from YAML survived the edit
    assert (live["manual-adopt"]["interval"], live["manual-adopt"]["packetSize"]) == (90, 99)

    # updates, unpausing a group included, converge in one apply
    changed = (
        FULL.replace("interval: 120, active: false", "interval: 180")
        .replace("CI paused, active: false", "CI paused")
        .replace("value: web", "value: api")
        .replace("parent: CI}", "parent: CI, description: moved}")
    )
    path.write_text(changed, encoding="utf-8")
    code, out = _run(capsys, "apply", path)
    assert (code, out["summary"]) == (2, {"create": 0, "update": 4, "delete": 0})
    code, out = _run(capsys, "plan", path)
    assert (code, out["actions"]) == (0, [])
    live = _by_name(client)
    assert (live["ci-tcp"]["active"], live["ci-tcp"]["interval"]) == (True, 180)
    assert live["ci-in-paused"]["active"] is True

    # an empty config with --prune removes what we own, and only that
    path.write_text("monitors: []", encoding="utf-8")
    _run(capsys, "apply", path)
    assert set(_by_name(client)) == {"manual-keep", "manual-group"}


def test_export_masks_secrets_and_round_trips(
    client: KumaClient, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "kuma.yml"
    path.write_text(FULL, encoding="utf-8")
    _run(capsys, "apply", path)

    exported = tmp_path / "export.yml"
    assert main(["export", "-o", str(exported)]) == 0
    capsys.readouterr()
    text = exported.read_text(encoding="utf-8")
    assert "s3cret" not in text
    assert "${KUMA_CI_WEBHOOK_WEBHOOK_URL}" in text

    monkeypatch.setenv("KUMA_CI_WEBHOOK_WEBHOOK_URL", os.environ["CI_HOOK"])
    code, out = _run(capsys, "plan", exported)
    assert (code, out["actions"]) == (0, [])


def test_kuma_2_only_field_is_rejected_on_kuma_1(
    client: KumaClient, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "kuma.yml"
    path.write_text(
        "monitors: [{name: p, type: ping, hostname: 127.0.0.1, ping_count: 2}]", encoding="utf-8"
    )
    code, out = _run(capsys, "plan", path)
    if client.fetch_state().server_major == 1:
        assert code == 1
        assert "ping_count" in out["error"]
    else:
        assert code == 2


def test_wrong_password_is_reported(client: KumaClient) -> None:
    with pytest.raises(AuthError), KumaClient(
        AuthConfig(url=KUMA_URL, username=USERNAME, password="wrong")
    ):
        pass
