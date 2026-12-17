"""Unit tests for YAML config loading, env substitution, and validation."""

from pathlib import Path

import pytest

from uptime_api.cli import main
from uptime_api.config import load_config
from uptime_api.errors import ConfigError


def test_load_single_file_with_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TG_TOKEN", "bot-secret-123")
    cfg_file = tmp_path / "kuma.yml"
    cfg_file.write_text(
        """
version: 2
tags:
  - name: env:prod
    color: "#16a34a"
notifications:
  - name: telegram-ops
    type: telegram
    telegramBotToken: ${TG_TOKEN}
    telegramChatID: "-100123"
groups:
  - name: Nodes
monitors:
  - name: node-01
    type: ping
    hostname: 10.66.0.1
    group: Nodes
    tags: [env:prod]
    notifications: [telegram-ops]
""",
        encoding="utf-8",
    )
    cfg = load_config(cfg_file)
    assert cfg.notifications[0]["telegramBotToken"] == "bot-secret-123"
    assert cfg.monitors[0]["group"] == "Nodes"


def test_load_directory_merges_files(tmp_path: Path) -> None:
    (tmp_path / "01-base.yml").write_text(
        "tags:\n  - name: core\n    color: '#000000'\ngroups:\n  - name: Core\n",
        encoding="utf-8",
    )
    (tmp_path / "02-monitors.yaml").write_text(
        "monitors:\n  - name: app-1\n    type: http\n    url: https://example.com\n    group: Core\n    tags: [core]\n",
        encoding="utf-8",
    )
    cfg = load_config(tmp_path)
    assert len(cfg.tags) == 1
    assert len(cfg.groups) == 1
    assert len(cfg.monitors) == 1


def test_missing_env_var_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MISSING_VAR", raising=False)
    cfg_file = tmp_path / "kuma.yml"
    cfg_file.write_text(
        "notifications:\n  - name: n1\n    type: telegram\n    telegramBotToken: ${MISSING_VAR}\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="MISSING_VAR"):
        load_config(cfg_file)


def test_unknown_reference_raises(tmp_path: Path) -> None:
    cfg_file = tmp_path / "kuma.yml"
    cfg_file.write_text(
        "monitors:\n  - name: m1\n    type: ping\n    hostname: 1.1.1.1\n    group: Nope\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="unknown group 'Nope'"):
        load_config(cfg_file)


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("monitors: [{name: a, type: ping, intervall: 60}]", "intervall"),
        ("groups: [{name: a, weight: 1}]", "weight"),
        ("groups: [{name: a, parent: b}, {name: b, parent: a}]", "cycle"),
        ("monitors: [{name: 123, type: ping}]", "string"),
    ],
)
def test_rejects_invalid_config(tmp_path: Path, body: str, message: str) -> None:
    path = tmp_path / "kuma.yml"
    path.write_text(body, encoding="utf-8")
    with pytest.raises(ConfigError, match=message):
        load_config(path)


def test_numeric_fields_from_env_become_int(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SSH_PORT", "2222")
    path = tmp_path / "kuma.yml"
    path.write_text("monitors: [{name: a, type: port, hostname: h, port: '${SSH_PORT}'}]", encoding="utf-8")
    assert load_config(path).monitors[0]["port"] == 2222


def test_usage_error_exits_1_not_2() -> None:
    with pytest.raises(SystemExit) as exc:
        main(["plan"])
    assert exc.value.code == 1
