"""Command-line interface for uptime-api."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import NoReturn

from . import __version__
from .auth import AuthConfig
from .client import KumaClient
from .config import DEFAULT_MANAGED_TAG, load_config
from .errors import UptimeApiError
from .exporter import convert_v1_files, dump_yaml, export_state_to_dict
from .planner import PlanResult, apply_plan, build_plan


class _Parser(argparse.ArgumentParser):
    """Exit 1 on usage errors: 2 means "changes" with --detailed-exitcode."""

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(1, f"{self.prog}: error: {message}\n")


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="uptime-api",
        description="Declarative IaC CLI for Uptime Kuma 1.23.x and 2.x",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    sub = parser.add_subparsers(dest="command", required=True)

    # validate
    p_val = sub.add_parser("validate", help="Validate YAML config without connecting to Kuma")
    p_val.add_argument("-f", "--config", required=True, help="YAML file or directory")
    p_val.add_argument("--json", action="store_true", help="Output JSON")

    # plan
    p_plan = sub.add_parser("plan", help="Show planned changes without modifying Kuma")
    _add_common_config_args(p_plan)
    _add_auth_args(p_plan)

    # apply
    p_apply = sub.add_parser("apply", help="Apply YAML config idempotently to Uptime Kuma")
    _add_common_config_args(p_apply)
    _add_auth_args(p_apply)

    # export
    p_exp = sub.add_parser("export", help="Export live Uptime Kuma state to v2 YAML")
    p_exp.add_argument("-o", "--output", help="Output YAML path (default: stdout)")
    p_exp.add_argument("--reveal-secrets", action="store_true", help="Do not mask secret values")
    p_exp.add_argument("--managed-tag", default=DEFAULT_MANAGED_TAG, help="Managed tag name to strip")
    _add_auth_args(p_exp)

    # convert
    p_conv = sub.add_parser("convert", help="Convert v1 JSON export files to v2 YAML")
    p_conv.add_argument("--monitors", help="Path to v1 monitors.json")
    p_conv.add_argument("--tags", help="Path to v1 tags.json")
    p_conv.add_argument("--notify", help="Path to v1 notify.json")
    p_conv.add_argument("-o", "--output", help="Output YAML path (default: stdout)")
    p_conv.add_argument("--reveal-secrets", action="store_true", help="Do not mask secret values")

    return parser


def _add_common_config_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("-f", "--config", required=True, help="YAML file or directory")
    p.add_argument("--prune", action="store_true", help="Delete managed monitors removed from YAML")
    p.add_argument(
        "--detailed-exitcode",
        action="store_true",
        help="Return exit code 2 when changes are detected/applied",
    )
    p.add_argument("--json", action="store_true", help="Output JSON")
    p.add_argument("--managed-tag", help="Override managed tag name")


def _add_auth_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--url", help="Uptime Kuma URL (or UPTIME_KUMA_URL)")
    p.add_argument("--username", help="Admin username (or UPTIME_KUMA_USERNAME)")
    p.add_argument("--password", help="Admin password (or UPTIME_KUMA_PASSWORD)")
    p.add_argument("--token", help="JWT token (or UPTIME_KUMA_TOKEN)")
    p.add_argument("--2fa-token", dest="totp_token", help="2FA token (or UPTIME_KUMA_2FA_TOKEN)")
    p.add_argument("--timeout", type=float, default=15.0, help="Socket.IO timeout in seconds")


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "validate":
            return _cmd_validate(args)
        if args.command == "plan":
            return _cmd_plan(args)
        if args.command == "apply":
            return _cmd_apply(args)
        if args.command == "export":
            return _cmd_export(args)
        if args.command == "convert":
            return _cmd_convert(args)
        parser.print_help()
        return 1
    except UptimeApiError as exc:
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"[error] {exc}", file=sys.stderr)
        return 1


def _cmd_validate(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    summary = {
        "ok": True,
        "managed_tag": config.managed_tag,
        "tags": len(config.tags),
        "notifications": len(config.notifications),
        "groups": len(config.groups),
        "monitors": len(config.monitors),
    }
    if args.json:
        print(json.dumps(summary, ensure_ascii=False))
    else:
        print(
            f"Valid config: {summary['tags']} tags, {summary['notifications']} notifications, "
            f"{summary['groups']} groups, {summary['monitors']} monitors."
        )
    return 0


def _cmd_plan(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    if args.managed_tag:
        config.managed_tag = args.managed_tag
    auth = AuthConfig.from_env_and_args(
        url=args.url,
        username=args.username,
        password=args.password,
        token=args.token,
        totp_token=args.totp_token,
        timeout=args.timeout,
    )
    with KumaClient(auth) as client:
        state = client.fetch_state()
        result = build_plan(config, state, prune=args.prune)

    _print_plan_result(result, as_json=args.json, applied=False)
    if args.detailed_exitcode and result.has_changes:
        return 2
    return 0


def _cmd_apply(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    if args.managed_tag:
        config.managed_tag = args.managed_tag
    auth = AuthConfig.from_env_and_args(
        url=args.url,
        username=args.username,
        password=args.password,
        token=args.token,
        totp_token=args.totp_token,
        timeout=args.timeout,
    )
    with KumaClient(auth) as client:
        result = apply_plan(client, config, prune=args.prune)

    _print_plan_result(result, as_json=args.json, applied=True)
    if args.detailed_exitcode and result.has_changes:
        return 2
    return 0


def _cmd_export(args: argparse.Namespace) -> int:
    auth = AuthConfig.from_env_and_args(
        url=args.url,
        username=args.username,
        password=args.password,
        token=args.token,
        totp_token=args.totp_token,
        timeout=args.timeout,
    )
    with KumaClient(auth) as client:
        state = client.fetch_state()
    yaml_text = dump_yaml(
        export_state_to_dict(
            state, reveal_secrets=args.reveal_secrets, managed_tag=args.managed_tag
        )
    )
    _write_output(yaml_text, args.output)
    return 0


def _cmd_convert(args: argparse.Namespace) -> int:
    data = convert_v1_files(
        monitors_file=args.monitors,
        tags_file=args.tags,
        notify_file=args.notify,
        reveal_secrets=args.reveal_secrets,
    )
    _write_output(dump_yaml(data), args.output)
    return 0


def _write_output(text: str, output_path: str | None) -> None:
    if output_path:
        Path(output_path).write_text(text, encoding="utf-8")
        print(f"Wrote {output_path}")
    else:
        print(text, end="")


def _print_plan_result(result: PlanResult, as_json: bool, applied: bool) -> None:
    if as_json:
        print(json.dumps(result.to_dict(), ensure_ascii=False))
        return

    if not result.has_changes:
        print("No changes." if not applied else "No changes applied.")
        return

    verb = "Applied" if applied else "Plan"
    for act in result.actions:
        symbol = {"create": "+", "update": "~", "delete": "-"}.get(act.action, "?")
        print(f"  {symbol} [{act.resource_type}] {act.name}")
        for field_name in act.changes:
            d = act.to_dict()["changes"][field_name]
            print(f"      {field_name}: {d[0]!r} -> {d[1]!r}")
    counts = result.summary_counts()
    print(
        f"{verb}: {counts['create']} create, {counts['update']} update, {counts['delete']} delete."
    )


if __name__ == "__main__":
    sys.exit(main())
